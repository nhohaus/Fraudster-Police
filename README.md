# Fraudster Police

An AI investigation tool for the **Audit Clue** challenge (Cortea track, Big Berlin Hack): follow the money,
find who cooked the books, and prove it from the records. Challenge notes are in [CHALLENGE.md](CHALLENGE.md).
**Not a developer? Start with [GUIDE.md](GUIDE.md).**

**Stack:** ClickHouse (ledger analytics) · Gemini (document understanding + reasoning) ·
Gradium (voice Q&A over a case) · Aikido (security scanning) · FastAPI · React/Vite · mise.

## Quick start

```bash
brew install mise          # once; then activate mise in your shell (see mise docs)
mise trust && mise install # Python 3.12, Node 22, uv
cp .env.example .env       # paste the team token + CLICKHOUSE_PASSWORD (team 1Password)
mise exec -- gcloud auth login && mise exec -- gcloud auth application-default login  # Gemini via Vertex
mise run setup             # Python + npm deps, starts ClickHouse in Docker
mise run download          # free ledger + records zip for practice
mise run load              # load them into ClickHouse
mise run pipeline          # parsing, rules R01-R18, checks A01-A07, scores, hypotheses, PBC picks (free, ~25 s)
mise run dev               # API on :8000, UI on http://localhost:5173
```

For the Final: `DATASET=final mise run download && DATASET=final mise run load && DATASET=final mise run pipeline`, then
`DATASET=final mise run check-format` (does every ledger source still parse? fix `sql/00_views.sql` below 95 %),
and set `DATASET=final` in `.env`.

## Tasks

| Task | What it does |
| --- | --- |
| `mise run dev` | Backend (hot reload) + frontend dev server |
| `mise run serve` | Production-style: builds the UI, backend serves everything on :8000 |
| `mise run test` / `mise run lint` | Backend tests / ruff |
| `mise run check-format` | Parsing coverage per ledger source + records loaded (run first on the Final) |
| `mise run hard-links` | Rule-based hard links from every document we hold (free, no AI; `-- --refresh` to redo) |
| `mise run eval` | Scorecard: where known practice culprits / innocents rank (evaluation only) |
| `mise run usage` | Our metered units (free call) |

`mise tasks` lists everything.

## Spending units: read this first

Every transaction ID we request costs **1 metered unit, every time**, and the Final is scored on units.
**Only ever request documents through `fraudster.pbc_client`** (or the UI button, which uses it). It:

- caches every response in `cache/<dataset>/pbc/` and **commits it to git**, so pull before requesting and
  push after, and nobody on the team pays for the same ID twice;
- requests one ID per call, which keeps the entry → document link (batch responses don't say which document
  belongs to which ID, and batching saves no units);
- uses a deterministic `Idempotency-Key`, so retries and teammate replays are free;
- respects 60 req/min and 4 concurrent, and stops at a hard budget (`UNIT_BUDGET_FINAL`, default 400).

```bash
uv run --project backend python -m fraudster.pbc_client GJ-2025-0008743 --dry-run   # what would it cost?
uv run --project backend python -m fraudster.pbc_client GJ-2025-0008743 --download  # spend + fetch files
```

## Runs (compare strategies)

A run is our own bookkeeping on top of the organisers' counter, which never resets (`backend/src/fraudster/runs.py`):
a run only sees documents requested in it; each distinct entry it requests counts as 1 *run unit* even when
served from our shared cache, so strategies compare as if starting empty; real units are spent only on the
team's first request for an entry. Runs store the rule weights and code version they started with. Use the
**Runs** tab, or `--run <run_id>` on `fraudster.pbc_client`. Tables: `runs`, `run_requests`, `run_accusations`.

## Automated investigation

`backend/src/fraudster/autorun.py` runs a whole investigation for a run in a background thread: plan hypotheses
(person + counterparty leads, best entry each) -> 4 leads in parallel: request (cache first), `evidence.extract`
(Gemini facts per entry, cached in `doc_facts`), `investigator.assess`, one more entry if needed (max 2 per lead,
within the run budget) -> conclude per responsible person into `run_cases` (suggested / review / dismissed).
Progress in `run_jobs`. It never accuses: `accusations.send` needs a person's confirmation in the UI.
API: `POST /api/runs/{id}/investigate`, `GET /api/runs/{id}/investigation`. Score a finished run against the known
practice answers with `mise run eval -- --run <run_id>` (evaluation only). Cloud Run is deployed with
`--no-cpu-throttling` so the background thread keeps its CPU.

## Hypotheses and hard links (lessons from practice)

Practice taught us (see [analytics/LESSONS.md](analytics/LESSONS.md)): every proven culprit was tied to the money by a
**document**, never by ledger signals alone; approvers collect signals by volume; the most extreme case of a pattern
is often a planted decoy. The backend now builds on that:

- `hypotheses` (built in `sql/30_scoring.sql`, `GET /api/hypotheses`): scheme × target (person, counterparty or rule)
  with the single best entry to request. Budget rule: at most 2 units per hypothesis.
