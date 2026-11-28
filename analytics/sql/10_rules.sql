-- 10_rules.sql — rule signals (known fraud patterns). Free: uses only ledger + records zip.
-- Every rule view returns: rule_id, entry_id, person_id (whom the signal points at), counterparty, amount, detail
-- person_id is a STARTING POINT, not the culprit: a preparer is often just doing their job (the "trap").

-- R01 Paid much faster than normal (supplier-owned-by-employee pattern; real terms only on the invoice document)
CREATE OR REPLACE VIEW r01_fast_payment AS
SELECT 'R01' AS rule_id, entry_id, approver_id AS person_id, supplier_name AS counterparty, amount,
       'paid after ' || lag_days || ' days (company median ~31)' AS detail
FROM ap_matched WHERE correction_type = '' AND lag_days <= 7;

-- R01b Supplier-level: suppliers whose median payment lag is far below everyone else
CREATE OR REPLACE VIEW r01b_fast_supplier AS
SELECT 'R01b' AS rule_id, NULL AS entry_id, NULL AS person_id, supplier_name AS counterparty,
       sum(amount) AS amount, 'median lag ' || median(lag_days) || ' days over ' || count(*) || ' invoices' AS detail
FROM ap_matched WHERE correction_type = '' AND lag_days IS NOT NULL
GROUP BY supplier_name HAVING count(*) >= 3 AND median(lag_days) <= 10;

-- R02 Same invoice paid twice (or invoice number with a suffix such as -1 / R to get past the duplicate check)
CREATE OR REPLACE VIEW r02_duplicate_payment AS
WITH p AS (
  SELECT *, regexp_replace(invoice_no, '(-\d|R)$', '') AS base_inv FROM ap_payments)
SELECT 'R02' AS rule_id, b.entry_id, b.preparer_id AS person_id, b.supplier_name AS counterparty, b.amount,
       'also paid in ' || a.entry_id || ' (' || a.invoice_no || ' vs ' || b.invoice_no || ')' AS detail
FROM p a JOIN p b ON a.supplier_name = b.supplier_name AND a.base_inv = b.base_inv
 AND abs(a.amount - b.amount) < 0.01 AND a.entry_id < b.entry_id;

-- R03 Payment that does not match an invoice (no invoice, or different amount)
CREATE OR REPLACE VIEW r03_payment_mismatch AS
SELECT 'R03' AS rule_id, p.entry_id, p.preparer_id AS person_id, p.supplier_name AS counterparty, p.amount,
       CASE WHEN i.entry_id IS NULL THEN 'no matching invoice in 2025 AP (check opening items)'
            ELSE 'paid ' || p.amount || ' vs invoice ' || i.amount END AS detail
FROM ap_payments p
LEFT JOIN ap_invoices i ON i.supplier_name = p.supplier_name AND i.invoice_no = p.invoice_no AND i.correction_type = ''
LEFT JOIN rec_opening_items_all o ON o.document = p.invoice_no AND o.type = 'payable'
WHERE (i.entry_id IS NULL AND o.document IS NULL) OR abs(p.amount - i.amount) > 0.01;

-- R04 Split purchases: >=3 invoices from one supplier within 7 days, each just under an approval limit
CREATE OR REPLACE VIEW r04_split_purchase AS
WITH lim AS (SELECT DISTINCT try_cast(approval_limit AS DOUBLE) AS lim FROM rec_authority_matrix_all
             WHERE try_cast(approval_limit AS DOUBLE) > 0),
c AS (SELECT i.*, l.lim FROM ap_invoices i JOIN lim l ON i.amount BETWEEN 0.85 * l.lim AND l.lim - 0.01
      WHERE i.correction_type = '')
SELECT 'R04' AS rule_id, a.entry_id, a.approver_id AS person_id, a.supplier_name AS counterparty, a.amount,
       count(*) || ' invoices just under ' || a.lim || ' within 7 days' AS detail
FROM c a JOIN c b ON a.supplier_name = b.supplier_name AND a.lim = b.lim
 AND b.posting_date BETWEEN a.posting_date - 7 AND a.posting_date + 7
GROUP BY a.entry_id, a.approver_id, a.supplier_name, a.amount, a.lim HAVING count(*) >= 3;

