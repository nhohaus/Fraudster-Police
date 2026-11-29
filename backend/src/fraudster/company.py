"""Read-only views of the company for the UI: policies, organisation, the people in a case with what is
normal for their role, investigation coverage and soft warnings on dismissed leads.

Nothing here spends units or calls an AI: it reads loaded records, the ledger and stored run results.
Everything is generic over the records that exist (the final company has other policies and more staff).
"""

from __future__ import annotations

import html
import json
import re
import statistics
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from . import hard_links, runs
from .config import settings
from .db import query_dicts
from .download import ensure_records
from .pbc_client import PbcClient

router = APIRouter(prefix="/api")
PID = re.compile(r"p-\d{5}")


def links_for(dataset: str, txs: list[str], recompute: int = 40) -> dict[str, list[dict]]:
    """Stored hard links; entries whose links were stored by an older parser are recomputed (free, from held documents)."""
    out = hard_links._stored(dataset, txs) if txs else {}
    for tx in [t for t in txs if t not in out][:recompute]:
        found = hard_links.extract(dataset, tx)
        if found:
            out[tx] = found
    return out


def _ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    ensure_records(d)
    return d


def _records(dataset: str) -> Path:
    ensure_records(dataset, wait=30)
    return settings().data_dir / dataset / "records"


@lru_cache(maxsize=8)
def _tables(dataset: str) -> frozenset[str]:
    return frozenset(r["name"] for r in query_dicts(dataset, "SELECT name FROM system.tables WHERE database = currentDatabase()"))


def _first_table(dataset: str, *names: str) -> str | None:
    return next((n for n in names if n in _tables(dataset)), None)


# ---------------------------------------------------------------- policies

def _policy_key(path: str) -> str:
    """POL-EXP.html and policy-exp.pdf are the same policy."""
    stem = Path(path).stem.lower()
    return re.sub(r"^(pol|policy)[-_]", "", stem)


def parse_policy_html(raw: str) -> dict:
    """Title, header facts (owner, effective date) and the rules (heading -> text) of a policy page."""
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
    clean = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()
    title = clean(m.group(1)) if (m := re.search(r"<h1[^>]*>(.*?)</h1>", raw, re.DOTALL)) else ""
    meta = {clean(k): clean(v) for k, v in re.findall(
        r'class="lb"[^>]*>(.*?)</div>\s*<div[^>]*class="vl"[^>]*>(.*?)</div>', raw, re.DOTALL)}
    body = raw.split("</h1>", 1)[-1]
    parts = re.split(r"<h[2-4][^>]*>(.*?)</h[2-4]>", body, flags=re.DOTALL)
    rules = [{"rule": clean(parts[i]), "text": clean(parts[i + 1])[:600]} for i in range(1, len(parts) - 1, 2)
             if clean(parts[i]) and clean(parts[i + 1])]
    return {"title": title, "meta": meta, "rules": rules}


@router.get("/company/policies")
def policies(dataset: str | None = None):
    """Every policy document loaded for the company, with its rules in plain words and the source files."""
    d = _ds(dataset)
    rows = query_dicts(d, """SELECT path, kind, title FROM records_index
        WHERE kind = 'policy' OR (kind = 'company' AND (path ILIKE '%polic%' OR title ILIKE '%polic%' OR title ILIKE '%manual%'))
        ORDER BY path""")
    out: dict[str, dict] = {}
    for r in rows:
        key = _policy_key(r["path"])
        p = out.setdefault(key, {"key": key, "title": "", "meta": {}, "rules": [], "files": []})
        p["files"].append({"path": r["path"], "kind": Path(r["path"]).suffix.lstrip(".").lower()})
        if not p["title"] or r["title"] not in ("Company policy", ""):
            p["title"] = p["title"] or r["title"]
            if r["title"] not in ("Company policy", ""):
                p["title"] = r["title"]
        f = _records(d) / r["path"]
        if f.suffix.lower() in (".html", ".htm") and f.is_file():
            parsed = parse_policy_html(f.read_text(errors="replace"))
            p["title"] = parsed["title"] or p["title"]
            p["meta"] = parsed["meta"] or p["meta"]
            p["rules"] = parsed["rules"] or p["rules"]
            p["source"] = r["path"]
    for p in out.values():
        p.setdefault("source", next((f["path"] for f in p["files"]), ""))
        if not p["rules"] and p["source"].lower().endswith((".html", ".htm", ".txt", ".csv")):
            text = hard_links.doc_text(_records(d) / p["source"])
            p["rules"] = [{"rule": "Text", "text": re.sub(r"\s+", " ", text)[:1200]}]
    authority = _first_table(d, "rec_company_authority_matrix", "rec_authority_matrix")
    rights = _first_table(d, "rec_company_access_rights", "rec_access_rights")
    return {
        "policies": sorted(out.values(), key=lambda p: (not p["rules"], p["title"])),
        "authority": query_dicts(d, f"SELECT * FROM {authority}") if authority else [],
        "access_rights": query_dicts(d, f"SELECT * FROM {rights}") if rights else [],
        "delegations": delegations(d, limit=500),
    }


