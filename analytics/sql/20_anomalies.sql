-- 20_anomalies.sql — pattern-free anomaly checks, to catch schemes no rule describes. Free.
-- Same output columns as the rules: rule_id, entry_id, person_id, counterparty, amount, detail

-- A01 Rare account combination for a source (e.g. a receipt that credits an expense account)
CREATE OR REPLACE VIEW a01_rare_account_combo AS
WITH combo AS (SELECT source, accounts, count(*) AS n FROM entries GROUP BY 1, 2),
tot AS (SELECT source, sum(n) AS total FROM combo GROUP BY 1)
SELECT 'A01' AS rule_id, e.entry_id, coalesce(e.approver_id, e.preparer_id) AS person_id, NULL AS counterparty, e.amount,
       e.source || ' entry with rare accounts [' || e.accounts || '] (' || c.n || 'x in year)' AS detail
FROM entries e JOIN combo c USING (source, accounts) JOIN tot t USING (source)
WHERE c.n <= 5 AND c.n::DOUBLE / t.total < 0.001;

-- A02 Human posting in a source they almost never use (outside their normal job)
CREATE OR REPLACE VIEW a02_unusual_preparer AS
WITH u AS (SELECT preparer_id, source, count(*) AS n FROM entries WHERE preparer_id IS NOT NULL GROUP BY 1, 2),
t AS (SELECT preparer_id, sum(n) AS total FROM u GROUP BY 1)
SELECT 'A02' AS rule_id, e.entry_id, e.preparer_id AS person_id, NULL AS counterparty, e.amount,
       e.preparer || ' (' || coalesce(e.preparer_title, '?') || ') posted ' || e.source || ', only ' || u.n || ' of ' || t.total || ' entries' AS detail
FROM entries_x e JOIN u USING (preparer_id, source) JOIN t USING (preparer_id)
WHERE e.source NOT IN ('Expense Claims') AND u.n <= 3 AND t.total >= 20;

-- A03 Round amounts in human-prepared entries (>= 1,000 and divisible by 1,000)
CREATE OR REPLACE VIEW a03_round_amounts AS
SELECT 'A03' AS rule_id, entry_id, preparer_id AS person_id, NULL AS counterparty, amount,
       source || ': round amount ' || amount AS detail
FROM entries_x WHERE preparer_id IS NOT NULL AND amount >= 1000 AND amount % 1000 = 0
  AND source NOT IN ('Property', 'Treasury') AND memo NOT LIKE '%premium%';

-- A04 Weekend postings by a human
CREATE OR REPLACE VIEW a04_weekend AS
SELECT 'A04' AS rule_id, entry_id, preparer_id AS person_id, NULL AS counterparty, amount,
       source || ' posted on a weekend (' || posting_date || ')' AS detail
FROM entries_x WHERE weekend AND preparer_id IS NOT NULL;

-- A05 Counterparties that appear only once or twice but with a large amount
CREATE OR REPLACE VIEW a05_one_off_counterparty AS
WITH cp AS (
  SELECT supplier_name AS name, entry_id, amount, approver_id AS person_id FROM ap_invoices WHERE correction_type = ''
  UNION ALL SELECT payee, entry_id, amount, preparer_id FROM wire_payments WHERE payee <> ''
  UNION ALL SELECT customer_name, entry_id, revenue, preparer_id FROM sales_docs WHERE kind = 'invoice'),
agg AS (SELECT name, count(*) AS n FROM cp GROUP BY 1)
SELECT 'A05' AS rule_id, cp.entry_id, cp.person_id, cp.name AS counterparty, cp.amount,
       'counterparty seen only ' || agg.n || 'x' AS detail
FROM cp JOIN agg USING (name)
WHERE agg.n <= 2 AND cp.amount > (SELECT quantile_cont(amount, 0.9) FROM cp);

