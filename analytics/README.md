# Cortea Hackathon – Audit Clue ("Who Cooked the Books?")

Analytics pipeline for the Cortea track (data stays out of git; `fetch_data.sh` pulls it from the API). Full handover (architecture, rules, scoring, workflow, demo, Sunday runbook):
**Claude Doc "Audit Clue – Technical handover"** (link shared by Lucas).

Everything up to `pbc_candidates` is **free** (no PBC units). Only `pbc_client.py request` spends units.

## Folder

| Path | What |
| --- | --- |
| `fetch_data.sh` | Downloads ledger + records for `practice` or `final` into `data/<dataset>/` (free, no token) |
| `load_db.py` | Loads ledger + records CSVs into DuckDB (handles the metadata header block in each records CSV) |
| `run_pipeline.py` | **One command** for everything below |
| `sql/00_views.sql` | Parsed helper views: people + roles/limits, AP invoices, payments, invoice↔payment match, sales, shipments, receipts, expenses, payroll, manual journals, journal wires |
| `sql/10_rules.sql` | Rules R01–R18 plus R02b (fuzzy duplicates), R10e (pay outlier), R12c (rep credits after year end) → `signals_rules` |
| `sql/20_anomalies.sql` | Pattern-free checks A01–A07 → `signals_anomalies`, `signals` |
| `sql/30_scoring.sql` | `rule_catalog` (weights + rule cards), `signals_scored`, `entry_scores`, `person_scores` (processors and approvers halved, `control_breach_only` flag), `counterparty_scores`, `pbc_candidates`, **`hypotheses`** (fraud type × target, best entry to request) |
| `sql/40_cases.sql` | Work tables: `cases`, `case_events` (append-only), `pbc_log`, `documents`, `accusations`; views `case_evidence`, `pbc_budget` |
| `case_memo.py` | Drafts a markdown case file per lead (signals, innocent explanations, suggested PBC requests, attribution checklist) |
| `pbc_client.py` | API client: cached PBC requests (1 ID per call, idempotency key, budget guard, 55 req/min throttle incl. downloads), downloads only decisive doc types, runs fact extraction, accuse/withdraw. API behaviour verified live on Practice |
| `extract_facts.py` | Parses decisive documents (payee setup, account holder, personnel file, change histories, registry, timesheet, correspondence, claims) and writes `hard_links` |
| `check_format.py` | Sunday first step: does the Final ledger parse? Coverage per source |
| `LESSONS.md` | What Practice taught us: decisive documents, decoys, methodology, budget rule |
| `tests/` | Offline tests (pytest): extraction on real Practice document texts, client with mocked HTTP |

## Run

```bash
pip install -r requirements.txt
./fetch_data.sh practice
python run_pipeline.py --ledger data/practice/ledger.csv.gz --records data/practice/records --db data/practice.duckdb
python case_memo.py --db data/practice.duckdb --top 10 --out out/memos
```

Re-running is safe: views and score tables are rebuilt; `cases`, `case_events`, `pbc_log`, `documents`,
`accusations` keep their rows. Full run on Practice: ~2 s; on a synthetic 1.08M-line ledger: 19 s.

After document requests: `python extract_facts.py --db data/practice.duckdb` (runs automatically inside `pbc_client.py`).
Tests: `python -m pytest -q tests`.

## Key tables

```sql
SELECT * FROM hypotheses WHERE NOT control_breach_only LIMIT 30;   -- what to request next (best_entry)
SELECT * FROM hard_links WHERE strength = 'hard';                    -- evidence that can carry an accusation
SELECT * FROM person_scores LIMIT 20;        -- score halved for processor roles (AP/AR/GL/payroll/stores)
SELECT * FROM counterparty_scores LIMIT 20;  -- billing schemes surface here (requester is only in the documents)
SELECT * FROM pbc_candidates WHERE lead = 'p-00197';   -- max 3 entries per lead, one per hypothesis
SELECT * FROM signals_scored WHERE person_id = 'p-00197';
SELECT * FROM rule_catalog;                  -- tune weights here, then re-run 30_scoring.sql
```

## PBC / API rules that shape the design

- 1 unit per transaction ID per request, charged again on repeats → always check `pbc_log` first.
- Same `Idempotency-Key` + same body = free replay → key is `<dataset>:<transaction_id>`.
- Response lists documents but not which ID they belong to; >50 docs = `too_broad` → **one ID per request**.
- 60 requests/min, 4 concurrent; 429 has `Retry-After`; 503 is safe to retry with the same key.
- Accuse: name + employee_id (or person ID `p-…`), 1–100 entry IDs, 1–20 document IDs **received from PBC**, reasoning 50–4000 chars (may cite records-zip paths). Final: no feedback until after the event; wrong accusations count.

## Final (Sunday 09:00–14:00)

```bash
curl -fsS -OJ https://audit-clue.exe.xyz/api/final/downloads/ledger
curl -fsS -OJ https://audit-clue.exe.xyz/api/final/downloads/records
python run_pipeline.py --ledger ledger.csv.gz --records final_records/ --db data/final.duckdb
```

If memo formats differ in the Final ledger, adapt only `sql/00_views.sql` (the parsing layer); rules build on it.
~1M lines: DuckDB handles it, but check `30_scoring.sql` runtime first thing.