def delegations(dataset: str, person_id: str = "", limit: int = 50) -> list[dict]:
    t = _first_table(dataset, "rec_delegations")
    if not t:
        return []
    rows = query_dicts(dataset, f"""SELECT * FROM {t} WHERE {{p:String}} = '' OR positionCaseInsensitive(concat(`From`, `To`), {{p:String}}) > 0
                                     ORDER BY `Valid from` LIMIT {{n:UInt32}}""", {"p": person_id, "n": limit})
    return [{k.lower().replace(" ", "_"): v for k, v in r.items() if not k.startswith("_")} | {"source": r.get("_path", "")} for r in rows]


# ---------------------------------------------------------------- organisation

@router.get("/runs/{run_id}/org")
def org(run_id: str, dataset: str | None = None):
    """The whole staff list with managers, limits and how each person stands in the investigation (flat; the UI builds the tree)."""
    d = _ds(dataset)
    people = query_dicts(d, """SELECT p.person_id AS person_id, p.name AS name, p.title AS title, p.department AS department, p.site AS site,
                                      p.manager_id AS manager_id, p.approval_limit AS approval_limit, p.unlimited AS unlimited,
                                      ifNull(s.score, 0) AS score
                               FROM people p LEFT JOIN person_scores s ON s.person_id = p.person_id ORDER BY p.department, p.name""")
    verdicts = {r["person_id"]: r["v"] for r in query_dicts(d, """
        SELECT person_id, argMax(verdict, multiIf(verdict = 'suggested', 3, verdict = 'review', 2, 1)) AS v
        FROM run_cases FINAL WHERE run_id = {r:String} AND person_id != '' GROUP BY person_id""", {"r": run_id})} \
        if "run_cases" in _tables(d) else {}
    runs.ensure(d)
    accused = {r["person_id"]: r["correct"] for r in query_dicts(d, f"""
        SELECT person_id, argMax(correct, at) AS correct FROM run_accusations WHERE {runs.NOT_WITHDRAWN} GROUP BY person_id""")}
    for p in people:
        p["verdict"] = verdicts.get(p["person_id"], "")
        p["accused"] = accused.get(p["person_id"], None) if p["person_id"] in accused else None
        p["was_accused"] = p["person_id"] in accused
    return {"people": people}


# ---------------------------------------------------------------- role normals

@lru_cache(maxsize=4)
def _activity(dataset: str) -> dict[str, dict]:
    """Per person: entries prepared / approved, amounts and main sources (whole ledger, cached)."""
    rows = query_dicts(dataset, """
        SELECT pid, sum(prep) AS prepared, sum(appr) AS approved, sumIf(amt, appr = 1) AS approved_amount,
               maxIf(amt, appr = 1) AS max_approved, sumIf(amt, prep = 1) AS prepared_amount,
               topKIf(3)(source, prep = 1) AS prep_sources, topKIf(3)(source, appr = 1) AS appr_sources
        FROM (SELECT preparer_id AS pid, 1 AS prep, 0 AS appr, abs(amount) AS amt, source FROM entries WHERE preparer_id != ''
              UNION ALL SELECT approver_id, 0, 1, abs(amount), source FROM entries WHERE approver_id != '')
        GROUP BY pid""")
    return {r["pid"]: r for r in rows}


