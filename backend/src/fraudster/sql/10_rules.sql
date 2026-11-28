-- Rules R01-R18: known fraud patterns (ACFE fraud tree). One row per hit.
--   entry_number = '' -> a counterparty- or person-level signal (no single entry)
--   person_id    = '' -> people are taken from people_roles (preparer / approver / claimant / payee / rep)

CREATE OR REPLACE TABLE signals_rules (
    entry_number String, rule LowCardinality(String), counterparty String, person_id String, detail String
) ENGINE = MergeTree ORDER BY (rule, entry_number);

-- R01 invoice paid within 7 days (company median ~31). Flag the invoice side (more documents) and the payment.
INSERT INTO signals_rules
SELECT e, 'R01', supplier_name, '', concat('invoice ', invoice_no, ' paid after ', toString(days_to_pay), ' days')
FROM ap_matched ARRAY JOIN [invoice_entry, payment_entry] AS e
WHERE days_to_pay <= 7 AND invoice_entry != '';

-- R01b supplier whose median payment time is <= 10 days (counterparty level).
INSERT INTO signals_rules
SELECT '', 'R01b', supplier_name, '', concat('median ', toString(median(days_to_pay)), ' days over ', toString(count()), ' payments')
FROM ap_matched WHERE invoice_entry != '' GROUP BY supplier_name
HAVING count() >= 3 AND median(days_to_pay) <= 10;

-- R02 same invoice paid twice (incl. suffixed numbers like INV-1-1 / A123R).
INSERT INTO signals_rules
SELECT payment_entry, 'R02', supplier_name, '',
       concat('invoice ', invoice_base, ' paid ', toString(n), ' times', if(invoice_no != invoice_base, concat(' (as ', invoice_no, ')'), ''))
FROM (SELECT *, count() OVER (PARTITION BY supplier_name, invoice_base) AS n FROM ap_matched)
WHERE n > 1 OR invoice_no != invoice_base;

-- R02 (invoice side) an invoice re-entered under an altered number (suffix -1 / R) for a number already
-- invoiced by the same supplier. The invoice side carries the vendor records, so it is the better request.
INSERT INTO signals_rules
SELECT d.entry_number, 'R02', d.supplier_name, '',
       concat('invoice ', d.invoice_no, ' re-enters ', o.invoice_no, ' (', toString(o.posting_date), ', ', toString(round(o.amount, 2)), ')')
FROM (SELECT * FROM ap_invoices WHERE kind = 'invoice' AND match(invoice_no, '(-1|R)$')) d
JOIN (SELECT * FROM ap_invoices WHERE kind = 'invoice') o
    ON o.supplier_name = d.supplier_name AND o.invoice_no = replaceRegexpOne(d.invoice_no, '(-1|R)$', '');

-- R02b fuzzy duplicate: same supplier, same amount, and an invoice number that is nearly the same
-- (prefix/suffix added, digits swapped or changed: <= 2 edits on the digits). Recurring fixed fees repeat the
-- amount with unrelated numbers, so the number similarity is what makes this a duplicate.
INSERT INTO signals_rules
WITH inv AS (
    SELECT entry_number, supplier_name, posting_date, round(amount, 2) AS amt, invoice_no,
           replaceRegexpAll(invoice_no, '[^0-9]', '') AS digits
    FROM ap_invoices WHERE kind = 'invoice' AND amount >= 100)
SELECT b.entry_number, 'R02b', b.supplier_name, '',
       concat('invoice ', b.invoice_no, ' (', toString(b.posting_date), ') repeats ', a.invoice_no, ' (',
              toString(a.posting_date), ') for the same ', toString(b.amt))
FROM inv a JOIN inv b ON a.supplier_name = b.supplier_name AND a.amt = b.amt
WHERE b.posting_date >= a.posting_date AND a.entry_number != b.entry_number AND a.invoice_no != b.invoice_no
  AND (b.posting_date > a.posting_date OR a.entry_number < b.entry_number)
  AND editDistance(a.digits, b.digits) <= 2 AND length(a.digits) >= 4;

-- R03 payment without a matching invoice (prior-year opening payables excluded).
INSERT INTO signals_rules
SELECT payment_entry, 'R03', supplier_name, '', concat('no invoice ', invoice_no, ' in ledger or opening items')
FROM ap_matched
WHERE invoice_entry = '' AND invoice_base NOT IN (SELECT Document FROM rec_opening_items WHERE Type = 'payable');

