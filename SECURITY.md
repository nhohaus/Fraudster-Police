# Security

Scanned continuously with [Aikido](https://app.aikido.dev). Summary of what protects the app and our team token:

- **Access:** the hosted app requires Basic auth (`APP_PASSWORD`, HTTPS via Cloud Run). On Cloud Run a missing
  password fails closed (503), never open.
- **CSRF:** every state-changing or costly request (POST/DELETE, Gemini check) must carry `X-Fraudster-Request: 1`,
  which cross-site pages cannot set. The UI sends it from `frontend/src/api.ts`, which only calls relative `/api/` paths.
- **Evidence files** (HTML/PDF/CSV from the challenge API and the records zip) are served with a CSP `sandbox` and
  `nosniff`, so a document cannot run script on our origin.
- **Input validation:** transaction IDs and document IDs must match the challenge formats before they touch file
  paths or API URLs; downloaded filenames are reduced to a bare name inside the cache directory.
- **Spend safety:** the unit budget is checked and reserved under a lock, so parallel requests cannot overspend.
  Request size is capped at 100 IDs (the API maximum) and list endpoints cap their `limit`.
- **Secrets** live in Secret Manager (Cloud Run) and a git-ignored `.env` (local). Nothing secret is baked into the image.
- **Voice (Gradium):** the browser talks only to our backend, which holds the key; recordings are size-capped, upstream
  error text is never passed on, and speech only becomes a typed chat question (it cannot spend units or send anything).
- **Supply chain / runtime:** CI actions are pinned to commit SHAs without persisted credentials; the container runs as
  an unprivileged user; local ClickHouse and the app bind to `127.0.0.1` only.

## Aikido status (rescanned Sunday 29 November, 13:30)

A fresh scan closed five earlier findings (pinned CI actions, non-root container, no persisted git credentials, among others).
What the dashboard still lists, and where it stands:

- **Fixed in code, waiting for an Aikido "Retest":** every AI-scan finding still listed was last detected before the
  fixes went in, and the regular scan does not re-run them. Checked one by one against the code: authentication with an
  empty `APP_PASSWORD` (fails closed on Cloud Run), HTML evidence as XSS (sandboxed), CSRF on pipeline rebuilds and the
  Gemini check (custom header), unbounded batches and result sizes (capped), cache path traversal (IDs validated),
  passwordless local ClickHouse and plain-HTTP serve mode (both bound to `127.0.0.1`), unpinned CI actions (pinned),
  memo text hiding entries from rules (closed), parallel requests overspending the budget (reserved under a lock).
  The shared service account and the cross-instance budget race are the accepted risks below.
- **`pdfjs-dist` (high, new in this scan):** upgraded from 4.10.38 to the patched 6.3.289.
- **File read findings (medium):** `pbc_client.py` writes its own spend log at a configured path, and `app.py` serves
  evidence files only for validated IDs from the cache directory, in a sandbox. We consider both false positives.
- **`assert` used as a check (low):** fixed; the reference client in `analytics/` now raises errors.

## Accepted risk

- **Cloud Run uses the default Compute service account.** Hackathon accounts cannot edit project-level IAM, so we cannot
  give a dedicated service account the Vertex AI role. The default account already has it; we grant it read access to
  our secrets only. With project IAM rights we would switch to `fraudster-run` with `roles/aiplatform.user`.
- **Multi-instance budget race:** the budget reservation is per process. Cloud Run runs at most 2 instances; the shared
  ClickHouse spend log and the challenge API's own usage counter remain the source of truth.
