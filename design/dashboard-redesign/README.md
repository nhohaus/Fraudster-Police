# Dashboard redesign (clickable prototype)

`index.html` is a self-contained prototype of the redesigned dashboard. Open it in a browser; it needs no build and no backend. All data in it is sample data and it makes **no API calls**. Use it as the reference for porting the look and the flows into `frontend/src`.

Add `#demo` to the URL for a guided 7-step walkthrough (used for the live presentation).

## What changes, screen by screen

| Screen | Change | Existing component |
| --- | --- | --- |
| Header | Only the name and five tabs: Investigation, Leads, Ledger, Company, Review. No unit counter, no freeze clock, no run picker. | `App.tsx` |
| Investigation | One table of cases. Columns: person, scheme with a one-line finding, amount, three criteria as icons (Own act, Money traced, Concealment), status. Filters by status and a sort (status, amount, fraud score). Nothing is crossed out. | `Report.tsx` |
| Leads | People and suppliers ranked by **fraud score**, with the top red flag. Filters: all, in investigation, not investigated. Search on the left. Every lead opens the same person page as a case. | `Leads.tsx` |
| Person / case page | See the order below. | `CaseView.tsx`, `CaseSections.tsx`, `CaseMap.tsx` |
| Ledger | Search on the left, then Flagged / All entries. Flags are red with a flag icon. A row opens the entry with "Request documents, 1 unit" and a link to the lead. | `Ledger.tsx`, `EntryPanel.tsx` |
| Company | Three subtabs: Policies (each policy names its source file), Organisation (departments with their leads on a 0 to 100 fraud-score strip), Coverage (examined per kind of fraud and the strongest target left). Every source opens its own document. | `Company.tsx` |
| Review | Accusations sent, who sent and signed off, withdraw. Empty state when none. | `Review.tsx` |

## Person / case page, top to bottom

1. Back link, Previous / Next case (arrow keys work), name, **Position:** and **Department:** lines, large **fraud score** with an info icon.
2. One summary line: status tag, amount at stake, criteria met (`3 of 3`).
3. **Key finding** box: one short sentence in large type, then a full explanation paragraph (who did what, how much, when, how it was hidden). Primary button on the right (Accuse / Request documents / Open a case); "Ask about this case" as a text link.
4. **Evidence**: the three criteria with their evidence documents on the left, **Against** (ruled out / still open / holds) on the right.
5. **Relationship map**: people, then what they did, then the account, then the holder. Thick green line = money, solid dark = own act, dashed grey = routine or reporting line. Falls back to a text list under 760 px.
6. **Red flags** (red, with flag icon) and **Timeline**.

Clicking an evidence document opens it in a panel docked on the right (screens of 1100 px or more) so the case stays visible; the line the case relies on is highlighted. "Ask about this case" opens a chat panel in the same place, with suggested questions. In the prototype the answers are prepared from the case data; in the app it should call the existing case chat (`ChatPanel.tsx`).

## Design system

- Idea: an auditor's working papers. Ledger-ruled tables, tick marks, few cards.
- Colours: paper `#F8FAF7`, rule `#D5E4D7`, binder green `#1E4636` (status, ticks, money), graphite `#1F2421`, blue pencil `#23589A` (open points), red `#B3261E` **only for red flags**.
- Type: Archivo (Google Fonts), wide cut for names and titles, tabular figures for amounts. No monospace labels, no all-caps labels.
- Wording: criteria are statements (Own act, Money traced, Concealment); explanations sit behind small info icons; no helper sentences under buttons or titles.
- Accessibility: 44 px targets (dots and info icons have enlarged hit areas), visible focus, reduced motion respected, no colour-only meaning (icons plus words).

## Porting notes

- The prototype keeps all CSS in one `<style>` block with short class names; the rules can move into `frontend/src/index.css` as they are.
- Sample data lives in plain arrays at the top of the script (`PEOPLE`, `DOCS`, `MAPS`, `LEDGER`, `POLICIES`). Each field maps to data the backend already returns (case checks, hard links, trial pro/contra, flows).
- `MAPS` is hand-laid-out per case. In the app, build it from the existing `buildMap` output in `CaseMap.tsx`, keeping the four-column layout (people, records, account, holder) and the three edge styles.
