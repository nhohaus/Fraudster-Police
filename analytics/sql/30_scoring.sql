-- 30_scoring.sql — points system on top of all signals. Free (no PBC units).
-- Idea (adapted from oneDotpy/ledger-forensics and common P2P fraud-scoring practice):
-- every (sub-)rule carries a weight that reflects how SPECIFIC it is to real wrongdoing.
-- Specific rules (duplicate payment, ghost employee) score high; noisy rules (round amounts) score low.
-- Weights are judgment calls: tune them on Practice with the instant accuse feedback.

-- ---------------------------------------------------------------------------
-- 1. Rule catalog: single source of truth for weights + the "rule card" fields
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE rule_catalog (
  sub_rule        VARCHAR PRIMARY KEY,
  rule_id         VARCHAR,
  name            VARCHAR,
  acfe_branch     VARCHAR,   -- ACFE fraud tree branch
  level           VARCHAR,   -- entry | person | counterparty | account
  weight          INTEGER,   -- points; 0 = innocent look-alike (shown, not scored)
  harmless        VARCHAR,   -- typical innocent explanation to rule out first
  evidence        VARCHAR,   -- which PBC documents settle it
  culprit_role    VARCHAR    -- who is typically responsible (not the processor)
);
INSERT INTO rule_catalog VALUES
 ('R01',  'R01', 'Paid much faster than normal',        'Billing scheme',            'entry',        5, 'Early-payment discount or agreed short terms', 'Invoice (payment terms), PO, goods receipt, company registry', 'Requester / department manager, not AP'),
 ('R01b', 'R01b','Supplier always paid fast',           'Billing scheme',            'counterparty', 25, 'Contractually short terms',                    'Invoice terms, supplier onboarding, registry',                 'Requester / whoever brought the supplier in'),
 ('R02',  'R02', 'Same invoice paid twice',             'Billing scheme',            'entry',        35, 'Duplicate caught and voided/refunded',          'Both payment records, bank details',                           'Whoever overrode the duplicate check or changed bank details'),
 ('R02b', 'R02b','Same supplier + amount, other invoice no.', 'Billing scheme',          'entry',        25, 'Recurring fixed fee (rent, retainer)',          'Both invoices, PO, change history, bank details',              'Whoever told AP the invoice was reissued / changed bank details'),
 ('R03',  'R03', 'Payment without matching invoice',    'Billing scheme',            'entry',        25, 'Prior-year open item, partial payment',         'Payment record, invoice',                                      'AP / payment approver'),
 ('R04',  'R04', 'Split purchases under a limit',       'Billing scheme',            'entry',        20, 'Framework contract with partial deliveries',    'POs, approvals',                                               'Requester / approver'),
 ('R05a', 'R05', 'Self-approved entry',                 'Control override',          'entry',        5, 'System auto-approval, small-value workflow',    'Approval log',                                                 'Preparer = approver'),
 ('R05b', 'R05', 'Approved above approval limit',       'Control override',          'entry',        25, 'Valid delegation not captured',                 'Approval log, delegation',                                     'Approver'),
 ('R06',  'R06', 'Journal approved without delegation', 'Control override',          'entry',        5, 'Delegation not in register',                    'Journal support, delegation letter',                           'Approver'),
 ('R07',  'R07', 'Wire paid outside AP to non-supplier','Billing scheme',            'entry',        10, 'Rent, fees, advisers under contract',           'Contract, invoice, payee bank details',                        'Journal preparer / requester'),
 ('R08a', 'R08', 'Supplier interest declared in time',  'Corruption (conflict)',     'person',        0, 'This IS the innocent look-alike',               'Disclosure register entry',                                    '- (innocent look-alike)'),
 ('R08b', 'R08', 'Supplier interest declared late',     'Corruption (conflict)',     'person',       30, 'Interest arose after onboarding',                'Disclosure, POs, approvals, registry',                         'Employee with the interest'),
 ('R09a', 'R09', 'Same expense amount claimed again',   'Expense reimbursement',     'entry',        15, 'Recurring fixed cost (e.g. parking pass)',       'Expense claims + receipts',                                    'Claimant'),
 ('R09b', 'R09', 'Expense just under 500 limit',        'Expense reimbursement',     'entry',         2, 'Normal spend near a round number',               'Expense claim + receipt',                                      'Claimant'),
 ('R09c', 'R09', 'Expense approved by non-manager',     'Expense reimbursement',     'entry',         5, 'Approval delegated during absence',              'Approval log',                                                 'Claimant + approver'),
 ('R10a', 'R10', 'Paid employee not in staff directory','Payroll scheme',            'entry',        35, 'Leaver removed from directory, final payment',  'Payslip, personnel file, bank details',                        'HR / payroll who created the record'),
 ('R10b', 'R10', 'Paid after final pay',                'Payroll scheme',            'entry',        5, 'Late overtime or bonus settlement',             'Payslip, termination record',                                  'HR / payroll / manager'),
 ('R10c', 'R10', 'Two regular payslips in one month',   'Payroll scheme',            'entry',        25, 'Correction run',                                'Payslips',                                                     'Payroll'),
 ('R10e', 'R10e','Pay far above title median',          'Payroll scheme',            'entry',        35, 'Senior hire, special skills',                    'Personnel file, payee setup (account first used by whom), change history (record created by), timesheet', 'HR / payroll who created the record'),
 ('R10d', 'R10', 'On payroll without a manager',        'Payroll scheme',            'person',       15, 'Senior role without line manager',              'Personnel file, time records',                                 'HR / payroll'),
 ('R11',  'R11', 'Supplier prices drift up',            'Corruption (kickback)',     'counterparty', 5, 'Volume change (avg invoice rises while UNIT price falls; Practice: Havfield was noise)',          'Invoices with unit prices, contract',                          'Recurring approver / buyer'),
 ('R12',  'R12', 'Year-end sale credited or unshipped', 'Financial statement fraud', 'entry',        30, 'Genuine return / complaint',                     'Delivery note, credit note, customer contract',                'Sales / whoever lifted the billing hold'),
 ('R12b', 'R12b','Product sale without shipment',       'Financial statement fraud', 'entry',        20, 'Bill-and-hold under signed agreement',           'Customer agreement, hold log',                                 'Sales'),
 ('R12c', 'R12c','Rep: December sales credited in January','Financial statement fraud', 'person',       20, 'Genuine returns after year end',                 'Incentive statement (target, booked, payout, clawback), credit notes, dispatch records', 'Sales rep who books to reach the bonus'),
 ('R13',  'R13', 'Receipt booked to odd account',       'Financial statement fraud', 'entry',        20, 'Refund from supplier',                           'Receipt record',                                               'Preparer'),
 ('R14',  'R14', 'Customer also paid by company',       'Financial statement fraud', 'counterparty', 30, 'Customer is also a supplier',                    'Contracts, payment flow',                                      'Sales / treasury'),
 ('R15',  'R15', 'Costs capitalised as assets',         'Financial statement fraud', 'entry',        15, 'Genuine capital expenditure',                    'Invoice, asset register',                                      'Preparer / controller'),
 ('R16',  'R16', 'Stock adjustment / write-off',        'Asset misappropriation',    'entry',        15, 'Documented shrinkage or scrap',                  'Count sheets, stock movements',                                'Stores lead / count signer'),
 ('R17',  'R17', 'Period-end manual journal',           'Financial statement fraud', 'entry',        15, 'Normal accrual or reclass',                      'Journal support',                                              'Preparer / controller'),
 ('R18',  'R18', 'Payment outside Tue/Thu runs',        'Billing scheme',            'entry',        10, 'Approved urgent payment',                        'Payment record',                                               'Treasury / approver'),
 ('A01',  'A01', 'Rare account combination',            'Unknown pattern',           'entry',        10, 'One-off but legitimate transaction',            'Entry support',                                                'Preparer / approver'),
 ('A02',  'A02', 'Posting outside own job',             'Unknown pattern',           'entry',        10, 'Cover during absence',                           'Entry support',                                                'Preparer'),
 ('A03',  'A03', 'Round amount',                        'Unknown pattern',           'entry',         5, 'Fixed fees, deposits',                           'Entry support',                                                'Preparer'),
 ('A04',  'A04', 'Weekend posting',                     'Unknown pattern',           'entry',         5, 'Month-end close work',                           'Entry support',                                                'Preparer'),
 ('A05',  'A05', 'One-off counterparty, large amount',  'Unknown pattern',           'entry',        10, 'One-time purchase',                              'Invoice, onboarding',                                          'Requester / approver'),
 ('A06',  'A06', 'Benford deviation (approver)',        'Unknown pattern',           'person',        5, 'Few, standardised amounts',                      '-',                                                            'Approver'),
 ('A07',  'A07', 'Unusual monthly account movement',    'Unknown pattern',           'account',       5, 'Seasonality, one-off event',                     'Trial balance, journals',                                      '-');

