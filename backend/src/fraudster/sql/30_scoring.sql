-- Rule catalog, scores and PBC picks. Scores decide what to look at first and which entries to request;
-- they never decide guilt. Tune weights here (35 = very specific, 5 = mostly noise, 0 = shown, not scored).

CREATE OR REPLACE TABLE rule_catalog (
    rule String, weight Float64, level LowCardinality(String), acfe_branch LowCardinality(String),
    title String, innocent String
) ENGINE = MergeTree ORDER BY rule;

INSERT INTO rule_catalog VALUES
('R01',  10, 'entry',        'Billing',             'Invoice paid within 7 days (median 31)',           'Discount, short terms'),
('R01b', 25, 'counterparty', 'Billing',             'Supplier median payment <= 10 days',              'Contract terms'),
('R02',  35, 'entry',        'Billing',             'Same invoice paid twice',                          'Caught and voided'),
('R02b', 30, 'entry',        'Billing',             'Invoice re-entered under an altered number',       'Genuine repeat order'),
('R03',  25, 'entry',        'Billing',             'Payment without matching invoice',                 'Prior-year item'),
('R04',  20, 'entry',        'Billing',             '>= 3 invoices in 7 days just under a limit',       'Partial deliveries'),
('R05a', 15, 'entry',        'Control override',    'Self-approved',                                    'System auto-approval'),
('R05b', 25, 'entry',        'Control override',    'Above approval limit',                             'Delegation'),
('R06',  15, 'entry',        'Control override',    'Journal approved without valid delegation',        'Not in register'),
('R07',  20, 'entry',        'Billing',             'Journal wire to payee not on supplier list',       'Rent, fees under contract'),
('R07c', 15, 'entry',        'Billing',             'Recurring journal wires to the same unlisted payee', 'Retainer under contract'),
('R07b', 25, 'entry',        'Billing',             'Wire paid to an employee outside payroll',         'Relocation or allowance'),
('R08a',  0, 'entry',        'Corruption',          'Supplier interest declared before use',            'Is the look-alike'),
('R08b', 30, 'entry',        'Corruption',          'Supplier interest declared late',                  'Interest arose later'),
('R09a', 15, 'entry',        'Expense reimbursement','Same expense amount claimed again',               'Recurring fixed cost'),
('R09b',  5, 'entry',        'Expense reimbursement','Expense just under 500',                          'Normal spend'),
('R09c',  5, 'entry',        'Expense reimbursement','Expense approved by non-manager',                 'Absence cover'),
('R10a', 35, 'entry',        'Payroll',             'Paid employee not in staff directory',             'Leaver'),
('R10b', 35, 'entry',        'Payroll',             'Paid after final pay',                             'Late settlement'),
('R10c', 25, 'entry',        'Payroll',             'Two payslips in a month',                          'Correction run'),
('R10d', 15, 'entry',        'Payroll',             'On payroll without manager',                       'Senior role'),
('R10f', 10, 'entry',        'Payroll',             'Joined the payroll mid-year',                      'New hire'),
('R10e', 30, 'entry',        'Payroll',             'More than one final pay for the same person',      'Corrected final pay'),
('R10g', 30, 'entry',        'Payroll',             'Pay far above the job title median',               'Senior hire, special skills'),
('R11',  15, 'counterparty', 'Billing',             'Supplier average invoice up every quarter',        'Inflation, volume'),
('R12',  30, 'entry',        'Financial statement', 'Year-end sale credited in Jan or unshipped',       'Genuine return'),
('R12b', 20, 'entry',        'Financial statement', 'Product sale without shipment',                    'Bill-and-hold contract'),
('R12c', 20, 'entry',        'Financial statement', 'Sales rep: several December sales credited in January', 'Genuine returns after year end'),
('R13',  20, 'entry',        'Skimming',            'Receipt booked to odd account',                    'Supplier refund'),
('R14',  30, 'entry',        'Financial statement', 'Customer also paid by the company',                'Customer is supplier'),
('R15',  15, 'entry',        'Financial statement', 'Non-capital costs moved into fixed assets',        'Genuine capital project'),
('R16',  15, 'entry',        'Asset misappropriation','Stock count adjustment / write-off',             'Documented shrinkage'),
('R17',  15, 'entry',        'Financial statement', 'Quarter-end journal on revenue/AR/stock/assets/accruals', 'Normal close entry'),
('R17b', 15, 'entry',        'Financial statement', 'Accrual not reversed the next months',             'Genuine longer accrual'),
('R19',  20, 'entry',        'Financial statement', 'Sales rep: period-end sales at risk far above peers', 'Genuine late shipments or returns'),
('R19t', 35, 'entry',        'Financial statement', 'Target met only thanks to period-end sales',       'Sales genuinely shipped and kept'),
('R18',  10, 'entry',        'Billing',             'Payment outside Tue/Thu runs',                     'Urgent payment'),
('A01',  10, 'entry',        'Anomaly',             'Rare account combination for its source',          'One-off'),
('A02',  10, 'entry',        'Anomaly',             'Posting in a source the person almost never uses', 'Cover'),
('A03',   5, 'entry',        'Anomaly',             'Round amount (>= 1,000) in a manual entry',        'Fixed fees'),
('A04',   5, 'entry',        'Anomaly',             'Weekend posting',                                  'Close work'),
('A05',  10, 'entry',        'Anomaly',             'Counterparty seen <= 2 times, large amount',       'One-time buy'),
('A06',   5, 'person',       'Anomaly',             'Benford deviation per approver',                   'Standard amounts'),
('A07',   5, 'entry',        'Anomaly',             'Monthly account movement > 3x typical',            'Seasonality');

