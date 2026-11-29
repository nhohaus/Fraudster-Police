"""Pro/contra trial: before a case is suggested for accusation, argue it both ways and let a judge decide.

    t = trial.run(dataset, run_id, lead, assessment)   # -> dict stored as assessment["trial"]

Only for cases that already pass autorun._verdict (a documented act AND a money link). Practice lesson: every
wrong accusation had an innocent explanation nothing forced us to rule out (policy allowed it, a control breach
without benefit, a mis-sent payment, the passive payee of someone else's act). So:

  1. prosecution (Gemini) - strongest case that the person KNOWINGLY did it, every point citing documents
  2. defense (Gemini, separate and in parallel) - every plausible innocent explanation, with what would rule it out
  3. judge (fresh Gemini call, sees both) - rules on each innocent explanation: do the documents contradict it?

The case stays suggested only if the judge rules out EVERY innocent explanation with a cited document (checked in
code, not left to the model's summary). Otherwise it goes to review with the surviving explanation as the reason
and, where one exists, the not-yet-requested entry that would settle it (autorun requests it once and re-runs).

Reads only what the run holds (documents of requested entries, the free ledger). Never requests anything itself.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from . import evidence, hard_links, records, runs
from .config import settings
from .db import query_dicts

KINDS = Literal["routine_duty", "instructed_processor", "someone_else_acted", "approval_set_by_other",
                "mis_sent_payment", "policy_allows", "declared_interest", "control_breach_without_benefit",
                "corrected_error", "withdrawn_resignation", "household_member_alone", "one_off_overclaim",
                "genuine_return", "bill_and_hold", "real_capex", "documented_shrinkage", "normal_accrual", "other"]
MAX_CANDIDATES = 40
# Innocent explanations a company record can establish on its own (a policy that permits it, a declared interest).
RECORD_KINDS = {"policy_allows", "declared_interest"}


# ---------- model I/O schemas ----------
class Point(BaseModel):
    point: str = Field(description="One fact-based argument, one or two sentences")
    document_ids: list[str] = Field(default_factory=list, description="doc-... ids that show it (from the list provided)")


class Prosecution(BaseModel):
    act: Point = Field(description="What the person DID themselves (not what was recorded about them), with documents")
    money: Point = Field(description="Where the money went and why that is not where it should go: an account of theirs or "
                                     "their household, or an account they themselves set up or redirected that the rightful "
                                     "payee does not hold; with documents")
    motive: Point = Field(default_factory=lambda: Point(point=""),
                          description="Books misstated only: the target, bonus, incentive or covenant the result served, with documents")
    intent: Point = Field(description="Why it was knowing, not an error: concealment, repetition, pressure, overriding a "
                                      "control, a reversal or credit after the period end")
    points: list[Point] = Field(default_factory=list, description="Further points, best first, at most 5")


class Explanation(BaseModel):
    kind: KINDS
    explanation: str = Field(description="The innocent story, concretely, for THIS person and these entries")
    plausibility: Literal["high", "medium", "low"]
    would_rule_out: str = Field(description="Which document or entry type would rule it out (e.g. 'bank change request signed by X', 'expense policy limit')")
    already_ruled_out: bool = Field(description="True only if a document provided already contradicts it")
    document_ids: list[str] = Field(default_factory=list, description="If already ruled out: the doc-... ids that contradict it")


class Defense(BaseModel):
    explanations: list[Explanation] = Field(description="Every plausible innocent explanation, most plausible first, 3-8")


class Ruling(BaseModel):
    index: int = Field(description="Index of the defense explanation (0-based)")
    status: Literal["supported", "unsupported", "contradicted"] = Field(
        description="supported = a document positively shows the innocent reading; unsupported = speculation no document "
                    "shows; contradicted = a document shows the opposite")
    ruling: str = Field(description="Why, one sentence, naming the document")
    document_ids: list[str] = Field(default_factory=list, description="doc-... ids that support (if supported) or contradict (if contradicted) it")


class Judgement(BaseModel):
    rulings: list[Ruling] = Field(description="One ruling per defense explanation, same order")
    reason: str = Field(description="One plain sentence: why the accusation stands, or which innocent explanation survives")
    settling_entry: str = Field("", description="If an explanation survives: ONE entry number from the candidate list whose documents would settle it; empty if none would")
    settling_why: str = Field("", description="What that entry's documents should show, one sentence")


SYSTEM_PROSECUTION = """You are the prosecutor in a fictional company's internal fraud hearing. Build the strongest
case that the named person KNOWINGLY took part in a scheme to take money: what they did themselves (keyed,
approved, changed bank details, created a record, onboarded a supplier, claimed more than a receipt), where the
money went (their own or household account, or an account they set up or redirected away from the rightful payee),
and what they did to hide it. State the act, the money and the intent separately. A reimbursement or salary
paid into the person's own registered account is the normal flow: for such a case the money point must show a
documented overclaim (more than the receipt, claimed twice, an expense that did not happen, a fictitious receipt).
When the scheme is BOOKS MISSTATED (results made to look better, nobody pockets money: early or unshipped sales
credited after period end, round trips, everyday costs booked as assets, stock not there, write-offs or accruals),
state instead of the money the MOTIVE: the target, bonus, incentive or covenant the result served (incentive
statements, minutes, covenant certificates among the company records). Every point must cite document ids from
the list provided (company records by their rec:... id). If no document shows one of them, say so plainly in that
point and cite nothing. Never invent names, ids, amounts or documents."""

SYSTEM_DEFENSE = """You are defense counsel for the named employee in a fictional company's internal fraud hearing.
List EVERY plausible innocent explanation of the facts, concretely for this person and these entries. Consider at
least: routine duty (a clerk, approver or HR/payroll processor doing their job); a processor acting on someone
else's instruction; someone else performed the act (the person is only named on, or paid by, a record another
person created or changed); the approval on the ledger was recorded by someone else under this person's id (check
the change history); a mis-sent or mis-keyed payment that landed in their account; the written policy allows it
(limits, allowances without receipts); an interest that was declared; a control breach (self-approval, override,
over-limit) without any personal benefit; an error later corrected or refunded; a withdrawn or reversed
resignation or termination; a household member, partner or flatmate acting alone; a one-off overclaim rather
than a scheme. When the scheme is BOOKS MISSTATED also test: a genuine customer return or dispute after period end;
a bill-and-hold or other contract that allows billing before shipment; a real capital purchase or improvement; a
documented stock shrinkage, damage or count error; a normal accrual or estimate reversed as usual; someone else
instructing the booking; no target, bonus or covenant actually depending on it. The company records (policies,
declared interests, minutes, covenant certificates) are free evidence: say whether they support or contradict an
explanation and cite them by rec:... id. For each,
say how plausible it is given the documents, which document or entry type would rule it out, and whether a
document provided ALREADY contradicts it (cite it). Be honest: mark low plausibility when the documents make it
far-fetched, but do not drop an explanation just because it is inconvenient. Never invent documents."""

SYSTEM_JUDGE = """You are the judge in a fictional company's internal fraud hearing. A wrong accusation is costly,
and so is letting a real fraudster go. You get the evidence, the prosecution's case and the defense's innocent
explanations. Rule on each explanation with one status:
- supported: a document provided POSITIVELY shows the innocent reading. Typical: the written policy allows what was
  done (an allowance without receipt below a stated limit, a declared interest); the documents show ANOTHER person
  performing the decisive act (changing the bank details, creating or reactivating the record, keying the payment)
  while this person only received or was named; the change history shows the approval recorded by someone else
  under this person's id; a processor acted on someone else's documented instruction; (MONEY TAKEN only) the person broke a control
  (self-approval, override, over-limit) but no document ties the money to them or their household; a document records a withdrawn resignation, a
  reversal, a refund or a correction, or declares the interest; a document shows the payment was keyed to their account by someone else. For BOOKS MISSTATED: a contract or
  policy allows billing before shipment (bill-and-hold); the credit note or correspondence documents a genuine
  return or dispute; a capital purchase approval or asset record shows real capex; a count or damage report
  documents the shrinkage; the accrual follows a documented estimate; another person documented instructing it;
  the target, bonus or covenant was met or missed regardless (the motive record shows nothing depended on it).
  For BOOKS MISSTATED nobody pockets money: the absence of a money tie supports nothing.
  For a PATTERN (the same act by the person on many entries of different counterparties) an explanation is
  supported only if it holds for EVERY entry; if documents show entries it does not cover (no contract for that
  customer, a contract expired before the date), rule it contradicted and cite them. "Routine for the role" is
  tested against role_normal (peers with the same title), not assumed.
  A company record (rec:... policy, disclosures register) that PERMITS what was done makes the explanation
  supported - a record is evidence - unless a document shows the rule was actually breached in this case (the
  stated limit exceeded, a required receipt missing, the interest not declared). Many claims just under an
  approval limit are not a breach when the policy allows that claim type without a receipt.
  A reimbursement or salary paid into the person's OWN registered account is the normal flow, not a money link:
  only a documented overclaim (more than the receipt, the same receipt or expense twice, an expense a document
  shows did not happen, a fictitious receipt) contradicts "they were simply reimbursed".
