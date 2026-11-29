"""Case file: everything behind one investigation case, laid out as a trail an auditor can follow.

lead (why it was flagged) -> entries requested (ledger summary) -> documents (what each shows) -> checks -> verdict.
Free: reads stored results only.
"""

from __future__ import annotations

import json
import re

from . import evidence, hard_links, runs
from .db import client, query_dicts
from .pbc_client import PbcClient


def _headline(dataset: str, run_id: str, case_id: str, a: dict) -> str:
    """One plain sentence for the case. Older cases have none: write it once from the reasoning and keep it."""
    if a.get("headline"):
        return a["headline"]
    text = a.get("reasoning") or ""
    try:
        from .config import settings
        from .llm import generate
        h = generate("Rewrite as ONE plain sentence a non-auditor understands: who did what, with how much money, how. "
                     "No ids, no document numbers.\n\n" + text[:3000], model=settings().gemini_fast_model).strip()
    except Exception:  # noqa: BLE001 - fall back to the first sentence
        h = re.split(r"(?<![A-Z])[.!?]\s", re.sub(r"\s*\((?:p-\d+|doc-[0-9a-f]+)\)", "", text), maxsplit=1)[0]
    a["headline"] = h[:400]
    client(dataset).command(
        "ALTER TABLE run_cases UPDATE assessment = {a:String} WHERE run_id = {r:String} AND case_id = {c:String}",
        parameters={"a": json.dumps(a, default=str), "r": run_id, "c": case_id})
    return a["headline"]


def _why_flagged(dataset: str, lead_type: str, lead_id: str) -> list[dict]:
    if lead_type == "person":
        src = "SELECT rule, entry_number FROM person_signals WHERE person_id = {i:String}"
    elif lead_type == "pattern":  # rule-level hypothesis (e.g. stock write-offs): the rule itself
        src = "SELECT rule, entry_number FROM signals_scored WHERE rule = {i:String}"
    else:
        src = "SELECT rule, entry_number FROM signals_scored WHERE cp = {i:String}"
    return query_dicts(dataset, f"""
        SELECT s.rule AS rule, c.title AS title, c.weight AS weight, c.innocent AS innocent, uniqExact(s.entry_number) AS hits
        FROM ({src}) s JOIN rule_catalog c ON c.rule = s.rule
        GROUP BY ALL HAVING c.weight > 0 ORDER BY c.weight DESC, hits DESC LIMIT 6""", {"i": lead_id})



# Document links that show the person's own act or tie the money to them: held entries of the same counterparty
# carrying one belong to the same scheme.
SCHEME_LINKS = {"REQUESTED_AND_ACCEPTED", "HOLDER_AT_STAFF_ADDRESS", "HOLDER_IS_HOUSEHOLD", "HOLDER_IS_OTHER_STAFF",
                "OWNER_IS_STAFF", "OWNER_IS_HOUSEHOLD", "PAYEE_IDENTITY_MISMATCH", "DIVERTED_TO_OTHER_HOLDER",
                "HOLD_RELEASED_BY", "APPROVAL_SET_BY_OTHER", "BANK_DETAILS_CHANGED_BY"}


