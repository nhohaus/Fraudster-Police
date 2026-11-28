"""Accusations: validated before sending, recorded per run, results synced from the organisers.

Sending is an outward, lasting action (in the Final, wrong ones count against us and stay until withdrawn),
so it always needs an explicit confirmation from a person in the UI. Autopilot never calls send().
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime

import httpx

from . import runs
from .config import settings
from .db import client, query_dicts
from .pbc_client import PbcClient


class AccusationError(ValueError):
    pass


def active(dataset: str, alias: str = "") -> str:
    """SQL condition for accusations that were not withdrawn (withdrawals are events in accusation_events)."""
    runs.ensure(dataset)
    return runs.NOT_WITHDRAWN.replace("accusation_id NOT IN", f"{alias}.accusation_id NOT IN", 1) if alias else runs.NOT_WITHDRAWN


def idempotency_key(dataset: str, person_id: str, txs: list[str], docs: list[str]) -> str:
    """Same person, entries and documents -> same key, so a retry (or a double click) is never a second accusation."""
    raw = "|".join([dataset, person_id, ",".join(sorted(txs)), ",".join(sorted(docs))])
    return "fp-acc-" + hashlib.sha256(raw.encode()).hexdigest()[:40]


def split_records(document_ids: list[str], reasoning: str) -> tuple[list[str], str]:
    """Company records ("rec:<path>") cannot be cited as documents: the API wants records-zip files named by path
    in the reasoning. Move them there (once) and keep only received documents."""
    recs = [d.strip()[4:] for d in document_ids if d.strip().startswith("rec:")]
    docs = [d for d in document_ids if not d.strip().startswith("rec:")]
    missing = [r for r in dict.fromkeys(recs) if r not in reasoning]
    if missing:
        reasoning = f"{reasoning.rstrip()} Company records cited (records zip): {', '.join(missing)}."
    return docs, reasoning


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
    document_ids, reasoning = split_records(document_ids, reasoning)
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


def _remote_list(dataset: str) -> list[dict]:
    url, headers = _api(dataset)
    r = httpx.get(url, headers=headers, timeout=60)
    r.raise_for_status()
    data = r.json()
    return data.get("accusations", data) if isinstance(data, dict) else data


def _find_remote(dataset: str, body: dict) -> dict | None:
    """Our accusation in the organisers' list (same person and entries), if they accepted it."""
    want = set(body["transaction_ids"])
    for a in _remote_list(dataset):
        same_person = str(a.get("employee_id", "")) == str(body["employee_id"]) or a.get("name") == body["name"]
        if same_person and set(a.get("transaction_ids") or []) == want:
            return a
    return None


def duplicate_of(dataset: str, person_id: str, txs: list[str]) -> str | None:
    """An active accusation of this person with exactly these entries, if we already sent one."""
    for r in query_dicts(dataset, f"""SELECT accusation_id, argMax(transaction_ids, at) AS txs FROM run_accusations
                                      WHERE person_id = {{p:String}} AND {active(dataset)} GROUP BY accusation_id""", {"p": person_id}):
        if set(r["txs"]) == set(txs):
            return r["accusation_id"]
    return None


def send(dataset: str, run_id: str, person_id: str, transaction_ids: list[str], document_ids: list[str],
         reasoning: str) -> dict:
    body = validate(dataset, run_id, person_id, transaction_ids, document_ids, reasoning)
    if dup := duplicate_of(dataset, body["person_id"], body["transaction_ids"]):
        raise AccusationError(f"already accused with exactly these entries (accusation {dup}); withdraw it first to resend")
    url, headers = _api(dataset)
    headers = {**headers, "Idempotency-Key": idempotency_key(dataset, body["person_id"], body["transaction_ids"], body["document_ids"])}
    payload = {k: body[k] for k in ("name", "employee_id", "transaction_ids", "document_ids", "reasoning")}
    r, uncertain = None, ""
    for attempt in range(3):  # the same Idempotency-Key makes retries safe
        try:
            r = httpx.post(url, headers=headers, timeout=60, json=payload)
        except httpx.TransportError as e:  # timeout or connection lost: it may or may not have arrived
            uncertain = f"{type(e).__name__}"
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code in (429, 502, 503, 504):
            uncertain = f"HTTP {r.status_code}"
            time.sleep(min(10.0, float(r.headers.get("Retry-After", 2 * (attempt + 1)))))
            continue
        uncertain = ""
        break
    if r is None or uncertain:
        # Outcome unknown: look in the organisers' list before telling anyone it failed.
        try:
            found = _find_remote(dataset, body)
        except Exception as e:
            raise AccusationError(f"outcome unknown ({uncertain}) and the organisers' list could not be read ({e}). "
                                  "Do not resend blindly: check the Review register (Sync) first.") from e
        if not found:
            raise AccusationError(f"not sent ({uncertain}); it is not in the organisers' list. Retrying is safe (same Idempotency-Key).")
        data = found
    else:
        if r.status_code >= 400:
            raise AccusationError(f"organisers rejected it ({r.status_code}): {r.text[:300]}")
        data = r.json()
    acc_id = data.get("accusation_id") or data.get("id") or ""
    correct = data.get("correct") if dataset == "practice" else None
    _record(dataset, run_id, acc_id, body["person_id"], body["name"], body["transaction_ids"], body["document_ids"],
            body["reasoning"], correct)
    return {"accusation_id": acc_id, "correct": correct, "name": body["name"], "raw": data, "recovered": bool(uncertain)}


def sync(dataset: str) -> int:
    """Import accusations the team sent outside the app (into Baseline) so runs can be compared. Returns new rows."""
    runs.ensure(dataset)
    items = _remote_list(dataset)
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