- unsupported: speculation that no document shows - an unseen scammer or spoofed email, a missing extra receipt,
  a hidden legitimate contract, a system glitch or migration, credentials misused, an unknown policy. When the
  person's OWN documented act moves money to an account of theirs or their household (or a claim exceeds its
  receipt), a story of innocent error or deception needs a document showing it, else it is unsupported.
- contradicted: a document shows the opposite (they signed the change themselves, the account was first paid for
  their own payslip, the claim exceeds the receipt and they insisted on it, the stated limit was exceeded).
Cite the document ids behind every supported or contradicted ruling. If an explanation is supported, name ONE
entry from the candidate list (not yet requested) whose documents would settle it, or leave it empty if none
would. Never invent ids."""


# ---------- evidence the trial sees (what the run holds) ----------
def _lead_entries(dataset: str, lead_type: str, lead_id: str) -> set[str]:
    from .investigator import _lead_entries as lead_entries
    try:
        return lead_entries(dataset, lead_type, lead_id)
    except Exception:  # noqa: BLE001 - pipeline tables missing: fall back to cited entries only
        return set()


def gather(dataset: str, run_id: str, lead: dict, a: dict) -> dict[str, dict]:
    """Facts of the held entries behind the case: cited ones plus the lead's held entries. Free (cache only)."""
    held = runs.requested(dataset, run_id)
    wanted = set(a.get("transaction_ids") or []) | set(lead.get("entries") or []) | _lead_entries(
        dataset, lead.get("lead_type", ""), lead.get("lead_id", ""))
    out = {}
    for tx in sorted(wanted & held):
        f = evidence.cached(dataset, tx)
        if f is None:
            links = hard_links.extract(dataset, tx)
            f = {"summary": "documents not read by AI; rule-based links only", "facts": [], "people": [], "documents": []} if links else None
        if f:
            out[tx] = evidence.with_hard_links(dataset, tx, f)
    return out


