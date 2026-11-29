"""AI investigator: proposes the next step of a run and assesses cases, using Gemini.

A guided run is a log of steps (`run_steps`). The investigator proposes one step at a time:
  * request  - ask for the documents of 1-3 entries of one lead (costs run units; never past the budget)
  * assess   - read the extracted facts of a lead's entries and say who is responsible, with a draft accusation
  * stop     - nothing promising left within the budget
A human approves or skips each proposal. Autopilot may approve requests and assessments within the budget,
but sending an accusation always needs a person (see accusations.py).

The investigator sees only what a run may see: free ledger signals and the documents requested in this run.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Literal

from google.genai import types
from pydantic import BaseModel, Field

from . import evidence, hard_links, llm, records, runs
from .config import settings
from .db import client, query_dicts
from .pbc_client import PbcClient

DDL = """CREATE TABLE IF NOT EXISTS run_steps (
    run_id String, step_id String, created_at DateTime64(3), kind LowCardinality(String),
    status LowCardinality(String), payload String, result String, updated_at DateTime64(3)
) ENGINE = ReplacingMergeTree(updated_at) ORDER BY (run_id, step_id)"""

DEFAULT_BUDGET = 30
LEADS_SHOWN = 15
HYPOTHESES_SHOWN = 15


# ---------- model I/O schemas ----------
class NextStep(BaseModel):
    action: Literal["request", "assess", "stop"]
    lead_type: Literal["person", "counterparty", "none"] = "none"
    lead_id: str = Field("", description="person_id (p-...) or counterparty name exactly as listed")
    lead_name: str = ""
    transaction_ids: list[str] = Field(default_factory=list, description="for request: 1-3 entry numbers from that lead's picks or flagged entries")
    rationale: str = Field(description="Why this is the best next step, in two sentences an auditor understands")
    expected_finding: str = Field("", description="What the documents should show if the suspicion is right")


class Criterion(BaseModel):
    met: bool
    evidence: str = Field(description="What the documents show, one sentence")
    document_ids: list[str] = Field(default_factory=list)


class Bystander(BaseModel):
    name: str
    why_not: str


class CoResponsible(BaseModel):
    name: str = Field(description="Full name of another person who ALSO took part, exactly as in the records")
    person_id: str = Field("", description="p-... id if known")
    act: str = Field(description="What THEY did themselves, one sentence (each person needs their own documented act)")
    document_ids: list[str] = Field(default_factory=list, description="Documents that show their act")


class Assessment(BaseModel):
    responsible_name: str = Field(description="Full name of the person responsible, exactly as in the records; empty if none")
    responsible_person_id: str = Field("", description="p-... id if known")
    headline: str = Field("", description="One plain sentence a non-auditor understands: who did what, with how much money, how. No ids.")
    confidence: float = Field(description="0 to 1")
    knowledge: Criterion = Field(description="Did they act: requested, approved, changed, created or own the counterparty? Receiving money alone is not knowledge.")
    benefit: Criterion = Field(description="Personal gain, or a target depends on it?")
    concealment: Criterion = Field(description="Control bypassed, interest not declared, own record, pressure applied, "
                                               "or (books misstated) reversed or credited after the period end?")
    scheme_kind: Literal["money_taken", "books_misstated", "none"] = Field(
        "money_taken", description="money_taken: someone pockets money. books_misstated: the books are made to look "
                                   "better (sales booked early or never shipped and credited after period end, round-trip "
                                   "sales, everyday costs booked as assets, stock counted but not there, write-offs or "
                                   "accruals to move results) usually to reach a target; nobody pockets money")
    motive: Criterion = Field(default_factory=lambda: Criterion(met=False, evidence=""),
                              description="books_misstated only: a documented target, bonus, incentive or covenant that "
                                          "the misstatement serves (incentive statements, minutes, covenant certificates)")
    overclaim: Criterion = Field(default_factory=lambda: Criterion(met=False, evidence=""),
                                 description="Expense or payroll paid to the person's OWN registered account: is there a "
                                             "document showing they claimed more than the expense, the same receipt or "
                                             "expense twice, an expense a document shows did not happen, or a fictitious "
                                             "receipt? Being reimbursed into one's own account is the normal flow.")
    also_responsible: list[CoResponsible] = Field(
        default_factory=list, description="Other people who also took part (a scheme may need two), each with their own act")
    bystanders: list[Bystander] = Field(default_factory=list, description="People on the entries who are not responsible, and why")
    transaction_ids: list[str] = Field(default_factory=list, description="Entries that are part of what they did")
    document_ids: list[str] = Field(default_factory=list, description="Up to 20 received documents that prove it")
    reasoning: str = Field(description="Accusation text, 80-1500 characters: who, what they did, which documents show it, why the bystanders are not responsible")
    recommendation: Literal["accuse", "request_more", "drop"]
    next_entries: list[str] = Field(default_factory=list, description="If request_more: entries worth requesting next")


SYSTEM_PLAN = """You lead a forensic audit of a fictional company's 2025 books. Several people cooked them, not
all together. Metered units are scarce: every entry whose documents you request costs one unit, so request
only entries likely to settle who is responsible, usually one per lead, the invoice/claim/payslip side first.
Leads come from rules over the free ledger; a score means "look here first", never guilt. The person on the
ledger line is often a clerk doing their job: the responsible person usually only appears in the documents
(who requested, received, created a record, changed bank details, owns the supplier). Supplier and payee
leads matter as much as people: billing schemes surface on the counterparty.
Method:
- Think in hypotheses (scheme x target), listed under "hypotheses" with the best entry to request first.
  Spend at most 2 units per hypothesis, then assess it or move on.