def scheme_entries(dataset: str, person_id: str, seeds: list[str], cap: int = 100) -> tuple[list[str], str]:
    """The seeds plus their sibling entries of the same scheme, from the free ledger only (no units):
    wires to the same payee by the same preparer, every payslip of the same (other) employee record, the person's own
    expense claims a rule flags, and the duplicated invoices of the same supplier. An accusation counts when at least
    one cited entry is part of what the person did, so the whole scheme is cited, not one sample entry.
    Returns (entries, note for the reasoning). Never raises: on any error the seeds are returned unchanged."""
    seeds = list(dict.fromkeys(seeds))
    if not seeds:
        return seeds, ""
    extra: dict[str, list[str]] = {}
    try:
        p = {"s": seeds, "p": person_id}
        extra["wires to the same payee by the same preparer"] = [r["e"] for r in query_dicts(dataset, """
            SELECT w.entry_number AS e FROM wire_payments w
            WHERE (w.payee_raw, w.preparer_id) IN (SELECT payee_raw, preparer_id FROM wire_payments
                                                   WHERE entry_number IN {s:Array(String)} AND payee_raw != '')
            ORDER BY w.posting_date""", p)]
        extra["payslips of the same employee record"] = [r["e"] for r in query_dicts(dataset, """
            SELECT y.entry_number AS e FROM payroll y
            WHERE y.employee_id IN (SELECT employee_id FROM payroll WHERE entry_number IN {s:Array(String)}
                                    AND employee_id != {p:String} AND employee_id != '')
            ORDER BY y.posting_date""", p)]
        extra["the person's own flagged expense claims"] = [r["e"] for r in query_dicts(dataset, """
            SELECT DISTINCT c.entry_number AS e FROM expense_claims c
            JOIN signals_rules s ON s.entry_number = c.entry_number AND s.rule LIKE 'R09%'
            WHERE c.employee_id = {p:String} AND {p:String} IN (SELECT employee_id FROM expense_claims
                                                               WHERE entry_number IN {s:Array(String)})
            ORDER BY e""", p)]
        extra["duplicated invoices of the same supplier"] = [r["e"] for r in query_dicts(dataset, """
            SELECT DISTINCT s.entry_number AS e FROM signals_rules s
            WHERE s.rule IN ('R02', 'R02b') AND s.counterparty != '' AND s.counterparty IN (
                SELECT counterparty FROM signals_rules WHERE rule IN ('R02', 'R02b') AND entry_number IN {s:Array(String)})
            ORDER BY e""", p)]
        from . import hard_links
        extra["held entries of the same counterparty whose documents show this person's act"] = [r["e"] for r in query_dicts(
            dataset, f"""
            SELECT DISTINCT h.transaction_id AS e FROM {hard_links.current_sql()} h
            JOIN entry_counterparty c ON c.entry_number = h.transaction_id
            WHERE position(h.person_hint, {{p:String}}) > 0 AND h.link_type IN {{k:Array(String)}}
              AND c.counterparty IN (SELECT counterparty FROM entry_counterparty WHERE entry_number IN {{s:Array(String)}})
            ORDER BY e""", {**p, "k": sorted(SCHEME_LINKS)})]
    except Exception as e:  # noqa: BLE001 - the case page must never fail on this
        print(f"[casefile] sibling entries unavailable: {e}")
        return seeds, ""
    out, notes = list(seeds), []
    for label, found in extra.items():
        new = [e for e in found if e and e not in out][: max(0, cap - len(out))]
        if new:
            out += new
            notes.append(f"{len(new)} {label}")
    note = (" Further ledger entries of the same scheme are cited (" + "; ".join(notes) + ").") if notes else ""
    return out, note


def _draft(dataset: str, person_id: str, a: dict) -> dict:
    """The accusation draft: the AI's reasoning and documents, with the whole scheme's entries cited."""
    txs, note = scheme_entries(dataset, person_id, a.get("transaction_ids", [])) if person_id else (a.get("transaction_ids", []), "")
    reasoning = a.get("reasoning", "")
    if note and reasoning and len(reasoning) + len(note) <= 4000:
        reasoning = reasoning.rstrip() + note
    return {"person_id": person_id, "reasoning": reasoning, "transaction_ids": txs, "document_ids": a.get("document_ids", []),
            "sample_entries": a.get("transaction_ids", [])}