-- R04 >= 3 invoices from one supplier within 7 days, each just under an approval limit (split purchases).
-- Limits from the authority matrix (params.approval_limits).
INSERT INTO signals_rules
WITH near AS (
    SELECT entry_number, supplier_name, posting_date, amount,
           arrayFirst(l -> amount >= 0.85 * l AND amount < l, (SELECT nums FROM params WHERE key = 'approval_limits')) AS lim
    FROM ap_invoices WHERE kind = 'invoice' AND lim > 0)
SELECT a.entry_number, 'R04', a.supplier_name, '',
       concat(toString(count()), ' invoices just under ', toString(any(a.lim)), ' within 7 days')
FROM near a JOIN near b ON a.supplier_name = b.supplier_name AND a.lim = b.lim
WHERE abs(dateDiff('day', a.posting_date, b.posting_date)) <= 7
GROUP BY a.entry_number, a.supplier_name HAVING count() >= 3;

-- R05a self-approved entry.
INSERT INTO signals_rules
SELECT entry_number, 'R05a', '', preparer_id, concat(preparer, ' prepared and approved')
FROM entries WHERE preparer_id != '' AND preparer_id = approver_id;

-- R05b approved above the approver's limit (authority matrix; 0-limit approvers are R06's job).
INSERT INTO signals_rules
SELECT e.entry_number, 'R05b', '', e.approver_id,
       concat(e.approver, ' (', p.title, ', limit ', toString(p.approval_limit), ') approved ', toString(round(e.amount, 2)))
FROM entries e JOIN people p ON p.person_id = e.approver_id
WHERE NOT p.unlimited AND p.approval_limit > 0 AND e.amount > p.approval_limit;

-- R06 manual journal approved by someone without approval authority and no delegation covering the date.
INSERT INTO signals_rules
WITH dlg AS (
    SELECT regexpExtract(`To`, '\\((p-\\d+)\\)', 1) AS to_id, toDate(`Valid from`) AS d_from, toDate(`Valid to`) AS d_to
    FROM rec_delegations)
SELECT j.entry_number, 'R06', '', j.approver_id, concat(j.approver, ' (', p.title, ') approved a journal without delegation')
FROM manual_journals j JOIN people p ON p.person_id = j.approver_id
WHERE ifNull(p.approval_limit, 0) = 0 AND NOT p.unlimited
  AND j.entry_number NOT IN (
      SELECT j2.entry_number FROM manual_journals j2 JOIN dlg ON dlg.to_id = j2.approver_id
      WHERE j2.posting_date BETWEEN dlg.d_from AND dlg.d_to);

-- R07 journal wire to a payee that is not on the supplier list. Tax authorities and lenders are excluded by what
-- the registers document (params.authority_payees / documented_wires), not by name.
INSERT INTO signals_rules
SELECT w.entry_number, 'R07', w.payee_raw, '', concat('wire to ', w.payee_raw, ', not on supplier list')
FROM wire_payments w
WHERE w.source = 'General' AND w.payee_raw != ''
  AND w.payee_raw NOT IN (SELECT name FROM suppliers)
  AND NOT has((SELECT names FROM params WHERE key = 'authority_payees'), w.payee_raw)
  AND NOT has((SELECT names FROM params WHERE key = 'documented_wires'), w.entry_number);

-- R07c the same unlisted payee wired by journal again and again (a "retainer" or "instalment" with no supplier
-- record, contract or invoice behind it): one-off wires are usually fees, a recurring stream to a payee nobody
-- onboarded is where a fictitious payee hides. Wires a register documents (rent, tax, loan) are excluded.
INSERT INTO signals_rules
WITH w AS (
    SELECT entry_number, payee_raw, amount, count() OVER (PARTITION BY payee_raw) AS n,
           sum(amount) OVER (PARTITION BY payee_raw) AS total
    FROM wire_payments
    WHERE source = 'General' AND payee_raw != ''
      AND payee_raw NOT IN (SELECT name FROM suppliers)
      AND NOT has((SELECT names FROM params WHERE key = 'authority_payees'), payee_raw)
      AND NOT has((SELECT names FROM params WHERE key = 'documented_wires'), entry_number))
SELECT entry_number, 'R07c', payee_raw, '',
       concat(toString(n), ' journal wires to unlisted payee ', payee_raw, ', ', toString(round(total, 2)), ' in total')
FROM w WHERE n >= 3;

-- R07b wire paid to a person on the staff directory (not payroll).
INSERT INTO signals_rules
SELECT w.entry_number, 'R07b', w.payee_raw, p.person_id, concat('wire to employee ', p.name, ' (', p.title, '): ', w.memo)
FROM wire_payments w JOIN people p ON p.name = w.payee_raw;