- One entry returns the documents of everyone involved (employee file, supplier registry, account holder,
  change history, correspondence), so pick the one telling entry; never scan many entries of one lead.
- Approvers and processors (accounts payable, general ledger, payroll, stores, treasury, managers who approve
  in volume) are bystanders until a document says otherwise. A lead marked control_breach_only broke a
  control (self-approval, over-limit or undelegated approval) with no money link: low priority.
- Decoy check: the most extreme or most obvious case of a pattern is often planted (for example many claims
  just under a limit where the policy needs no receipt, or an interest that was declared). One unit at most
  to check it; never pursue it on ledger signals alone.
- Hard links and staff warnings in documents_held (stores saw no delivery, receipt differs from the claim,
  "the amounts are as submitted") mark real cases: follow them before opening new leads.
Prefer assessing a lead once its documents are in. Never request an entry already held."""

SYSTEM_ASSESS = """You are a forensic auditor deciding whether the documents prove who is responsible.
The person an entry is ABOUT (the payee of a payslip, the claimant, the beneficiary of a payment) is not
automatically the person who DID it. Knowledge means a documented act by them: they keyed or approved it,
changed bank details, created or reactivated a record, onboarded a supplier, accepted goods, claimed more than
the receipt. Things recorded about them (timesheets under their name, a payslip issued to them, money landing
in an account linked to them) are not their acts. If someone else performed the change, name that person as
responsible when the money is tied to them, or recommend request_more to find the link; never the passive payee.
Hard link or no accusation: recommend accuse only when a document ties the money to the person, namely an
account in their name, at their address or held by their household; a registry owner or officer who is the
person or their household; a record or bank-detail change created by the person; or a claim that exceeds its
receipts. Each entry's hard_links lists such ties found by a rule-based parser (strength hard = decisive tie,
soft = context such as staff warnings); you may also find them in the documents yourself. On top of the hard
link you need a second attribution point (knowledge, benefit or concealment), each backed by a document id
from the list provided. A control breach (self-approval, override, approval over a limit) without a money
link is never enough. Approvers and processors are bystanders unless a document shows them creating or
changing the record or tied to the account. The approver on the ledger line may not be who approved: the entry's
change history can show someone else recording the approval under the approver's id (that person acted, the
named approver did not) - check it before naming an approver. Name the responsible person, which may differ from the lead (a
supplier lead points to the employee behind it). Explain why the clerk or approver on the ledger line is not
to blame when that holds. Never invent names, ids or documents.
Books made to look better (scheme_kind books_misstated: revenue cut-off, sales without shipment, round trips,
everyday costs capitalised as assets, stock counted but not there, thin write-offs, accruals that move results)
need no money tie. Recommend accuse only with all three: a documented act by the person (they booked it,
instructed it, overrode a hold, signed it off), a documented motive (a target, bonus or covenant the result
serves: incentive statements, board or management minutes, covenant certificates - the company records below are
free to cite by their rec:... id), and concealment or a reversal or credit after the period end. Genuine returns,
bill-and-hold contracts, real capital purchases, documented shrinkage and normal accruals are innocent.
If two people each did their own part, name the second one in also_responsible with their act.
An expense claim or payslip paid into the claimant's or employee's OWN registered account is the normal flow, not
a money link. For such cases the money link is a documented overclaim (overclaim): more than the receipt, the same
receipt or expense claimed twice, an expense a document shows did not happen, a fictitious receipt. Many claims
just under an approval limit are not a breach when the policy allows that claim type without a receipt."""


# ---------- storage ----------
_ready: set[str] = set()


def ensure(dataset: str) -> None:
    if dataset in _ready:  # once per process
        return
    runs.ensure(dataset)
    evidence.ensure(dataset)
    client(dataset).command(DDL)
    _ready.add(dataset)


def _now() -> datetime:
    return datetime.fromtimestamp(time.time(), UTC)


def _save(dataset: str, run_id: str, step_id: str, kind: str, status: str, payload: dict, result: dict | None,
          created_at: datetime | None = None) -> dict:
    now = _now()
    client(dataset).insert("run_steps", [[run_id, step_id, created_at or now, kind, status, json.dumps(payload, default=str),
                                          json.dumps(result or {}, default=str), now]],
                           column_names=["run_id", "step_id", "created_at", "kind", "status", "payload", "result", "updated_at"])
    return {"step_id": step_id, "kind": kind, "status": status, "payload": payload, "result": result or {}}


def steps(dataset: str, run_id: str) -> list[dict]:
    ensure(dataset)
    rows = query_dicts(dataset, """SELECT step_id, created_at, kind, status, payload, result FROM run_steps FINAL
                                   WHERE run_id = {r:String} ORDER BY created_at""", {"r": run_id})
    for r in rows:
        r["payload"] = json.loads(r["payload"] or "{}")
        r["result"] = json.loads(r["result"] or "{}")
    return rows


def _step(dataset: str, run_id: str, step_id: str) -> dict:
    for s in steps(dataset, run_id):
        if s["step_id"] == step_id:
            return s
    raise KeyError(step_id)


# ---------- context the model sees (only what this run may see) ----------
def _budget(dataset: str, run_id: str) -> tuple[int, int]:
    r = runs.get(dataset, run_id)
    return int(r["run_units"]), int(r["unit_budget"] or DEFAULT_BUDGET)


def _leads(dataset: str) -> list[dict]:
    leads = query_dicts(dataset, f"""
        SELECT 'person' AS lead_type, person_id AS lead_id, name, title AS what, round(score) AS score, rules,
               toBool(control_breach_only) AS control_breach_only
        FROM (SELECT * FROM person_scores ORDER BY score DESC LIMIT {LEADS_SHOWN})
        UNION ALL
        SELECT 'counterparty', counterparty, counterparty, kind, round(score), rules, false
        FROM (SELECT * FROM counterparty_scores ORDER BY score DESC LIMIT {LEADS_SHOWN})
    """)
    titles = {r["rule"]: r["title"] for r in query_dicts(dataset, "SELECT rule, title FROM rule_catalog")}
    picks = query_dicts(dataset, "SELECT lead_type, lead_id, entry_number, rules, source FROM pbc_candidates ORDER BY pick")
    by_lead: dict[tuple, list] = {}
    for p in picks:
        by_lead.setdefault((p["lead_type"], p["lead_id"]), []).append(
            {"entry": p["entry_number"], "source": p["source"], "tests": [titles.get(r, r) for r in p["rules"]]})
    for lead in leads:
        lead["reasons"] = [titles.get(r, r) for r in lead.pop("rules")][:6]
        lead["picks"] = by_lead.get((lead["lead_type"], lead["lead_id"]), [])
        if not lead["control_breach_only"]:
            lead.pop("control_breach_only")
    return leads


def _hypotheses(dataset: str) -> list[dict]:
    """Scheme x target, best first; control-breach-only ones last (and only a few of them)."""
    try:
        rows = query_dicts(dataset, f"""
            SELECT acfe_branch AS scheme, target_type, target_id, target_name, round(score) AS score, rules,
                   n_entries, best_entry, control_breach_only
            FROM hypotheses WHERE best_entry != ''
            ORDER BY control_breach_only, score DESC LIMIT {HYPOTHESES_SHOWN}""")
    except Exception:  # noqa: BLE001 - pipeline not re-run yet
        return []
    for r in rows:
        if not r["control_breach_only"]:
            r.pop("control_breach_only")
    return rows


def _held_facts(dataset: str, run_id: str, only: set[str] | None = None) -> dict[str, dict]:
    """Facts of the entries this run holds (only those in `only`, if given: one lead need not read them all)."""
    out = {}
    held = runs.requested(dataset, run_id)
    for tx in sorted(held & only if only is not None else held):
        try:
            f = evidence.extract(dataset, tx)
        except Exception as e:  # noqa: BLE001 - AI reading failed: the free rule-based links still count
            links = hard_links.extract(dataset, tx)
            f = {"summary": f"AI reading failed ({e}); rule-based hard links only", "facts": [], "people": [],
                 "hard_links": links, "documents": []} if links else None
        if f:
            out[tx] = f
    return out


def _link_lines(f: dict) -> list[str]:
    return [f"{x['strength']}: {x['link_type']} {x['person_hint']}: {x['detail']}".replace("  ", " ")
            for x in f.get("hard_links", [])][:10]


def _context(dataset: str, run_id: str) -> dict:
    used, budget = _budget(dataset, run_id)
    held = _held_facts(dataset, run_id)
    history = [{"kind": s["kind"], "status": s["status"], "lead": s["payload"].get("lead_name") or s["payload"].get("lead_id"),
                "entries": s["payload"].get("transaction_ids", []), "outcome": s["result"].get("summary", "")}
               for s in steps(dataset, run_id)][-20:]
    runs.ensure(dataset)
    accused = query_dicts(dataset, f"SELECT name, correct FROM run_accusations WHERE run_id = {{r:String}} AND {runs.NOT_WITHDRAWN}", {"r": run_id})
    return {
        "budget": {"used": used, "limit": budget, "left": max(0, budget - used)},
        "leads": _leads(dataset),
        "hypotheses": _hypotheses(dataset),
        "documents_held": {tx: {"summary": f.get("summary"), "red_flags": [x["statement"] for x in f.get("facts", []) if x.get("red_flag")][:6],
                                "people": [f"{p['name']}: {p['involvement']}" for p in f.get("people", [])][:6],
                                "hard_links": _link_lines(f)}
                           for tx, f in held.items()},
        "steps_so_far": history,
        "accused_in_this_run": accused,
    }


def _ask(model: str, system: str, prompt: str, schema: type[BaseModel]) -> dict:
    res = llm.call(model, prompt, types.GenerateContentConfig(
        system_instruction=system, response_mime_type="application/json", response_schema=schema, temperature=0.2))
    return json.loads(res.text or "{}")


# ---------- the three operations ----------
def propose(dataset: str, run_id: str) -> dict:
    """Ask the model for the next step and store it as 'proposed'."""
    ensure(dataset)
    ctx = _context(dataset, run_id)
    if ctx["budget"]["left"] <= 0 and not ctx["documents_held"]:
        return _save(dataset, run_id, uuid.uuid4().hex[:10], "stop", "proposed",
                     {"action": "stop", "rationale": "The run's unit budget is used up."}, None)
    step = _ask(settings().gemini_model, SYSTEM_PLAN,
                "Current state of the investigation (JSON):\n" + json.dumps(ctx, default=str) +
                "\n\nPropose exactly one next step.", NextStep)
    held = runs.requested(dataset, run_id)
    if step.get("action") == "request":
        allowed = {p["entry"] for lead in ctx["leads"] for p in lead["picks"]} | {
            h["best_entry"] for h in ctx["hypotheses"]} | {
            r["entry_number"] for r in query_dicts(dataset, "SELECT DISTINCT entry_number FROM signals WHERE entry_number != ''")}
        ids = [t for t in step.get("transaction_ids", []) if t in allowed and t not in held][:3]
        ids = ids[: max(0, ctx["budget"]["left"])]
        if not ids:
            step = {"action": "stop", "rationale": "No requestable entry within the budget for the suggested lead.",
                    "lead_type": step.get("lead_type"), "lead_id": step.get("lead_id"), "lead_name": step.get("lead_name")}
        step["transaction_ids"] = ids
        step["cost"] = {"run_units": len(ids), "real_units": sum(1 for t in ids if PbcClient(dataset).cached(t) is None)}
    return _save(dataset, run_id, uuid.uuid4().hex[:10], step.get("action", "stop"), "proposed", step, None)


def _lead_entries(dataset: str, lead_type: str, lead_id: str) -> set[str]:
    if lead_type == "person":
        rows = query_dicts(dataset, "SELECT DISTINCT entry_number FROM person_signals WHERE person_id = {i:String}", {"i": lead_id})
        # entries whose documents show this person acting (document-actor leads, see autorun._document_actors)
        hard_links.ensure(dataset)
        rows += query_dicts(dataset, f"""SELECT DISTINCT transaction_id AS entry_number FROM {hard_links.current_sql()}
                                         WHERE extract(person_hint, 'p-[0-9]+') = {{i:String}}""", {"i": lead_id})
    elif lead_type == "pattern":  # a rule with no person or counterparty named, e.g. stock write-offs (R16)
        rows = query_dicts(dataset, "SELECT DISTINCT entry_number FROM signals_scored WHERE rule = {i:String}", {"i": lead_id})
    else:  # flagged entries of the counterparty, plus its other entries (a price-drift lead requests an unflagged invoice)
        rows = query_dicts(dataset, """SELECT entry_number FROM signals_scored WHERE cp = {i:String}
                                       UNION ALL SELECT entry_number FROM entry_counterparty WHERE counterparty = {i:String}""",
                           {"i": lead_id})
    return {r["entry_number"] for r in rows if r["entry_number"]}


def assess(dataset: str, run_id: str, lead_type: str, lead_id: str, lead_name: str = "",
           extra: set[str] | frozenset[str] = frozenset(), pattern: dict | None = None) -> dict:
    """Who is responsible for this lead, judged only on documents held in this run for this lead: its flagged
    entries plus `extra` (entries requested for it, e.g. its hypothesis picks or a settling entry)."""
    lead_entries = _lead_entries(dataset, lead_type, lead_id) | set(extra)
    held_ids = runs.requested(dataset, run_id)
    related = _held_facts(dataset, run_id, lead_entries)  # never another lead's documents (cross-case contamination)
    if not related:
        return {"recommendation": "request_more", "reasoning": "No documents held for this lead in this run yet.",
                "confidence": 0, "summary": "nothing to assess yet"}
    docs = {d["document_id"] for f in related.values() for d in f.get("documents", [])}
    target = bool(target_rules(dataset, set(related)))  # ledger signals of a target-driven scheme on these entries
    people = sorted({p.get("name", "") for f in related.values() for p in f.get("people", []) if p.get("name")})
    recs = records.context(dataset, people, [lead_name] if lead_type == "counterparty" else [], motive=target)
    docs |= recs["ids"]
    prompt = (f"Lead: {lead_type} {lead_name or lead_id} ({lead_id}).\nExtracted facts per entry (JSON):\n"
              + json.dumps(related, default=str)[:60_000]
              + "\n\nCompany records (free; cite by id):\n" + json.dumps(recs["documents"], default=str)
              + (("\n\nPATTERN under assessment (JSON): the same person did the same kind of act on all these entries of "
                  "different counterparties. Judge the whole pattern: an innocent explanation counts only if it holds for "
                  "EVERY entry (a contract for one customer does not explain the others); compare with the role normal "
                  "(peers with the same title) instead of assuming the act is routine.\n" + json.dumps(pattern, default=str))
                 if pattern else "")
              + f"\nDocument ids you may cite: {sorted(docs)}")
    a = _ask(settings().gemini_model, SYSTEM_ASSESS, prompt, Assessment)
    a["document_ids"] = [d for d in a.get("document_ids", []) if d in docs][:20]
    for k in ("knowledge", "benefit", "concealment", "motive", "overclaim"):
        if isinstance(a.get(k), dict):
            a[k]["document_ids"] = [d for d in a[k].get("document_ids", []) if d in docs]
    a["transaction_ids"] = [t for t in a.get("transaction_ids", []) if t in held_ids or t in lead_entries][:100]
    if a.get("recommendation") == "drop" and any(x.get("link_type") == "STAFF_WARNING" for f in related.values()
                                                  for x in f.get("hard_links", [])):
        a["recommendation"] = "request_more"  # staff saw something off: never drop on the first entry
        a["drop_blocked"] = "a staff warning in the correspondence: look at a second entry before dropping"
    # Resolve the responsible person against the staff directory.
    name = (a.get("responsible_name") or "").strip()
    match = query_dicts(dataset, "SELECT person_id, employee_no, title FROM people WHERE name = {n:String} OR person_id = {p:String} LIMIT 1",
                        {"n": name, "p": a.get("responsible_person_id", "")}) if name else []
    if match:
        a["responsible_person_id"], a["employee_no"], a["title"] = match[0]["person_id"], match[0]["employee_no"], match[0]["title"]
    co = []
    for c in a.get("also_responsible") or []:  # other people who took part: each resolved, each with their own act
        m = query_dicts(dataset, "SELECT person_id, title FROM people WHERE name = {n:String} OR person_id = {p:String} LIMIT 1",
                        {"n": (c.get("name") or "").strip(), "p": c.get("person_id", "")})
        if m and m[0]["person_id"] != a.get("responsible_person_id"):
            co.append({**c, "person_id": m[0]["person_id"], "title": m[0]["title"],
                       "document_ids": [d for d in c.get("document_ids", []) if d in docs]})
    a["also_responsible"] = co
    a["target_rules"] = target_rules(dataset, set(related))
    if pattern:
        a["pattern"], a["role_normal"] = {k: v for k, v in pattern.items() if k != "role_normal"}, pattern.get("role_normal")
        if not (a.get("responsible_name") or "").strip() and lead_type == "person":  # the case stays about the pattern's person
            p = query_dicts(dataset, "SELECT name, employee_no, title FROM people WHERE person_id = {p:String}", {"p": lead_id})
            if p:
                a.update(responsible_name=p[0]["name"], responsible_person_id=lead_id, employee_no=p[0]["employee_no"],
                         title=p[0]["title"], responsible_from_pattern=True)
    a["mentioned_entries"], a["named_people"] = _mentions(dataset, related, held_ids)
    _hard_link_check(dataset, a, related)
    a["summary"] = (f"{name or 'Nobody'} · {a.get('recommendation')} · confidence {a.get('confidence', 0):.0%}")
    return a


ENTRY_ID = re.compile(r"\b[A-Z]{2,4}-\d{4}-\d{4,}\b")


def _mentions(dataset: str, related: dict[str, dict], held: set[str]) -> tuple[list[str], list[str]]:
    """Entries the documents themselves quote (a payee's first payment, a credited invoice's journal, a reissued
    invoice) that exist in the ledger and are not held yet, and staff the documents name. Lets a follow-up request
    what the documents point at, never an id the model made up."""
    text = json.dumps(related, default=str)
    ids = sorted({m for m in ENTRY_ID.findall(text)} - held - set(related))[:50]
    found = [r["entry_number"] for r in query_dicts(dataset, "SELECT entry_number FROM entries WHERE entry_number IN {t:Array(String)}",
                                                     {"t": ids})] if ids else []
    pids = sorted({m for m in re.findall(r"\bp-\d+\b", text)})[:30]
    return sorted(found), pids


# Ledger rules that point at books made to look better (our own rule catalog, the same for every dataset):
# year-end sales credited after period end / unshipped / per sales rep, assets debited outside a purchase,
# stock adjustments and write-offs, period-end manual journals.
TARGET_RULES = {"R12", "R12b", "R12c", "R15", "R16", "R17", "R17b", "R19", "R19t"}
TARGET_BRANCH = "Financial statement"


def target_rules(dataset: str, txs: set[str]) -> list[str]:
    """Target-driven rules fired on these entries (one query)."""
    if not txs:
        return []
    try:
        rows = query_dicts(dataset, """SELECT DISTINCT rule, acfe_branch FROM signals_scored
                                       WHERE entry_number IN {t:Array(String)}""", {"t": sorted(txs)})
    except Exception:  # noqa: BLE001 - pipeline not run yet
        return []
    return sorted({r["rule"] for r in rows if r["rule"] in TARGET_RULES or r["acfe_branch"] == TARGET_BRANCH})


def _hard_link_check(dataset: str, a: dict, related: dict[str, dict]) -> None:
    """Hard link or no accusation: list the rule-based hard links naming the person; without any, warn, and
    hold back an accusation of someone whose only ledger signals are control breaches."""
    pid, name = a.get("responsible_person_id") or "", (a.get("responsible_name") or "").strip()
    if not name and not pid:
        return
    from .autorun import _names
    mine = [x for f in related.values() for x in f.get("hard_links", [])
            if x.get("strength") == "hard" and _names(x, pid, name)]
    a["hard_links"] = mine
    # Every document link on the case's entries (any person, hard or soft): the verdict checks who acted from these.
    a["links"] = [x for f in related.values() for x in f.get("hard_links", [])][:80]
    if mine or a.get("recommendation") != "accuse":
        return
    if a.get("scheme_kind") == "books_misstated":  # nobody pockets money: the verdict's own standard applies
        a["hard_link_warning"] = ("Books made to look better: no money tie expected. Check the act, the motive (target, "
                                  "bonus, covenant) and the reversal after period end before sending.")
        return
    rows = query_dicts(dataset, "SELECT control_breach_only FROM person_scores WHERE person_id = {p:String}", {"p": pid}) if pid else []
    if rows and rows[0]["control_breach_only"]:
        a["recommendation"] = "request_more"
        a["hard_link_warning"] = ("Held back: no document ties money to this person and their only ledger signals are "
                                  "control breaches (self-approval, over-limit or undelegated approval).")
    else:
        a["hard_link_warning"] = ("No rule-based hard link names this person. Check that a document ties the money "
                                  "to them (account, address, household, registry, record or bank change) before sending.")


def approve(dataset: str, run_id: str, step_id: str) -> dict:
    """Carry out a proposed step. Requests spend run units (and real units if new to the team)."""
    s = _step(dataset, run_id, step_id)
    if s["status"] != "proposed":
        return s
    p = s["payload"]
    created = datetime.fromisoformat(str(s["created_at"])).replace(tzinfo=UTC)
    try:
        if s["kind"] == "request":
            used, budget = _budget(dataset, run_id)
            have = runs.requested(dataset, run_id)
            ids = [t for t in p.get("transaction_ids", []) if t not in have][: max(0, budget - used)]
            results = PbcClient(dataset).fetch(ids) if ids else []
            runs.record(dataset, run_id, results)
            facts = {r.transaction_id: evidence.extract(dataset, r.transaction_id) for r in results if r.status == "ready"}
            result = {"summary": "; ".join(f"{tx}: {(f or {}).get('summary', 'no documents')}" for tx, f in facts.items())[:1500],
                      "requested": ids, "documents": sum(len(r.documents) for r in results)}
        elif s["kind"] == "assess":
            result = assess(dataset, run_id, p.get("lead_type", ""), p.get("lead_id", ""), p.get("lead_name", ""))
        else:
            result = {"summary": p.get("rationale", "stopped")}
        return _save(dataset, run_id, step_id, s["kind"], "done", p, result, created)
    except Exception as e:  # noqa: BLE001 - surface the failure on the step, keep the run usable
        return _save(dataset, run_id, step_id, s["kind"], "failed", p, {"summary": f"failed: {e}"}, created)


def skip(dataset: str, run_id: str, step_id: str) -> dict:
    s = _step(dataset, run_id, step_id)
    created = datetime.fromisoformat(str(s["created_at"])).replace(tzinfo=UTC)
    return _save(dataset, run_id, step_id, s["kind"], "skipped", s["payload"], {"summary": "skipped by a person"}, created)


def autopilot(dataset: str, run_id: str, max_steps: int = 5) -> list[dict]:
    """Propose and carry out up to max_steps steps within the run's budget. Never accuses."""
    done = []
    for _ in range(max(1, min(max_steps, 15))):
        s = propose(dataset, run_id)
        if s["kind"] == "stop":
            done.append(s)
            break
        done.append(approve(dataset, run_id, s["step_id"]))
        used, budget = _budget(dataset, run_id)
        if used >= budget and s["kind"] == "request":
            continue  # budget spent: next proposals can still assess what we hold
    return done
