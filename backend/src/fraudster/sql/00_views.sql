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

-- Company parameters the rules use, derived from this dataset's own records and ledger (no practice constants:
-- the Final is a different company with its own year, policies and limits). One row per parameter with where it
-- came from; `mise run pipeline` prints them. Check them first on a new dataset.
--   fy_start / fy_end         financial year: from the ledger's first month (the opening balances), 12 months
--   opening_entries           the opening-balances entry (excluded from anomaly rules)
--   approval_limits           distinct numeric approval limits of the authority matrix (R04 split purchases)
--   expense_second_approval   the claim amount from which a second approval is needed (R09b just-under band)
--   payment_weekdays          weekdays carrying >= 90 % of supplier payments: the payment runs (R18)
--   authority_payees          payees of wires the tax-filing / loan registers document (R07 / R07c exclusions)
--   documented_wires          wires a register documents (tax filings, loan statement, rent schedule)
CREATE OR REPLACE TABLE params (
    key String, num Float64, nums Array(Float64), day Date, names Array(String), source String
) ENGINE = MergeTree ORDER BY key;

INSERT INTO params (key, day, source)
SELECT 'fy_start', toStartOfMonth(min(posting_date)), 'first month of the ledger' FROM entries;

INSERT INTO params (key, day, source)
SELECT 'fy_end', addMonths(toStartOfMonth(min(posting_date)), 12) - 1, 'fy_start + 12 months - 1 day' FROM entries;

-- An opening entry says so in its memo; failing that, the largest entry (>= 10 lines) on the ledger's first day.
INSERT INTO params (key, names, source)
WITH first_day AS (SELECT entry_number, count() AS lines FROM ledger
                   WHERE posting_date = (SELECT min(posting_date) FROM ledger) GROUP BY entry_number),
     by_memo AS (SELECT groupUniqArray(entry_number) AS e FROM entries WHERE match(memo, '(?i)opening balance'))
SELECT 'opening_entries',
       if(notEmpty(m.e), m.e, if(max(f.lines) >= 10, [argMax(f.entry_number, f.lines)], [])),
       if(notEmpty(m.e), 'memo mentions opening balances', 'largest entry on the first day')
FROM first_day f CROSS JOIN by_memo m GROUP BY m.e;

-- Fallback without an authority matrix: typical round amounts (1 significant digit) at the 50/90/99 % quantiles
-- of supplier invoices.
INSERT INTO params (key, nums, source)
WITH (SELECT arraySort(groupUniqArray(toFloat64OrZero(`Approval limit`))) FROM rec_company_authority_matrix
      WHERE toFloat64OrZero(`Approval limit`) > 0) AS matrix,
     (SELECT arrayDistinct(arrayMap(x -> round(x / pow(10, floor(log10(x)))) * pow(10, floor(log10(x))),
                                    arrayFilter(x -> x > 0, quantiles(0.5, 0.9, 0.99)(amount))))
      FROM ap_invoices WHERE kind = 'invoice') AS by_data
SELECT 'approval_limits', if(notEmpty(matrix), matrix, by_data),
       if(notEmpty(matrix), 'authority matrix', 'no authority matrix: invoice amount quantiles');

-- From the expense policy text ("Second approval from USD 500.00"); failing that, the round amount (multiple of
-- 50) under which claims bunch most: many claims in [0.9 x, x), few in [x, 1.1 x).
INSERT INTO params (key, num, source)
WITH (SELECT max(toFloat64OrZero(replaceAll(extract(text,
          '(?i)second approval (?:from|above|over|at|for amounts? (?:from|above|over)) [A-Z]{0,3} ?([0-9][0-9,]*(?:[.][0-9]+)?)'),
          ',', ''))) FROM rec_policy_text) AS policy,
     (SELECT argMax(x, below / (above + 1)) FROM (
          SELECT x, countIf(c.amount >= 0.9 * x AND c.amount < x) AS below, countIf(c.amount >= x AND c.amount < 1.1 * x) AS above
          FROM expense_claims c ARRAY JOIN arrayMap(i -> 50. * i, range(2, 201)) AS x
          WHERE NOT c.is_repayment GROUP BY x HAVING below >= 20)) AS by_data
SELECT 'expense_second_approval', if(policy > 0, policy, by_data),
       if(policy > 0, 'expense policy text', 'no policy threshold found: where claims bunch below a round amount');

INSERT INTO params (key, nums, source)
WITH d AS (SELECT toFloat64(toDayOfWeek(posting_date)) AS wd, toFloat64(count()) AS n FROM ap_payments GROUP BY wd),
     s AS (SELECT arrayReverseSort(x -> x.2, groupArray((wd, n))) AS days, sum(n) AS total FROM d)
SELECT 'payment_weekdays',
       arraySort(arrayMap(x -> x.1, arrayFilter((x, cum) -> cum - x.2 < 0.9 * total, days,
                                               arrayCumSum(arrayMap(x -> x.2, days))))),
       'weekdays carrying >= 90 % of supplier payments'
FROM s;

INSERT INTO params (key, names, source)
SELECT 'documented_wires', groupUniqArray(e), 'journal entries in the tax filings, loan statement and rent schedule'
FROM (SELECT `Journal entry` AS e FROM rec_tax_filings UNION ALL SELECT `Journal entry` FROM rec_loan_statement
      UNION ALL SELECT `Journal entry` FROM rec_rent_schedule) WHERE e != '';

INSERT INTO params (key, names, source)
SELECT 'authority_payees', groupUniqArray(payee_raw), 'payees of wires the tax filings / loan statement document'
FROM wire_payments
WHERE payee_raw != '' AND entry_number IN (SELECT `Journal entry` FROM rec_tax_filings
                                           UNION ALL SELECT `Journal entry` FROM rec_loan_statement);