def candidates(dataset: str, run_id: str, lead: dict, a: dict) -> list[dict]:
    """Not-yet-requested entries the judge may name to settle a surviving explanation: the lead's picks, the
    person's flagged entries, then the lead's other flagged entries. Each with its free ledger line."""
    held = runs.requested(dataset, run_id)
    order = list(lead.get("entries") or [])
    pid = a.get("responsible_person_id") or ""
    try:
        if pid:
            order += [r["entry_number"] for r in query_dicts(
                dataset, "SELECT DISTINCT entry_number FROM person_signals WHERE person_id = {p:String} AND entry_number != ''", {"p": pid})]
    except Exception as e:  # noqa: BLE001 - pipeline table missing: the lead's own entries still count
        print(f"[trial] person entries for {pid} unavailable: {e}")
    order += sorted(_lead_entries(dataset, lead.get("lead_type", ""), lead.get("lead_id", "")))
    txs = [t for t in dict.fromkeys(order) if t and t not in held][:MAX_CANDIDATES]
    if not txs:
        return []
    rows = query_dicts(dataset, """SELECT entry_number, toString(posting_date) AS date, source, memo, amount, preparer, approver
                                   FROM entries WHERE entry_number IN {t:Array(String)}""", {"t": txs})
    by = {r["entry_number"]: r for r in rows}
    return [by[t] for t in txs if t in by]


