"""Accusations: validated before sending, recorded per run, results synced from the organisers.

Sending is an outward, lasting action (in the Final, wrong ones count against us and stay until withdrawn),
so it always needs an explicit confirmation from a person in the UI. Autopilot never calls send().
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import httpx

from . import runs
from .config import settings
from .db import client, query_dicts
from .pbc_client import PbcClient


class AccusationError(ValueError):
    pass


def _api(dataset: str) -> tuple[str, dict]:
    s = settings()
    return f"{s.audit_clue_base.rstrip('/')}/api/{dataset}/accuse", {"Authorization": f"Bearer {s.audit_clue_token}"}


def _person(dataset: str, person_id: str = "", name: str = "", employee_no: str = "") -> dict:
    rows = query_dicts(dataset, """SELECT person_id, employee_no, name, title FROM people
                                   WHERE person_id = {p:String} OR employee_no = {e:String} OR name = {n:String} LIMIT 1""",
                       {"p": person_id, "e": employee_no, "n": name})
    if not rows:
        raise AccusationError(f"'{name or person_id or employee_no}' is not in the staff directory")
    return rows[0]


def run_documents(dataset: str, run_id: str) -> set[str]:
    """Document ids received in this run (the only ones an accusation from this run may cite)."""
    c = PbcClient(dataset)
    ids: set[str] = set()
    for tx in runs.requested(dataset, run_id):
        payload = c.cached(tx) or {}
        ids |= {d["document_id"] for d in payload.get("documents", [])}
    return ids


def validate(dataset: str, run_id: str, person_id: str, transaction_ids: list[str], document_ids: list[str],
             reasoning: str) -> dict:
    p = _person(dataset, person_id=person_id)
    txs = list(dict.fromkeys(t.strip() for t in transaction_ids if t.strip()))
    docs = list(dict.fromkeys(d.strip() for d in document_ids if d.strip()))
    if not 1 <= len(txs) <= 100:
        raise AccusationError("cite 1 to 100 ledger entries")
    if not 1 <= len(docs) <= 20:
        raise AccusationError("cite 1 to 20 documents")
    unknown = set(docs) - run_documents(dataset, run_id)
    if unknown:
        raise AccusationError(f"documents not received in this run: {sorted(unknown)}")
    if not 50 <= len(reasoning.strip()) <= 4000:
        raise AccusationError("reasoning must be 50 to 4000 characters")
    return {"name": p["name"], "employee_id": p["employee_no"], "person_id": p["person_id"],
            "transaction_ids": txs, "document_ids": docs, "reasoning": reasoning.strip()}


def _record(dataset: str, run_id: str, acc_id: str, person_id: str, name: str, txs: list[str], docs: list[str],
            reasoning: str, correct: bool | None) -> None:
    runs.ensure(dataset)
    client(dataset).insert("run_accusations", [[run_id, acc_id, person_id, name, txs, docs, reasoning,
                                                None if correct is None else int(correct), datetime.fromtimestamp(time.time(), UTC)]],
                           column_names=["run_id", "accusation_id", "person_id", "name", "transaction_ids", "document_ids",
                                         "reasoning", "correct", "at"])


def send(dataset: str, run_id: str, person_id: str, transaction_ids: list[str], document_ids: list[str],
         reasoning: str) -> dict:
    body = validate(dataset, run_id, person_id, transaction_ids, document_ids, reasoning)
    url, headers = _api(dataset)
    r = httpx.post(url, headers=headers, timeout=60, json={k: body[k] for k in
                   ("name", "employee_id", "transaction_ids", "document_ids", "reasoning")})
    if r.status_code >= 400:
        raise AccusationError(f"organisers rejected it ({r.status_code}): {r.text[:300]}")
    data = r.json()
    acc_id = data.get("accusation_id") or data.get("id") or ""
    correct = data.get("correct") if dataset == "practice" else None
    _record(dataset, run_id, acc_id, body["person_id"], body["name"], body["transaction_ids"], body["document_ids"],
            body["reasoning"], correct)
    return {"accusation_id": acc_id, "correct": correct, "name": body["name"], "raw": data}


def sync(dataset: str) -> int:
    """Import accusations the team sent outside the app (into Baseline) so runs can be compared. Returns new rows."""
    runs.ensure(dataset)
    url, headers = _api(dataset)
    r = httpx.get(url, headers=headers, timeout=60)
    r.raise_for_status()
    data = r.json()
    items = data.get("accusations", data) if isinstance(data, dict) else data
    have = {row["accusation_id"] for row in query_dicts(dataset, "SELECT DISTINCT accusation_id FROM run_accusations")}
    added = 0
    for a in items:
        if a.get("accusation_id") in have:
            continue
        try:
            p = _person(dataset, employee_no=str(a.get("employee_id", "")), name=a.get("name", ""))
        except AccusationError:
            p = {"person_id": "", "name": a.get("name", "")}
        _record(dataset, runs.BASELINE_ID, a.get("accusation_id", ""), p["person_id"], p["name"],
                a.get("transaction_ids", []), a.get("document_ids", []), a.get("reasoning", ""), a.get("correct"))
        added += 1
    return added