def case(dataset: str, run_id: str, case_id: str) -> dict:
    rows = query_dicts(dataset, """SELECT * FROM run_cases FINAL WHERE run_id = {r:String} AND case_id = {c:String}
                                   ORDER BY updated_at DESC LIMIT 1""", {"r": run_id, "c": case_id})
    if not rows:
        raise KeyError(case_id)
    c = rows[0]
    a = json.loads(c["assessment"])
    held = runs.requested(dataset, run_id)

    # Entries in the trail: the ones the case cites, plus those requested for its lead, held ones first.
    lead_entries = [r["entry_number"] for r in query_dicts(dataset, """
        SELECT DISTINCT entry_number FROM run_leads FINAL ARRAY JOIN JSONExtract(result, 'entries', 'Array(String)') AS entry_number
        WHERE run_id = {r:String} AND lead_id = {l:String}""", {"r": run_id, "l": c["lead_id"]})]
    cited = list(dict.fromkeys([*a.get("transaction_ids", []), *[e for e in lead_entries if e in held]]))
    txs = [t for t in cited if t in held] + [t for t in cited if t not in held]
    ledger = {r["entry_number"]: r for r in query_dicts(dataset, """
        SELECT e.entry_number AS entry_number, e.posting_date AS date, e.source AS source, e.memo AS memo, e.amount AS amount,
               e.preparer AS preparer, e.approver AS approver
        FROM entries e WHERE e.entry_number IN {t:Array(String)}""", {"t": txs or [""]})}
    links = hard_links._stored(dataset, txs) if txs else {}
    # Links stored by an older parser version are not returned by _stored: recompute them (free, from held documents).
    for tx in [t for t in txs[:30] if t in held and t not in links]:
        links[tx] = hard_links.extract(dataset, tx)
    client = PbcClient(dataset)
    cited_docs = set(a.get("document_ids", []))
    trail, documents = [], {}
    for tx in txs[:30]:
        facts = evidence.cached(dataset, tx) if tx in held else None
        payload = client.cached(tx) if tx in held else None
        by_doc: dict[str, list[dict]] = {}
        for f in (facts or {}).get("facts", []):
            by_doc.setdefault(f.get("document_id", ""), []).append({"statement": f["statement"], "red_flag": f.get("red_flag", False)})
        docs = []
        for d in (payload or {}).get("documents", []):
            entry = {"document_id": d["document_id"], "filename": d["filename"], "kind": hard_links.doc_type(d["filename"]),
                     "shows": by_doc.get(d["document_id"], []), "cited": d["document_id"] in cited_docs}
            docs.append(entry)
            documents[d["document_id"]] = {**entry, "transaction_id": tx}
        docs.sort(key=lambda x: (not x["cited"], not any(s["red_flag"] for s in x["shows"]), not x["shows"]))
        trail.append({"transaction_id": tx, "held": tx in held, "ledger": ledger.get(tx), "summary": (facts or {}).get("summary", ""),
                      "documents": docs, "hard_links": links.get(tx, []),
                      "people": (facts or {}).get("people", [])})

    def crit(k: str) -> dict:
        x = a.get(k) or {}
        return {"met": bool(x.get("met")), "evidence": x.get("evidence", ""),
                "documents": [documents.get(d, {"document_id": d, "filename": d}) for d in x.get("document_ids", [])]}

    runs.ensure(dataset)
    accused = query_dicts(dataset, f"""SELECT run_id, correct, at FROM run_accusations WHERE person_id = {{p:String}} AND {runs.NOT_WITHDRAWN}
                                      ORDER BY at DESC LIMIT 1""", {"p": c["person_id"]}) if c["person_id"] else []
    person = query_dicts(dataset, "SELECT name, title, department FROM people WHERE person_id = {p:String}",
                         {"p": c["person_id"]}) if c["person_id"] else []
    return {
        "case_id": case_id, "verdict": c["verdict"], "reason": c["reason"], "confidence": c["confidence"],
        "person": {"person_id": c["person_id"], "name": c["person_name"], **(person[0] if person else {})},
        "headline": _headline(dataset, run_id, case_id, a),
        "lead": {"type": c["lead_type"], "id": c["lead_id"], "name": c["lead_name"], "also_via": a.get("also_via", []),
                 "why_flagged": _why_flagged(dataset, c["lead_type"], c["lead_id"])},
        "checks": {"knowledge": crit("knowledge"), "money_link": crit("benefit"), "concealment": crit("concealment")},
        "money_link_from_document": a.get("money_link_from_document", ""),
        "bystanders": a.get("bystanders", []),
        "trial": a.get("trial"),
        "scheme_kind": a.get("scheme_kind", "money_taken"),
        "motive": a.get("motive"),
        "co_responsible": a.get("co_with", []),
        "trail": trail,
        "draft": _draft(dataset, c["person_id"], a),
        "accused": accused[0] if accused else None,
        "assessment": a,
    }
