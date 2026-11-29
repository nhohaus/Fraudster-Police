"""The whole ledger, one row per entry: server-side filters, sorting and paging (built for ~1M lines).

Every filter is a bound parameter; the SQL text only changes by which fixed clauses are switched on.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from . import runs
from .config import settings
from .db import query_dicts

router = APIRouter(prefix="/api/ledger")
LIST = Query(None)  # repeated query parameter (?source=a&source=b)

SORTS = {"date_desc": "e.posting_date DESC, e.entry_number DESC", "date_asc": "e.posting_date ASC, e.entry_number ASC",
         "amount_desc": "abs(e.amount) DESC, e.entry_number DESC", "amount_asc": "abs(e.amount) ASC, e.entry_number ASC"}


class Filters(BaseModel):
    q: str = ""
    date_from: date | None = None
    date_to: date | None = None
    sources: list[str] = []
    account: str = ""
    person_id: str = ""
    person_role: str = "either"     # keyed | approved | either
    counterparty: str = ""
    amount_min: float | None = None
    amount_max: float | None = None
    flagged: bool = False
    rules: list[str] = []
    held: bool = False
    run_id: str = ""


def where(f: Filters) -> tuple[str, dict]:
    """The WHERE clause over `entries AS e` and its parameters."""
    c, p = ["1"], {}
    if f.q.strip():
        c.append("(e.memo ILIKE {q:String} OR e.document_number ILIKE {q:String} OR e.preparer ILIKE {q:String}"
                 " OR e.approver ILIKE {q:String} OR e.entry_number = {qraw:String})")
        p |= {"q": f"%{f.q.strip()}%", "qraw": f.q.strip()}
    if f.date_from:
        c.append("e.posting_date >= {df:Date}"); p["df"] = f.date_from
    if f.date_to:
        c.append("e.posting_date <= {dt:Date}"); p["dt"] = f.date_to
    if f.sources:
        c.append("e.source IN {src:Array(String)}"); p["src"] = f.sources
    if f.account.strip():
        c.append("has(e.accounts, {acct:String})"); p["acct"] = f.account.strip()
    if f.person_id.strip():
        p["pid"] = f.person_id.strip()
        c.append({"keyed": "e.preparer_id = {pid:String}", "approved": "e.approver_id = {pid:String}"}
                 .get(f.person_role, "(e.preparer_id = {pid:String} OR e.approver_id = {pid:String})"))
    if f.counterparty.strip():
        c.append("e.entry_number IN (SELECT entry_number FROM entry_counterparty WHERE counterparty ILIKE {cp:String})")
        p["cp"] = f"%{f.counterparty.strip()}%"
    if f.amount_min is not None:
        c.append("abs(e.amount) >= {amin:Float64}"); p["amin"] = f.amount_min
    if f.amount_max is not None:
        c.append("abs(e.amount) <= {amax:Float64}"); p["amax"] = f.amount_max
    if f.flagged or f.rules:
        if f.rules:
            c.append("e.entry_number IN (SELECT entry_number FROM signals_scored WHERE rule IN {rules:Array(String)})")
            p["rules"] = f.rules
        else:
            c.append("e.entry_number IN (SELECT entry_number FROM signals_scored)")
    if f.held:
        if not f.run_id:
            raise HTTPException(400, "pick a run to filter on documents held")
        c.append("e.entry_number IN (SELECT transaction_id FROM run_requests WHERE run_id = {run:String})")
        p["run"] = f.run_id
    return " AND ".join(c), p


def page(dataset: str, f: Filters, sort: str = "date_desc", offset: int = 0, limit: int = 50) -> dict:
    if sort not in SORTS:
        raise HTTPException(400, f"sort must be one of {sorted(SORTS)}")
    if f.held:
        runs.ensure(dataset)
    w, p = where(f)
    tot = query_dicts(dataset, f"SELECT count() AS n, sum(abs(e.amount)) AS amount FROM entries AS e WHERE {w}", p)[0]
    rows = query_dicts(dataset, f"""
        SELECT e.entry_number AS entry_number, toString(e.posting_date) AS date, e.source AS source, e.document_number AS doc,
               e.memo AS memo, e.amount AS amount, e.preparer AS prep, e.preparer_id AS prep_id, e.approver AS appr,
               e.approver_id AS appr_id, e.accounts AS accounts
        FROM entries AS e WHERE {w} ORDER BY {SORTS[sort]} LIMIT {{lim:UInt32}} OFFSET {{off:UInt64}}""",
        p | {"lim": limit, "off": offset})
    ids = [r["entry_number"] for r in rows] or [""]
    rules: dict[str, list[str]] = {}
    for r in query_dicts(dataset, """SELECT entry_number, groupUniqArray(rule) AS rules FROM signals_scored
                                     WHERE entry_number IN {ids:Array(String)} GROUP BY entry_number""", {"ids": ids}):
        rules[r["entry_number"]] = sorted(r["rules"])
    cps = {r["entry_number"]: r["cp"] for r in query_dicts(dataset, """SELECT entry_number, any(counterparty) AS cp FROM entry_counterparty
                                     WHERE entry_number IN {ids:Array(String)} GROUP BY entry_number""", {"ids": ids})}
    held = set()
    if f.run_id:
        runs.ensure(dataset)
        held = {r["transaction_id"] for r in query_dicts(dataset, """SELECT DISTINCT transaction_id FROM run_requests
                WHERE run_id = {run:String} AND transaction_id IN {ids:Array(String)}""", {"run": f.run_id, "ids": ids})}
    for r in rows:
        r["rules"], r["counterparty"], r["held"] = rules.get(r["entry_number"], []), cps.get(r["entry_number"], ""), r["entry_number"] in held
    return {"total": tot["n"], "total_amount": float(tot["amount"] or 0), "offset": offset, "limit": limit,
            "page_amount": sum(abs(float(r["amount"])) for r in rows), "rows": rows}


def _ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    return d


@router.get("/entries")
def entries(dataset: str | None = None, q: str = Query("", max_length=200), date_from: date | None = None, date_to: date | None = None,
            source: list[str] | None = LIST, account: str = Query("", max_length=80), person_id: str = Query("", max_length=40),
            person_role: str = Query("either", pattern="^(keyed|approved|either)$"), counterparty: str = Query("", max_length=120),
            amount_min: float | None = None, amount_max: float | None = None, flagged: bool = False, rule: list[str] | None = LIST,
            held: bool = False, run_id: str = Query("", max_length=80), sort: str = "date_desc",
            offset: int = Query(0, ge=0, le=5_000_000), limit: int = Query(50, ge=1, le=200)):
    f = Filters(q=q, date_from=date_from, date_to=date_to, sources=source or [], account=account, person_id=person_id, person_role=person_role,
                counterparty=counterparty, amount_min=amount_min, amount_max=amount_max, flagged=flagged, rules=rule or [], held=held, run_id=run_id)
    return page(_ds(dataset), f, sort, offset, limit)


@router.get("/facets")
def facets(dataset: str | None = None):
    """Choices for the filter boxes: sources, rules (with hit counts) and accounts."""
    d = _ds(dataset)
    return {
        "sources": [r["source"] for r in query_dicts(d, "SELECT source, count() AS n FROM entries GROUP BY source ORDER BY n DESC")],
        "rules": query_dicts(d, """SELECT c.rule AS rule, c.title AS title, count(s.entry_number) AS hits FROM rule_catalog c
                                   LEFT JOIN signals_scored s ON s.rule = c.rule GROUP BY c.rule, c.title HAVING hits > 0 ORDER BY hits DESC"""),
        "accounts": [r["a"] for r in query_dicts(d, "SELECT arrayJoin(accounts) AS a, count() AS n FROM entries GROUP BY a ORDER BY a LIMIT 2000")],
        "range": query_dicts(d, "SELECT toString(min(posting_date)) AS first, toString(max(posting_date)) AS last FROM entries")[0],
    }
