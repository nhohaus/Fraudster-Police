# Technical documentation

For the jury: how Fraudster Police is built, what it depends on, and where to look in the code.
The plain-language overview is in the [README](../README.md).

## 1. Architecture

```
Browser (React + Vite, TypeScript)
   │  same-origin /api calls, custom CSRF header, Basic auth
   ▼
FastAPI backend (Python 3.12, one container on Google Cloud Run)
   ├── ClickHouse Cloud ........ ledger, records, detection tables, runs, cases, chat threads, document cache
   ├── Audit Clue API .......... free downloads, metered documents (PBC), accusations, usage
   ├── Gemini on Vertex AI ..... document reading, lead assessment, trial, case chat with tools
   └── Gradium ................. speech to text and text to speech for the case chat
```

One container serves both the API and the built UI. All state lives in ClickHouse, so the container is stateless and
a redeploy loses nothing except an investigation that is running at that moment.

## 2. Data flow, step by step

| Step | What happens | Code |
| --- | --- | --- |
| Download | Free ledger (CSV.gz) and records zip from the Audit Clue API | [`download.py`](../backend/src/fraudster/download.py) |
| Load | Ledger lines and company records into ClickHouse tables | [`load.py`](../backend/src/fraudster/load.py), [`records.py`](../backend/src/fraudster/records.py) |
| Detect | SQL views parse each ledger source; rules R01… and checks A01… flag entries; scores and hypotheses rank people and counterparties | [`pipeline.py`](../backend/src/fraudster/pipeline.py), [`sql/`](../backend/src/fraudster/sql) (`00_views`, `10_rules`, `20_anomalies`, `30_scoring`) |
| Plan | Each hypothesis (scheme × target) gets the single best entry to request; at most 2 units per hypothesis | [`sql/30_scoring.sql`](../backend/src/fraudster/sql/30_scoring.sql), [`leads.py`](../backend/src/fraudster/leads.py), [`autorun.py`](../backend/src/fraudster/autorun.py) |
| Target test | For schemes where nobody takes money: was a bonus, budget or covenant target only met thanks to period-end sales at risk? | [`targets.py`](../backend/src/fraudster/targets.py) |
| Request | One entry per call, cached on disk and in ClickHouse, deterministic `Idempotency-Key`, hard unit budget under a lock | [`pbc_client.py`](../backend/src/fraudster/pbc_client.py), [`docrequests.py`](../backend/src/fraudster/docrequests.py) |
| Read (rules) | Deterministic parsers for the decisive document types: payee setup, account holder, personnel file, change history, registry extract, timesheet, claims vs receipts | [`hard_links.py`](../backend/src/fraudster/hard_links.py) |
| Read (AI) | Gemini extracts structured facts per entry from PDF, HTML, CSV and images; cached in `doc_facts` | [`evidence.py`](../backend/src/fraudster/evidence.py), [`llm.py`](../backend/src/fraudster/llm.py) |
| Assess | Gemini weighs the lead: accuse, request more, or dismiss. Without a hard link a control-breach-only person is held back | [`investigator.py`](../backend/src/fraudster/investigator.py) |
| Trial | Prosecution and defence argue (fast model), a judge decides (strong model). Fails closed: no verdict, no suggestion | [`trial.py`](../backend/src/fraudster/trial.py) |
| Conclude | One case per responsible person: suggested, review or dismissed, with the three questions answered | [`autorun.py`](../backend/src/fraudster/autorun.py), [`casefile.py`](../backend/src/fraudster/casefile.py) |
| Review | Gate re-checked on the server, sign-off bound to the exact draft, a different teammate sends | [`review.py`](../backend/src/fraudster/review.py), [`assist.py`](../backend/src/fraudster/assist.py) |
| Accuse | Only after a person confirms; idempotent; register synced with the organisers | [`accusations.py`](../backend/src/fraudster/accusations.py) |
| Ask | Case chat: Gemini with function calls into our own data; every cited ID is checked before it becomes clickable | [`chat.py`](../backend/src/fraudster/chat.py), [`voice.py`](../backend/src/fraudster/voice.py) |

Known practice answers live only in [`eval/`](../eval) and are never read by runtime code
(enforced by `backend/tests/test_eval_isolation.py`).

## 3. External APIs and services

| Service | Used for | How we call it |
| --- | --- | --- |
| **Audit Clue API** (challenge organisers) | `GET /downloads/{ledger,records}`, `POST /pbc` (metered), `GET /documents/{id}`, `POST/GET/DELETE /accuse`, `GET /usage` | `httpx`, Bearer token, 60 requests/min and 4 concurrent respected; spec in [`data/openapi.json`](../data/openapi.json) |
| **Google Gemini** on Vertex AI | Document understanding, structured extraction (JSON schema), reasoning, function calling | `google-genai` SDK; a strong model for judgement and a fast model for bulk reading (names in [`config.py`](../backend/src/fraudster/config.py)); own retry and timeout handling |
| **ClickHouse Cloud** | Analytics database and application store | `clickhouse-connect` over HTTPS; local development uses ClickHouse in Docker |
| **Gradium** | Speech to text (`POST /api/speech/asr`) and text to speech (`POST /api/speech/tts`) | `httpx`, key stays on the server |
| **Aikido** | Security scanning of code, dependencies, container and CI | Connected to the GitHub repository; status in [SECURITY.md](../SECURITY.md) |
| **Google Cloud Run** + Secret Manager + Cloud Build | Hosting, secrets, image build | [`deploy/`](../deploy), [`Dockerfile`](../Dockerfile) |