-- R05 Approved above the approver's limit (authority matrix) or approver = preparer
CREATE OR REPLACE VIEW r05_approval_breach AS
SELECT 'R05' AS rule_id, entry_id, approver_id AS person_id, NULL AS counterparty, amount,
       CASE WHEN approver_id = preparer_id THEN 'self-approved'
            ELSE approver_title || ' approved ' || round(amount) || ' > limit ' || approver_limit END AS detail
FROM entries_x
WHERE approver_id IS NOT NULL
  AND (approver_id = preparer_id OR (NOT coalesce(approver_unlimited, false) AND amount > approver_limit));

-- R06 Manual journal approved by someone without a valid delegation on that date (POL-DOA)
CREATE OR REPLACE VIEW r06_journal_no_delegation AS
SELECT 'R06' AS rule_id, j.entry_id, j.approver_id AS person_id, NULL AS counterparty, j.amount,
       j.approver || ' approved a ' || j.source || ' journal without delegation on ' || j.posting_date AS detail
FROM manual_journals j
WHERE j.approver_role NOT IN ('ceo', 'cfo', 'controller')
  AND NOT EXISTS (SELECT 1 FROM rec_delegations_all d
                  WHERE d."to" LIKE '%(' || j.approver_id || ')%'
                    AND j.posting_date BETWEEN d.valid_from::DATE AND d.valid_to::DATE);

-- R07 Wire payments booked as journals outside the AP process, to payees not on the supplier list
CREATE OR REPLACE VIEW r07_offbook_wire AS
SELECT 'R07' AS rule_id, w.entry_id, w.preparer_id AS person_id, w.payee AS counterparty, w.amount,
       'journal wire "' || coalesce(w.purpose, '?') || '" to payee not on supplier list' AS detail
FROM wire_payments w
LEFT JOIN rec_company_supplier_list s ON s.name = w.payee
WHERE w.payee <> '' AND s.supplier_id IS NULL
  AND w.payee NOT IN ('Zimvard Insurance Corp', 'Federal Tax Deposit Service', 'State Department of Revenue',
                      'County Treasurer', 'Fenford Bank Corp', 'Holwick Estates LLC')
  AND w.payee NOT LIKE '%Properties LLC';

-- R08 Supplier interest: supplier linked to an employee in the disclosures register.
-- Declared BEFORE first use = innocent look-alike; declared AFTER first use = late disclosure.
-- Undeclared ownership only shows in the documents (company registry) -> use R01/R11 to find candidates.
CREATE OR REPLACE VIEW r08_supplier_interest AS
SELECT 'R08' AS rule_id, NULL AS entry_id, regexp_extract(d.employee, '\((p-\d+)\)', 1) AS person_id,
       d.supplier AS counterparty, s.total AS amount,
       d.nature || ' | declared ' || d.filed_on || ' | first invoice ' || s.first_seen ||
       CASE WHEN d.filed_on::DATE > s.first_seen THEN ' | LATE' ELSE ' | before use' END AS detail
FROM rec_disclosures_all d JOIN suppliers_seen s ON s.supplier_id = d.supplier_id;

-- R09 Expense claims: duplicates (same employee + amount), claims just under the 500 second-approval limit,
-- and approvals by someone who is not the claimant's manager
CREATE OR REPLACE VIEW r09_expenses AS
WITH x AS (SELECT e.*, p.person_id AS claimant_id, p.manager_id FROM expense_claims e
           LEFT JOIN people p ON p.employee_no = e.employee_no WHERE NOT e.is_repayment)
SELECT 'R09' AS rule_id, b.entry_id, b.claimant_id AS person_id, NULL AS counterparty, b.amount,
       'same amount as ' || a.claim_no || ' (' || a.posting_date || ')' AS detail
FROM x a JOIN x b ON a.employee_no = b.employee_no AND abs(a.amount - b.amount) < 0.01 AND a.entry_id < b.entry_id
UNION ALL
SELECT 'R09', entry_id, claimant_id, NULL, amount, 'just under 500 second-approval limit'
FROM x WHERE amount BETWEEN 450 AND 499.99
UNION ALL
SELECT 'R09', entry_id, claimant_id, NULL, amount, 'approved by ' || approver_id || ', not the claimant''s manager ' || manager_id
FROM x WHERE approver_id IS NOT NULL AND manager_id IS NOT NULL AND approver_id <> manager_id;

