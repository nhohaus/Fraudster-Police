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

-- R14 a customer that the company also pays: the payee's name matches a customer's once case, punctuation and the
-- legal form are ignored ("Torland Ore Processing Inc" = "TORLAND ORE PROCESSING, LLC"). A match on bank account,
-- registry number or account holder needs the documents: added after the rules from CUSTOMER_IS_PAYEE (targets.py).
INSERT INTO signals_rules
WITH norm AS (SELECT name, arrayStringConcat(arrayFilter(w -> NOT has(['inc', 'ltd', 'llc', 'co', 'corp', 'corporation',
                     'company', 'plc', 'gmbh', 'limited', 'the'], w), splitByWhitespace(trim(replaceRegexpAll(lower(name),
                     '[^a-z0-9 ]', ' ')))), ' ') AS n FROM customers)
SELECT x.entry_number, 'R14', x.name, '', concat(x.name, ' is customer ', c.name, ' and was paid via ', x.src)
FROM (SELECT p.entry_number AS entry_number, p.supplier_name AS name, 'AP' AS src FROM ap_payments p
      UNION ALL SELECT w.entry_number, w.payee_raw, 'wire' FROM wire_payments w) x
JOIN norm c ON c.n = arrayStringConcat(arrayFilter(w -> NOT has(['inc', 'ltd', 'llc', 'co', 'corp', 'corporation',
                     'company', 'plc', 'gmbh', 'limited', 'the'], w), splitByWhitespace(trim(replaceRegexpAll(lower(x.name),
                     '[^a-z0-9 ]', ' ')))), ' ')
WHERE c.n != '';

-- R16 stock count adjustment / write-off.
INSERT INTO signals_rules
SELECT entry_number, 'R16', '', '', concat(document_number, ' for ', toString(amount))
FROM entries WHERE source = 'Inventory' AND startsWith(memo, 'Stock count adjustment');

-- R17 period-end journal: an Inventory, Treasury or General entry within 3 days of a quarter end (the year end
-- included) on revenue, receivables, stock, fixed assets or accruals. Routine recurring entries are left out:
-- depreciation, opening balances, interest accruals of the loan schedule, stock counts (R16), shipments' cost
-- relief, and any memo pattern booked in 6 or more months (the monthly accrual cycle and its reversals).
INSERT INTO signals_rules
WITH (SELECT day FROM params WHERE key = 'fy_start') AS fy,
qe AS (SELECT arrayMap(k -> addMonths(fy, 3 * k) - 1, range(1, 5)) AS ends),
-- a memo pattern (digits removed) booked in >= 6 different months is a recurring routine entry
routine AS (SELECT replaceRegexpAll(memo, '[0-9]', '') AS stem FROM entries
            WHERE source IN ('Inventory', 'Treasury', 'General') GROUP BY stem
            HAVING uniqExact(toStartOfMonth(posting_date)) >= 6)
SELECT e.entry_number, 'R17', '', '',
       concat(toString(e.posting_date), ' (quarter end ', toString(arrayFirst(q -> abs(dateDiff('day', q, e.posting_date)) <= 3, qe.ends)),
              ') ', e.source, ' ', e.account_set, ': ', e.memo)
FROM entries e, qe
WHERE e.source IN ('Inventory', 'Treasury', 'General')
  AND arrayExists(q -> abs(dateDiff('day', q, e.posting_date)) <= 3, qe.ends)
  AND match(e.account_set, 'REVENUE|AR 001|INVENTORY|FIXED ASSET|BUILDINGS|LAND|ACCRUED')
  AND NOT match(e.memo, '(?i)^(Monthly depreciation|Opening balances|Interest accrual|Stock count adjustment|Cost of goods sold relief|Revers)')
  AND NOT has((SELECT names FROM params WHERE key = 'opening_entries'), e.entry_number)
  AND replaceRegexpAll(e.memo, '[0-9]', '') NOT IN (SELECT stem FROM routine);

-- R17b accrual not reversed: an accrual journal with no reversal referring to it (or booking the same amount
-- against the same accounts) within the next two months. Accruals from the data's last two months are left out:
-- their reversal may fall after the data ends.
INSERT INTO signals_rules
WITH (SELECT max(posting_date) FROM entries) AS last_day,
rev AS (SELECT DISTINCT regexpExtract(memo, '(GJ-\\d{4}-\\d+)', 1) AS ref FROM entries
        WHERE match(memo, '(?i)^revers') AND ref != ''),
