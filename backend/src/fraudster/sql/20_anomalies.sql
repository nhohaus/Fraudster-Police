-- Anomaly checks A01-A07: statistical outliers, weaker than rules (weights 5-10).
-- Same shape as signals_rules. The union of both is `signals`.

CREATE OR REPLACE TABLE signals_anomalies (
    entry_number String, rule LowCardinality(String), counterparty String, person_id String, detail String
) ENGINE = MergeTree ORDER BY (rule, entry_number);

-- A01 rare account combination for its source (<= 2 entries with that set of accounts).
INSERT INTO signals_anomalies
SELECT entry_number, 'A01', '', '', concat(source, ': ', account_set, ' (', toString(n), 'x)')
FROM (SELECT *, count() OVER (PARTITION BY source, account_set) AS n FROM entries)
WHERE n <= 2 AND NOT has((SELECT names FROM params WHERE key = 'opening_entries'), entry_number);

-- A02 posting in a source the person almost never uses (<= 3 entries, < 2% of their own work).
INSERT INTO signals_anomalies
SELECT entry_number, 'A02', '', preparer_id, concat(preparer, ' rarely posts in ', source, ' (', toString(n), ' of ', toString(total), ')')
FROM (SELECT *, count() OVER (PARTITION BY preparer_id, source) AS n, count() OVER (PARTITION BY preparer_id) AS total
      FROM entries WHERE preparer_id != '')
WHERE n <= 3 AND total >= 50 AND n / total < 0.02;

-- A03 round amount (>= 1,000, whole thousands) in a manual journal.
INSERT INTO signals_anomalies
SELECT entry_number, 'A03', '', '', concat('round ', toString(amount), ': ', memo)
FROM manual_journals WHERE amount >= 1000 AND amount % 1000 = 0 AND NOT has((SELECT names FROM params WHERE key = 'opening_entries'), entry_number);

-- A04 weekend posting by a person.
INSERT INTO signals_anomalies
SELECT entry_number, 'A04', '', '', concat('posted on ', toString(posting_date))
FROM entries WHERE toDayOfWeek(posting_date) >= 6 AND preparer_id != '';

-- A05 counterparty seen at most twice, with a large amount (top 5% of its source).
INSERT INTO signals_anomalies
WITH cp AS (
    SELECT entry_number, supplier_name AS name, amount, 'AP' AS src FROM ap_invoices WHERE kind = 'invoice'
    UNION ALL SELECT entry_number, payee_raw, amount, 'wire' FROM wire_payments WHERE payee_raw != '')
SELECT entry_number, 'A05', name, '', concat(name, ' appears ', toString(n), 'x, amount ', toString(round(amount, 2)))
FROM (SELECT *, count() OVER (PARTITION BY name) AS n, quantile(0.95)(amount) OVER (PARTITION BY src) AS p95 FROM cp)
WHERE n <= 2 AND amount >= p95;

-- A06 Benford first-digit deviation per approver (MAD > 0.015 over >= 100 approvals; person level).
INSERT INTO signals_anomalies
SELECT '', 'A06', '', approver_id, concat('Benford MAD ', toString(round(mad, 4)), ' over ', toString(n), ' approvals')
FROM (
    SELECT approver_id, sum(cnt) AS n,
           avg(abs(cnt / n_all - log10(1 + 1 / d))) AS mad
    FROM (SELECT approver_id, toUInt8(substring(toString(floor(amount)), 1, 1)) AS d, count() AS cnt,
                 sum(count()) OVER (PARTITION BY approver_id) AS n_all
          FROM entries WHERE approver_id != '' AND amount >= 10 GROUP BY approver_id, d)
    WHERE d BETWEEN 1 AND 9 GROUP BY approver_id)
WHERE n >= 100 AND mad > 0.015;

-- A07 manual journals in an account-month whose movement is > 3x that account's typical month.
INSERT INTO signals_anomalies
WITH m AS (
    SELECT replaceRegexpOne(account, '^Source account ', '') AS acct, toStartOfMonth(posting_date) AS mon,
           sum(debit) AS moved
    FROM ledger GROUP BY acct, mon),