-- ---------------------------------------------------------------------------
-- 2. Signals with sub-rule + weight
-- ---------------------------------------------------------------------------
-- Materialised as tables: the rule views are expensive and are reused many times below.
-- Re-run this whole file after any rule change to refresh.
CREATE OR REPLACE TABLE signals_mat AS SELECT * FROM signals;

CREATE OR REPLACE TABLE signals_scored AS
SELECT s.*, c.name AS rule_name, c.acfe_branch, c.level, c.weight, c.harmless, c.evidence, c.culprit_role,
       c.sub_rule
FROM (
  SELECT s.*,
    CASE
      WHEN s.rule_id = 'R05' THEN CASE WHEN s.detail = 'self-approved' THEN 'R05a' ELSE 'R05b' END
      WHEN s.rule_id = 'R08' THEN CASE WHEN s.detail LIKE '%| LATE' THEN 'R08b' ELSE 'R08a' END
      WHEN s.rule_id = 'R09' THEN CASE WHEN s.detail LIKE 'same amount%' THEN 'R09a'
                                       WHEN s.detail LIKE 'just under%' THEN 'R09b' ELSE 'R09c' END
      WHEN s.rule_id = 'R10' THEN CASE WHEN s.detail LIKE 'employee no not in%' THEN 'R10a'
                                       WHEN s.detail LIKE '%after final pay%' THEN 'R10b'
                                       WHEN s.detail LIKE '%payslips in%' THEN 'R10c' ELSE 'R10d' END
      ELSE s.rule_id END AS sub_rule_key
  FROM signals_mat s) s