@lru_cache(maxsize=4)
def _title_normals(dataset: str) -> dict[str, dict]:
    act = _activity(dataset)
    by_title: dict[str, list[dict]] = {}
    for p in query_dicts(dataset, "SELECT person_id, title FROM people"):
        by_title.setdefault(p["title"], []).append(act.get(p["person_id"], {}))
    med = lambda xs: float(statistics.median(xs)) if xs else 0.0
    return {t: {"people": len(xs), "prepared": med([x.get("prepared", 0) for x in xs]),
                "approved": med([x.get("approved", 0) for x in xs]),
                "max_approved": med([x.get("max_approved", 0) or 0 for x in xs])} for t, xs in by_title.items()}


RIGHT_NEEDED = {  # what an action needs, as words that appear in the access-rights listing
    "BANK_DETAILS_CHANGED_BY": ("bank details", "bank notice", "supplier master"),
    "ACCOUNT_KEYED_BY": ("bank details", "supplier master", "employee record"),
    "RECORD_CREATED_BY": ("supplier master", "employee record", "onboarding"),
    "SUPPLIER_ONBOARDED_BY": ("supplier master", "onboarding"),
    "CONTROL_OVERRIDDEN_BY": ("override",),
    "LEAVER_REACTIVATED_BY": ("payroll status", "employee record"),
    "APPROVAL_SET_BY_OTHER": ("journal approval outside workflow",),
    "SELF_APPROVAL_RECORDED": ("journal approval outside workflow",),
}
ACTION_WORDS = {
    "BANK_DETAILS_CHANGED_BY": "changed bank details", "ACCOUNT_KEYED_BY": "keyed a payee bank account",
    "RECORD_CREATED_BY": "created a record", "SUPPLIER_ONBOARDED_BY": "set up a supplier", "CONTROL_OVERRIDDEN_BY": "overrode a control",
    "LEAVER_REACTIVATED_BY": "reactivated a leaver", "APPROVAL_SET_BY_OTHER": "set an approval under someone else's id",
    "SELF_APPROVAL_RECORDED": "approved their own entry", "REQUESTED_AND_ACCEPTED": "requested and accepted the goods",
    "CLAIM_SUBMITTED_BY": "submitted the claim", "INSTRUCTION_BY": "wrote the instruction", "HOLDER_IS_HOUSEHOLD": "their household holds the account",
    "HOLDER_AT_STAFF_ADDRESS": "the account holder lives at their address", "ACCOUNT_FIRST_PAID_FOR_OTHER": "the account is their own pay account",
    "OWNER_IS_STAFF": "owns the payee", "OWNER_IS_HOUSEHOLD": "their household owns the payee",
}


def _a(title: str) -> str:
    return f"{'an' if title[:1].lower() in 'aeiou' else 'a'} {title}"


def _ratio_line(verb: str, mine: float, typical: float, title: str) -> str | None:
    if mine >= 5 and typical == 0:
        return f"{verb} {int(mine)} entries; {_a(title)} typically {verb} none"
    if typical and mine >= 5 and mine / typical >= 2:
        return f"{verb} {mine / typical:.1f}× the entries typical for {_a(title)} ({int(mine)} vs median {typical:g})"
    return None