- `person_scores.control_breach_only` (also on `/api/leads`): the person broke a control (self-approval, over-limit
  or undelegated approval) but no rule ties money to them. Never accuse on that alone.
- `hard_links.py` → ClickHouse table `hard_links` (`GET /api/hard-links/{entry}`): rule-based parsers for the decisive
  document types (payee setup, account holder, personnel file household, change histories, registry, timesheet,
  claims vs receipts, staff warnings in correspondence). Free and deterministic; runs on documents we already hold and
  is attached to every `evidence.extract` result, so the investigator sees it.
- The investigator prompts follow the method: hard link or no accusation, bystanders until a document says otherwise,
  decoy check, ≤ 2 units per hypothesis. An assessment that recommends accusing a control-breach-only person without a
  hard link is held back (`request_more`). Known practice answers stay in `eval/` and never reach runtime code.
- Rules added from the analytics work: **R10g** pay far above the job title's median, **R12c** a sales rep whose
  December customers got several credit notes after year end.

`analytics/` is the original DuckDB package from pull request 1, kept for reference only. The app does not use it.

## Final runbook (Sunday 09:00–14:00)

No feedback in the Final and wrong accusations count against us: the app is our own quality control.
The Final's free data (Bnron Manufacturing, 1,077,766 ledger lines, 2,500 staff) is **already loaded** and the detection
tables are built (`fraudster_final`); `check_format` says "All good". See `HANDOVER-FINAL.md` for the state on Sunday morning.

| When | Step | Watch for |
|---|---|---|
| Done | Download, load, pipeline, format check for `final` | re-run only if the organisers re-release the files |
| Done (or 09:00) | `DATASET=final FINAL_FREEZE_AT=13:00 mise run deploy` (then no more deploys while an investigation runs: a deploy interrupts it) | the header shows the Final company; practice stays reachable with `?dataset=practice` |
| 09:05 | **Canary**: new run, Start investigation with *people to find* 20 and `max_leads` 20 (first real units) | hard links appear on case pages ("Hard link …"); `mise run hard-links -- --check` with `DATASET=final` says ok. None → the Final's documents parse differently: stop and fix `hard_links.py` first |
| 09:20 → 13:00 | Full investigations: new run each time, *people to find* 20, *only new people and leads* on | Investigation page: found people, "Needs more documents", "Document requests waiting"; job events for "failed" / "unit cap reached" / "stalled" |
| Continuously | Review suggested cases: open the documents behind *acted* and *money tied to them* (inline viewer), read For-and-against, ask the case chat; a teammate signs off, a **different** teammate sends (enforced) | only "Passes the gate" cases without a typed override; the draft cites the whole scheme's entries |
| 13:00 | Freeze: start no new investigations | — |
| 13:30 | Freeze sends; review the Accusation register (Sync) | conflicts, alternatives, weakened evidence → **Withdraw** doubtful ones (Final only) |
| 13:50 | Done | — |

Stop rule: two jobs in a row with no new suggestion, or the unit cap (`UNIT_BUDGET_FINAL`, default 1000; raising it needs a redeploy).
Practice reference: 5 of 6 people found by a fresh run with 160 run units (22 real, the rest cached); a first run pays for all of them.

What the practice organisers' results taught us (their own words per culprit, `GET /api/practice/team`):
a manager had invoices entered twice and changed the supplier's bank details; HR created two payroll records nobody hired;
two general ledger accountants wired money to a payee tied to them (self-approved, or approved under another name);
a manager claimed more than his receipts, mostly just under the second-approval limit. In every case the clerk who
processed it "is not to blame". About 35 practice test accusations of people with only a control breach, an override,
a late declaration, a name match or money received were all wrong: keep the gate (documented act + money tied to them).

## Layout

```
backend/src/fraudster/   config, download, load (ClickHouse), pipeline + sql/ (detection), leads (case API),
                         pbc_client (metered), llm (Gemini), app (FastAPI)
backend/tests/
analytics/               reference only: DuckDB version of the analysis + LESSONS.md (not used by the app)
frontend/                React + Vite UI (proxies /api to :8000 in dev)
data/<dataset>/          free downloads (git-ignored, `mise run download`)
cache/<dataset>/pbc/     metered responses (committed!)
```

## Running for the demo / deploying

**Hosted (team + judges):** https://fraudster-police-1050753897745.europe-west4.run.app
(user `auditor`, password = `APP_PASSWORD` from the team 1Password). Runs on Cloud Run in the hackathon GCP
project `berlinhack26ber-4013`, with ClickHouse Cloud "Fraud Police" (europe-west4) and Gemini via Vertex AI.
Redeploy any time with `mise run deploy` (≈4 min). One-time setup was `mise run gcp:setup` (re-run it after
changing a secret in `.env`). Check Gemini from the hosted app at `/api/health/llm`.


The demo runs on one laptop: `mise run serve` (or everything in Docker:
`docker compose --profile app up -d --build`, then open http://localhost:8000).
To share a hosted instance, the same image runs on any container host (Fly.io, Cloud Run, a VM) with
`CLICKHOUSE_URL` pointing at ClickHouse Cloud and `.env` values set as secrets. Never bake the token into the image.
