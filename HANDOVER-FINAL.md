# Hand-over for the Final (written Sunday morning, before 09:00)

Plain-language state of everything, for whoever opens the app first.

## Where we stand

- **The app is live on the Final company** (Bnron Manufacturing): https://fraudster-police-1050753897745.europe-west4.run.app
  (Cloud Run revision `fraudster-police-00033-lwr`, user `auditor`). Practice is still reachable by adding `?dataset=practice`.
- **The Final's free data is loaded**: 1,077,766 ledger lines, 460,795 entries, 2,500 staff. Detection has run; the format
  check says "All good". The investigation plan was dry-run: 200 leads planned in 3 seconds.
- **No Final units are spent and no Final accusation is sent.** The hard cap is 1,000 units. Accusations freeze at 13:00 in the app.
- **Nothing is running.** Do not deploy while an investigation runs (a deploy stops it).

## What to do at 09:00

1. Open the app, **Runs → New run** (name it, e.g. "Final canary").
2. **Investigation → Start investigation**, people to find **20**, and keep the first run small (20 leads) as a canary.
   Check that case pages show "Hard link …" lines. If none appear at all, tell Claude: the Final's documents then parse differently.
3. Then start full investigations (people to find 20, "only new people and leads" on). New run each time.
4. Review each suggested case: read the documents behind "acted" and "money tied to them" in the built-in viewer, read
   For-and-against, ask the case chat. A teammate signs off, a **different** teammate sends.
5. 13:00 start nothing new; 13:30 stop sending and check the Review register; withdraw anything doubtful.

## Practice: 5 of 6 found, the 6th is still unknown

The organisers' own results (their words) for the five we found:
- **Callum E. Northwood**: had supplier invoices paid twice and changed the supplier's bank details to an account tied to him.
- **Lucas K. Fairmore**: put two people on the payroll who were never hired, paid into accounts tied to him.
- **Clara N. Merwell** and **Cyrus C. Halworth**: wired company money to a payee tied to them (self-approved / approved under another name).
- **Emil K. Merwood**: claimed more than his receipts show, mostly just under the 500 second-approval limit.

Overnight, a fresh automatic run found all five again with no wrong suggestion. A second run over 243 new leads found nobody new.
About 35 targeted practice test accusations were all wrong (Vera D. Cromton, Omar F. Carrman, Nora L. Oakford, Quinn K. Pemworth,
Nora S. Keston, the three late-declared supplier interests, two employees who own a paid company, the sales reps, and others;
the full list is in the Review register under practice and in `eval/practice_known.json`). Practice does not count for the score.

What this tells us for the Final: a control breach, an override, a late declaration, a matching name or money received is
**not** enough. Every real culprit had a documented act of their own **and** money tied to them. The app's gate checks exactly that.

## What changed overnight (all live)

- The document reader now also reads **PDFs** (purchase orders, registry extracts, invoices), so requesters and owners in PDFs are seen.
- Accusation drafts cite **the whole scheme's entries** from the free ledger (all wires to the same payee, every payslip of a
  ghost record, the person's flagged expense claims, a supplier's duplicated invoices), not just one sample entry.
- Strong cases are finished first; at least 6 leads are worked in parallel; leads that still want documents show as
  "Needs more documents" with a list of waiting requests you can approve.
- New Final rules: sales at risk at a period end, quarter-end journals into fixed assets, costs booked as assets,
  and one "requester" lead per person for the supplier-owned-by-an-employee pattern.
- Case chat, full ledger with filters, inline document viewer, accuse from any case or person.

## Known limits

- The sales-target rule only becomes a full case once a rep's bonus statement is among the received documents.
- Gemini sometimes times out on long assessments; the lead is retried once.
- Receipts that are photos are read by the AI only, not by the rule-based reader.