JOIN rule_catalog c ON c.sub_rule = s.sub_rule_key;

-- ---------------------------------------------------------------------------
-- 3. Harmless hints: entries that were already caught/corrected (look-alikes)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW harmless_hints AS
SELECT entry_id, 'AP correction: ' || correction_type AS reason FROM ap_invoices WHERE correction_type <> ''
UNION ALL
SELECT entry_id, 'Expense overclaim repaid' FROM expense_claims WHERE is_repayment
UNION ALL
SELECT entry_id, 'Reversal journal' FROM entries WHERE memo LIKE 'Reversal of%'
UNION ALL
SELECT r.entry_id, 'Invoice later corrected/voided' FROM ap_invoices r
WHERE r.correction_type = '' AND EXISTS (SELECT 1 FROM ap_invoices c WHERE c.correction_type <> ''
      AND c.supplier_name = r.supplier_name AND regexp_replace(c.invoice_no, 'R$', '') = r.invoice_no);

-- Entry -> counterparty (so counterparty-level points can flow to entries)
CREATE OR REPLACE VIEW entry_counterparty AS
SELECT entry_id, supplier_name AS counterparty FROM ap_invoices
UNION ALL SELECT entry_id, supplier_name FROM ap_payments
UNION ALL SELECT entry_id, payee FROM wire_payments WHERE payee <> ''
UNION ALL SELECT entry_id, customer_name FROM sales_docs
UNION ALL SELECT entry_id, customer_name FROM receipts;