-- R10 Payroll: paid employee numbers not in the staff directory, paid after a final pay, or two payslips in one month
CREATE OR REPLACE VIEW r10_payroll AS
WITH x AS (SELECT p.*, s.person_id, s.manager_id FROM payroll p LEFT JOIN people s ON s.employee_no = p.employee_no),
fin AS (SELECT employee_no, min(period) AS final_period FROM payroll WHERE pay_type = 'final pay' GROUP BY 1)
SELECT 'R10' AS rule_id, entry_id, person_id, employee_no AS counterparty, gross AS amount,
       'employee no not in staff directory' AS detail FROM x WHERE person_id IS NULL
UNION ALL
SELECT 'R10', x.entry_id, x.person_id, x.employee_no, x.gross, 'paid in ' || x.period || ' after final pay ' || f.final_period
FROM x JOIN fin f USING (employee_no) WHERE x.period > f.final_period
UNION ALL
SELECT 'R10', min(entry_id), any_value(person_id), employee_no, sum(gross), count(*) || ' payslips in ' || period
FROM x WHERE coalesce(pay_type, '') = '' GROUP BY employee_no, period HAVING count(*) > 1
UNION ALL
SELECT 'R10', min(entry_id), any_value(person_id), employee_no, sum(gross), 'on payroll, no manager in staff directory'
FROM x WHERE person_id IS NOT NULL AND (manager_id IS NULL OR manager_id = '') GROUP BY employee_no;

-- R11 Price drift: one supplier's average invoice keeps rising quarter on quarter (unit prices are in the documents)
CREATE OR REPLACE VIEW r11_price_drift AS
WITH q AS (SELECT supplier_name, quarter(posting_date) AS qtr, avg(amount) AS avg_amt, count(*) n,
                  mode(approver_id) AS approver_id
           FROM ap_invoices WHERE correction_type = '' AND year(posting_date) = 2025 GROUP BY 1, 2),
w AS (SELECT *, lag(avg_amt) OVER (PARTITION BY supplier_name ORDER BY qtr) AS prev FROM q)
SELECT 'R11' AS rule_id, NULL AS entry_id, any_value(approver_id) AS person_id, supplier_name AS counterparty,
       max(avg_amt) AS amount, 'avg invoice up every quarter, Q4/Q1 = ' || round(max(avg_amt) / min(avg_amt), 2) AS detail
FROM w GROUP BY supplier_name
HAVING count(*) = 4 AND count(*) FILTER (WHERE avg_amt > prev * 1.05) = 3;

-- R12 Revenue cut-off: invoices in the last 10 days of the year that are credited or never shipped
CREATE OR REPLACE VIEW r12_cutoff AS
SELECT 'R12' AS rule_id, s.entry_id, s.preparer_id AS person_id, s.customer_name AS counterparty, s.revenue AS amount,
       CASE WHEN sh.entry_id IS NULL THEN 'year-end sale without shipment (bill and hold?)'
            ELSE 'year-end sale, credit note ' || cn.doc_no || ' on ' || cn.posting_date END AS detail
FROM sales_docs s
LEFT JOIN shipments sh ON sh.invoice_no = s.doc_no
LEFT JOIN sales_docs cn ON cn.kind = 'credit_note' AND cn.customer_name = s.customer_name
     AND cn.posting_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' AND abs(cn.ar_amount + s.ar_amount) < 0.01
WHERE s.kind = 'invoice' AND s.posting_date BETWEEN DATE '2025-12-20' AND DATE '2025-12-31'
  AND (cn.entry_id IS NOT NULL
       -- only PRODUCT sales need a delivery note; service invoices never have one (Practice: false alarms)
       OR (sh.entry_id IS NULL AND EXISTS (SELECT 1 FROM ledger l WHERE l.entry_id = s.entry_id
                                           AND l.account_code = 'SERVICE REVENUE 001')));

