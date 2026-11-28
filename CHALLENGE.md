# Audit Clue: Who Cooked the Books? (Cortea, Tech: Europe hackathon)

Source: https://audit-clue.exe.xyz (tabs: Brief, Join, Datasets, Docs, Your team, API)

## Goal
Build an interactive AI investigation tool an auditor can use: connect company records,
inspect evidence, and tell knowing involvement apart from an innocent employee just doing
their job. Name the people responsible and cite the ledger entries and documents that tie them to it.

## Stages
- **Practice (Saturday):** Anron Manufacturing, Inc., FY2025. **6 people**, not all acting together.
  Accusations get instant `correct: true/false`. Doesn't count, but wrong accusations are counted.
- **Final (Sunday 09:00 to 14:00):** much larger company (~1M ledger lines), **20 people**. Same API.
  Results come only after the event. Wrong accusations count against you. **Metered units matter, so fewer is better.**
- **Live demo (Sunday afternoon):** run the tool live and walk the judges from conclusion back to records.

## Judging
1. Did it find who? (correct people + supporting entries and docs; unsupported accusations hurt)
2. Efficiency: fewer metered units on Final (re-requesting the same ID is charged again)
3. Is it a usable auditor tool? Traceable from conclusion to source, clear, with an original idea.

## Data
- Free, no token: `ledger` (CSV.gz, every journal line) and `records` (zip of company-wide records + `index.csv`).
  `curl -fsS -OJ https://audit-clue.exe.xyz/api/{dataset}/downloads/{ledger|records}`
- Metered: `POST /api/{dataset}/pbc {"transaction_ids": [...]}` returns the documents behind ledger entries
  (the entry's own paperwork plus records of the people/companies involved). **1 unit per ID, every time.**
- Practice ledger: 107,930 lines, 45,165 entries, sources Sales/Payroll/AP/Cash Disb/Cash Rcpt/Inventory/
  Expense Claims/General/Bank/Property/Treasury. Columns: Entry number, Line, Line ID, Parent line ID,
  Posting date, Source, Document number, Memo, Account, Debit, Credit, Preparer, Approver, Status,
  Company, Company code, Preparer ID, Approver ID.
- Records zip: staff directory (~354), supplier list (~254), customer list (~670), authority matrix,
  delegations, disclosures (outside interests), access rights, policies (DOA/EXP/PAY/PROC/REV),
  board/management minutes, loans + covenant certificates, leases, property, insurance, tax, item master.

## API (Bearer token, one per team, valid 48h from signup)
- `POST /api/{ds}/pbc`: max 100 IDs/request, max 50 docs/response (422 `too_broad`; 3 IDs always fit, 10 often don't).
  Unknown ID: 422 `UNKNOWN_TRANSACTION`.
- `GET /api/{ds}/documents/{id}` (via `download_path`): PDF / image / HTML / CSV; `X-Content-SHA256` header.
- `POST /api/{ds}/accuse`: `{name, employee_id, transaction_ids[1..100], document_ids[1..20], reasoning(50..4000 chars)}`.
  Docs must be ones we received. Records-zip files are cited by path inside `reasoning`.
  Practice: correct when the person is responsible AND at least one cited entry is part of what they did.
- `GET /api/final/accuse` lists ours; `DELETE /api/final/accuse/{id}` withdraws.
- `GET /api/{ds}/usage`: `metered_units`.
- Limits: 60 req/min per team (both datasets, rejected ones too), 4 concurrent. 429 has Retry-After; 503 is retryable.
- **Always send `Idempotency-Key`** so retries are free.
- Full spec: `data/openapi.json`.

## Fraud patterns (Docs tab)
Worked example: an employee secretly owns a supplier (registry names them as owner, undeclared interest,
self-accepted goods with no stores log entry, fast payment pushed). **Trap:** the AP clerk whose name is
on the ledger lines just did their job. **Innocent look-alike:** an interest that *was* declared.

Other patterns: duplicate payments (maybe to a different account); inflated or duplicate expense claims;
ghost vendors (no address, bank = employee); ghost employees (no manager/time records, shared bank);
split POs under approval thresholds; price drift for one supplier with the same approver; revenue cut-off
(booked before year-end, reversed after); stock/asset write-offs with thin paperwork; phantom stock counts;
capitalised opex; round-tripped sales (customer funded by the company). Some schemes are about hitting
targets, not taking money. Honest mistakes (voided duplicates, late invoices, typos) were caught and reversed.

## Rules
Not a hacking challenge: use the documented API only, don't probe the service.