-- A06 Benford first-digit deviation per approver (MAD > 0.015 = nonconformity per Nigrini)
CREATE OR REPLACE VIEW a06_benford_approver AS
WITH d AS (SELECT approver_id, left(regexp_replace(cast(floor(amount * 100) AS VARCHAR), '^0+', ''), 1)::INT AS digit
           FROM entries WHERE approver_id IS NOT NULL AND amount >= 10),
f AS (SELECT approver_id, digit, count(*)::DOUBLE / sum(count(*)) OVER (PARTITION BY approver_id) AS p,
             sum(count(*)) OVER (PARTITION BY approver_id) AS n FROM d GROUP BY 1, 2)
SELECT 'A06' AS rule_id, NULL AS entry_id, approver_id AS person_id, NULL AS counterparty, NULL::DOUBLE AS amount,
       'Benford MAD ' || round(avg(abs(p - log10(1 + 1.0 / digit))), 4) || ' over ' || any_value(n) || ' entries' AS detail
FROM f GROUP BY approver_id
HAVING any_value(n) >= 50 AND avg(abs(p - log10(1 + 1.0 / digit))) > 0.015;

-- A07 Trial-balance swings: account balance change month on month > 3x its typical change
CREATE OR REPLACE VIEW a07_tb_swings AS
WITH tb AS (
  SELECT '2025-' || lpad(m::VARCHAR, 2, '0') AS period, m FROM range(1, 13) t(m)),
moves AS (
  SELECT l.account_code, strftime(l.posting_date, '%Y-%m') AS period, sum(l.debit - l.credit) AS net
  FROM ledger l WHERE l.memo NOT LIKE 'Opening balances%' GROUP BY 1, 2),
stats AS (SELECT account_code, median(abs(net)) AS typical FROM moves GROUP BY 1)
SELECT 'A07' AS rule_id, NULL AS entry_id, NULL AS person_id, m.account_code AS counterparty, m.net AS amount,
       m.account_code || ' moved ' || round(m.net) || ' in ' || m.period || ' (typical ' || round(s.typical) || ')' AS detail
FROM moves m JOIN stats s USING (account_code)
WHERE s.typical > 0 AND abs(m.net) > 3 * s.typical;

CREATE OR REPLACE VIEW signals_anomalies AS
SELECT rule_id, entry_id, person_id, counterparty, amount::DOUBLE AS amount, detail FROM a01_rare_account_combo
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM a02_unusual_preparer
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM a03_round_amounts
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM a04_weekend
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM a05_one_off_counterparty
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM a06_benford_approver
UNION ALL SELECT rule_id, entry_id, person_id, counterparty, amount, detail FROM a07_tb_swings;

-- Everything together + a simple lead score per person and per counterparty
CREATE OR REPLACE VIEW signals AS
SELECT * FROM signals_rules UNION ALL SELECT * FROM signals_anomalies;

-- Lead board: how many DIFFERENT rules point at the same person (independent signals = stronger lead)
CREATE OR REPLACE VIEW leads_by_person AS
SELECT s.person_id, p.name, p.title, p.department,
       count(DISTINCT s.rule_id) AS n_rules, string_agg(DISTINCT s.rule_id, ', ' ORDER BY s.rule_id) AS rules,
       count(DISTINCT s.entry_id) AS n_entries, round(sum(s.amount)) AS amount
FROM signals s LEFT JOIN people p ON p.person_id = s.person_id
WHERE s.person_id IS NOT NULL
GROUP BY ALL ORDER BY n_rules DESC, amount DESC;

CREATE OR REPLACE VIEW leads_by_counterparty AS
SELECT counterparty, count(DISTINCT rule_id) AS n_rules, string_agg(DISTINCT rule_id, ', ' ORDER BY rule_id) AS rules,
       count(DISTINCT entry_id) AS n_entries, round(sum(amount)) AS amount
FROM signals WHERE counterparty IS NOT NULL
GROUP BY 1 ORDER BY n_rules DESC, amount DESC;