-- R12c Sales rep near a bonus target: share of the rep's December sales credited in January.
-- Points at the REP (sales_docs.rep_employee_no), who benefits from the incentive plan.
-- The incentive statement in the PBC documents of one of these sales settles it (target, booked, payout, clawback).
CREATE OR REPLACE VIEW r12c_rep_credits AS
WITH inv AS (SELECT * FROM sales_docs WHERE kind = 'invoice'),
cn AS (SELECT * FROM sales_docs WHERE kind = 'credit_note' AND posting_date >= DATE '2026-01-01'),
m AS (SELECT i.rep_employee_no, i.entry_id, i.revenue
      FROM inv i JOIN cn ON cn.customer_name = i.customer_name AND abs(cn.ar_amount + i.ar_amount) < 0.01
      WHERE i.posting_date BETWEEN DATE '2025-12-01' AND DATE '2025-12-31'),
agg AS (SELECT rep_employee_no, count(*) AS n, sum(revenue) AS credited, max(entry_id) AS example FROM m GROUP BY 1)
SELECT 'R12c' AS rule_id, a.example AS entry_id, p.person_id, p.name AS counterparty, a.credited AS amount,
       a.n || ' December sales credited in January, ' || round(a.credited) || ' revenue reversed' AS detail
FROM agg a LEFT JOIN people p ON p.employee_no = a.rep_employee_no
WHERE a.n >= 3;

-- R12b Any sale without a shipment (whole year): bill-and-hold needs a signed customer agreement (POL-REV)
CREATE OR REPLACE VIEW r12b_no_shipment AS
SELECT 'R12b' AS rule_id, s.entry_id, NULL AS person_id, s.customer_name AS counterparty, s.revenue AS amount,
       'product sale ' || s.doc_no || ' with no shipment (SR ' || s.rep_employee_no || ')' AS detail
FROM sales_docs s LEFT JOIN shipments sh ON sh.invoice_no = s.doc_no
WHERE s.kind = 'invoice' AND sh.entry_id IS NULL AND s.memo NOT LIKE '%service%'
  AND EXISTS (SELECT 1 FROM ledger l WHERE l.entry_id = s.entry_id AND l.account_code = 'SERVICE REVENUE 001');

-- R13 Customer receipts booked to unusual accounts (e.g. against expenses instead of receivables)
CREATE OR REPLACE VIEW r13_odd_receipts AS
SELECT 'R13' AS rule_id, entry_id, NULL AS person_id, nullif(customer_name, '') AS counterparty, amount,
       'receipt booked to ' || accounts AS detail
FROM receipts WHERE accounts <> 'AR 001, CASH 001' AND accounts <> 'CASH 001, AR 001';

-- R14 Customer that is also paid by the company (round-tripping: sales funded by the company itself)
CREATE OR REPLACE VIEW r14_round_trip AS
SELECT 'R14' AS rule_id, NULL AS entry_id, NULL AS person_id, r.customer_name AS counterparty, sum(r.amount) AS amount,
       'customer also receives payments from the company' AS detail
FROM receipts r
WHERE r.customer_name <> ''
  AND r.customer_name IN (SELECT supplier_name FROM ap_payments UNION SELECT payee FROM wire_payments)
GROUP BY r.customer_name;

-- R15 Costs capitalised: debits to fixed assets / buildings outside the property purchase
CREATE OR REPLACE VIEW r15_capitalised AS
SELECT 'R15' AS rule_id, l.entry_id, any_value(l.preparer_id) AS person_id, NULL AS counterparty, sum(l.debit) AS amount,
       any_value(l.source) || ': ' || any_value(l.memo) AS detail
FROM ledger l
WHERE l.account_code IN ('FIXED ASSET 001', 'BUILDINGS 001', 'LAND 001') AND l.debit > 0
  AND l.memo NOT LIKE 'Opening balances%' AND l.entry_id <> 'GJ-2025-0007992'
GROUP BY l.entry_id;

-- R16 Inventory: stock count adjustments and write-offs (and stock held at a site with no staff, SITE-07)
CREATE OR REPLACE VIEW r16_inventory AS
SELECT 'R16' AS rule_id, l.entry_id, any_value(l.preparer_id) AS person_id, any_value(l.doc_no) AS counterparty,
       sum(l.debit) AS amount, any_value(l.memo) AS detail
