-- 00_views.sql — parsed helper views on top of load_db.py output (DuckDB)
-- Run after load_db.py. All views are free (no PBC units).

-- People with their authority role + approval limit (title match against the authority matrix)
CREATE OR REPLACE VIEW people_roles AS
SELECT p.*, am.role, try_cast(nullif(am.approval_limit, 'Unlimited') AS DOUBLE) AS approval_limit,
       am.approval_limit = 'Unlimited' AS unlimited
FROM people p
LEFT JOIN rec_authority_matrix_all am
  ON lower(am.title) = lower(p.title)
  OR (am.role = 'staff' AND p.title IN ('Production technician','Machine operator','Maintenance engineer','Planner',
      'Process engineer','Mission-integration specialist','Quality inspector','Test and qualification engineer'));

-- Entry-level view with role info for preparer and approver
CREATE OR REPLACE VIEW entries_x AS
SELECT e.*, pp.title AS preparer_title, pp.department AS preparer_dept, pp.role AS preparer_role,
       pa.title AS approver_title, pa.department AS approver_dept, pa.role AS approver_role,
       pa.approval_limit AS approver_limit, pa.unlimited AS approver_unlimited,
       dayofweek(e.posting_date) IN (0, 6) AS weekend
FROM entries e
LEFT JOIN people_roles pp ON pp.person_id = e.preparer_id
LEFT JOIN people_roles pa ON pa.person_id = e.approver_id;

-- Supplier invoices (Accounts Payable): "<Supplier> inv <invoice no>"
CREATE OR REPLACE VIEW ap_invoices AS
SELECT entry_id, posting_date, doc_no AS invoice_no,
       regexp_replace(regexp_extract(memo, '^(.*) inv (.*)$', 1), '^(Void duplicate entry|Correction of keying error) - ', '') AS supplier_name,
       regexp_extract(memo, '^(Void duplicate entry|Correction of keying error) - ', 1) AS correction_type,
       sum(credit) FILTER (WHERE account_code = 'AP 001') AS amount,
       string_agg(DISTINCT account_code, ', ' ORDER BY account_code) FILTER (WHERE account_code <> 'AP 001') AS expense_accounts,
       any_value(preparer_id) AS preparer_id, any_value(approver_id) AS approver_id, any_value(memo) AS memo
FROM ledger WHERE source = 'Accounts Payable'
GROUP BY entry_id, posting_date, doc_no, memo;

-- Supplier payments (Cash Disbursements): "AP pymt - <Supplier> inv <invoice no>"
CREATE OR REPLACE VIEW ap_payments AS
SELECT entry_id, posting_date, doc_no AS payment_ref,
       regexp_extract(memo, '^AP pymt - (.*) inv (.*)$', 1) AS supplier_name,
       regexp_extract(memo, '^AP pymt - (.*) inv (.*)$', 2) AS invoice_no,
       sum(debit) FILTER (WHERE account_code = 'AP 001') AS amount,
       any_value(preparer_id) AS preparer_id, any_value(approver_id) AS approver_id
FROM ledger WHERE source = 'Cash Disbursements'
GROUP BY entry_id, posting_date, doc_no, memo;

-- Invoice -> payment match (incl. payment lag in days)
CREATE OR REPLACE VIEW ap_matched AS
SELECT i.*, p.entry_id AS pay_entry_id, p.posting_date AS pay_date, p.amount AS pay_amount,
       p.payment_ref, date_diff('day', i.posting_date, p.posting_date) AS lag_days
FROM ap_invoices i
LEFT JOIN ap_payments p ON p.supplier_name = i.supplier_name AND p.invoice_no = i.invoice_no;

-- Supplier master incl. whether it is on the official supplier list
CREATE OR REPLACE VIEW suppliers_seen AS
SELECT s.supplier_name, sl.supplier_id, sl.category, sl.supplier_id IS NOT NULL AS on_supplier_list,
       min(s.posting_date) AS first_seen, count(*) AS n_invoices, sum(s.amount) AS total
FROM ap_invoices s LEFT JOIN rec_company_supplier_list sl ON sl.name = s.supplier_name
GROUP BY ALL;