acc AS (SELECT entry_number, posting_date, amount, account_set, memo, source FROM entries
        WHERE source IN ('General', 'Treasury') AND match(memo, '(?i)^accrual') AND NOT match(memo, '(?i)^Interest accrual')
          AND posting_date <= last_day - 62),
same AS (SELECT DISTINCT a.entry_number AS entry_number FROM acc a JOIN entries r
             ON r.account_set = a.account_set AND round(r.amount, 2) = round(a.amount, 2)
         WHERE r.entry_number != a.entry_number AND r.posting_date > a.posting_date
           AND r.posting_date <= a.posting_date + 62 AND match(r.memo, '(?i)^revers'))
SELECT entry_number, 'R17b', '', '', concat(toString(posting_date), ' ', account_set, ': ', memo, ' - not reversed')
FROM acc WHERE entry_number NOT IN (SELECT ref FROM rev) AND entry_number NOT IN (SELECT entry_number FROM same);

-- R15 costs moved into fixed assets that are not capital spending: an AP invoice of a supplier the supplier list
-- does not class as equipment, or a journal moving an expense account (repairs, fees, services) into fixed
-- assets. Equipment bought from equipment suppliers is ordinary capex and no longer fires.
INSERT INTO signals_rules
SELECT l.entry_number, 'R15', ifNull(ec.counterparty, ''), '',
       concat('debit ', toString(sum(l.debit)), ' to ', any(l.account), ' (', any(e.source),
              if(any(s.category) != '', concat(', supplier class ', any(s.category)), ''), '): ', any(e.memo))
FROM ledger l JOIN entries e ON e.entry_number = l.entry_number
LEFT JOIN entry_counterparty ec ON ec.entry_number = l.entry_number
LEFT JOIN suppliers s ON s.name = ec.counterparty
WHERE l.debit > 0 AND match(l.account, 'FIXED ASSET|BUILDINGS|LAND')
  AND e.source != 'Property' AND NOT has((SELECT names FROM params WHERE key = 'opening_entries'), l.entry_number)
  AND NOT startsWith(e.memo, 'Opening balances')
  AND ((e.source = 'Accounts Payable' AND ifNull(s.category, '') NOT IN ('equipment', ''))
       OR (e.source != 'Accounts Payable'
           AND match(e.account_set, '(?i)REPAIR|PROF|FEES|SERVICE COST|CONSULT|MAINT|OFFICE|MARKETING|TRAVEL|RENT|UTILIT|INSURANCE|FREIGHT')))
GROUP BY l.entry_number, ec.counterparty;

-- Sales at risk at a period end, per sales rep (person level): what a target could have been met with.
-- For every quarter end (the year end included) and rep: product invoices of the period's last month never
-- shipped, invoiced on or before the period end but shipped after it, and credit notes in the month after the
-- period end for customers the rep invoiced in that last month (capped at those sales). Invoices of the data's
-- last N days are not "unshipped": N = the 99th percentile invoice -> shipment lag (shipments can fall after the
-- data ends). One row per rep and period; the entry is the rep's largest such invoice (its documents carry the
-- incentive statement). Ledger only: whether a target depended on it is settled by the incentive statement
-- (targets.py, TARGET_MET_BY_PERIOD_END_SALES).
CREATE OR REPLACE TABLE sales_at_risk ENGINE = MergeTree ORDER BY (rep, period_end) SETTINGS allow_nullable_key = 1 AS
WITH (SELECT day FROM params WHERE key = 'fy_start') AS fy,
     (SELECT max(posting_date) FROM entries) AS last_day,
     (SELECT toUInt32(ceil(quantile(0.99)(greatest(0, dateDiff('day', s.posting_date, sh.d)))))
      FROM sales_docs s JOIN (SELECT invoice_no, min(posting_date) AS d FROM shipments GROUP BY invoice_no) sh
          ON sh.invoice_no = s.document_number WHERE s.kind = 'invoice') AS lag,
