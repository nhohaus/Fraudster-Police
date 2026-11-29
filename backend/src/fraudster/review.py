"""Review screens for the Final, where the organisers give no feedback: the accusation register, alternatives
and conflicts per accusation, the portfolio, a four-eyes sign-off before sending, and withdrawals.

Reads stored results; the only outward calls are the organisers' accusation list (sync, a free GET) and a
withdrawal, which, like sending, needs an explicit confirmation and a reason from a named person.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import accusations, runs
from .company import ACTION_WORDS, links_for
from .config import settings
from .db import client, query_dicts
from .download import ensure_records

router = APIRouter(prefix="/api")

# accusation_events is created with the run tables (runs.DDL). key: an accusation id (events 'sent', 'signoff',
# 'override', 'withdrawn') or '<run_id>:<person_id>:<content hash>' for a signed-off draft ('signoff').
_ready: set[str] = set()


def _ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    ensure_records(d)
    return d


def ensure(dataset: str) -> None:
    if dataset not in _ready:
        runs.ensure(dataset)
        _ready.add(dataset)


def record(dataset: str, key: str, event: str, by: str, reason: str = "") -> None:
    ensure(dataset)
    client(dataset).insert("accusation_events", [[key, event, by.strip(), reason.strip(), datetime.fromtimestamp(time.time(), UTC)]],
                           column_names=["key", "event", "by", "reason", "at"])


def events(dataset: str, keys: list[str]) -> dict[str, list[dict]]:
    ensure(dataset)
    out: dict[str, list[dict]] = {}
    for r in query_dicts(dataset, "SELECT key, event, by, reason, at FROM accusation_events WHERE key IN {k:Array(String)} ORDER BY at",
                         {"k": keys or [""]}):
        out.setdefault(r["key"], []).append({k: r[k] for k in ("event", "by", "reason", "at")})
    return out


def case_state(dataset: str, run_id: str, person_id: str) -> dict | None:
    """The latest case of this person in this run: verdict, trial conclusion and when it last changed (None if there is none)."""
    if not person_id.strip():
        return None
    runs.ensure(dataset)
    rows = query_dicts(dataset, """SELECT verdict, reason, assessment, toString(updated_at) AS version FROM run_cases FINAL
                                   WHERE run_id = {r:String} AND person_id = {p:String} ORDER BY updated_at DESC LIMIT 1""",
                       {"r": run_id, "p": person_id})
    if not rows:
        return None
    try:
        t = (json.loads(rows[0]["assessment"] or "{}") or {}).get("trial") or {}
    except (ValueError, AttributeError):
        t = {}
    t = t if isinstance(t, dict) else {}
    return {"verdict": rows[0]["verdict"], "reason": rows[0]["reason"], "trial": t.get("conclusion"), "trial_reason": t.get("reason", ""),
            "version": rows[0]["version"]}


def gate_check(dataset: str, run_id: str, person_id: str) -> tuple[bool, str]:
    """Does the current case pass the gate? (verdict suggested, and the trial agrees when there is one)"""
    if not person_id.strip():
        return False, "no person is chosen"
    c = case_state(dataset, run_id, person_id)
    if not c:
        return False, "there is no case for this person in this run, so the investigation has not tested them"
    if c["verdict"] != "suggested":
        return False, f"the case is '{c['verdict']}': {c['reason']}"
    if c["trial"] and c["trial"] != "suggested":
        return False, f"the trial concluded '{c['trial']}': {c['trial_reason']}"
    return True, ""


def content_key(dataset: str, run_id: str, person_id: str, txs: list[str], docs: list[str], reasoning: str) -> str:
    """A sign-off covers exactly this draft of this case: changing the entries, documents, reasoning or the case voids it."""
    docs, reasoning = accusations.split_records(docs, reasoning)
    c = case_state(dataset, run_id, person_id) or {}
    raw = "|".join([",".join(sorted({t.strip() for t in txs if t.strip()})), ",".join(sorted({d.strip() for d in docs if d.strip()})),
                    reasoning.strip(), c.get("version", ""), c.get("verdict", "")])
    return f"{run_id}:{person_id}:{hashlib.sha256(raw.encode()).hexdigest()[:24]}"


def signoff_for(dataset: str, run_id: str, person_id: str, txs: list[str], docs: list[str], reasoning: str) -> dict | None:
    key = content_key(dataset, run_id, person_id, txs, docs, reasoning)
    rows = events(dataset, [key]).get(key, [])
    return next((e for e in reversed(rows) if e["event"] == "signoff"), None)


def freeze_at() -> str:
    return os.environ.get("FINAL_FREEZE_AT", "")


# ---------------------------------------------------------------- gate status per person (latest case, any run)

def _gates(dataset: str, person_ids: list[str]) -> dict[str, dict]:
    rows = query_dicts(dataset, """
        SELECT person_id, argMax(run_id, updated_at) AS run_id, argMax(case_id, updated_at) AS case_id,
               argMax(verdict, updated_at) AS verdict, argMax(reason, updated_at) AS reason, argMax(assessment, updated_at) AS assessment
        FROM run_cases FINAL WHERE person_id IN {p:Array(String)} GROUP BY person_id""", {"p": person_ids or [""]})
    out = {}
    for r in rows:
        a = json.loads(r["assessment"] or "{}")
        t = a.get("trial") or {}
        defense = t.get("defense") or []
        out[r["person_id"]] = {
            "run_id": r["run_id"], "case_id": r["case_id"], "verdict": r["verdict"], "reason": r["reason"],
            "acted": bool((a.get("knowledge") or {}).get("met")),
            "scheme_kind": a.get("scheme_kind") or t.get("scheme_kind") or "",
            "money": bool((a.get("motive") or {}).get("met")) if (a.get("scheme_kind") or t.get("scheme_kind")) == "books_misstated"
            else bool((a.get("benefit") or {}).get("met") or a.get("money_link_from_document")),
            "trial": t.get("conclusion") or None, "trial_reason": t.get("reason") or "",
            "refuted": sum(1 for x in defense if x.get("ruled_out")), "tested": len(defense) if t else None,
        }
    return out


def _branches(dataset: str, txs: list[str]) -> dict[str, str]:
    """Main fraud branch of each entry (its heaviest flagged rule)."""
    if not txs:
        return {}
    rows = query_dicts(dataset, """
        SELECT e, argMax(branch, weight) AS branch FROM (
            SELECT s.entry_number AS e, c.acfe_branch AS branch, c.weight AS weight
            FROM (SELECT entry_number, rule FROM signals_scored WHERE entry_number IN {t:Array(String)}
                  UNION DISTINCT SELECT entry_number, rule FROM person_signals WHERE entry_number IN {t:Array(String)}) s
            JOIN rule_catalog c ON c.rule = s.rule WHERE c.weight > 0) GROUP BY e""", {"t": txs})
    return {r["e"]: r["branch"] for r in rows}


# ---------------------------------------------------------------- register

@router.get("/accusations/register")
def register(dataset: str | None = None, sync: bool = False, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    """Every accusation we sent (optionally synced from the organisers first), with gate status, who sent it,
    alternatives and conflicts. Paged."""
    d = _ds(dataset)
    ensure(d)
    sync_error = ""
    if sync:
        try:
            accusations.sync(d)
        except Exception as e:  # noqa: BLE001 - the register still shows what we have
            sync_error = str(e)[:200]
    rows = query_dicts(d, """SELECT accusation_id, argMax(run_id, at) AS run_id, argMax(person_id, at) AS person_id, argMax(name, at) AS name,
                                    argMax(transaction_ids, at) AS transaction_ids, argMax(document_ids, at) AS document_ids,
                                    argMax(reasoning, at) AS reasoning, argMax(correct, at) AS correct, max(at) AS sent_at
                             FROM run_accusations GROUP BY accusation_id ORDER BY sent_at DESC""")
    ev = events(d, [r["accusation_id"] for r in rows])
    for r in rows:
        r["events"] = ev.get(r["accusation_id"], [])
        r["withdrawn"] = any(e["event"] == "withdrawn" for e in r["events"])
        r["sent_by"] = next((e["by"] for e in r["events"] if e["event"] == "sent"), "")
        r["signed_off_by"] = next((e["by"] for e in r["events"] if e["event"] == "signoff"), "")
    active = [r for r in rows if not r["withdrawn"]]
    # conflicts: one entry cited against different people; one person accused with disjoint entries
    by_entry: dict[str, set[str]] = {}
    for r in active:
        for t in r["transaction_ids"]:
            by_entry.setdefault(t, set()).add(r["name"])
    by_person: dict[str, list[dict]] = {}
    for r in active:
        by_person.setdefault(r["person_id"] or r["name"], []).append(r)
    page = rows[offset:offset + limit]
    txs = sorted({t for r in page for t in r["transaction_ids"]})
    actors = query_dicts(d, """SELECT entry_number, preparer_id, preparer, approver_id, approver FROM entries
                               WHERE entry_number IN {t:Array(String)}""", {"t": txs or [""]})
    links = links_for(d, txs)
    names = {p["person_id"]: p["name"] for p in query_dicts(d, "SELECT person_id, name FROM people")}
    others_by_tx: dict[str, dict[str, str]] = {}
    for a in actors:
        if a["preparer_id"]:
            others_by_tx.setdefault(a["entry_number"], {})[a["preparer_id"]] = "keyed it"
        if a["approver_id"]:
            others_by_tx.setdefault(a["entry_number"], {})[a["approver_id"]] = "approved it"
    for tx, ls in links.items():
        for x in ls:
            for pid in re.findall(r"p-\d{5}", x.get("person_hint", "")):
                others_by_tx.setdefault(tx, {})[pid] = ACTION_WORDS.get(x["link_type"]) or (x["link_type"] or "linked").lower().replace("_", " ")
    alt_ids = sorted({p for r in page for t in r["transaction_ids"] for p in others_by_tx.get(t, {})} | {r["person_id"] for r in page})
    gates = _gates(d, alt_ids)
    branches = _branches(d, txs)
    for r in page:
        r["gate"] = gates.get(r["person_id"])
        alts: dict[str, dict] = {}
        for t in r["transaction_ids"]:
            for pid, what in others_by_tx.get(t, {}).items():
                if pid != r["person_id"]:
                    alts.setdefault(pid, {"person_id": pid, "name": names.get(pid, pid), "did": set(), "entries": set(), "gate": gates.get(pid)})
                    alts[pid]["did"].add(what)
                    alts[pid]["entries"].add(t)
        r["alternatives"] = [{**a, "did": sorted(a["did"]), "entries": sorted(a["entries"])} for a in alts.values()][:10]
        conflicts = [f"{t} is also cited against {', '.join(sorted(n - {r['name']}))}" for t in r["transaction_ids"]
                     if len(n := by_entry.get(t, set())) > 1 and not r["withdrawn"]]
        mine = by_person.get(r["person_id"] or r["name"], [])
        if len(mine) > 1 and not r["withdrawn"]:
            others = [m for m in mine if m["accusation_id"] != r["accusation_id"] and not set(m["transaction_ids"]) & set(r["transaction_ids"])]
            if others:
                conflicts.append(f"{r['name']} is accused {len(mine)} times, with entries that do not overlap (two schemes, or a duplicate)")
        r["conflicts"] = conflicts
        r["branches"] = sorted({branches[t] for t in r["transaction_ids"] if t in branches})
    return {"dataset": d, "total": len(rows), "offset": offset, "accusations": page, "freeze_at": freeze_at(), "sync_error": sync_error}


# ---------------------------------------------------------------- portfolio

@router.get("/runs/{run_id}/portfolio")
def portfolio(run_id: str, dataset: str | None = None):
    """Accusations by fraud branch, cost per person found, and the review queue."""
    d = _ds(dataset)
    ensure(d)
    accs = query_dicts(d, """SELECT accusation_id, argMax(person_id, at) AS person_id, argMax(name, at) AS name,
                                    argMax(transaction_ids, at) AS txs, argMax(correct, at) AS correct
                             FROM run_accusations GROUP BY accusation_id""")
    withdrawn = {r["key"] for r in query_dicts(d, "SELECT DISTINCT key FROM accusation_events WHERE event = 'withdrawn'")}
    accs = [a for a in accs if a["accusation_id"] not in withdrawn]
    branches = _branches(d, sorted({t for a in accs for t in a["txs"]}))
    by_branch: dict[str, list[str]] = {}
    for a in accs:
        b = next((branches[t] for t in a["txs"] if t in branches), "Unclassified")
        by_branch.setdefault(b, []).append(a["name"])
    n = len(accs)
    top = max(by_branch.items(), key=lambda kv: len(kv[1]), default=("", []))
    warn = f"{len(top[1])} of {n} accusations are in {top[0]}: the scheme types may be under-covered elsewhere" \
        if n >= 3 and len(top[1]) / n > 0.5 else ""
    accused_ids = {a["person_id"] for a in accs if a["person_id"]}
    cases = query_dicts(d, """SELECT case_id, person_id, person_name, verdict, reason, assessment FROM run_cases FINAL
                              WHERE run_id = {r:String} AND verdict IN ('suggested', 'review') AND person_id != ''""", {"r": run_id})
    gates = _gates(d, sorted(accused_ids))
    correct = {a["person_id"]: a["correct"] for a in accs}
    weakened = [{"person_id": pid, "name": next((a["name"] for a in accs if a["person_id"] == pid), pid), "correct": correct.get(pid), **g}
                for pid, g in gates.items() if g["verdict"] != "suggested" or g["trial"] == "review"]
    run = next(iter(runs.list_runs(d, include_archived=True, run_id=run_id)), {})
    units = int(run.get("run_units") or 0)
    found = len([a for a in accs if a["correct"] == 1]) if d == "practice" else len(accused_ids)
    return {
        "dataset": d, "accusations": n, "by_branch": [{"branch": k, "count": len(v), "names": v} for k, v in sorted(by_branch.items(), key=lambda kv: -len(kv[1]))],
        "concentration_warning": warn,
        "units": units, "people_found": found, "units_per_person": round(units / found, 1) if found else None,
        "queue": {
            "suggested_not_sent": [{"case_id": c["case_id"], "name": c["person_name"], "reason": c["reason"]} for c in cases
                                   if c["verdict"] == "suggested" and c["person_id"] not in accused_ids],
            "needs_judgement": [{"case_id": c["case_id"], "name": c["person_name"], "reason": c["reason"]} for c in cases
                                if c["verdict"] == "review" and c["person_id"] not in accused_ids],
            "weakened": weakened,
        },
        "freeze_at": freeze_at(),
    }


# ---------------------------------------------------------------- four-eyes sign-off and withdrawal

class DraftBody(BaseModel):
    person_id: str
    transaction_ids: list[str] = Field(default_factory=list, max_length=100)
    document_ids: list[str] = Field(default_factory=list, max_length=40)
    reasoning: str = Field("", max_length=6000)


class SignoffBody(DraftBody):
    by: str = Field(min_length=2, max_length=80)
    note: str = Field("", max_length=500)


@router.post("/runs/{run_id}/signoff")
def signoff(run_id: str, body: SignoffBody, dataset: str | None = None):
    """A second teammate reviewed this exact draft (entries, documents, reasoning) of the current case and agrees it can be sent."""
    d = _ds(dataset)
    record(d, content_key(d, run_id, body.person_id, body.transaction_ids, body.document_ids, body.reasoning), "signoff", body.by, body.note)
    return signoff_for(d, run_id, body.person_id, body.transaction_ids, body.document_ids, body.reasoning)


@router.post("/runs/{run_id}/signoff/status")
def signoff_status(run_id: str, body: DraftBody, dataset: str | None = None):
    """Sign-off for this exact draft (none if the draft or the case changed since), whether it is required, and the gate."""
    d = _ds(dataset)
    ok, why = gate_check(d, run_id, body.person_id)
    return {"signoff": signoff_for(d, run_id, body.person_id, body.transaction_ids, body.document_ids, body.reasoning),
            "required": d == "final", "freeze_at": freeze_at(), "gate_ok": ok, "gate_why": why}


@router.get("/runs/{run_id}/signoff/{person_id}")
def get_signoff(run_id: str, person_id: str, dataset: str | None = None):
    d = _ds(dataset)
    ok, why = gate_check(d, run_id, person_id)
    return {"signoff": None, "required": d == "final", "freeze_at": freeze_at(), "gate_ok": ok, "gate_why": why}


class WithdrawBody(BaseModel):
    by: str = Field(min_length=2, max_length=80)
    reason: str = Field(min_length=20, max_length=1000)
    confirm: bool = False


@router.post("/accusations/{accusation_id}/withdraw")
def withdraw(accusation_id: str, body: WithdrawBody, dataset: str | None = None):
    """Withdraw an accusation at the organisers (Final only). Needs a person's explicit confirmation and a reason."""
    d = _ds(dataset)
    if not body.confirm:
        raise HTTPException(400, "a person must confirm before an accusation is withdrawn")
    if d != "final":
        raise HTTPException(400, "the organisers only support withdrawing accusations in the Final")
    known = query_dicts(d, "SELECT count() AS n FROM run_accusations WHERE accusation_id = {a:String}", {"a": accusation_id})[0]["n"]
    if not known:
        raise HTTPException(404, "unknown accusation (sync the register first)")
    s = settings()
    r = httpx.delete(f"{s.audit_clue_base.rstrip('/')}/api/{d}/accuse/{accusation_id}", timeout=60,
                     headers={"Authorization": f"Bearer {s.audit_clue_token}", "Idempotency-Key": f"withdraw-{accusation_id}-{uuid.uuid4().hex[:8]}"})
    if r.status_code >= 400 and r.status_code != 404:
        raise HTTPException(502, f"organisers refused the withdrawal ({r.status_code}): {r.text[:300]}")
    record(d, accusation_id, "withdrawn", body.by, body.reason)
    return {"withdrawn": True, "accusation_id": accusation_id, "organisers_status": r.status_code}
