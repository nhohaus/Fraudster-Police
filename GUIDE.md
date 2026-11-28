# Team guide (no coding needed)

This is the short version for everyone on the team. Developers: see [README.md](README.md).

## Open the app

**https://fraudster-police-1050753897745.europe-west4.run.app**
User `auditor`, password from the team 1Password ("APP_PASSWORD").

## What the app does

The challenge: find the people at Anron Manufacturing who cooked the 2025 books, and prove it with records.
The app does the first sweep for free. It reads the whole ledger and the company records, checks them against
known fraud patterns, and ranks who to look at first.

**A high score means "look here first", never "guilty".** The person who typed an entry is often just doing their
job. The real culprit usually only shows up in the documents (who asked for it, who owns the supplier, and so on).

The AI investigator follows what practice taught us: it only recommends accusing someone when a document ties the
money to them (their account, their address or family, a supplier they own, a record or bank change they made).
People who only approved or broke a control, with no money link, are held back.

## How to investigate a lead

1. **Investigate** tab: pick a person (or a company / payee) from the list on the left.
2. **Why it was flagged**: each reason is labelled Strong, Medium or Weak, with the innocent explanation next to it.
   Click a reason to see the entries behind it.
3. **Evidence to request**: up to three entries that would settle it. Click **Open** to see the entry.
4. In the panel that slides in, **Request** gets the documents (invoices, wire instructions, registry extracts…).
   Click a document to read it.
5. **People involved**: who else touched those entries. "Likely bystander" marks clerks doing routine work.

## Units: the one thing to be careful with

Every *new* entry we request documents for costs **1 unit**, and the judges reward using **fewer units**.
Asking for the same entry again would cost again, so the app remembers everything the team has requested
and never pays twice. Always request through the app, not through the challenge website.

The top bar shows two numbers:

| Number | What it means |
|---|---|
| **Run units** | What the run you are working in has used (see below). |
| **Team units** | The organisers' counter for the whole team. It only goes up and can't be reset. |

## Runs: try a strategy from an empty start

A **run** is a fresh attempt. Use one whenever you want to try a different approach and compare it fairly
(for example "only the top 10 leads, one document each" versus "follow the strongest signal only").

- **Runs** tab → *Start a new run*: give it a name and a sentence on what you're trying. You switch to it.
- A new run **starts empty**: it shows no documents yet.
- Every entry the run asks for counts as **1 run unit**. That holds even when the team already has those
  documents, so runs compare fairly, as if each started from zero.
- If the team already has the documents, the button says **"Add to run · 0 real units"**: no real unit is spent.
- Switch runs from the **Run** menu in the top bar. Archive runs you no longer need (nothing is deleted).
- *Compare runs* shows run units, real units, documents and, once we send accusations, people found and
  units per person found. **Fewer units for the same people found wins.**

## Investigation: let the AI do the whole investigation (you only review)

The **Investigation** page is the start screen.

1. Pick or create a run (top bar), then **Start investigation**. It shows how many people the team has confirmed so
   far and suggests how many are still missing (Practice has 6 in total, the Final 20). With **Only new people and
   leads** (on by default) it skips people already accused and leads examined before, so it explores new ground.
   There is no unit budget: it runs until it has found that many new people or runs out of leads.
2. The AI works on its own for about 10–15 minutes, several leads at once: it picks the most promising people and
   suppliers, requests the documents of one entry each (a second one only if needed), reads them and decides who is
   responsible. You can watch the progress or leave the page.
3. The report shows:
   - **Suggested accusations**: documents show the person **acted** (requested, approved, changed or created
     something) **and** the money is tied to them. Money landing in someone's account alone is not enough: on
     Practice that was a wrong accusation.
   - **Needs your judgement**: something is off but the evidence isn't enough, with the reason (for example "no
     document ties the money to this person", which is how decoys look).
   - **Dismissed leads**: the documents explain them.
4. Click a card to open the **case page**: a one-sentence summary, the three questions (did they act? is the money
   tied to them? did they hide it?) with the documents that answer them, and **How we got here**: why the lead was
   flagged, which entries were requested, what each document shows (click to read it), hard links, and who is not
   to blame. At the bottom, **Review the accusation…** to edit, check and send. **Nothing is ever sent automatically.**

Running it again in a new run lets you compare strategies (different budgets, more or fewer leads) on the **Runs** page.
The **Leads** page is still there if you want to dig into one person or supplier by hand.

## Practice vs Final

- **Practice (Saturday):** small company, 6 people to find. Accusations get an instant right/wrong. Units don't count.
  Use this to learn which signals actually lead to the right people.
- **Final (Sunday 09:00–14:00):** much larger company, 20 people. Units count and we only learn results afterwards.

## On Final day

There is no right/wrong feedback in the Final, so the **Review** page is where we check ourselves: every accusation
we sent, whether it still passes the checks, who else could be responsible, and a **Withdraw** button for doubtful
ones. In the Final an accusation needs a second teammate's sign-off before it can be sent. The step-by-step
timetable is in README.md ("Final runbook").

## Changing things

Spotted something confusing, a lead that's obviously wrong, or an idea for a new check? Write it in the team chat,
or ask Claude in the repo to make the change. Please don't edit files directly on GitHub. Changes go through a
quick check (tests) and a redeploy before they show up in the app.
