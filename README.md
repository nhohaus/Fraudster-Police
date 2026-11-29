# Fraudster Police

**An AI investigation desk for auditors.** Built at Big Berlin Hack for the Cortea track
*"Audit Clue: Who Cooked the Books?"* ([challenge notes](CHALLENGE.md)).

Give it a company's ledger and records. It finds the suspicious money, asks for only the few documents that can
settle each suspicion, holds a small trial for every case (prosecution, defence, judge), and hands the auditor a
short list of people to accuse, each with the ledger entries and documents that prove it.
**A person always decides and sends the accusation. The tool never does.**

- Not a developer? Read the [team guide](GUIDE.md).
- Demo walk-through: [docs/DEMO.md](docs/DEMO.md).
- Technical documentation for the jury (architecture, every API, framework and tool, our own endpoints, configuration):
  [docs/TECHNICAL.md](docs/TECHNICAL.md).
- Security and Aikido status: [SECURITY.md](SECURITY.md).

## The problem

A company with a million ledger lines hides a handful of people who cooked the books. Every supporting document
costs a metered unit, wrong accusations count against you, and the clerk whose name is on the entry is usually
innocent. So the job is: find the right people, prove it from the records, and spend as little as possible.

## Our approach in four ideas

1. **Documents convict, the ledger only points.** Ledger patterns tell us where to look. Nobody is suggested until a
   document shows the person acted *and* ties the money to them. This is what keeps innocent clerks and approvers out.
2. **A trial for every case.** Prosecution, defence and judge are separate Gemini calls. The defence has to be beaten
   before a name reaches the auditor, which filters out planted decoys.
3. **One or two units per suspicion.** The tool picks the single entry most likely to settle a lead, reads it with
   rules first (free, exact) and AI second, and never pays for the same entry twice.
4. **The auditor stays in charge.** Every conclusion links back to its entries and documents, the case can be
   questioned by chat or voice, and two different people are needed to send an accusation.