def profile(dataset: str, pid: str, people: dict[str, dict], rights: dict[str, list[str]],
            acts: list[dict], approvals: list[dict], approvals_set_by_other: set[str]) -> dict:
    p = people.get(pid, {"person_id": pid, "name": pid, "title": "", "department": "", "manager_id": ""})
    chain, seen, m = [], {pid}, p.get("manager_id")
    while m and m not in seen and len(chain) < 10:
        seen.add(m)
        mp = people.get(m)
        if not mp:
            break
        chain.append({"person_id": m, "name": mp["name"], "title": mp["title"]})
        m = mp.get("manager_id")
    a = _activity(dataset).get(pid, {})
    n = _title_normals(dataset).get(p.get("title", ""), {})
    my_rights = rights.get(p.get("title", ""), [])
    title = p.get("title") or "person in this role"
    lines: list[str] = []
    for verb, k in (("approved", "approved"), ("prepared", "prepared")):
        if line := _ratio_line(verb, float(a.get(k, 0) or 0), float(n.get(k, 0) or 0), title):
            lines.append(line)
    limit = None if p.get("unlimited") else p.get("approval_limit")
    over = [x for x in approvals if limit is not None and abs(float(x["amount"] or 0)) > float(limit)]
    for x in over[:3]:
        amt = abs(float(x["amount"]))
        lines.insert(0, f"approved {x['entry_number']} ({amt:,.2f}) with no approval authority" if not float(limit)
                     else f"approved {x['entry_number']} for {amt:,.2f}, above their limit of {float(limit):,.2f}")
    outside = []
    for act in acts:
        need = RIGHT_NEEDED.get(act["link_type"])
        if need and not any(w in r.lower() for r in my_rights for w in need):
            outside.append(ACTION_WORDS.get(act["link_type"], act["link_type"].lower()))
    for o in dict.fromkeys(outside):
        lines.insert(0, f"{o}, which {_a(title)} has no access right to do")
    named_only = [x["entry_number"] for x in approvals if x["entry_number"] in approvals_set_by_other]
    if named_only:
        lines.append(f"named as approver of {', '.join(named_only[:3])}, but the change history shows someone else set it")
    return {
        "person_id": pid, "name": p.get("name", pid), "title": p.get("title", ""), "department": p.get("department", ""),
        "site": p.get("site", ""), "approval_limit": limit, "unlimited": bool(p.get("unlimited")), "chain": chain,
        "rights": my_rights, "delegations": delegations(dataset, pid, limit=8),
        "activity": {k: a.get(k, 0) for k in ("prepared", "approved", "approved_amount", "max_approved", "prepared_amount")}
                    | {"prep_sources": a.get("prep_sources", []), "appr_sources": a.get("appr_sources", [])},
        "normal": n, "acts": acts, "approvals": approvals, "named_only": named_only,
        "deviations": lines or [f"within the normal range for {_a(title)}"],
        "deviates": bool(lines),
    }


@router.get("/runs/{run_id}/cases/{case_id}/people")
def case_people(run_id: str, case_id: str, dataset: str | None = None, limit: int = Query(12, ge=1, le=40)):
    """The people involved in one case with reporting lines, responsibilities and role normals."""
    d = _ds(dataset)
    rows = query_dicts(d, """SELECT person_id, person_name, assessment FROM run_cases FINAL
                             WHERE run_id = {r:String} AND case_id = {c:String} ORDER BY updated_at DESC LIMIT 1""",
                       {"r": run_id, "c": case_id})
    if not rows:
        raise HTTPException(404, "unknown case")
    c, a = rows[0], json.loads(rows[0]["assessment"])
    txs = list(dict.fromkeys(a.get("transaction_ids") or []))[:30]
    people = {p["person_id"]: p for p in query_dicts(d, "SELECT * FROM people")}
    by_name = {p["name"].lower(): pid for pid, p in people.items()}
    entries = query_dicts(d, """SELECT entry_number, posting_date, source, amount, preparer_id, approver_id
                                FROM entries WHERE entry_number IN {t:Array(String)}""", {"t": txs or [""]})
    links = [x for xs in links_for(d, txs).values() for x in xs]
    set_by_other = {x["transaction_id"] for x in links if x["link_type"] == "APPROVAL_SET_BY_OTHER"}
    order: list[str] = []
    add = lambda pid: pid and pid in people and pid not in order and order.append(pid)
    add(c["person_id"])
    for x in links:
        for pid in PID.findall(x.get("person_hint", "")):
            add(pid)
    for b in a.get("bystanders") or []:
        add(by_name.get(str(b.get("name", "")).lower(), ""))
    for e in entries:
        add(e["preparer_id"])
        add(e["approver_id"])
    rights: dict[str, list[str]] = {}
    if rt := _first_table(d, "rec_company_access_rights", "rec_access_rights"):
        for r in query_dicts(d, f"SELECT Title, `Right` FROM {rt}"):
            rights.setdefault(r["Title"], []).append(r["Right"])
    out = []
    for pid in order[:limit]:
        acts = [{"link_type": x["link_type"], "transaction_id": x["transaction_id"], "detail": x["detail"], "strength": x["strength"]}
                for x in links if pid in x.get("person_hint", "") and x["link_type"] in RIGHT_NEEDED]
        approvals = [{"entry_number": e["entry_number"], "amount": e["amount"], "date": str(e["posting_date"])}
                     for e in entries if e["approver_id"] == pid]
        prof = profile(d, pid, people, rights, acts, approvals, set_by_other)
        prof["prepared_here"] = [e["entry_number"] for e in entries if e["preparer_id"] == pid]
        prof["suspect"] = pid == c["person_id"]
        out.append(prof)
    return {"people": out, "more": max(0, len(order) - limit),
            "approval_set_by_other": [x for x in links if x["link_type"] == "APPROVAL_SET_BY_OTHER"]}