hot AS (
    SELECT acct, mon, moved, median(moved) OVER (PARTITION BY acct) AS typical FROM m)
SELECT DISTINCT j.entry_number, 'A07', '', '',
       concat(h.acct, ' moved ', toString(round(h.moved)), ' in ', toString(h.mon), ' vs typical ', toString(round(h.typical)))
FROM hot h
JOIN ledger l ON replaceRegexpOne(l.account, '^Source account ', '') = h.acct AND toStartOfMonth(l.posting_date) = h.mon
JOIN manual_journals j ON j.entry_number = l.entry_number
WHERE h.moved > 3 * h.typical AND h.typical > 0 AND NOT has((SELECT names FROM params WHERE key = 'opening_entries'), j.entry_number);

-- All signals together.
CREATE OR REPLACE TABLE signals ENGINE = MergeTree ORDER BY (rule, entry_number) AS
SELECT * FROM signals_rules UNION ALL SELECT * FROM signals_anomalies;

-- Reversals the ledger itself confirms (see harmless_hints).
CREATE OR REPLACE TABLE verified_reversals ENGINE = MergeTree ORDER BY entry_number AS
SELECT r.entry_number AS entry_number, o.entry_number AS original
FROM (SELECT *, regexpExtract(memo, '^Reversal of (GJ-\\d{4}-\\d+)', 1) AS orig FROM manual_journals
      WHERE startsWith(memo, 'Reversal of GJ')) r
JOIN manual_journals o ON o.entry_number = r.orig
WHERE startsWith(o.memo, 'Accrual - ') AND abs(o.amount - r.amount) < 0.01
  AND o.account_set = r.account_set AND o.posting_date <= r.posting_date;

-- Already-caught look-alikes: voided duplicates, keying corrections, repaid overclaims, reversed accruals.
CREATE OR REPLACE TABLE harmless_hints ENGINE = MergeTree ORDER BY entry_number AS
SELECT DISTINCT entry_number, hint FROM (
    -- void / correction entries and the invoices they undo. Only trusted when the ledger backs the memo up:
    -- posted on or after the invoice, and a void must be for the same amount (a correction may change it).
    SELECT v.entry_number, concat(v.kind, ' of ', v.supplier_name, ' ', v.invoice_no) AS hint
    FROM ap_invoices v JOIN (SELECT * FROM ap_invoices WHERE kind = 'invoice') i
        ON i.supplier_name = v.supplier_name AND i.invoice_no = v.invoice_no
    WHERE v.kind != 'invoice' AND v.posting_date >= i.posting_date
      AND (v.kind = 'correction' OR abs(v.amount - i.amount) < 0.01)
    UNION ALL
    SELECT i.entry_number, concat('later ', v.kind, ' entry ', v.entry_number) FROM ap_invoices i
    JOIN (SELECT * FROM ap_invoices WHERE kind != 'invoice') v ON v.supplier_name = i.supplier_name AND v.invoice_no = i.invoice_no
    WHERE i.kind = 'invoice' AND v.posting_date >= i.posting_date
      AND (v.kind = 'correction' OR abs(v.amount - i.amount) < 0.01)
    UNION ALL
    -- expense claims repaid later, and the repayment itself
    SELECT c.entry_number, concat('overclaim repaid in ', r.entry_number) FROM expense_claims c
    JOIN (SELECT * FROM expense_claims WHERE is_repayment) r ON r.claim_no = c.claim_no WHERE NOT c.is_repayment
    UNION ALL
    SELECT entry_number, concat('repayment of ', claim_no) FROM expense_claims WHERE is_repayment
    UNION ALL
    -- accruals and their reversals. A memo saying "Reversal of GJ-..." is not enough (anyone can type it):
    -- the named entry must exist, be an accrual, carry the same amount on the same accounts, and come first.
    SELECT r.entry_number, 'accrual reversal' FROM verified_reversals r
    UNION ALL
    SELECT r.original, concat('reversed by ', r.entry_number) FROM verified_reversals r
    UNION ALL
    -- refund of a duplicate payment received back
    SELECT entry_number, 'refund of duplicate payment' FROM receipts WHERE startsWith(memo, 'Refund - '));