## 4. Frameworks, libraries and tools

| Area | What |
| --- | --- |
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic and pydantic-settings, httpx, clickhouse-connect, google-genai, pypdf |
| Frontend | React 19, TypeScript, Vite, pdfjs-dist (inline PDF viewer); no UI framework, plain CSS |
| Data | ClickHouse (SQL for all detection rules) |
| Tooling | mise (tool versions and tasks), uv (Python packages), npm, Docker and Docker Compose |
| Quality | pytest and respx (161 backend tests), ruff (lint), TypeScript compiler, GitHub Actions CI with actions pinned to commit hashes |
| Built with | Claude Code as coding assistant |

Exact versions: [`backend/pyproject.toml`](../backend/pyproject.toml), [`backend/uv.lock`](../backend/uv.lock),
[`frontend/package.json`](../frontend/package.json), [`mise.toml`](../mise.toml).

## 5. Our own HTTP API

All routes are under `/api`, need Basic auth on the hosted app, and every POST or DELETE needs the header
`X-Fraudster-Request: 1`. FastAPI serves an interactive reference at `/docs` when the app runs locally.
Most routes take `?dataset=practice|final`.

| Group | Routes | Purpose |
| --- | --- | --- |
| Health and usage | `GET /health`, `GET /health/llm`, `GET /usage` | Liveness, Gemini check, metered units |
| Ledger | `GET /ledger/search`, `/ledger/entry/{entry}`, `/ledger/latest`, `GET /entries`, `/facets` | Browse and filter the full ledger |
| Company | `GET /people`, `/records`, `/records/file/{path}`, `/company/policies` | Staff, records zip, policies |
| Detection | `GET /leads`, `/hypotheses`, `/rules`, `/case/person/{id}`, `/case/counterparty/{name}`, `POST /pipeline/run` | Ranked leads and why they were flagged |
| Documents | `POST /pbc`, `GET /documents/{id}`, `/documents/{id}/text`, `/facts/{entry}`, `/hard-links/{entry}` | Metered requests (confirmed spend only), sandboxed viewing, extracted facts |
| Runs | `GET/POST /runs`, `POST /runs/{id}/archive`, `GET /runs/{id}/requests`, `/coverage`, `/portfolio` | Compare strategies from an empty start |
| Investigation | `POST /runs/{id}/investigate`, `GET /runs/{id}/investigation`, `POST …/investigation/stop`, `GET …/cases/{case}`, `…/doc-requests`, `POST …/doc-requests/decide` | The automated loop and its cases |
| Review and accusation | `GET …/people/{id}/draft`, `POST …/accuse/check`, `POST …/signoff`, `POST …/accuse`, `GET /accusations/register`, `POST /accusations/sync`, `POST /accusations/{id}/withdraw` | Gate, four-eyes sign-off, send, withdraw |
| Chat and voice | `GET/POST /runs/{id}/chat`, `GET /voice/status`, `POST /voice/transcribe`, `POST /voice/speak` | Ask about a case, typed or spoken |

## 6. Configuration

All settings come from environment variables or `.env` (see [`.env.example`](../.env.example) and
[`config.py`](../backend/src/fraudster/config.py)):

| Variable | Meaning |
| --- | --- |
| `AUDIT_CLUE_TOKEN`, `AUDIT_CLUE_BASE` | Challenge API access |
| `DATASET` | `practice` or `final` |
| `CLICKHOUSE_URL`, `CLICKHOUSE_PASSWORD` | Database (local Docker needs no password) |
| `GEMINI_MODEL`, `GEMINI_FAST_MODEL`, `GEMINI_USE_VERTEX`, `GCP_PROJECT` | Gemini models and access |
| `GRADIUM_API_KEY` | Optional; switches voice on |
| `APP_PASSWORD` | Basic auth for the hosted app; on Cloud Run a missing password blocks the app |
| `UNIT_BUDGET_PRACTICE`, `UNIT_BUDGET_FINAL` | Hard cap on metered units |
| `TRIAL_ENABLED` | Prosecution/defence/judge step on or off |

## 7. Tests and CI

`mise run lint` and `mise run test` run ruff and the backend tests; `mise run build` type-checks and builds the UI.
GitHub Actions runs all three on every push ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)).
Tests need no database, no network and no keys: external calls are mocked.

## 8. Security

See [SECURITY.md](../SECURITY.md): access control, CSRF protection, sandboxed evidence files, input validation,
spend safety, secrets handling, and the current Aikido status.