-- R08a / R08b supplier interest declared before (look-alike) / after the supplier was first used.
INSERT INTO signals_rules
SELECT ifNull(fi.entry_number, ''), if(toDate(d.`Filed on`) <= s.first_invoice, 'R08a', 'R08b'), s.name,
       regexpExtract(d.Employee, '\\((p-\\d+)\\)', 1),
       concat(d.Employee, ' declared "', d.Nature, '" in ', d.Supplier, ' on ', d.`Filed on`,
              '; first invoice ', toString(s.first_invoice))
FROM rec_disclosures d
JOIN suppliers_seen s ON s.supplier_id = d.`Supplier ID`
LEFT JOIN (SELECT supplier_name, argMin(entry_number, posting_date) AS entry_number FROM ap_invoices
           WHERE kind = 'invoice' GROUP BY supplier_name) fi ON fi.supplier_name = s.name
WHERE d.`Supplier ID` NOT IN ('', '-');

-- R09a same expense amount claimed again by the same employee.
INSERT INTO signals_rules
SELECT entry_number, 'R09a', '', employee_id, concat('amount ', toString(amount), ' claimed ', toString(n), ' times')
FROM (SELECT *, count() OVER (PARTITION BY employee_no, amount) AS n FROM expense_claims WHERE NOT is_repayment)
WHERE n > 1;

-- R09b expense claim just under the second-approval threshold (params.expense_second_approval: policy text, else
-- where claims bunch), band = threshold x [0.9, 1).
INSERT INTO signals_rules
WITH (SELECT num FROM params WHERE key = 'expense_second_approval') AS t
SELECT entry_number, 'R09b', '', employee_id, concat('claim ', claim_no, ' for ', toString(amount))
FROM expense_claims WHERE NOT is_repayment AND t > 0 AND amount >= 0.9 * t AND amount < t;

-- R09c expense approved by someone other than the claimant's manager.
INSERT INTO signals_rules
SELECT entry_number, 'R09c', '', approver_id, concat('claim ', claim_no, ' approved by non-manager')
FROM expense_claims WHERE NOT is_repayment AND approver_id != '' AND approver_id != employee_manager_id;

-- R10a payslip for an employee number not in the staff directory.
INSERT INTO signals_rules
SELECT entry_number, 'R10a', '', '', concat('employee ', employee_no, ' not in staff directory (', period, ')')
FROM payroll WHERE employee_id = '';

-- R10b paid after the final pay. Memo suffixes ("final pay", "severance") are typed text, so they must not
-- hide anything: every payslip after the first final pay counts, except one severance payment.
INSERT INTO signals_rules
SELECT p.entry_number, 'R10b', '', p.employee_id,
       concat(p.pay_type, ' payslip for ', p.period, ' after final pay in ', f.final_period)
FROM (SELECT *, row_number() OVER (PARTITION BY employee_no, pay_type ORDER BY period) AS nth FROM payroll) p
JOIN (SELECT employee_no, min(period) AS final_period FROM payroll WHERE pay_type = 'final' GROUP BY employee_no) f
    USING employee_no
WHERE p.period > f.final_period AND NOT (p.pay_type = 'severance' AND p.nth = 1);

-- R10c two payslips for the same employee in one month (any label; a final pay plus one severance excepted).
INSERT INTO signals_rules
SELECT entry_number, 'R10c', '', employee_id, concat(toString(n), ' payslips for ', period, ' (', labels, ')')
FROM (SELECT *, count() OVER w AS n, countIf(pay_type != 'severance') OVER w AS n_pay,
             arrayStringConcat(groupArray(pay_type) OVER w, ', ') AS labels
      FROM payroll WINDOW w AS (PARTITION BY employee_no, period))
WHERE n_pay > 1;

-- R10e more than one "final pay" for the same employee.
INSERT INTO signals_rules
SELECT entry_number, 'R10e', '', employee_id, concat('final pay number ', toString(nth), ' (', period, ')')
FROM (SELECT *, row_number() OVER (PARTITION BY employee_no ORDER BY period) AS nth FROM payroll WHERE pay_type = 'final')
WHERE nth > 1;

-- R10d on payroll without a manager.
INSERT INTO signals_rules
SELECT p.entry_number, 'R10d', '', p.employee_id, concat(pe.name, ' (', pe.title, ') has no manager')
FROM payroll p JOIN people pe ON pe.person_id = p.employee_id
WHERE pe.manager_id = '' AND NOT pe.unlimited;

