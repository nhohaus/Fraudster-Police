-- Parsing layer: turns ledger lines + records CSVs into typed business objects.
-- Only this file depends on memo formats; adapt it first if the Final ledger looks different.
-- Statements are separated by a line ending in ';'.

CREATE OR REPLACE TABLE people ENGINE = MergeTree ORDER BY person_id AS
SELECT `Person ID` AS person_id, `Employee no` AS employee_no, Name AS name, Title AS title,
       Department AS department, Site AS site, Manager AS manager_id,
       Title IN ('Accounts payable specialist', 'Accounts receivable specialist', 'General ledger accountant',
                 'Payroll administrator', 'Stores operative', 'Treasury manager') AS is_processor,
       toFloat64OrNull(nullIf(am.`Approval limit`, 'Unlimited')) AS approval_limit,
       am.`Approval limit` = 'Unlimited' AS unlimited
FROM rec_company_staff_directory s
LEFT JOIN rec_company_authority_matrix am ON am.Title = s.Title;

CREATE OR REPLACE TABLE suppliers ENGINE = MergeTree ORDER BY supplier_id AS
SELECT `Supplier ID` AS supplier_id, Name AS name, Category AS category, City AS city
FROM rec_company_supplier_list;

CREATE OR REPLACE TABLE customers ENGINE = MergeTree ORDER BY customer_id AS
SELECT `Customer ID` AS customer_id, Name AS name, City AS city FROM rec_company_customer_list;

-- One row per journal entry.
CREATE OR REPLACE TABLE entries ENGINE = MergeTree ORDER BY entry_number AS
SELECT entry_number,
       any(posting_date) AS posting_date,
       any(source) AS source,
       any(document_number) AS document_number,
       argMin(memo, line) AS memo,
       toFloat64(sum(debit)) AS amount,
       any(preparer) AS preparer, any(preparer_id) AS preparer_id,
       any(approver) AS approver, any(approver_id) AS approver_id,
       groupArray(account) AS accounts,
       arrayStringConcat(arraySort(groupUniqArray(replaceRegexpOne(account, '^Source account ', ''))), ' + ')
           AS account_set
FROM ledger GROUP BY entry_number;

-- Accounts payable invoices (incl. voids and keying corrections).
CREATE OR REPLACE TABLE ap_invoices ENGINE = MergeTree ORDER BY entry_number AS
SELECT e.entry_number, e.posting_date, e.amount, e.preparer_id, e.approver_id, e.document_number,
       multiIf(startsWith(e.memo, 'Void duplicate entry'), 'void',
               startsWith(e.memo, 'Correction of keying error'), 'correction', 'invoice') AS kind,
       regexpExtract(e.memo, '^(?:Void duplicate entry - |Correction of keying error - )?(.+?) inv (\\S+)$', 1)
           AS supplier_name,
       regexpExtract(e.memo, ' inv (\\S+)$', 1) AS invoice_no,
       x.expense_account
FROM entries e
LEFT JOIN (SELECT entry_number, anyIf(replaceRegexpOne(account, '^Source account ', ''), debit > 0) AS expense_account
           FROM ledger WHERE source = 'Accounts Payable' GROUP BY entry_number) x USING entry_number
WHERE e.source = 'Accounts Payable';

CREATE OR REPLACE TABLE ap_payments ENGINE = MergeTree ORDER BY entry_number AS
SELECT entry_number, posting_date, amount, preparer_id, approver_id, document_number AS payment_ref,
       regexpExtract(memo, '^AP pymt - (.+?) inv (\\S+)$', 1) AS supplier_name,
       regexpExtract(memo, ' inv (\\S+)$', 1) AS invoice_no,
       replaceRegexpOne(regexpExtract(memo, ' inv (\\S+)$', 1), '-(1|R)$', '') AS invoice_base
FROM entries WHERE source = 'Cash Disbursements';

-- Payments matched to the invoice they settle (latest real invoice with that number).
CREATE OR REPLACE TABLE ap_matched ENGINE = MergeTree ORDER BY payment_entry AS
SELECT p.entry_number AS payment_entry, p.posting_date AS paid_on, p.amount AS paid_amount,
       p.supplier_name, p.invoice_no, p.invoice_base, p.approver_id AS payment_approver_id,
       i.entry_number AS invoice_entry, i.posting_date AS invoiced_on, i.amount AS invoice_amount,
       i.preparer_id AS invoice_preparer_id, i.approver_id AS invoice_approver_id,
       if(i.entry_number = '', NULL, dateDiff('day', i.posting_date, p.posting_date)) AS days_to_pay
FROM ap_payments p
LEFT JOIN (SELECT * FROM ap_invoices WHERE kind = 'invoice') i
    ON i.supplier_name = p.supplier_name AND i.invoice_no = p.invoice_base;

-- Every counterparty the ledger shows, with where it was seen.
CREATE OR REPLACE TABLE suppliers_seen ENGINE = MergeTree ORDER BY name AS
SELECT supplier_name AS name, countIf(kind = 'invoice') AS invoices, min(posting_date) AS first_invoice,
       sum(amount) AS invoiced, s.supplier_id