# ---------------------------------------------------------------- coverage

@router.get("/runs/{run_id}/coverage")
def coverage(run_id: str, dataset: str | None = None, unexamined: int = Query(8, ge=0, le=50)):
    """Fraud branch x planned targets x examined leads x units x outcome, plus the strongest targets never examined."""
    d = _ds(dataset)
    if "hypotheses" not in _tables(d):
        return {"branches": [], "note": "no hypotheses table loaded"}
    rows = query_dicts(d, """
        SELECT h.acfe_branch AS branch, h.target_type AS target_type, h.target_id AS target_id, h.target_name AS target_name,
               h.score AS score, h.n_entries AS n_entries, h.best_entry AS best_entry, h.rules AS rules,
               l.lead_id != '' AS examined, ifNull(l.spent, 0) AS units, ifNull(c.verdict, '') AS verdict
        FROM hypotheses h
        LEFT JOIN (SELECT lead_id, sum(spent) AS spent FROM run_leads FINAL WHERE run_id = {r:String} GROUP BY lead_id) l ON l.lead_id = h.target_id
        LEFT JOIN (SELECT lead_id, argMax(verdict, updated_at) AS verdict FROM run_cases FINAL WHERE run_id = {r:String} GROUP BY lead_id) c
               ON c.lead_id = h.target_id""", {"r": run_id})
    branches: dict[str, dict] = {}
    for r in rows:
        b = branches.setdefault(r["branch"], {"branch": r["branch"], "planned": 0, "examined": 0, "units": 0,
                                               "suggested": 0, "review": 0, "dismissed": 0, "by_type": {}, "top_unexamined": []})
        b["planned"] += 1
        b["by_type"][r["target_type"]] = b["by_type"].get(r["target_type"], 0) + 1
        if r["examined"]:
            b["examined"] += 1
            b["units"] += int(r["units"] or 0)
            if r["verdict"] in ("suggested", "review", "dismissed"):
                b[r["verdict"]] += 1
        else:
            b["top_unexamined"].append({k: r[k] for k in ("target_type", "target_name", "score", "n_entries", "best_entry", "rules")})
    for b in branches.values():
        b["top_unexamined"] = sorted(b["top_unexamined"], key=lambda x: -float(x["score"] or 0))[:unexamined]
    return {"branches": sorted(branches.values(), key=lambda b: -(b["planned"] - b["examined"]))}