-- Counterparty of each entry, from whichever parsed table knows it.
CREATE OR REPLACE TABLE entry_counterparty ENGINE = MergeTree ORDER BY entry_number AS
SELECT entry_number, any(name) AS counterparty FROM (
    SELECT entry_number, supplier_name AS name FROM ap_invoices
    UNION ALL SELECT entry_number, supplier_name FROM ap_payments
    UNION ALL SELECT entry_number, customer_name FROM sales_docs
    UNION ALL SELECT entry_number, party_name FROM receipts
    UNION ALL SELECT entry_number, payee_raw FROM wire_payments)
WHERE name != '' GROUP BY entry_number;

CREATE OR REPLACE TABLE signals_scored ENGINE = MergeTree ORDER BY entry_number AS
SELECT s.entry_number AS entry_number, s.rule AS rule, s.counterparty AS counterparty, s.person_id AS person_id,
       s.detail AS detail, c.weight AS weight, c.level AS level, c.acfe_branch AS acfe_branch, c.title AS title,
       if(s.counterparty != '', s.counterparty, ifNull(ec.counterparty, '')) AS cp
FROM signals s JOIN rule_catalog c ON c.rule = s.rule
LEFT JOIN entry_counterparty ec ON ec.entry_number = s.entry_number;

-- Entry score = distinct entry-rule weights + 0.5 x counterparty-level weights of its counterparty;
-- halved when the entry is an already-caught look-alike.
CREATE OR REPLACE TABLE entry_scores ENGINE = MergeTree ORDER BY entry_number AS
WITH er AS (
    SELECT entry_number, any(cp) AS cp, groupUniqArray(rule) AS rules,
           sum(weight) AS w FROM (SELECT DISTINCT entry_number, rule, weight, cp FROM signals_scored WHERE entry_number != '')
    GROUP BY entry_number),
cpw AS (
    SELECT cp, sum(weight) AS w, groupUniqArray(rule) AS rules
    FROM (SELECT DISTINCT cp, rule, weight FROM signals_scored WHERE entry_number = '' AND cp != '') GROUP BY cp)
SELECT er.entry_number AS entry_number, e.posting_date AS posting_date, e.source AS source, e.memo AS memo,
       e.amount AS amount, e.preparer_id AS preparer_id, e.approver_id AS approver_id, er.cp AS counterparty,
       arraySort(arrayConcat(er.rules, ifNull(cpw.rules, []))) AS rules,
       h.hint AS harmless_hint,
       (er.w + 0.5 * ifNull(cpw.w, 0)) * if(h.hint != '', 0.5, 1) AS score
FROM er JOIN entries e ON e.entry_number = er.entry_number
LEFT JOIN cpw ON cpw.cp = er.cp
LEFT JOIN (SELECT entry_number, any(hint) AS hint FROM harmless_hints GROUP BY entry_number) h
    ON h.entry_number = er.entry_number;

