"""Runs: try investigation strategies against each other, each starting from an empty slate.

The organisers' unit counter is team-wide and can never be reset, so a "run" is our own bookkeeping:

* A run only sees documents that were requested *in that run* (it starts empty).
* Every distinct entry a run requests counts as 1 unit for that run ("run units"), even when the documents
  already sit in our shared cache. That keeps strategies comparable, as if each had started from zero.
* Real units are only spent the first time anyone on the team asks for an entry ("fresh" requests).
* A run stores the rule weights and code version it started with, so results can be traced to a strategy.

Tables (in fraudster_<dataset>): runs, run_requests, run_accusations.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from datetime import UTC, datetime

from .db import client, query_dicts

DDL = [
    """CREATE TABLE IF NOT EXISTS runs (
        run_id String, name String, notes String, owner String, created_at DateTime64(3),
        archived UInt8, weights String, code_version String, unit_budget UInt32, updated_at DateTime64(3)
    ) ENGINE = ReplacingMergeTree(updated_at) ORDER BY run_id""",
    """CREATE TABLE IF NOT EXISTS run_requests (
        run_id String, transaction_id String, at DateTime64(3), fresh UInt8, status LowCardinality(String),
        documents UInt16
    ) ENGINE = MergeTree ORDER BY (run_id, transaction_id)""",
    """CREATE TABLE IF NOT EXISTS run_accusations (
        run_id String, accusation_id String, person_id String, name String, transaction_ids Array(String),
        document_ids Array(String), reasoning String, correct Nullable(UInt8), at DateTime64(3)
    ) ENGINE = MergeTree ORDER BY (run_id, at)""",
    # sent / signoff / override / withdrawn, by a named person (see review.py)
    """CREATE TABLE IF NOT EXISTS accusation_events (
        key String, event LowCardinality(String), by String, reason String, at DateTime64(3)
    ) ENGINE = MergeTree ORDER BY (key, at)""",
]

BASELINE_ID = "baseline"
# Accusations that were not withdrawn (a withdrawal is an event in accusation_events, the row stays).
NOT_WITHDRAWN = "accusation_id NOT IN (SELECT key FROM accusation_events WHERE event = 'withdrawn')"
_ready: set[str] = set()


def _now() -> datetime:
    return datetime.fromtimestamp(time.time(), UTC)


def code_version() -> str:
    """Git commit (local) or COMMIT_SHA (set by the deploy)."""
    if os.environ.get("COMMIT_SHA"):
        return os.environ["COMMIT_SHA"][:12]
    try:
        out = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, timeout=3,
                             check=False)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _weights(dataset: str) -> str:
    try:
        rows = query_dicts(dataset, "SELECT rule, weight FROM rule_catalog ORDER BY rule")
    except Exception:  # noqa: BLE001 - pipeline not run yet
        return "{}"
    return json.dumps({r["rule"]: r["weight"] for r in rows})


def ensure(dataset: str) -> None:
    """Create tables; on first use create the Baseline run holding everything requested so far."""
    if dataset in _ready:
        return
    ch = client(dataset)
    for ddl in DDL:
        ch.command(ddl)
    if not ch.query("SELECT count() FROM runs").result_rows[0][0]:
        _insert_run(dataset, BASELINE_ID, "Baseline", "Everything the team requested before runs existed.", "team", 0)
        if ch.query("EXISTS TABLE pbc_responses").result_rows[0][0]:
            ch.command("""
                INSERT INTO run_requests
                SELECT 'baseline', transaction_id, min(fetched_at), 1, any(status),
                       toUInt16(length(JSONExtractArrayRaw(any(payload), 'documents')))
                FROM pbc_responses GROUP BY transaction_id
            """)
    _ready.add(dataset)


def _insert_run(dataset: str, run_id: str, name: str, notes: str, owner: str, unit_budget: int,
                archived: int = 0, created_at: datetime | None = None, weights: str | None = None,
                version: str | None = None) -> None:
    now = _now()
    client(dataset).insert(
        "runs",
        [[run_id, name, notes, owner, created_at or now, archived, weights if weights is not None else _weights(dataset),
          version if version is not None else code_version(), unit_budget, now]],
        column_names=["run_id", "name", "notes", "owner", "created_at", "archived", "weights", "code_version",
                      "unit_budget", "updated_at"])


def create(dataset: str, name: str, notes: str = "", owner: str = "", unit_budget: int = 0) -> dict:
    ensure(dataset)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "run"
    run_id = f"{slug}-{uuid.uuid4().hex[:6]}"
    _insert_run(dataset, run_id, name.strip() or "Untitled run", notes.strip(), owner.strip(), unit_budget)
    return get(dataset, run_id)


def archive(dataset: str, run_id: str, archived: bool = True) -> dict:
    r = get(dataset, run_id)
    created = datetime.fromisoformat(str(r["created_at"])).replace(tzinfo=UTC)
    _insert_run(dataset, run_id, r["name"], r["notes"], r["owner"], r["unit_budget"], int(archived), created,
                r["weights"], r["code_version"])
    return get(dataset, run_id)


def get(dataset: str, run_id: str) -> dict:
    ensure(dataset)
    rows = list_runs(dataset, include_archived=True, run_id=run_id)
    if not rows:
        raise KeyError(run_id)
    return rows[0]


def list_runs(dataset: str, include_archived: bool = False, run_id: str | None = None) -> list[dict]:
    ensure(dataset)
    return query_dicts(dataset, """
        SELECT r.run_id AS run_id, r.name AS name, r.notes AS notes, r.owner AS owner, r.created_at AS created_at,
               r.archived AS archived, r.weights AS weights, r.code_version AS code_version, r.unit_budget AS unit_budget,
               ifNull(q.run_units, 0) AS run_units, ifNull(q.fresh_units, 0) AS fresh_units,
               ifNull(q.n_docs, 0) AS documents, q.last_request AS last_request,
               ifNull(a.n_accused, 0) AS accused, ifNull(a.n_correct, 0) AS correct, ifNull(a.n_wrong, 0) AS wrong
        FROM (SELECT * FROM runs FINAL) r
        LEFT JOIN (SELECT run_id, uniqExact(transaction_id) AS run_units, uniqExactIf(transaction_id, fresh = 1) AS fresh_units,
                          sum(docs) AS n_docs, max(last_at) AS last_request
                   FROM (SELECT run_id, transaction_id, max(fresh) AS fresh, max(documents) AS docs, max(at) AS last_at
                         FROM run_requests WHERE status = 'ready' GROUP BY run_id, transaction_id)
                   GROUP BY run_id) q ON q.run_id = r.run_id
        LEFT JOIN (SELECT run_id, uniqExact(person_id) AS n_accused, uniqExactIf(person_id, correct = 1) AS n_correct,
                          uniqExactIf(person_id, correct = 0) AS n_wrong
                   FROM run_accusations WHERE {NOT_WITHDRAWN} GROUP BY run_id) a ON a.run_id = r.run_id
        WHERE ({inc:UInt8} = 1 OR r.archived = 0) AND ({rid:String} = '' OR r.run_id = {rid:String})
        ORDER BY r.run_id = 'baseline', r.created_at DESC
    """.replace("{NOT_WITHDRAWN}", NOT_WITHDRAWN), {"inc": int(include_archived), "rid": run_id or ""})


def requested(dataset: str, run_id: str) -> set[str]:
    ensure(dataset)
    rows = client(dataset).query(
        "SELECT DISTINCT transaction_id FROM run_requests WHERE run_id = {r:String}", parameters={"r": run_id}
    ).result_rows
    return {r[0] for r in rows}


def record(dataset: str, run_id: str, results: list) -> None:
    """Log PbcResults against a run (cached ones included: they still count as run units)."""
    ensure(dataset)
    now = _now()
    rows = [[run_id, r.transaction_id, now, int(not r.from_cache and r.status == "ready"), r.status, len(r.documents)]
            for r in results if r.status != "error"]
    if rows:
        client(dataset).insert("run_requests", rows,
                               column_names=["run_id", "transaction_id", "at", "fresh", "status", "documents"])
        _sweep_later(dataset, run_id)


def _sweep_later(dataset: str, run_id: str) -> None:
    """Whatever requested it (a lead, the chat, the drawer): queued document requests for these entries are done,
    and their cases are re-assessed with them, in the background (see docrequests.sweep)."""
    import threading

    def work():
        try:
            from . import docrequests
            docrequests.sweep(dataset, run_id)
        except Exception as e:  # noqa: BLE001 - the queue is a bonus: never fail a request over it
            print(f"[runs] document request sweep failed: {e}")
    threading.Thread(target=work, daemon=True, name=f"docreq-sweep-{run_id}").start()