@router.get("/runs/{run_id}/leads-examined")
def leads_examined(run_id: str, dataset: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    """Each examined lead: which entries were tested and why those (the rules they hit), with the outcome. Paged."""
    d = _ds(dataset)
    total = query_dicts(d, "SELECT uniqExact(lead_id) AS n FROM run_leads WHERE run_id = {r:String}", {"r": run_id})[0]["n"]
    rows = query_dicts(d, """SELECT lead_type, lead_id, argMax(lead_name, at) AS lead_name, sum(spent) AS units, argMax(result, at) AS result
                             FROM run_leads FINAL WHERE run_id = {r:String} GROUP BY lead_type, lead_id
                             ORDER BY max(at) DESC LIMIT {n:UInt32} OFFSET {o:UInt32}""", {"r": run_id, "n": limit, "o": offset})
    txs = sorted({e for r in rows for e in (json.loads(r["result"] or "{}").get("entries") or [])})
    hits: dict[str, list[dict]] = {}
    if txs:
        for h in query_dicts(d, """SELECT s.entry_number AS e, s.rule AS rule, c.title AS title, c.weight AS weight
                                   FROM (SELECT entry_number, rule FROM signals_scored WHERE entry_number IN {t:Array(String)}
                                         UNION DISTINCT SELECT entry_number, rule FROM person_signals WHERE entry_number IN {t:Array(String)}) s
                                   JOIN rule_catalog c ON c.rule = s.rule WHERE c.weight > 0 ORDER BY c.weight DESC""", {"t": txs}):
            hits.setdefault(h["e"], []).append({"rule": h["rule"], "title": h["title"], "weight": h["weight"]})
    verdicts = {r["lead_id"]: r for r in query_dicts(d, """SELECT lead_id, argMax(verdict, updated_at) AS verdict, argMax(case_id, updated_at) AS case_id
                                                           FROM run_cases FINAL WHERE run_id = {r:String} GROUP BY lead_id""", {"r": run_id})}
    out = []
    for r in rows:
        res = json.loads(r["result"] or "{}")
        es = res.get("entries") or []
        out.append({"lead_type": r["lead_type"], "lead_id": r["lead_id"], "lead_name": r["lead_name"], "units": r["units"],
                    "score": res.get("score"), "verdict": verdicts.get(r["lead_id"], {}).get("verdict", ""),
                    "case_id": verdicts.get(r["lead_id"], {}).get("case_id", ""),
                    "entries": [{"entry": e, "why": hits.get(e, [])[:4]} for e in es[:6]]})
    return {"total": total, "offset": offset, "leads": out}


# ---------------------------------------------------------------- warnings on dismissed leads

ROUTINE_SOFT = {"SUPPLIER_ONBOARDED_BY", "REQUESTED_AND_ACCEPTED", ""}


@router.get("/runs/{run_id}/warnings")
def warnings(run_id: str, dataset: str | None = None):
    """Soft warnings found in the paperwork of each case's entries, so a dismissed lead with a warning stands out."""
    d = _ds(dataset)
    cases = query_dicts(d, "SELECT case_id, entries FROM run_cases FINAL WHERE run_id = {r:String}", {"r": run_id})
    txs = sorted({e for c in cases for e in (c["entries"] or [])})
    if not txs:
        return {}
    links = hard_links._stored(d, txs)
    out: dict[str, list[str]] = {}
    for c in cases:
        ws = [x["detail"] for e in (c["entries"] or []) for x in links.get(e, [])
              if x["strength"] == "soft" and x["link_type"] not in ROUTINE_SOFT]
        if ws:
            out[c["case_id"]] = list(dict.fromkeys(ws))[:4]
    return out


@router.get("/runs/{run_id}/people/{person_id}/cases")
def person_cases(run_id: str, person_id: str, dataset: str | None = None, limit: int = Query(20, ge=1, le=100)):
    """Cases of this run a person appears in: as the person of the case, named in it, or keying/approving its entries."""
    d = _ds(dataset)
    p = query_dicts(d, "SELECT name FROM people WHERE person_id = {p:String}", {"p": person_id})
    name = p[0]["name"] if p else person_id
    txs = [r["entry_number"] for r in query_dicts(d, """SELECT entry_number FROM entries
        WHERE preparer_id = {p:String} OR approver_id = {p:String}""", {"p": person_id})]
    return query_dicts(d, """
        SELECT case_id, lead_name, verdict, person_name,
               multiIf(person_id = {p:String}, 'the person of the case',
                       positionCaseInsensitive(assessment, {n:String}) > 0, 'named in it', 'keyed or approved its entries') AS how
        FROM run_cases FINAL
        WHERE run_id = {r:String} AND (person_id = {p:String} OR positionCaseInsensitive(assessment, {n:String}) > 0
              OR hasAny(entries, {t:Array(String)}))
        ORDER BY person_id = {p:String} DESC, verdict = 'suggested' DESC, verdict = 'review' DESC LIMIT {l:UInt32}""",
        {"r": run_id, "p": person_id, "n": name, "t": txs or [""], "l": limit})


@router.get("/runs/{run_id}/people/{person_id}/draft")
def person_draft(run_id: str, person_id: str, dataset: str | None = None):
    """A starting draft to accuse any person: their entries held in this run (keyed, approved, or in their case) and those
    entries' received documents. Entries not held yet are listed so the UI can offer to request one."""
    d = _ds(dataset)
    p = query_dicts(d, "SELECT person_id, name, title, department FROM people WHERE person_id = {p:String}", {"p": person_id})
    if not p:
        raise HTTPException(404, "no such person")
    mine = query_dicts(d, """SELECT entry_number, any(posting_date) AS date, max(abs(amount)) AS amount,
                                    multiIf(max(preparer_id = {p:String}) AND max(approver_id = {p:String}), 'keyed and approved',
                                            max(preparer_id = {p:String}), 'keyed', 'approved') AS how
                             FROM entries WHERE preparer_id = {p:String} OR approver_id = {p:String}
                             GROUP BY entry_number ORDER BY amount DESC""", {"p": person_id})
    how = {r["entry_number"]: r["how"] for r in mine}
    if "run_cases" in _tables(d):
        for r in query_dicts(d, """SELECT arrayJoin(entries) AS e FROM run_cases FINAL
                                   WHERE run_id = {r:String} AND person_id = {p:String}""", {"r": run_id, "p": person_id}):
            how.setdefault(r["e"], "in their case")
    held = runs.requested(d, run_id)
    pbc = PbcClient(d)
    out_held, docs = [], []
    for tx in [t for t in how if t in held]:
        got = [x for x in (pbc.cached(tx) or {}).get("documents", []) if x.get("document_id")]
        out_held.append({"transaction_id": tx, "how": how[tx],
                         "documents": [{"document_id": x["document_id"], "kind": x.get("kind", ""), "filename": x.get("filename", "")} for x in got]})
        docs += [x["document_id"] for x in got]
    out_held.sort(key=lambda e: not e["documents"])  # entries with documents first
    out_held = out_held[:100]
    not_held = [{"transaction_id": r["entry_number"], "how": r["how"], "amount": r["amount"], "date": str(r["date"])}
                for r in mine if r["entry_number"] not in held][:10]
    return {"person": p[0], "held": out_held, "transaction_ids": [e["transaction_id"] for e in out_held],
            "document_ids": list(dict.fromkeys(docs))[:20], "not_held": not_held, "not_held_total": sum(1 for r in mine if r["entry_number"] not in held)}


@router.get("/runs/{run_id}/lead-origins")
def lead_origins(run_id: str, dataset: str | None = None):
    """Why each lead of the run was raised: its branches (e.g. 'Document actor', 'Pattern actor'), which lead's documents
    revealed it, and the pattern it showed. Keyed 'lead_type:lead_id' (the newest result per lead)."""
    d = _ds(dataset)
    if "run_leads" not in _tables(d):
        return {}
    out = {}
    for r in query_dicts(d, """SELECT lead_type, lead_id, argMax(result, at) AS result FROM run_leads FINAL
                               WHERE run_id = {r:String} GROUP BY lead_type, lead_id""", {"r": run_id}):
        try:
            x = json.loads(r["result"])
        except ValueError:
            continue
        b = [y for y in x.get("branches") or [] if y]
        if b or x.get("discovered_by") or x.get("pattern"):
            out[f"{r['lead_type']}:{r['lead_id']}"] = {"branches": b, "discovered_by": x.get("discovered_by", ""),
                                                      "pattern": x.get("pattern"), "entries": (x.get("entries") or [])[:20],
                                                      "followup": bool(x.get("followup"))}
    return out