FROM ap_invoices LEFT JOIN suppliers s ON s.name = supplier_name
GROUP BY supplier_name, s.supplier_id;

CREATE OR REPLACE TABLE sales_docs ENGINE = MergeTree ORDER BY entry_number AS
SELECT e.entry_number, e.posting_date, e.amount, e.preparer_id, e.approver_id, e.document_number,
       if(position(e.memo, ' credit note ') > 0, 'credit_note', 'invoice') AS kind,
       regexpExtract(e.memo, '^(.+?) (?:inv|credit note) ', 1) AS customer_name,
       regexpExtract(e.memo, ' SR (\\d+)$', 1) AS rep_employee_no,
       has(e.accounts, 'Source account SERVICE REVENUE 001 Product sales') AS is_product_sale
FROM entries e WHERE e.source = 'Sales';

CREATE OR REPLACE TABLE shipments ENGINE = MergeTree ORDER BY entry_number AS
SELECT entry_number, posting_date, amount, document_number AS delivery_note,
       regexpExtract(memo, ' for (INV-\\d+)$', 1) AS invoice_no
FROM entries WHERE source = 'Inventory' AND startsWith(memo, 'Cost of goods sold relief');

CREATE OR REPLACE TABLE receipts ENGINE = MergeTree ORDER BY entry_number AS
SELECT e.entry_number, e.posting_date, e.amount, e.preparer_id, e.approver_id, e.document_number, e.memo,
       if(startsWith(e.memo, 'Deposit - '), substring(e.memo, 11), regexpExtract(e.memo, '^Refund - (.+?) duplicate', 1))
           AS party_name,
       c.credit_account
FROM entries e
LEFT JOIN (SELECT entry_number, anyIf(replaceRegexpOne(account, '^Source account ', ''), credit > 0) AS credit_account
           FROM ledger WHERE source = 'Cash Receipts' GROUP BY entry_number) c USING entry_number
WHERE e.source = 'Cash Receipts';

CREATE OR REPLACE TABLE expense_claims ENGINE = MergeTree ORDER BY entry_number AS
SELECT e.entry_number, e.posting_date, e.amount, e.preparer_id, e.approver_id, e.document_number AS claim_no,
       startsWith(e.memo, 'Repayment of overclaimed') AS is_repayment,
       regexpExtract(e.memo, 'employee (\\d+)$', 1) AS employee_no,
       p.person_id AS employee_id, p.manager_id AS employee_manager_id
FROM entries e LEFT JOIN people p ON p.employee_no = regexpExtract(e.memo, 'employee (\\d+)$', 1)
WHERE e.source = 'Expense Claims';

CREATE OR REPLACE TABLE payroll ENGINE = MergeTree ORDER BY entry_number AS
SELECT e.entry_number, e.posting_date, e.amount, e.preparer_id, e.approver_id, e.document_number AS payslip,
       regexpExtract(e.memo, '^Payroll (\\d{4}-\\d{2})', 1) AS period,
       regexpExtract(e.memo, 'employee (\\d+)', 1) AS employee_no,
       multiIf(endsWith(e.memo, 'final pay'), 'final', endsWith(e.memo, 'severance'), 'severance', 'regular')
           AS pay_type,
       e.memo, p.person_id AS employee_id, p.manager_id AS employee_manager_id
FROM entries e LEFT JOIN people p ON p.employee_no = regexpExtract(e.memo, 'employee (\\d+)', 1)
WHERE e.source = 'Payroll';

CREATE OR REPLACE TABLE manual_journals ENGINE = MergeTree ORDER BY entry_number AS
SELECT * FROM entries WHERE source = 'General';

CREATE OR REPLACE TABLE wire_payments ENGINE = MergeTree ORDER BY entry_number AS
SELECT entry_number, posting_date, amount, source, preparer_id, approver_id, document_number, memo,
       -- payee = the Title Case words before the first lowercase word
       regexpExtract(memo, '^Wire payment - (.+?) [a-z]', 1) AS payee_raw
FROM entries WHERE startsWith(memo, 'Wire payment - ');

-- Who touched what, in which role (preparer / approver / subject of the entry).
CREATE OR REPLACE TABLE people_roles ENGINE = MergeTree ORDER BY (person_id, entry_number) AS
SELECT entry_number, preparer_id AS person_id, 'preparer' AS role FROM entries WHERE preparer_id != ''
UNION ALL SELECT entry_number, approver_id, 'approver' FROM entries WHERE approver_id != ''
UNION ALL SELECT entry_number, employee_id, 'claimant' FROM expense_claims WHERE employee_id != ''
UNION ALL SELECT entry_number, employee_id, 'payee' FROM payroll WHERE employee_id != ''
UNION ALL SELECT s.entry_number, p.person_id, 'sales_rep' FROM sales_docs s
          JOIN people p ON p.employee_no = s.rep_employee_no WHERE s.rep_employee_no != '';