-- R10f joined the payroll mid-year (first payslip after the opening month): where ghost employees hide.
INSERT INTO signals_rules
SELECT p.entry_number, 'R10f', '', p.employee_id, concat('first payslip ', f.first_period, ', ', toString(f.n), ' payslips since')
FROM payroll p
JOIN (SELECT employee_no, min(period) AS first_period, count() AS n FROM payroll GROUP BY employee_no) f USING employee_no
WHERE f.first_period > (SELECT min(period) FROM payroll) AND p.period = f.first_period;

-- R10g pay far above the job title's median (> 1.4x, titles with >= 3 people). Made-up employees are often
-- set up with a generous salary; real senior hires usually get a different title.
INSERT INTO signals_rules
WITH g AS (
    SELECT p.employee_no AS employee_no, any(p.employee_id) AS pid, any(pe.title) AS title,
           median(p.amount) AS pay, min(p.period) AS first_period
    FROM payroll p JOIN people pe ON pe.person_id = p.employee_id
    WHERE p.pay_type = 'regular' GROUP BY p.employee_no),
t AS (SELECT title, median(pay) AS med, count() AS n FROM g GROUP BY title)
SELECT p.entry_number, 'R10g', '', g.pid,
       concat('pay ', toString(round(g.pay)), ' vs ', g.title, ' median ', toString(round(t.med)),
              ', first paid ', g.first_period)
FROM payroll p JOIN g ON g.employee_no = p.employee_no JOIN t ON t.title = g.title
WHERE p.pay_type = 'regular' AND t.n >= 3 AND g.pay > 1.4 * t.med;

-- R11 supplier average invoice up every quarter of the financial year (counterparty level).
INSERT INTO signals_rules
SELECT '', 'R11', supplier_name, '', concat('quarterly averages ', arrayStringConcat(arrayMap(x -> toString(round(x)), avgs), ' -> '))
FROM (SELECT supplier_name, arrayMap(t -> t.2, arraySort(groupArray((q, a)))) AS avgs
      FROM (SELECT supplier_name, intDiv(dateDiff('month', (SELECT day FROM params WHERE key = 'fy_start'),
                                                     toStartOfMonth(posting_date)), 3) + 1 AS q,
                   avg(amount) AS a, count() AS n
            FROM ap_invoices WHERE kind = 'invoice'
              AND posting_date BETWEEN (SELECT day FROM params WHERE key = 'fy_start') AND (SELECT day FROM params WHERE key = 'fy_end')
            GROUP BY supplier_name, q HAVING n >= 2)
      GROUP BY supplier_name)
WHERE length(avgs) = 4 AND avgs[1] < avgs[2] AND avgs[2] < avgs[3] AND avgs[3] < avgs[4] AND avgs[4] > 1.15 * avgs[1];

-- R12 sale in the last ~2 weeks of the financial year, credited in the month after year end or never shipped.
INSERT INTO signals_rules
SELECT s.entry_number, 'R12', s.customer_name, '',
       concat('invoiced ', toString(s.posting_date),
              if(cn.customer_name != '', concat(', customer credited in Jan (', cn.notes, ')'), ''),
              if(sh.invoice_no = '' AND s.is_product_sale, ', no shipment', ''))
FROM sales_docs s
LEFT JOIN (SELECT customer_name, arrayStringConcat(groupArray(document_number), ' ') AS notes FROM sales_docs
           WHERE kind = 'credit_note'
             AND toStartOfMonth(posting_date) = toStartOfMonth((SELECT day FROM params WHERE key = 'fy_end') + 1)
           GROUP BY customer_name) cn
    ON cn.customer_name = s.customer_name
LEFT JOIN (SELECT DISTINCT invoice_no FROM shipments) sh ON sh.invoice_no = s.document_number
WHERE s.kind = 'invoice' AND s.posting_date >= (SELECT day FROM params WHERE key = 'fy_end') - 16
  AND s.posting_date <= (SELECT day FROM params WHERE key = 'fy_end')
  AND (cn.customer_name != '' OR (sh.invoice_no = '' AND s.is_product_sale));

-- R12b product sale without any shipment.
INSERT INTO signals_rules
SELECT s.entry_number, 'R12b', s.customer_name, '', concat('product sale ', s.document_number, ' never shipped')
FROM sales_docs s LEFT JOIN (SELECT DISTINCT invoice_no FROM shipments) sh ON sh.invoice_no = s.document_number
WHERE s.kind = 'invoice' AND s.is_product_sale AND sh.invoice_no = '';

