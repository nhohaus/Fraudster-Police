# Lessons from Practice (Anron, 28 Nov 2026)

Result on Practice: **2 of 6 found** with the tool (Callum E. Northwood, Lucas K. Fairmore), **2 wrong** (Leslie K. Dunman, Kofi D. Mercombe).
About 190 units were spent, most of them on a brute-force scan that we stopped. On Sunday that would have been a disaster.

## 1. What decided the correct cases

| Culprit | Scheme | Ledger signal that pointed there (free) | Document that proved it |
|---|---|---|---|
| Callum E. Northwood (department manager) | Supplier invoices re-entered under altered numbers; second payment to his partner's account | **R02b** fuzzy duplicate: same supplier + amount, different invoice no. (A-, R-, -1, swapped digits) | `entry_change_history`: he filed the supplier bank notice. `account_holder`: new account held by his partner (`personnel_file` household) |
| Lucas K. Fairmore (HR business partner) | Two ghost employees created by him, salaries to his old account / his home address | **R10e** pay far above the job title's median, first paid 2025-05 | `payee_setup`: account first paid for *his* payslip. `entry_change_history`: record created by him. `timesheet`: identical every month |

## 2. What fooled us (decoys / look-alikes)

| Accused | Why it looked strong | Why it was wrong |
|---|---|---|
| Leslie K. Dunman | 73 allowance claims just under the 500 second-approval limit; duplicates | Allowances need no receipt by policy. A planted pattern without a benefit link |
| Kofi D. Mercombe | Prepared, approved (override) and paid 29 wires himself to payees without contract | Control breach, but no document linked the money to him. Approvers collect signals by volume |

Other look-alikes seen: withdrawn resignations (R10b), flatmates sharing a bank account, a salary briefly paid to a mistyped account and corrected, fast payments to suppliers with 5-day terms (R01), "price drift" where only volumes rose (R11), service invoices without delivery notes (R12).

## 3. Methodology (applies on Sunday)

1. **Hypotheses, not people.** Rank `hypotheses` (fraud type × target). Approvers and processors (AP, GL, payroll, stores) are bystanders until a document says otherwise.
2. **Hard link or no accusation.** One of: an account in the person's name, at their address or held by their household; a registry owner who is the person or household; a record or bank change *created by* the person; a claim that exceeds its receipts. Plus a second attribution point (knowledge, motive, or acting outside their role). See `hard_links` (from `extract_facts.py`).
3. **Decoy check.** The most extreme case of a fraud type is often planted. Check it, but never accuse it on ledger signals alone. `control_breach_only = true` → never accuse.
4. **Budget.** At most 2 units per hypothesis, about 100 units for the whole Final (20 people). One entry returns the documents of *everyone involved* (employee file, supplier registry, account holder), so pick the entry, don't scan.
5. **Rate limit.** 60 requests/min **including downloads**. `pbc_client.py` throttles at 55/min and downloads only the decisive document types (`DOC_PRIORITY`).
6. **Staff warnings are gold.** Correspondence lines like "No delivery … booked through stores", "receipt total differs from the amount claimed" or "the amounts are as submitted" mark the real cases. They are extracted as `STAFF_WARNING`.
7. **Persist everything.** Browser or page memory is lost on reload. All responses and documents go to DuckDB immediately.

## 4. Open leads on Practice (not yet tested, no units spent)

| Lead | Evidence so far | Next step (units) |
|---|---|---|
| Emil K. Merwood (department manager) | AP queried twice "receipt total differs", he replied "as submitted" | Request his Oct and Dec claims (2) |
| Diego C. Blackley (account executive) | Hotel line 1,457.20 vs a 145.77 receipt from the same hotel (decimal shift?); receipt PDF is a scan | Vision on the receipt (0, already downloaded) |
| Omar F. Carrman (account executive) | R12c: 4 December sales credited in January; asked AP to date invoices "this month"; but missed target, payout 0 | Low priority |
| Vera D. Cromton (department manager) | Zimgate: onboarded, ordered, accepted herself; stores asked three times where deliveries are | Needs an ownership link; 1 unit for a non-split Zimgate invoice |
| Stock count SITE-07 (Dana H. Radton) | Count in a warehouse with no staff, −17k variance | Page 2 of stock movements |
