"""Extra supporting documents a case wants, by policy, and the queue of the ones a person decides on.

Policy (autorun applies it after each lead, see autorun._extras):
  * free entries (already held in this run, in the team's shared cache, or requested by another lead) are always
    requested: they cost no real unit;
  * a live candidate (verdict suggested or review) may request up to EXTRA_PER_LEAD more of the entries the AI or
    the judge named, as long as the run's real spend stays under RESERVE_SHARE of the unit cap;
  * everything else a case wants goes to the queue (table run_doc_requests) as 'waiting'; an id that is not in the
    ledger is queued as 'rejected' with the reason (never spend on an id that does not exist).

Queue rows: run_id, request_id, lead (type/id/name + entries), person, entry, reason (what it would settle),
asked_by (ai | judge | chat), status (waiting | approved | rejected | done | superseded), cost (0 cached, 1 new),
verdict (of the case when asked), at. A waiting entry that gets requested anyway (by any lead, the chat or the
drawer) is marked done by sweep() and its lead is re-assessed with it without asking anyone.

API (assist.py):
  GET  /api/runs/{run_id}/doc-requests                 -> {"waiting": n, "requests": [...]}
  POST /api/runs/{run_id}/doc-requests/decide          body {"request_ids": [...], "approve": true|false}
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import traceback
from datetime import UTC, datetime

from . import runs
from .db import client, query_dicts
from .pbc_client import PbcClient

EXTRA_PER_LEAD = 4      # automatic extra (paid) entries for a live candidate
FREE_PER_LEAD = 6       # automatic free entries (held / shared cache) per lead
RESERVE_SHARE = 0.8     # automatic extras stop once real spend reaches this share of the unit cap

DDL = """CREATE TABLE IF NOT EXISTS run_doc_requests (
    run_id String, request_id String, job_id String, lead String, lead_type String, lead_id String, lead_name String,
    person_id String, person_name String, entry String, reason String, asked_by LowCardinality(String),
    status LowCardinality(String), cost UInt8, verdict LowCardinality(String), note String, at DateTime64(3)
) ENGINE = ReplacingMergeTree(at) ORDER BY (run_id, request_id)"""

_ready: set[str] = set()


def ensure(dataset: str) -> None:
    if dataset not in _ready:
        client(dataset).command(DDL)
        _ready.add(dataset)


def _now() -> datetime:
    return datetime.fromtimestamp(time.time(), UTC)


def request_id(run_id: str, lead_type: str, lead_id: str, entry: str) -> str:
    return hashlib.sha256(f"{run_id}|{lead_type}|{lead_id}|{entry}".encode()).hexdigest()[:16]


def _write(dataset: str, rows: list[dict]) -> None:
    ensure(dataset)
    cols = ["run_id", "request_id", "job_id", "lead", "lead_type", "lead_id", "lead_name", "person_id", "person_name",
            "entry", "reason", "asked_by", "status", "cost", "verdict", "note", "at"]
    client(dataset).insert("run_doc_requests", [[r.get(c, "") if c not in ("cost", "at") else r.get(c, 0)
                                                 for c in cols[:-1]] + [_now()] for r in rows], column_names=cols)


def queue(dataset: str, run_id: str, job_id: str, lead: dict, a: dict, entry: str, reason: str, asked_by: str,
          status: str, verdict: str, cost: int = 1, note: str = "") -> dict:
    """Queue (or log) one wanted entry. Existing rows of the same lead+entry are kept unless they were waiting."""
    rid = request_id(run_id, lead["lead_type"], lead["lead_id"], entry)
    old = get(dataset, run_id, rid)
    if old and old["status"] not in ("waiting",) and status == "waiting":
        return old  # already decided or done: never re-ask
    row = {"run_id": run_id, "request_id": rid, "job_id": job_id,
           "lead": json.dumps({k: lead.get(k) for k in ("lead_type", "lead_id", "lead_name", "entries", "pattern")}, default=str),
           "lead_type": lead["lead_type"], "lead_id": lead["lead_id"], "lead_name": lead.get("lead_name", ""),
           "person_id": a.get("responsible_person_id") or "", "person_name": a.get("responsible_name") or "",
           "entry": entry, "reason": reason[:500], "asked_by": asked_by, "status": status, "cost": int(cost),
           "verdict": verdict, "note": note[:300]}
    _write(dataset, [row])
    return row


def get(dataset: str, run_id: str, rid: str) -> dict | None:
    ensure(dataset)
    rows = query_dicts(dataset, "SELECT * FROM run_doc_requests FINAL WHERE run_id = {r:String} AND request_id = {i:String}",
                       {"r": run_id, "i": rid})
    return rows[0] if rows else None


def listing(dataset: str, run_id: str) -> dict:
    """Every document request of a run, waiting ones first, with the case's person and verdict."""
    ensure(dataset)
    rows = query_dicts(dataset, """SELECT request_id, lead_type, lead_id, lead_name, person_id, person_name, entry, reason,
                                          asked_by, status, cost, verdict, note, at
                                   FROM run_doc_requests FINAL WHERE run_id = {r:String}
                                   ORDER BY status = 'waiting' DESC, at DESC""", {"r": run_id})
    return {"waiting": sum(1 for r in rows if r["status"] == "waiting"), "requests": rows}