-- Sales invoices / credit notes: "<Customer> inv INV-x SR <rep employee no>"
CREATE OR REPLACE VIEW sales_docs AS
SELECT entry_id, posting_date, doc_no,
       CASE WHEN memo LIKE '%credit note%' THEN 'credit_note' ELSE 'invoice' END AS kind,
       coalesce(nullif(regexp_extract(memo, '^(.*) inv ', 1), ''), regexp_extract(memo, '^(.*) credit note', 1)) AS customer_name,
       regexp_extract(memo, ' SR (\d+)', 1) AS rep_employee_no,
       sum(debit) FILTER (WHERE account_code = 'AR 001') - sum(credit) FILTER (WHERE account_code = 'AR 001') AS ar_amount,
       sum(credit) FILTER (WHERE account_code LIKE 'SERVICE REVENUE%') - sum(debit) FILTER (WHERE account_code LIKE 'SERVICE REVENUE%') AS revenue,
       any_value(memo) AS memo, any_value(preparer_id) AS preparer_id, any_value(approver_id) AS approver_id
FROM ledger WHERE source = 'Sales'
GROUP BY entry_id, posting_date, doc_no, memo;

-- Shipments (COGS relief) per sales invoice: "Cost of goods sold relief on shipment DN-x for INV-y"
CREATE OR REPLACE VIEW shipments AS
SELECT entry_id, posting_date, doc_no AS dn_no, regexp_extract(memo, 'for (INV-\d+)', 1) AS invoice_no,
       sum(debit) FILTER (WHERE account_code = 'COGS 001') AS cogs
FROM ledger WHERE source = 'Inventory' AND memo LIKE 'Cost of goods sold relief%'
GROUP BY ALL;

-- Customer receipts: "Deposit - <Customer>"
CREATE OR REPLACE VIEW receipts AS
SELECT entry_id, posting_date, doc_no, regexp_extract(memo, '^Deposit - (.*)$', 1) AS customer_name,
       sum(debit) FILTER (WHERE account_code = 'CASH 001') AS amount,
       string_agg(DISTINCT account_code, ', ' ORDER BY account_code) AS accounts
FROM ledger WHERE source = 'Cash Receipts'
GROUP BY ALL;

-- Expense claims: "Expense claim EC-x employee <no>"
CREATE OR REPLACE VIEW expense_claims AS
SELECT entry_id, posting_date, doc_no AS claim_no,
       regexp_extract(memo, 'employee (\d+)', 1) AS employee_no,
       memo LIKE 'Repayment%' AS is_repayment,
       sum(credit) FILTER (WHERE account_code = 'CASH 001') - sum(debit) FILTER (WHERE account_code = 'CASH 001') AS amount,
       string_agg(DISTINCT account_code, ', ' ORDER BY account_code) FILTER (WHERE account_code <> 'CASH 001') AS expense_accounts,
       any_value(preparer_id) AS preparer_id, any_value(approver_id) AS approver_id
FROM ledger WHERE source = 'Expense Claims'
GROUP BY ALL;

-- Payroll lines: "Payroll YYYY-MM employee <no> [final pay|severance]"
CREATE OR REPLACE VIEW payroll AS
SELECT entry_id, posting_date, doc_no,
       regexp_extract(memo, 'Payroll (\d{4}-\d{2})', 1) AS period,
       regexp_extract(memo, 'employee (\d+)', 1) AS employee_no,
       regexp_extract(memo, 'employee \d+ (.*)$', 1) AS pay_type,
       sum(debit) FILTER (WHERE account_code = 'WAGES 001') AS gross
FROM ledger WHERE source = 'Payroll'
GROUP BY ALL;

-- Manual journals (General / Treasury / Property / Inventory adjustments) by a human preparer
CREATE OR REPLACE VIEW manual_journals AS
SELECT * FROM entries_x
WHERE preparer_id IS NOT NULL AND source IN ('General', 'Treasury', 'Property', 'Inventory', 'Bank');

-- Wire payments booked as journals (outside the AP invoice process): "Wire payment - <Payee> <purpose>"
CREATE OR REPLACE VIEW wire_payments AS
SELECT e.entry_id, e.posting_date, e.source, e.doc_no, e.memo, e.amount, e.preparer_id, e.approver_id,
       regexp_extract(e.memo, '^Wire payment - (.+?) (settlement|per agreement|monthly retainer|rent|premium|membership|purchase|payroll|sales tax|property tax)', 1) AS payee,
       regexp_extract(e.memo, '(settlement of account|settlement instalment|per agreement|monthly retainer|membership dues|rent)', 1) AS purpose
FROM entries_x e WHERE e.memo LIKE 'Wire payment - %';