-- Who each signal points at: an explicit person, else everyone with a role on the entry.
CREATE OR REPLACE TABLE person_signals ENGINE = MergeTree ORDER BY (person_id, rule) AS
SELECT s.person_id AS person_id, s.entry_number AS entry_number, s.rule AS rule, s.weight AS weight, 'named' AS role,
       s.detail AS detail
FROM signals_scored s WHERE s.person_id != ''
UNION ALL
SELECT r.person_id AS person_id, s.entry_number AS entry_number, s.rule AS rule, s.weight AS weight, r.role AS role,
       s.detail AS detail
FROM signals_scored s JOIN people_roles r ON r.entry_number = s.entry_number
WHERE s.person_id = '' AND s.entry_number != '';

-- Person score = (distinct rule weights pointing at them + their best entry score), halved for processor roles
-- (clerks touch every transaction, so they collect signals by volume alone).
CREATE OR REPLACE TABLE person_scores ENGINE = MergeTree ORDER BY person_id AS
-- A rule counts fully for someone it names (claimant, payee, owner, sales rep, explicitly named) and half for
-- someone who only keyed or approved the entry: approvers touch everything, so volume alone must not rank them.
WITH pr AS (
    SELECT person_id, sum(weight * k) AS w, groupArray(rule) AS rules
    FROM (SELECT person_id, rule, any(weight) AS weight, max(if(role IN ('preparer', 'approver'), 0.5, 1)) AS k
          FROM person_signals GROUP BY person_id, rule)
    GROUP BY person_id),
best AS (
    SELECT ps.person_id AS person_id, max(es.score * if(ps.role IN ('preparer', 'approver'), 0.5, 1)) AS best_entry,
           argMax(es.entry_number, es.score) AS best_entry_number,
           uniqExact(ps.entry_number) AS flagged_entries, groupUniqArray(ps.role) AS roles
    FROM person_signals ps LEFT JOIN entry_scores es ON es.entry_number = ps.entry_number GROUP BY ps.person_id),
-- control_breach_only: the person broke a control (self-approval, over-limit or undelegated approval) but no
-- rule ties money to them as claimant, payee, rep, owner or named beneficiary. Never accuse on that alone:
-- approvers sign off thousands of entries and collect signals by volume.
cb AS (
    SELECT person_id,
           countIf(rule IN ('R05a', 'R05b', 'R06', 'R09c')) > 0 AS has_control,
           countIf(rule NOT IN ('R05a', 'R05b', 'R06', 'R09c') AND NOT startsWith(rule, 'A') AND weight > 0
                   AND role NOT IN ('preparer', 'approver')) > 0 AS has_money_link
    FROM person_signals GROUP BY person_id)
SELECT pr.person_id AS person_id, p.name AS name, p.title AS title, p.department AS department,
       p.employee_no AS employee_no, p.is_processor AS is_processor,
       arraySort(pr.rules) AS rules, b.roles AS roles, b.flagged_entries AS flagged_entries,
       b.best_entry_number AS best_entry_number,
       pr.w + ifNull(b.best_entry, 0) AS raw_score,
       (pr.w + ifNull(b.best_entry, 0)) * if(p.is_processor, 0.5, 1) AS score,
       cb.has_control AND NOT cb.has_money_link AS control_breach_only
FROM pr LEFT JOIN people p ON p.person_id = pr.person_id LEFT JOIN best b ON b.person_id = pr.person_id
LEFT JOIN cb ON cb.person_id = pr.person_id
WHERE pr.w > 0;

-- Counterparty score = distinct rule weights on it + best entry score with it (billing schemes show up here).
CREATE OR REPLACE TABLE counterparty_scores ENGINE = MergeTree ORDER BY counterparty AS
WITH cr AS (
    SELECT cp, sum(weight) AS w, groupArray(rule) AS rules
    FROM (SELECT DISTINCT cp, rule, weight FROM signals_scored WHERE cp != '') GROUP BY cp)
SELECT cr.cp AS counterparty, arraySort(cr.rules) AS rules,
       multiIf(cr.cp IN (SELECT name FROM suppliers), 'supplier', cr.cp IN (SELECT name FROM customers), 'customer',
               cr.cp IN (SELECT name FROM people), 'employee', 'unlisted') AS kind,
       cr.w + ifNull(b.best, 0) AS score, b.flagged_entries AS flagged_entries