Built with **Google Gemini**, **ClickHouse Cloud**, **Gradium**, **Aikido** and **Google Cloud Run**
([details below](#partner-technologies)).

## How it works

```
 free ledger + records ──► ClickHouse ──► detection rules ──► leads (who / what to look at first)
                                                                   │
                     organisers' metered documents  ◄── request 1–2 entries per lead (cached, never paid twice)
                                  │
                 rule-based reader + Gemini read each document
                                  │
        trial per case: prosecution ─ defence ─ judge (Gemini)  ──►  suggested / needs judgement / dismissed
                                  │
          auditor reviews the case page, asks the case chat (text or voice), signs off
                                  │
                a second teammate sends the accusation (the app enforces two people)
```

1. **Sweep for free.** The whole ledger and the company records go into ClickHouse. About 30 rules written in SQL
   (duplicate payments, ghost employees, payees tied to staff, expense claims under the approval limit, period-end
   sales, costs booked as assets…) rank people and counterparties. A high score means "look here first", never "guilty".
2. **Spend carefully.** For each lead the tool requests the one entry most likely to settle it (a second only if
   needed). Every response is cached and shared, so the team never pays for the same entry twice.
3. **Read the documents twice.** A rule-based reader pulls the hard facts with no AI (whose bank account, who owns the
   supplier, who changed the record). Gemini reads the same documents for everything else, including PDFs and photos.
4. **Hold a trial.** One Gemini call argues the person is responsible, one argues they are not, a judge decides.
   A case is only suggested when documents show the person **acted** and the **money is tied to them**.
   A broken control, a matching name or money received is not enough.
5. **A person decides.** The case page walks from the conclusion back to every entry and document. The auditor can
   question the case in a chat (typed or spoken), then one teammate signs off and a different one sends.

## Partner technologies

| Partner | What we use it for | Where in the code |
| --- | --- | --- |
| **Google Gemini** (Vertex AI) | Reads documents (PDF, HTML, images), assesses each lead, argues and judges the trial, answers the case chat with tool calls into our data | [`llm.py`](backend/src/fraudster/llm.py), [`evidence.py`](backend/src/fraudster/evidence.py), [`investigator.py`](backend/src/fraudster/investigator.py), [`trial.py`](backend/src/fraudster/trial.py), [`chat.py`](backend/src/fraudster/chat.py) |
| **ClickHouse Cloud** | Holds the ledger (over a million lines in the Final) and runs all detection as SQL in seconds; also stores runs, cases, the shared document cache and the chat threads | [`db.py`](backend/src/fraudster/db.py), [`load.py`](backend/src/fraudster/load.py), [`pipeline.py`](backend/src/fraudster/pipeline.py), [`sql/`](backend/src/fraudster/sql) |
| **Gradium** | Voice for the case chat: ask a question by speaking, have the answer read out, hands-free while reading documents | [`voice.py`](backend/src/fraudster/voice.py), [`VoiceButtons.tsx`](frontend/src/VoiceButtons.tsx) |
| **Aikido** | Security scanning of the repo; the findings were fixed and are covered by regression tests | [SECURITY.md](SECURITY.md), [`test_security.py`](backend/tests/test_security.py) |
| **Google Cloud Run** | Hosts the app (one container: API + built UI), secrets in Secret Manager | [`Dockerfile`](Dockerfile), [`deploy/`](deploy) |

## Built with

- **Backend:** Python 3.12, FastAPI, Uvicorn, Pydantic, httpx, clickhouse-connect, google-genai, pypdf
- **Frontend:** React 19, TypeScript, Vite, pdfjs-dist
- **Data and AI:** ClickHouse Cloud, Google Gemini on Vertex AI, Gradium (voice)
- **External API:** the organisers' Audit Clue API (ledger, records, metered documents, accusations)
- **Hosting and tooling:** Google Cloud Run, Secret Manager, Docker, mise, uv, npm, GitHub Actions, ruff, pytest, Aikido

What each one does and where it sits in the code is in [docs/TECHNICAL.md](docs/TECHNICAL.md).

## Results

- **Practice (Anron Manufacturing, 6 culprits):** all 6 found. A fresh automatic run re-finds the documented
  cases with no wrong suggestion.
- **Final (Bnron Manufacturing, about 1.08 million ledger lines, 2,500 staff, 20 culprits):** investigated live on
  Sunday with the hosted app; the organisers publish the results after the event.
- What practice taught us is written down in [analytics/LESSONS.md](analytics/LESSONS.md): every real culprit was tied
  to the money by a **document**, never by ledger signals alone.

## Try it

The hosted app runs on Cloud Run and is password-protected because it can spend the team's metered units.
Judges: ask the team for the link and password.

To run it yourself:

```bash
brew install mise          # once; then activate mise in your shell (see mise docs)
mise trust && mise install # Python 3.12, Node 22, uv
cp .env.example .env       # fill in the challenge token and ClickHouse password
mise exec -- gcloud auth login && mise exec -- gcloud auth application-default login  # Gemini via Vertex
mise run setup             # Python + npm deps, starts ClickHouse in Docker
mise run download          # free ledger + records zip for practice
mise run load              # load them into ClickHouse
mise run pipeline          # detection rules, scores, hypotheses (free, about 25 s)
mise run dev               # API on :8000, UI on http://localhost:5173
```

Voice is optional: put a Gradium key in `.env` as `GRADIUM_API_KEY`. Without it the microphone and speaker
buttons stay hidden and everything else works.

---

# For developers

## Tasks

| Task | What it does |
| --- | --- |
| `mise run dev` | Backend (hot reload) + frontend dev server |
| `mise run serve` | Production-style: builds the UI, backend serves everything on :8000 |
| `mise run test` / `mise run lint` | Backend tests / ruff |
| `mise run check-format` | Parsing coverage per ledger source + records loaded (run first on a new dataset) |
| `mise run hard-links` | Rule-based hard links from every document we hold (free, no AI; `-- --refresh` to redo) |
| `mise run eval` | Scorecard: where known practice culprits / innocents rank (evaluation only) |
| `mise run usage` | Our metered units (free call) |
| `mise run deploy` | Build and deploy to Cloud Run (interrupts a running investigation) |

`mise tasks` lists everything. For another dataset prefix the task: `DATASET=final mise run download`.

## Layout

```
backend/src/fraudster/   config, download, load (ClickHouse), pipeline + sql/ (detection), leads (case API),
                         pbc_client (metered documents), hard_links (rule-based reader), evidence + investigator +
                         trial (Gemini), autorun (investigation loop), casefile, accusations, runs, chat, voice (Gradium),
                         app (FastAPI)
backend/tests/
frontend/                React + Vite UI (proxies /api to :8000 in dev)
eval/                    evaluation scripts and known practice answers (never read by runtime code)
analytics/               reference only: the first DuckDB version of the analysis + LESSONS.md
data/<dataset>/          free downloads (git-ignored, `mise run download`)
cache/<dataset>/pbc/     metered responses (committed, so nobody pays twice)
deploy/                  Cloud Run setup and deploy scripts
```

## Spending units: read this first

Every transaction ID we request costs **1 metered unit, every time**, and the Final is scored on units.
**Only ever request documents through `fraudster.pbc_client`** (or the UI button, which uses it). It:

- caches every response in `cache/<dataset>/pbc/` and **commits it to git**, so pull before requesting and
  push after, and nobody on the team pays for the same ID twice;
- requests one ID per call, which keeps the entry → document link (batch responses don't say which document
  belongs to which ID, and batching saves no units);
- uses a deterministic `Idempotency-Key`, so retries and teammate replays are free;
- respects 60 req/min and 4 concurrent, and stops at a hard budget (`UNIT_BUDGET_FINAL`).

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
(person + counterparty leads, best entry each) -> several leads in parallel: request (cache first), `evidence.extract`
(Gemini facts per entry, cached in `doc_facts`), `investigator.assess`, one more entry if needed (max 2 per lead,
within the run budget) -> trial (`trial.py`) -> conclude per responsible person into `run_cases`
(suggested / review / dismissed). Progress in `run_jobs`. It never accuses: `accusations.send` needs a person's
confirmation in the UI. API: `POST /api/runs/{id}/investigate`, `GET /api/runs/{id}/investigation`. Score a finished
run against the known practice answers with `mise run eval -- --run <run_id>` (evaluation only). Cloud Run is deployed
with `--no-cpu-throttling` so the background thread keeps its CPU.

## Hypotheses and hard links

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

## Voice (Gradium)

`backend/src/fraudster/voice.py` is a thin proxy so the Gradium key never reaches the browser:
`GET /api/voice/status`, `POST /api/voice/transcribe` (recorded question → text) and `POST /api/voice/speak`
(answer text → audio). The chat panel shows a microphone and a "read aloud" button only when a key is configured.
Speech only ever becomes a normal chat question: it cannot request documents or send anything.

## Deploying

Cloud Run in a Google Cloud project, ClickHouse Cloud for the data, Gemini via Vertex AI.
One-time: `mise run gcp:setup` (creates the secrets from `.env`; re-run after changing one). Then `mise run deploy`
(about 4 minutes). Check Gemini from the hosted app at `/api/health/llm`.

On one laptop: `mise run serve`, or everything in Docker with `docker compose --profile app up -d --build`
and open http://localhost:8000. Never bake the token into the image.

The hour-by-hour plan we used for the Final is in [HANDOVER-FINAL.md](HANDOVER-FINAL.md); security notes are in
[SECURITY.md](SECURITY.md).