-- R12c a sales rep whose December customers got >= 3 credit notes after year end (bonus / target pressure:
-- book in December, credit in January). Points at the rep, who benefits from the incentive plan; the
-- incentive statement in the documents settles it. Credit notes do not always match one invoice, so we count
-- credit notes per customer the rep invoiced in December. One row per rep: the largest such December sale is
-- the entry to request (its documents include the incentive statement).
INSERT INTO signals_rules
WITH cn AS (
    SELECT customer_name, count() AS n_cn, sum(amount) AS credited,
           arrayStringConcat(groupArray(document_number), ' ') AS notes
    FROM sales_docs WHERE kind = 'credit_note' AND posting_date > (SELECT day FROM params WHERE key = 'fy_end')
    GROUP BY customer_name),
dec AS (
    SELECT d.entry_number AS entry_number, d.customer_name AS customer_name, d.rep_employee_no AS rep,
           d.document_number AS document_number, d.amount AS amount, c.n_cn AS n_cn, c.credited AS credited
    FROM sales_docs d JOIN cn c ON c.customer_name = d.customer_name
    WHERE d.kind = 'invoice' AND toStartOfMonth(d.posting_date) = toStartOfMonth((SELECT day FROM params WHERE key = 'fy_end'))
      AND d.rep_employee_no != ''),
reps AS (
    SELECT rep, sum(n_cn) AS n, sum(credited) AS credited, count() AS n_sales
    FROM (SELECT DISTINCT rep, customer_name, n_cn, credited FROM dec) GROUP BY rep HAVING n >= 3),
top AS (SELECT rep, argMax(entry_number, amount) AS entry_number, argMax(customer_name, amount) AS customer_name,
               argMax(document_number, amount) AS document_number, count() AS n_dec FROM dec GROUP BY rep)
SELECT t.entry_number, 'R12c', t.customer_name, p.person_id,
       concat(toString(r.n), ' credit notes after year end (', toString(round(r.credited)), ') for customers the rep sold to in ',
              'December (', toString(t.n_dec), ' sales); largest ', t.document_number)
FROM top t JOIN reps r ON r.rep = t.rep JOIN people p ON p.employee_no = t.rep;

-- R13 customer receipt booked to an account other than receivables.
INSERT INTO signals_rules
SELECT entry_number, 'R13', party_name, '', concat('receipt credited to ', credit_account, ': ', memo)
FROM receipts WHERE credit_account != 'AR 001 Accounts receivable';

-- R14 a customer that the company also pays.
INSERT INTO signals_rules
SELECT entry_number, 'R14', name, '', concat(name, ' is a customer and was paid via ', src)
FROM (SELECT p.entry_number, p.supplier_name AS name, 'AP' AS src FROM ap_payments p
      UNION ALL SELECT w.entry_number, w.payee_raw, 'wire' FROM wire_payments w)
WHERE name IN (SELECT name FROM customers);

-- R15 debits to fixed assets outside the property purchase (expenses capitalised?).
INSERT INTO signals_rules
SELECT l.entry_number, 'R15', '', '', concat('debit ', toString(sum(l.debit)), ' to ', any(l.account), ': ', any(l.memo))
FROM ledger l
WHERE l.debit > 0 AND match(l.account, 'FIXED ASSET|BUILDINGS|LAND')
  AND l.source != 'Property' AND NOT has((SELECT names FROM params WHERE key = 'opening_entries'), l.entry_number)
  AND NOT startsWith(l.memo, 'Opening balances')
GROUP BY l.entry_number;

-- R16 stock count adjustment / write-off.
INSERT INTO signals_rules
SELECT entry_number, 'R16', '', '', concat(document_number, ' for ', toString(amount))
FROM entries WHERE source = 'Inventory' AND startsWith(memo, 'Stock count adjustment');

-- R17 period-end manual journal on revenue, receivables, stock or assets.
INSERT INTO signals_rules
SELECT entry_number, 'R17', '', '', concat(toString(posting_date), ' ', account_set, ': ', memo)
FROM manual_journals
WHERE (toDayOfMonth(posting_date) >= toDayOfMonth(toLastDayOfMonth(posting_date)) - 2 OR toDayOfMonth(posting_date) <= 3)
  AND match(account_set, 'REVENUE|AR 001|INVENTORY|FIXED ASSET|BUILDINGS|LAND')
  AND NOT match(memo, '^(Monthly depreciation|Opening balances|Accrual - |Reversal of GJ)');

-- R18 supplier payment outside the usual payment-run weekdays (params.payment_weekdays, from the data).
INSERT INTO signals_rules
WITH (SELECT nums FROM params WHERE key = 'payment_weekdays') AS runs
SELECT entry_number, 'R18', supplier_name, '', concat('paid on ', toString(posting_date), ' (weekday ', toString(toDayOfWeek(posting_date)), ')')
FROM ap_payments WHERE notEmpty(runs) AND NOT has(runs, toFloat64(toDayOfWeek(posting_date)));