# ---------- the three calls ----------
def _argue_model() -> str:
    s = settings()
    return s.trial_argue_model or s.gemini_fast_model
def _ask(system: str, prompt: str, schema: type[BaseModel], model: str | None = None) -> dict:
    """One structured Gemini call on the shared client, with retries and backoff (llm.call)."""
    from google.genai import types

    from .llm import call
    cfg = types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json",
                                      response_schema=schema, temperature=0.2)
    return json.loads(call(model or settings().gemini_model, prompt, cfg).text or "{}")


def misstated(a: dict) -> bool:
    return a.get("scheme_kind") == "books_misstated"


def _case_text(a: dict, facts: dict[str, dict], docs: set[str], recs: list[dict]) -> str:
    claim = {k: a.get(k) for k in ("responsible_name", "responsible_person_id", "title", "headline", "reasoning",
                                   "transaction_ids", "entry_actors", "hard_links", "money_link_from_document",
                                   "target_rules", "motive", "co_with", "pattern", "role_normal")}
    kind = ("BOOKS MISSTATED (results made to look better; ledger signals: " + ", ".join(a.get("target_rules") or []) + ")"
            if misstated(a) else "MONEY TAKEN")
    if a.get("own_payee_entries") and not misstated(a):
        kind += (" - the entries pay the person their OWN reimbursement or salary into their registered account "
                 f"({', '.join(a['own_payee_entries'][:5])}): that alone is the normal flow")
    return (f"Scheme under trial: {kind}\nAccusation under trial (JSON):\n" + json.dumps(claim, default=str)[:8000]
            + "\n\nEvidence: extracted facts per requested entry (JSON):\n" + json.dumps(facts, default=str)[:60_000]
            + "\n\nCompany records (free, citable by id; policies, declared interests, motive records):\n"
            + json.dumps(recs, default=str)
            + f"\n\nDocument ids you may cite: {sorted(docs)}")


def _keep_docs(ids: list[str] | None, docs: set[str]) -> list[str]:
    return [d for d in ids or [] if d in docs]


def run(dataset: str, run_id: str, lead: dict, a: dict, rounds: int = 1) -> dict:
    """Try the case. Returns the trial dict (see module doc). Raises nothing: a failed trial is 'review'."""
    t0 = time.time()
    base = {"rounds": rounds, "model": f"{_argue_model()} / {settings().gemini_model}", "at": datetime.now(UTC).isoformat(timespec="seconds")}
    try:
        facts = gather(dataset, run_id, lead, a)
        docs = {d["document_id"] for f in facts.values() for d in f.get("documents", [])}
        people = [a.get("responsible_name", ""), *(a.get("co_with") or [])]
        cps = [lead.get("lead_name", "")] if lead.get("lead_type") == "counterparty" else []
        recs = records.context(dataset, people, cps, motive=misstated(a))
        docs |= recs["ids"]
        cands = candidates(dataset, run_id, lead, a)
        case = _case_text(a, facts, docs, recs["documents"])
        with ThreadPoolExecutor(2) as pool:
            pro_f = pool.submit(_ask, SYSTEM_PROSECUTION, case + "\n\nMake the prosecution's case.", Prosecution, _argue_model())
            con_f = pool.submit(_ask, SYSTEM_DEFENSE, case + "\n\nList the innocent explanations.", Defense, _argue_model())
            pro, con = pro_f.result(), con_f.result()
        prosecution = [{"aspect": k, "point": (pro.get(k) or {}).get("point", ""),
                        "document_ids": _keep_docs((pro.get(k) or {}).get("document_ids"), docs)} for k in ("act", "motive" if misstated(a) else "money", "intent")]
        prosecution += [{"aspect": "other", "point": p.get("point", ""), "document_ids": _keep_docs(p.get("document_ids"), docs)}
                        for p in pro.get("points", [])[:5]]
        defense = [{"kind": e.get("kind", "other"), "explanation": e.get("explanation", ""),
                    "plausibility": e.get("plausibility", "medium"), "would_rule_out": e.get("would_rule_out", ""),
                    "defense_says_ruled_out": bool(e.get("already_ruled_out")),
                    "defense_document_ids": _keep_docs(e.get("document_ids"), docs)}
                   for e in con.get("explanations", [])]
        j = _ask(SYSTEM_JUDGE, case
                 + "\n\nProsecution (JSON):\n" + json.dumps(prosecution)
                 + "\n\nDefense explanations, indexed (JSON):\n" + json.dumps(dict(enumerate(defense)))
                 + "\n\nCandidate entries not yet requested (free ledger lines, JSON):\n" + json.dumps(cands, default=str)
                 + "\n\nRule on every explanation.", Judgement)
        return {**base, "scheme_kind": a.get("scheme_kind", "money_taken"),
                **decide(prosecution, defense, j, docs, {c["entry_number"] for c in cands}), "seconds": round(time.time() - t0, 1)}
    except Exception as e:  # noqa: BLE001 - precision first: an untried case is not suggested
        return {**base, "conclusion": "review", "reason": f"the pro/contra trial could not run ({str(e)[:200]})",
                "surviving": [], "settling_entry": None, "prosecution": [], "defense": [], "seconds": round(time.time() - t0, 1),
                "failed": True}


