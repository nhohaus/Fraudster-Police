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
        "draft": {"person_id": c["person_id"], "reasoning": a.get("reasoning", ""), "transaction_ids": a.get("transaction_ids", []),
                  "document_ids": a.get("document_ids", [])},
        "accused": accused[0] if accused else None,
        "assessment": a,
    }