FROM cr LEFT JOIN (SELECT counterparty, max(score) AS best, count() AS flagged_entries FROM entry_scores GROUP BY counterparty) b
    ON b.counterparty = cr.cp
WHERE cr.w > 0;

-- PBC picks: up to 3 entries per lead, one per distinct rule pattern, so each request tests a different
-- hypothesis. Entries without look-alike hints first, then the document-rich side (invoice / claim / payslip /
-- sale before payment), then score.
CREATE OR REPLACE TABLE pbc_candidates ENGINE = MergeTree ORDER BY (lead_type, lead_id, pick) AS
WITH leads AS (
    SELECT 'person' AS lead_type, person_id AS lead_id, name AS lead_name, score AS lead_score FROM person_scores
    UNION ALL
    SELECT 'counterparty', counterparty, counterparty, score FROM counterparty_scores),
lead_entries AS (
    SELECT 'person' AS lead_type, person_id AS lead_id, entry_number FROM person_signals WHERE entry_number != ''
    UNION ALL
    SELECT 'counterparty', cp, entry_number FROM signals_scored WHERE entry_number != '' AND cp != ''),
ranked AS (
    SELECT DISTINCT l.lead_type AS lead_type, l.lead_id AS lead_id, l.lead_name AS lead_name, l.lead_score AS lead_score,
           es.entry_number AS entry_number, es.score AS score, es.rules AS rules, es.source AS source,
           es.harmless_hint AS harmless_hint, arrayStringConcat(es.rules, '+') AS pattern,
           if(es.source = 'Cash Disbursements', 1, 0) AS payment_side
    FROM leads l JOIN lead_entries le ON le.lead_type = l.lead_type AND le.lead_id = l.lead_id
    JOIN entry_scores es ON es.entry_number = le.entry_number
    WHERE es.score > 0),
one_per_pattern AS (
    SELECT * FROM ranked
    ORDER BY lead_type, lead_id, pattern, harmless_hint != '', payment_side, score DESC
    LIMIT 1 BY lead_type, lead_id, pattern)
-- (an R09b-only pick, a claim just under the limit, goes last: the classic look-alike, see hypotheses)
SELECT lead_type, lead_id, lead_name, lead_score, entry_number, score AS entry_score, rules, source, harmless_hint,
       row_number() OVER (PARTITION BY lead_type, lead_id
                          ORDER BY harmless_hint != '', rules = ['R09b'], payment_side, score DESC, entry_number) AS pick
FROM one_per_pattern
ORDER BY lead_type, lead_id, pick
LIMIT 3 BY lead_type, lead_id;

-- Hypotheses: what we rank and spend units on is a scheme x target, not a person.
--   target = the named person (claimant, payee, rep, owner, approver of a control breach), else the
--   counterparty for billing / corruption / revenue schemes, else the rule itself (e.g. stock write-offs).
-- best_entry = the single entry to request first (1 unit); entries = up to 3 to try, best first. Budget rule: at
-- most 2 units per hypothesis. The entry is chosen among the most suspicious ones for the one with the most
-- documents behind it: an AP invoice returns ~15 documents (PO, goods receipt, vendor master, bank change history,
-- registry), claims / sales / payslips ~10, a payment or manual journal ~7. So the score is weighted by source.
-- An entry flagged only for "just under the expense limit" (R09b) is a weak pick (allowances need no receipt,
-- a classic look-alike): it counts at a fifth, and a claimant's largest claim is always offered as well
-- (first when the best flagged entry is R09b-only): inflated claims show on the big lines.
-- Counterparty-level rules (price drift R11, fast-pay supplier R01b) flag no single entry; without one the
-- hypothesis could never be tested, so it falls back to that supplier's largest invoice in its own last 90 days
-- of invoicing (where a drift shows; no calendar literals, so it adapts to any fiscal year).
-- control_breach_only = a control was broken but no money link: check it, never accuse on it alone.
CREATE OR REPLACE TABLE hypotheses ENGINE = MergeTree ORDER BY (acfe_branch, target_type, target_id) AS
WITH s AS (
    SELECT acfe_branch, rule, weight, entry_number,
           multiIf(person_id != '', 'person',
                   cp != '' AND acfe_branch IN ('Billing', 'Corruption', 'Financial statement', 'Skimming'), 'counterparty',
                   'pattern') AS target_type,
           multiIf(person_id != '', person_id,
                   cp != '' AND acfe_branch IN ('Billing', 'Corruption', 'Financial statement', 'Skimming'), cp,
                   rule) AS target_id
    FROM signals_scored WHERE weight > 0 AND acfe_branch != 'Anomaly'),