-- ---------------------------------------------------------------------------
-- 4. Scores
-- ---------------------------------------------------------------------------
-- Entry score = distinct entry-level sub-rule weights on the entry
--             + half of the counterparty-level weights of its counterparty
--             halved again if the entry carries a harmless hint
CREATE OR REPLACE TABLE entry_scores AS
WITH own AS (
  SELECT entry_id, sum(weight) AS pts, string_agg(sub_rule, ', ' ORDER BY sub_rule) AS sub_rules
  FROM (SELECT DISTINCT entry_id, sub_rule, weight FROM signals_scored WHERE entry_id IS NOT NULL AND weight > 0)
  GROUP BY entry_id),
cp AS (
  SELECT counterparty, sum(weight) AS pts, string_agg(sub_rule, ', ' ORDER BY sub_rule) AS sub_rules
  FROM (SELECT DISTINCT counterparty, sub_rule, weight FROM signals_scored WHERE level = 'counterparty' AND weight > 0)
  GROUP BY counterparty),
hh AS (SELECT entry_id, string_agg(reason, '; ') AS harmless_hint FROM harmless_hints GROUP BY 1)
SELECT e.entry_id, e.posting_date, e.source, e.doc_no, e.memo, e.amount,
       e.preparer_id, e.preparer, e.approver_id, e.approver, ec.counterparty,
       round((coalesce(own.pts, 0) + 0.5 * coalesce(cp.pts, 0)) * CASE WHEN hh.entry_id IS NULL THEN 1 ELSE 0.5 END, 1) AS score,
       own.sub_rules AS entry_rules, cp.sub_rules AS counterparty_rules, hh.harmless_hint
FROM entries e
LEFT JOIN own USING (entry_id)
LEFT JOIN (SELECT DISTINCT entry_id, counterparty FROM entry_counterparty) ec USING (entry_id)
LEFT JOIN cp ON cp.counterparty = ec.counterparty
LEFT JOIN hh USING (entry_id)
WHERE own.entry_id IS NOT NULL OR cp.counterparty IS NOT NULL;

-- Roles that usually just PROCESS transactions (the "trap"): a high score here means
-- "look at who initiated or approved", not "accuse this person".
CREATE OR REPLACE VIEW processor_roles AS
SELECT * FROM (VALUES ('ap'), ('ar'), ('gl'), ('pay'), ('wh')) t(role);

-- Approvers sign off thousands of entries and collect signals by volume (Practice: the finance manager
-- topped the list and was innocent). Their score is also halved.
CREATE OR REPLACE VIEW approver_roles AS
SELECT * FROM (VALUES ('fin_mgr'), ('controller'), ('ap_sup'), ('treasury'), ('cfo'), ('ceo')) t(role);

-- Person score = distinct sub-rule weights pointing at the person + their best entry score,
-- halved for processor roles (AP/AR/GL/payroll/stores clerks touch every transaction, so they
-- collect many signals by volume alone). raw_score keeps the unadjusted value.
-- NOTE: for billing schemes the real culprit (requester, goods receiver, owner of the supplier)
-- is NOT in the ledger — it only appears in the PBC documents. Find those via counterparty_scores.
CREATE OR REPLACE TABLE person_scores AS
WITH sr AS (
  SELECT person_id, sum(weight) AS rule_pts, count(*) AS n_sub_rules,
         string_agg(sub_rule, ', ' ORDER BY sub_rule) AS sub_rules,
         count(DISTINCT acfe_branch) AS n_branches
  FROM (SELECT DISTINCT person_id, sub_rule, weight, acfe_branch FROM signals_scored
        WHERE person_id IS NOT NULL AND weight > 0)
  GROUP BY person_id),
