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

## Accepted risk

- **Cloud Run uses the default Compute service account.** Hackathon accounts cannot edit project-level IAM, so we cannot
  give a dedicated service account the Vertex AI role. The default account already has it; we grant it read access to
  our secrets only. With project IAM rights we would switch to `fraudster-run` with `roles/aiplatform.user`.
- **Multi-instance budget race:** the budget reservation is per process. Cloud Run runs at most 2 instances; the shared
  ClickHouse spend log and the challenge API's own usage counter remain the source of truth.