def decide(prosecution: list[dict], defense: list[dict], j: dict, docs: set[str], candidate_ids: set[str]) -> dict:
    """Apply the judge's rulings in code, failing closed: an innocent explanation is out only when the judge calls it
    unsupported speculation, or contradicted AND cites a real document for that. A 'supported' ruling survives even
    without a document (absences such as "no benefit" or "the policy allows it" often have nothing to cite); a
    'contradicted' ruling without a real document survives too; a skipped one survives."""
    rulings = {int(r.get("index", -1)): r for r in j.get("rulings", [])}
    out, surviving = [], []
    for i, e in enumerate(defense):
        r = rulings.get(i, {})
        cited = _keep_docs(r.get("document_ids"), docs)
        status = r.get("status") or "missing"
        survives = status in ("missing", "supported") or (status == "contradicted" and not cited)
        # A company record permitting the pattern is evidence: it stands unless a real (non-record) document is
        # cited for a breach in this case.
        recs = [d for d in [*e.get("defense_document_ids", []), *re.findall(r"rec:[\w./-]+", e.get("explanation", ""))]
                if d.startswith("rec:") and d.rstrip(".,;)") in docs]
        if e.get("kind") in RECORD_KINDS and recs and not (status == "contradicted" and any(not d.startswith("rec:") for d in cited)):
            survives, status = True, "supported"
        out.append({"kind": e["kind"], "explanation": e["explanation"], "plausibility": e["plausibility"],
                    "would_rule_out": e["would_rule_out"], "status": status, "ruled_out": not survives,
                    "defense_document_ids": e.get("defense_document_ids", []),
                    "ruling": r.get("ruling", "") if r else "the judge gave no ruling",
                    "document_ids": cited})
        if survives:
            surviving.append({"kind": e["kind"], "explanation": e["explanation"]})
    if not defense:
        surviving.append({"kind": "other", "explanation": "the defense produced no explanations to test"})
    unproven = [p["aspect"] for p in prosecution if p.get("aspect") in ("act", "money", "motive") and not p.get("document_ids")]
    if unproven:  # the prosecution could not put a document behind the act or the money
        surviving.insert(0, {"kind": "other", "explanation": f"no document shows the person's {' and '.join(unproven)}"})
    settle = (j.get("settling_entry") or "").strip()
    settling = {"transaction_id": settle, "why": j.get("settling_why", ""), "requested": False} if (
        surviving and settle in candidate_ids) else None
    if not surviving:
        conclusion, reason = "suggested", j.get("reason") or "every innocent explanation is contradicted by a document"
    else:
        conclusion = "review"
        reason = j.get("reason") or ""
        first = surviving[0]["explanation"]
        if unproven or not defense or not reason or "stands" in reason.lower()[:40]:
            reason = f"innocent explanation not ruled out: {first}"
    return {"conclusion": conclusion, "reason": reason[:600], "surviving": surviving, "settling_entry": settling,
            "prosecution": prosecution, "defense": out}