def waiting_count(dataset: str, run_id: str) -> int:
    try:
        ensure(dataset)
        rows = query_dicts(dataset, """SELECT count() AS n FROM run_doc_requests FINAL
                                       WHERE run_id = {r:String} AND status = 'waiting'""", {"r": run_id})
        return int(rows[0]["n"]) if rows else 0
    except Exception:  # noqa: BLE001 - table not there yet
        return 0


def _set(dataset: str, row: dict, status: str, note: str = "") -> None:
    _write(dataset, [{**row, "status": status, "note": note or row.get("note", "")}])


def _rework_async(dataset: str, run_id: str, row: dict) -> None:
    """Re-assess the lead with the entry now held (and re-run the trial), in the background."""
    from . import autorun

    def work():
        try:
            autorun.rework(dataset, run_id, row["job_id"], json.loads(row["lead"]), row["entry"])
            _set(dataset, row, "done")
        except Exception as e:  # noqa: BLE001
            print(f"[docrequests] rework of {row['lead_name']} with {row['entry']} failed: {e}\n{traceback.format_exc()[-800:]}")
            _set(dataset, row, "done", f"held, but the re-assessment failed: {str(e)[:200]}")
    threading.Thread(target=work, daemon=True, name=f"docreq-{row['request_id']}").start()


def decide(dataset: str, run_id: str, request_ids: list[str], approve: bool, note: str = "") -> dict:
    """A person approves (request through the normal path, logged to the run, then re-assess the lead and re-run
    the trial) or rejects waiting requests."""
    out = []
    for rid in request_ids:
        row = get(dataset, run_id, rid)
        if not row or row["status"] != "waiting":
            out.append({"request_id": rid, "status": row["status"] if row else "unknown"})
            continue
        if not approve:
            _set(dataset, row, "rejected", f"rejected by a person: {note.strip()}" if note.strip() else "rejected by a person")
            out.append({"request_id": rid, "status": "rejected"})
            continue
        c = PbcClient(dataset)
        res = c.fetch([row["entry"]])
        runs.record(dataset, run_id, res)
        if not res or res[0].status != "ready":
            _set(dataset, row, "rejected", f"request failed: {res[0].status if res else 'no result'}")
            out.append({"request_id": rid, "status": "rejected"})
            continue
        _set(dataset, row, "approved", "requested; re-assessing the case")
        _rework_async(dataset, run_id, row)
        out.append({"request_id": rid, "status": "approved"})
    return {"decided": out, **listing(dataset, run_id)}


_SWEEP = threading.Lock()


def sweep(dataset: str, run_id: str) -> int:
    """Waiting entries that got requested anyway (any lead, chat or drawer): mark done and re-assess their lead."""
    with _SWEEP:  # two sweeps at once must not re-assess the same request twice
        return _sweep(dataset, run_id)


def _sweep(dataset: str, run_id: str) -> int:
    ensure(dataset)
    rows = query_dicts(dataset, "SELECT * FROM run_doc_requests FINAL WHERE run_id = {r:String} AND status = 'waiting'",
                       {"r": run_id})
    if not rows:
        return 0
    held = runs.requested(dataset, run_id)
    n = 0
    for row in rows:
        if row["entry"] in held:
            _set(dataset, row, "approved", "requested anyway: re-assessing the case")
            _rework_async(dataset, run_id, row)
            n += 1
    return n