best AS (
  SELECT person_id, max(score) AS best_entry, count(DISTINCT entry_id) AS n_entries, sum(amount) AS amount_flagged
  FROM (SELECT es.*, s.person_id FROM entry_scores es JOIN signals_scored s USING (entry_id) WHERE s.person_id IS NOT NULL)
  GROUP BY person_id),
lookalike AS (
  SELECT person_id, string_agg(counterparty, '; ') AS declared_interests
  FROM signals_scored WHERE sub_rule = 'R08a' GROUP BY 1)
SELECT p.person_id, p.employee_no, p.name, p.title, p.department, p.manager_id,
       round((sr.rule_pts + coalesce(best.best_entry, 0))
             * CASE WHEN pr.role IN (SELECT role FROM processor_roles) THEN 0.5 ELSE 1 END
             * CASE WHEN pr.role IN (SELECT role FROM approver_roles) THEN 0.5 ELSE 1 END, 1) AS score,
       round(sr.rule_pts + coalesce(best.best_entry, 0), 1) AS raw_score,
       sr.rule_pts, best.best_entry, sr.n_sub_rules, sr.n_branches, sr.sub_rules,
       best.n_entries, round(best.amount_flagged, 2) AS amount_flagged,
       pr.role IN (SELECT role FROM processor_roles) AS processor_role,
       pr.role IN (SELECT role FROM approver_roles) AS approver_role,
       -- only control-override rules (self-approval, limits, delegations): a breach, not a benefit.
       -- Never accuse on these alone (Practice: wrong accusation of the finance manager).
       sr.sub_rules IS NOT NULL AND NOT regexp_matches(sr.sub_rules, 'R0[1-4]|R0[7-9]|R1[0-8]') AS control_breach_only,
       la.declared_interests
FROM sr
LEFT JOIN best USING (person_id)
LEFT JOIN people_roles pr ON pr.person_id = sr.person_id
LEFT JOIN people p ON p.person_id = sr.person_id
LEFT JOIN lookalike la ON la.person_id = sr.person_id
ORDER BY score DESC, amount_flagged DESC NULLS LAST;

-- Counterparty score = distinct sub-rule weights + best entry score with that counterparty
CREATE OR REPLACE TABLE counterparty_scores AS
WITH sr AS (
  SELECT counterparty, sum(weight) AS rule_pts, string_agg(sub_rule, ', ' ORDER BY sub_rule) AS sub_rules
  FROM (SELECT DISTINCT counterparty, sub_rule, weight FROM signals_scored
        WHERE counterparty IS NOT NULL AND counterparty <> '' AND weight > 0 AND level <> 'account')
  GROUP BY counterparty),
best AS (
  SELECT counterparty, max(score) AS best_entry, count(*) AS n_entries, sum(amount) AS amount_flagged
  FROM entry_scores WHERE counterparty IS NOT NULL GROUP BY 1)
SELECT sr.counterparty, sl.supplier_id, cl.customer_id,
       round(sr.rule_pts + coalesce(best.best_entry, 0), 1) AS score,
       sr.rule_pts, best.best_entry, sr.sub_rules, best.n_entries, round(best.amount_flagged, 2) AS amount_flagged
FROM sr
LEFT JOIN best USING (counterparty)
LEFT JOIN rec_company_supplier_list sl ON sl.name = sr.counterparty
LEFT JOIN rec_company_customer_list cl ON cl.name = sr.counterparty
ORDER BY score DESC, amount_flagged DESC NULLS LAST;