agg AS (
    SELECT acfe_branch, target_type, target_id, sum(weight) AS rule_pts, arraySort(groupArray(rule)) AS rules
    FROM (SELECT DISTINCT acfe_branch, target_type, target_id, rule, weight FROM s)
    GROUP BY acfe_branch, target_type, target_id),
ranked AS (
    SELECT DISTINCT s.acfe_branch AS acfe_branch, s.target_type AS target_type, s.target_id AS target_id,
           es.entry_number AS entry_number, es.score AS score, abs(es.amount) AS amount,
           es.rules = ['R09b'] AS only_r09b,
           -- prefer entries without a look-alike hint, then suspicion x documents behind the entry
           (es.harmless_hint = '',
            es.score * multiIf(es.source = 'Accounts Payable', 1.0,
                               es.source IN ('Expense Claims', 'Sales', 'Payroll'), 0.9,
                               es.source = 'Cash Disbursements', 0.7, 0.75)
                     * if(es.rules = ['R09b'], 0.2, 1),
            abs(es.amount)) AS pref  -- equal scores (e.g. stock write-offs): the largest amount first
    FROM s JOIN entry_scores es ON es.entry_number = s.entry_number
    WHERE s.entry_number != ''),
best AS (
    SELECT acfe_branch, target_type, target_id, uniqExact(entry_number) AS n_entries,
           arraySlice(arrayMap(x -> x.2, arrayReverseSort(groupArray((pref, entry_number)))), 1, 3) AS entries,
           max(score) AS best_score, sum(amount) AS money,
           argMax(only_r09b, pref) AS best_only_r09b
    FROM ranked GROUP BY acfe_branch, target_type, target_id),
fallback AS (
    SELECT i.supplier_name AS supplier_name,
           argMax(i.entry_number, (i.posting_date >= m.last - 90, i.amount)) AS entry_number
    FROM ap_invoices i JOIN (SELECT supplier_name, max(posting_date) AS last FROM ap_invoices WHERE kind = 'invoice'
                             GROUP BY supplier_name) m ON m.supplier_name = i.supplier_name
    WHERE i.kind = 'invoice' GROUP BY i.supplier_name),
top_claim AS (
    SELECT employee_id, argMax(entry_number, amount) AS entry_number FROM expense_claims
    WHERE NOT is_repayment AND employee_id != '' GROUP BY employee_id)
SELECT a.acfe_branch AS acfe_branch, a.target_type AS target_type, a.target_id AS target_id,
       multiIf(a.target_type = 'person' AND p.name != '', p.name,
               a.target_type = 'pattern' AND c.title != '', c.title, a.target_id) AS target_name,
       a.rules AS rules, a.rule_pts + ifNull(b.best_score, 0) AS score,
       ifNull(b.n_entries, 0) AS n_entries,
       multiIf(a.acfe_branch = 'Expense reimbursement' AND a.target_type = 'person' AND tc.entry_number != '',
                   arrayDistinct(if(b.best_only_r09b, arrayConcat([tc.entry_number], b.entries),
                                    arrayConcat(b.entries, [tc.entry_number]))),
               notEmpty(ifNull(b.entries, [])), b.entries,
               a.target_type = 'counterparty' AND f.entry_number != '', [f.entry_number], []) AS entries,
       entries[1] AS best_entry,
       if(a.acfe_branch = 'Control override', true, false) AS control_breach_only,
       -- equal scores (many one-rule payees): the one with more money on flagged entries first
       row_number() OVER (PARTITION BY a.acfe_branch ORDER BY a.rule_pts + ifNull(b.best_score, 0) DESC,
                                                             ifNull(b.money, 0) DESC, a.target_id) AS rank_in_branch
FROM agg a
LEFT JOIN best b ON b.acfe_branch = a.acfe_branch AND b.target_type = a.target_type AND b.target_id = a.target_id
LEFT JOIN fallback f ON f.supplier_name = a.target_id
LEFT JOIN top_claim tc ON tc.employee_id = a.target_id
LEFT JOIN people p ON p.person_id = a.target_id
LEFT JOIN rule_catalog c ON c.rule = a.target_id;