FROM ledger l WHERE l.account_code = 'INVENTORY ADJ 001' GROUP BY l.entry_id;

-- R17 Reclass / manual journals touching revenue, receivables, inventory or assets near period end
CREATE OR REPLACE VIEW r17_period_end_journals AS
SELECT 'R17' AS rule_id, j.entry_id, j.preparer_id AS person_id, NULL AS counterparty, j.amount,
       j.memo || ' | accounts: ' || j.accounts AS detail
FROM manual_journals j
WHERE (day(j.posting_date) >= 25 OR day(j.posting_date) <= 3)
  AND regexp_matches(j.accounts, 'SERVICE REVENUE|AR 001|INVENTORY|FIXED ASSET|COGS')
  AND j.memo NOT LIKE 'Monthly depreciation%' AND j.memo NOT LIKE 'Opening balances%';

-- R18 Off-cycle payment: supplier payments outside the Tuesday/Thursday payment runs (POL-PAY)
CREATE OR REPLACE VIEW r18_off_cycle_payment AS
SELECT 'R18' AS rule_id, entry_id, approver_id AS person_id, supplier_name AS counterparty, amount,
       'paid on ' || dayname(posting_date) || ', outside Tue/Thu payment runs' AS detail
FROM ap_payments WHERE dayofweek(posting_date) NOT IN (2, 4);

-- R02b Fuzzy duplicate: same supplier + same amount on two different invoices within 45 days,
-- whatever the invoice number looks like (prefixes A-/R-, suffixes, swapped digits).
-- Learned on Practice: the real case (Vexford Security) re-entered 21 invoices under altered numbers.
CREATE OR REPLACE VIEW r02b_fuzzy_duplicate AS
SELECT 'R02b' AS rule_id, b.entry_id, b.approver_id AS person_id, b.supplier_name AS counterparty, b.amount,
       'same amount as ' || a.invoice_no || ' (' || a.posting_date || ') vs ' || b.invoice_no AS detail
FROM ap_invoices a JOIN ap_invoices b
  ON a.supplier_name = b.supplier_name AND abs(a.amount - b.amount) < 0.01 AND a.entry_id < b.entry_id
 AND b.posting_date BETWEEN a.posting_date AND a.posting_date + 45
 AND a.invoice_no <> b.invoice_no AND a.correction_type = '' AND b.correction_type = ''
WHERE a.amount >= 100;

-- R10e Pay far above the job title's median (learned on Practice: two ghost employees hired 2025-05,
-- paid 1.7x and 2.5x the median of their title, salaries routed to an HR partner's accounts)
CREATE OR REPLACE VIEW r10e_pay_outlier AS
WITH g AS (SELECT p.person_id, p.title, y.employee_no, median(y.gross) AS gross, min(y.period) AS first_period
           FROM payroll y JOIN people p USING (employee_no) WHERE coalesce(y.pay_type, '') = '' GROUP BY ALL),
t AS (SELECT title, median(gross) AS med, count(*) AS n FROM g GROUP BY 1)
SELECT 'R10e' AS rule_id, y.entry_id, g.person_id, g.employee_no AS counterparty, y.gross AS amount,
       'pay ' || round(g.gross) || ' vs ' || g.title || ' median ' || round(t.med) || ', first paid ' || g.first_period AS detail
FROM g JOIN t USING (title) JOIN payroll y ON y.employee_no = g.employee_no
WHERE t.n >= 3 AND g.gross > 1.4 * t.med;

-- All rule signals in one table
CREATE OR REPLACE VIEW signals_rules AS
SELECT rule_id, entry_id, person_id, counterparty, amount::DOUBLE AS amount, detail FROM r01_fast_payment
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r01b_fast_supplier
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r02_duplicate_payment
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r02b_fuzzy_duplicate
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r03_payment_mismatch
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r04_split_purchase
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r05_approval_breach
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r06_journal_no_delegation
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r07_offbook_wire
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r08_supplier_interest
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r09_expenses
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r10_payroll
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r10e_pay_outlier
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r11_price_drift
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r12_cutoff
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r12b_no_shipment
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r12c_rep_credits
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r13_odd_receipts
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r14_round_trip
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r15_capitalised
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r16_inventory
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r17_period_end_journals
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM r18_off_cycle_payment;