ends AS (SELECT arrayJoin(arrayMap(k -> addMonths(fy, 3 * k) - 1, range(1, 5))) AS pe),
ship AS (SELECT invoice_no, min(posting_date) AS d FROM shipments GROUP BY invoice_no),
inv AS (
    SELECT ends.pe AS pe, s.entry_number AS entry_number, s.rep_employee_no AS rep, s.customer_name AS customer,
           s.document_number AS doc, s.amount AS amount, s.posting_date AS day, ship.d AS shipped,
           multiIf(s.is_product_sale AND ship.invoice_no = '' AND s.posting_date <= last_day - lag, 'unshipped',
                   s.is_product_sale AND ship.d > ends.pe, 'shipped after', '') AS why
    FROM sales_docs s CROSS JOIN ends LEFT JOIN ship ON ship.invoice_no = s.document_number
    WHERE s.kind = 'invoice' AND s.rep_employee_no != '' AND s.posting_date > addMonths(ends.pe + 1, -1) - 1
      AND s.posting_date <= ends.pe AND ends.pe <= last_day),
quarter AS (
    SELECT ends.pe AS pe, s.rep_employee_no AS rep, sum(s.amount) AS booked
    FROM sales_docs s CROSS JOIN ends
    WHERE s.kind = 'invoice' AND s.rep_employee_no != '' AND s.posting_date > addMonths(ends.pe + 1, -3) - 1
      AND s.posting_date <= ends.pe GROUP BY pe, rep),
credits AS (
    SELECT ends.pe AS pe, c.customer_name AS customer, sum(c.amount) AS credited
    FROM sales_docs c CROSS JOIN ends
    WHERE c.kind = 'credit_note' AND c.posting_date > ends.pe AND c.posting_date <= addMonths(ends.pe, 1)
    GROUP BY pe, customer),
rep_credit AS (
    SELECT i.pe AS pe, i.rep AS rep, sum(least(c.credited, i.sold)) AS credited, groupArray(i.customer) AS customers
    FROM (SELECT pe, rep, customer, sum(amount) AS sold FROM inv GROUP BY pe, rep, customer) i
    JOIN credits c ON c.pe = i.pe AND c.customer = i.customer GROUP BY pe, rep)
SELECT q.rep AS rep, p.person_id AS person_id, q.pe AS period_end, q.booked AS booked,
       sumIf(i.amount, i.why = 'unshipped') AS unshipped, sumIf(i.amount, i.why = 'shipped after') AS shipped_after,
       any(ifNull(rc.credited, 0)) AS credited_after,
       unshipped + shipped_after + credited_after AS at_risk,
       argMaxIf(i.entry_number, i.amount, i.why != '') AS top_entry,
       if(top_entry = '', argMax(i.entry_number, i.amount), top_entry) AS best_entry, any(lag) AS lag_days
FROM quarter q JOIN people p ON p.employee_no = q.rep
LEFT JOIN inv i ON i.pe = q.pe AND i.rep = q.rep
LEFT JOIN rep_credit rc ON rc.pe = q.pe AND rc.rep = q.rep
GROUP BY q.rep, p.person_id, q.pe, q.booked;

-- R19 a sales rep whose period-end sales at risk are far above the other reps' (>= 5x the period's median share of
-- the quarter's sales, and >= 5 %): a target may have been met with them. Settled by the incentive statement.
INSERT INTO signals_rules
WITH med AS (SELECT period_end, median(at_risk / booked) AS m FROM sales_at_risk WHERE booked > 0 GROUP BY period_end)
SELECT s.best_entry, 'R19', '', s.person_id,
       concat(toString(s.period_end), ': ', toString(round(s.at_risk, 2)), ' of ', toString(round(s.booked, 2)),
              ' quarter sales at risk (unshipped ', toString(round(s.unshipped, 2)), ', shipped after ',
              toString(round(s.shipped_after, 2)), ', credited after ', toString(round(s.credited_after, 2)),
              '); other reps median ', toString(round(100 * m.m, 2)), ' %')
FROM sales_at_risk s JOIN med m ON m.period_end = s.period_end
WHERE s.booked > 0 AND s.best_entry != '' AND s.person_id != '' AND s.at_risk / s.booked >= greatest(5 * m.m, 0.05);

-- R18 supplier payment outside the usual payment-run weekdays (params.payment_weekdays, from the data).
INSERT INTO signals_rules
WITH (SELECT nums FROM params WHERE key = 'payment_weekdays') AS runs
SELECT entry_number, 'R18', supplier_name, '', concat('paid on ', toString(posting_date), ' (weekday ', toString(toDayOfWeek(posting_date)), ')')
FROM ap_payments WHERE notEmpty(runs) AND NOT has(runs, toFloat64(toDayOfWeek(posting_date)));
