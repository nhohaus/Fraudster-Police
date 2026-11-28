-- 40_cases.sql — tables for the review workflow (APGuard-style) and the PBC cache.
-- Run ONCE per database. Unlike the views, these tables hold work: never drop them on a re-run.
-- Everything an auditor does is written to case_events (append-only), so the demo can replay
-- "conclusion -> evidence -> ledger" for every accusation.

CREATE SEQUENCE IF NOT EXISTS seq_case_events;

-- A case = one lead (a person or a counterparty) under review
CREATE TABLE IF NOT EXISTS cases (
  case_id        VARCHAR PRIMARY KEY,          -- e.g. 'person:p-00197' or 'counterparty:Zimgate Bearings LLC'
  lead_type      VARCHAR NOT NULL,             -- person | counterparty
  lead           VARCHAR NOT NULL,             -- person_id or counterparty name
  status         VARCHAR NOT NULL DEFAULT 'open',
     -- open -> in_review -> evidence_requested -> confirmed | false_positive -> accused | withdrawn
  score_at_open  DOUBLE,
  hypothesis     VARCHAR,                      -- plain-language theory, e.g. 'owns supplier X, signs for deliveries'
  suspect_id     VARCHAR,                      -- person finally held responsible (may differ from lead)
  opened_at      TIMESTAMP DEFAULT current_timestamp,
  updated_at     TIMESTAMP DEFAULT current_timestamp
);

-- Append-only log of every decision (status change, note, evidence added, accusation)
CREATE TABLE IF NOT EXISTS case_events (
  event_id       BIGINT PRIMARY KEY DEFAULT nextval('seq_case_events'),
  case_id        VARCHAR NOT NULL,
  event_at       TIMESTAMP DEFAULT current_timestamp,
  actor          VARCHAR,                      -- 'lucas', 'partner', 'claude', 'pipeline'
  action         VARCHAR NOT NULL,             -- status_change | note | pbc_request | evidence_link | accuse | withdraw
  from_status    VARCHAR,
  to_status      VARCHAR,
  note           VARCHAR                       -- required for false_positive and accuse (the "why")
);

-- Every PBC call, so no transaction ID is ever paid for twice
CREATE TABLE IF NOT EXISTS pbc_log (
  transaction_id VARCHAR PRIMARY KEY,          -- ledger Entry number (GJ-2025-...)
  dataset        VARCHAR NOT NULL,             -- practice | final
  request_id     VARCHAR,
  idempotency_key VARCHAR,
  case_id        VARCHAR,                      -- which case asked for it
  requested_at   TIMESTAMP DEFAULT current_timestamp,
  status         VARCHAR,                      -- ready | rejected | error
  response_json  JSON,                         -- full API response (documents + unavailable)
  units_after    INTEGER                       -- usage.metered_units reported after the call
);

-- Documents received (one row per document; files saved to data/pbc/<dataset>/<document_id>.<ext>)
CREATE TABLE IF NOT EXISTS documents (
  document_id    VARCHAR PRIMARY KEY,
  transaction_id VARCHAR NOT NULL,
  dataset        VARCHAR NOT NULL,
  filename       VARCHAR,
  content_type   VARCHAR,
  sha256         VARCHAR,
  local_path     VARCHAR,
  text           VARCHAR,                      -- extracted text (pdfplumber / html2text / OCR for images)
  facts_json     JSON,                         -- LLM-extracted facts: who requested/approved/received/owns, dates, amounts
  downloaded_at  TIMESTAMP
);

-- Accusations as sent to the API (mirror of POST /api/{dataset}/accuse)
CREATE TABLE IF NOT EXISTS accusations (
  accusation_id  VARCHAR,                      -- returned by the API (Final: needed to withdraw)
  dataset        VARCHAR NOT NULL,
  case_id        VARCHAR,
  name           VARCHAR NOT NULL,
  employee_id    VARCHAR NOT NULL,
  transaction_ids JSON NOT NULL,               -- 1..100 entry numbers
  document_ids   JSON NOT NULL,                -- 1..20 document ids received from PBC
  reasoning      VARCHAR NOT NULL,             -- 50..4000 chars, may cite records-zip paths
  sent_at        TIMESTAMP DEFAULT current_timestamp,
  correct        BOOLEAN,                      -- Practice only (instant feedback)
  withdrawn      BOOLEAN DEFAULT false
);

-- Evidence chain for one case: ledger lines + signals + documents (what the case screen shows)
CREATE OR REPLACE VIEW case_evidence AS
SELECT c.case_id, es.entry_id, es.posting_date, es.source, es.memo, es.amount, es.score AS entry_score,
       es.entry_rules, es.counterparty_rules, es.harmless_hint,
       d.document_id, d.filename, d.content_type, d.facts_json
FROM cases c
JOIN pbc_candidates pc ON pc.lead = c.lead AND pc.lead_type = c.lead_type
JOIN entry_scores es ON es.entry_id = pc.entry_id
LEFT JOIN documents d ON d.transaction_id = es.entry_id;

-- Budget overview
CREATE OR REPLACE VIEW pbc_budget AS
SELECT dataset, count(*) AS ids_requested, max(units_after) AS metered_units,
       count(DISTINCT case_id) AS cases_with_requests
FROM pbc_log GROUP BY dataset;