-- ---------------------------------------------------------------------------
-- 5. PBC candidates: the 3 most informative entries per top lead (NO units spent here)
-- ---------------------------------------------------------------------------
-- Pick entries with the highest score, prefer entries without harmless hints,
-- and prefer the invoice/claim/payslip side (more documents) over the payment side.
CREATE OR REPLACE TABLE pbc_candidates AS
WITH lead_entries AS (
  SELECT ps.person_id AS lead, 'person' AS lead_type, ps.score AS lead_score, es.*
  FROM person_scores ps
  JOIN (SELECT DISTINCT entry_id, person_id FROM signals_scored WHERE entry_id IS NOT NULL) s ON s.person_id = ps.person_id
  JOIN entry_scores es USING (entry_id)
  UNION ALL
  SELECT cs.counterparty, 'counterparty', cs.score, es.*
  FROM counterparty_scores cs JOIN entry_scores es ON es.counterparty = cs.counterparty),
best_per_pattern AS (   -- one entry per distinct rule pattern, so the 3 picks test different hypotheses
  SELECT * FROM (
    SELECT *, row_number() OVER (
             PARTITION BY lead, lead_type, coalesce(entry_rules, '') || '|' || coalesce(counterparty_rules, '')
             ORDER BY (harmless_hint IS NULL) DESC, score DESC,
                      CASE source WHEN 'Accounts Payable' THEN 0 WHEN 'Expense Claims' THEN 0 WHEN 'Payroll' THEN 0
                                  WHEN 'Sales' THEN 0 ELSE 1 END, amount DESC) AS rn
    FROM lead_entries) WHERE rn = 1),
ranked AS (
  SELECT *, row_number() OVER (PARTITION BY lead, lead_type
                               ORDER BY (harmless_hint IS NULL) DESC, score DESC, amount DESC) AS pick
  FROM best_per_pattern)
SELECT lead_type, lead, lead_score, pick, entry_id, source, posting_date, amount, score AS entry_score,
       entry_rules, counterparty_rules, harmless_hint, memo
FROM ranked WHERE pick <= 3
ORDER BY lead_score DESC, lead, pick;


-- ---------------------------------------------------------------------------
-- 6. Hypotheses: the unit we rank and spend units on (scheme x target), not people
-- ---------------------------------------------------------------------------
-- One row per (ACFE branch, target). target = counterparty for billing schemes, person otherwise.
-- best_entry = the single entry to request first (1 unit). Budget rule: max 2 units per hypothesis.
CREATE OR REPLACE TABLE hypotheses AS
WITH s AS (
  SELECT acfe_branch,
         CASE WHEN acfe_branch IN ('Billing scheme', 'Corruption (kickback)') AND counterparty IS NOT NULL
              THEN 'counterparty:' || counterparty
              WHEN person_id IS NOT NULL THEN 'person:' || person_id ELSE 'counterparty:' || counterparty END AS target,
         sub_rule, weight, entry_id
  FROM signals_scored WHERE weight > 0 AND level <> 'account'),
agg AS (
  SELECT acfe_branch, target, sum(DISTINCT weight) AS rule_pts, string_agg(DISTINCT sub_rule, ', ') AS sub_rules,
         count(DISTINCT entry_id) AS n_entries
  FROM s GROUP BY 1, 2),
best AS (
  SELECT s.acfe_branch, s.target, arg_max(s.entry_id, es.score) AS best_entry, max(es.score) AS best_score
  FROM s JOIN entry_scores es USING (entry_id) WHERE es.harmless_hint IS NULL GROUP BY 1, 2)
SELECT a.acfe_branch, a.target, round(a.rule_pts + coalesce(b.best_score, 0), 1) AS score, a.sub_rules,
       a.n_entries, b.best_entry,
       a.acfe_branch = 'Control override' AS control_breach_only,
       row_number() OVER (PARTITION BY a.acfe_branch ORDER BY a.rule_pts + coalesce(b.best_score, 0) DESC) AS rank_in_branch
FROM agg a LEFT JOIN best b USING (acfe_branch, target)
WHERE a.target IS NOT NULL AND a.target NOT IN ('person:', 'counterparty:')
ORDER BY control_breach_only, score DESC;
