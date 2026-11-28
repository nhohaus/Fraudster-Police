"""Metered PBC client: the only code allowed to spend units.

Design rules (see CHALLENGE.md):
  * One unit per transaction ID per served request, so asking twice costs twice.
    -> Every response is cached on disk (cache/<dataset>/pbc/<id>.json) and never re-requested.
  * Batch responses do not say which document belongs to which ID, and batching saves no units.
    -> We request ONE ID per call so evidence keeps a clean entry -> document link.
  * Retries are free with the same Idempotency-Key + body.
    -> The key is deterministic per (dataset, id), so a replay by any teammate is free as well.
  * 60 requests/min per team and 4 concurrent; 429 has Retry-After; 503 is retryable.
  * A hard unit budget per dataset stops runaway spending.
  * Responses are stored twice: as files (committed to git) and in ClickHouse tables pbc_responses /
    pbc_spend, which is the shared team cache when everyone points CLICKHOUSE_URL at ClickHouse Cloud
    (and the only durable store for the hosted Cloud Run app).

CLI:
    uv run python -m fraudster.pbc_client GJ-2025-0000123 GJ-2025-0000456 [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .config import settings
from .db import client as ch_client

CH_DDL = [
    """CREATE TABLE IF NOT EXISTS pbc_responses (
        transaction_id String, status LowCardinality(String), payload String, fetched_at DateTime64(3)
    ) ENGINE = ReplacingMergeTree(fetched_at) ORDER BY transaction_id""",
    """CREATE TABLE IF NOT EXISTS pbc_spend (
        transaction_id String, units UInt32, status LowCardinality(String), at DateTime64(3)
    ) ENGINE = MergeTree ORDER BY at""",
]

MAX_CONCURRENT = 4

# Inputs end up in file paths and API URLs: accept only the formats the challenge API uses.
TX_RE = re.compile(r"^[A-Z]{2,4}-\d{4}-\d{5,10}$")         # ledger Entry number, e.g. GJ-2025-0017409
DOC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,127}$")  # e.g. doc-25bd868f7b0189628c3e

# Budget reservations shared by every client in this process, so parallel requests cannot overspend.
_BUDGET_LOCK = threading.Lock()
_RESERVED: dict[str, int] = {}


def valid_tx(tx: str) -> str:
    if not isinstance(tx, str) or not TX_RE.fullmatch(tx):
        raise ValueError(f"not a ledger Entry number: {tx!r}")
    return tx


def valid_doc_id(doc_id: str) -> str:
    if not isinstance(doc_id, str) or not DOC_RE.fullmatch(doc_id):
        raise ValueError(f"not a document id: {doc_id!r}")
    return doc_id
MIN_INTERVAL_S = 60 / 55  # stay just under 60 requests/minute


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class PbcResult:
    transaction_id: str
    status: str  # ready | unknown_transaction | no_evidence | error
    documents: list[dict]
    unavailable: list[dict]
    charged_units: int
    from_cache: bool
    raw: dict


class _RateLimiter:
    def __init__(self, interval: float):
        self.interval = interval
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay:
            time.sleep(delay)


_SHARED: dict[str, tuple[_RateLimiter, threading.Semaphore]] = {}
_SHARED_LOCK = threading.Lock()


def _shared_limits(dataset: str) -> tuple[_RateLimiter, threading.Semaphore]:
    """One rate limiter and one concurrency semaphore per dataset for the whole process: every PbcClient (the
    job's, the evidence reader's, the hard-link parser's, the case page's) counts against the same 60/min, 4 at once."""
    with _SHARED_LOCK:
        if dataset not in _SHARED:
            _SHARED[dataset] = (_RateLimiter(MIN_INTERVAL_S), threading.Semaphore(MAX_CONCURRENT))
        return _SHARED[dataset]


class PbcClient:
    def __init__(self, dataset: str | None = None, token: str | None = None, dry_run: bool = False):
        s = settings()
        self.dataset = dataset or s.dataset
        self.base = s.audit_clue_base.rstrip("/")
        self.token = token or s.audit_clue_token
        self.dry_run = dry_run
        self.budget = s.unit_budget(self.dataset)
        self.root = s.cache_dir / self.dataset
        self.pbc_dir = self.root / "pbc"
        self.doc_dir = self.root / "docs"
        self.pbc_dir.mkdir(parents=True, exist_ok=True)
        self.doc_dir.mkdir(parents=True, exist_ok=True)
        self.spend_log = self.root / "spend.jsonl"
        self._limiter, self._sem = _shared_limits(self.dataset)
        self._lock = threading.Lock()
        self._ch = None
        if s.pbc_cache_clickhouse:
            try:
                self._ch = ch_client(self.dataset)
                for ddl in CH_DDL:
                    self._ch.command(ddl)
            except Exception as e:  # noqa: BLE001 - fall back to file cache only
                print(f"[pbc] ClickHouse cache unavailable ({e}); using file cache only")
                self._ch = None
        self._http = httpx.Client(
            base_url=self.base, timeout=120, headers={"Authorization": f"Bearer {self.token}"}
        )

    # ---------- bookkeeping ----------
    def _cache_path(self, tx: str) -> Path:
        p = (self.pbc_dir / f"{valid_tx(tx)}.json").resolve()
        if p.parent != self.pbc_dir.resolve():
            raise ValueError("cache path escapes the cache directory")
        return p

    def cached(self, tx: str) -> dict | None:
        p = self._cache_path(tx)
        if p.exists():
            return json.loads(p.read_text())
        if self._ch is not None:
            rows = self._ch.query("SELECT payload FROM pbc_responses FINAL WHERE transaction_id = {t:String}",
                                  parameters={"t": tx}).result_rows
            if rows:
                p.write_text(rows[0][0])  # mirror to files so it lands in git too
                return json.loads(rows[0][0])
        return None

    def units_spent(self) -> int:
        local = 0
        if self.spend_log.exists():
            local = sum(json.loads(line)["units"] for line in self.spend_log.read_text().splitlines() if line)
        shared = 0
        if self._ch is not None:
            shared = int(self._ch.query("SELECT sum(units) FROM pbc_spend").result_rows[0][0] or 0)
        return max(local, shared)

    def _idempotency_key(self, tx: str) -> str:
        return "fp-" + hashlib.sha256(f"{self.dataset}:{tx}".encode()).hexdigest()[:40]

    # ---------- API ----------
    def usage(self) -> dict:
        r = self._http.get(f"/api/{self.dataset}/usage")
        r.raise_for_status()
        return r.json()

    def _post_one(self, tx: str) -> PbcResult:
        body = {"transaction_ids": [tx]}
        headers = {"Idempotency-Key": self._idempotency_key(tx), "Content-Type": "application/json"}
        for attempt in range(8):
            with self._sem:
                self._limiter.wait()
                r = self._http.post(f"/api/{self.dataset}/pbc", json=body, headers=headers)
            if r.status_code == 429:
                time.sleep(float(r.headers.get("Retry-After", "5")))
                continue
            if r.status_code in (502, 503, 504):
                time.sleep(min(2**attempt, 30))
                continue
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if r.status_code == 200:
                units = int(data.get("metered", {}).get("transaction_units", 1))
                return PbcResult(tx, "ready", data.get("documents", []), data.get("unavailable", []),
                                 units, False, data)
            if r.status_code == 422:
                code, reason = data.get("code", ""), data.get("reason", "")
                status = ("unknown_transaction" if code == "UNKNOWN_TRANSACTION"
                          else reason or code.lower() or "rejected")
                return PbcResult(tx, status, [], [], 0, False, data)
            return PbcResult(tx, "error", [], [], 0, False, {"status_code": r.status_code, "body": r.text[:2000]})
        return PbcResult(tx, "error", [], [], 0, False, {"error": "retries exhausted"})

    def fetch(self, transaction_ids: list[str]) -> list[PbcResult]:
        """Return documents for each ID, from cache when possible. New IDs cost 1 unit each."""
        ids = [valid_tx(t) for t in dict.fromkeys(transaction_ids)]  # dedupe, keep order, validate
        results: dict[str, PbcResult] = {}
        todo = []
        for tx in ids:
            c = self.cached(tx)
            if c is not None:
                results[tx] = PbcResult(tx, c["status"], c["documents"], c["unavailable"], 0, True, c["raw"])
            else:
                todo.append(tx)

        if todo and self.dry_run:
            print(f"[dry-run] would request {len(todo)} new IDs ({len(todo)} units): {todo}")
        elif todo:
            # Check and reserve atomically: concurrent fetches see each other's reservations.
            with _BUDGET_LOCK:
                reserved = _RESERVED.get(self.dataset, 0)
                spent = self.units_spent() + reserved
                if spent + len(todo) > self.budget:
                    raise BudgetExceeded(
                        f"{len(todo)} new IDs would bring {self.dataset} spend to {spent + len(todo)} "
                        f"> budget {self.budget}. Raise UNIT_BUDGET_{self.dataset.upper()} deliberately."
                    )
                _RESERVED[self.dataset] = reserved + len(todo)
            try:
                with ThreadPoolExecutor(MAX_CONCURRENT) as pool:
                    for res in pool.map(self._post_one, todo):
                        self._record(res)
                        results[res.transaction_id] = res
            finally:
                with _BUDGET_LOCK:
                    _RESERVED[self.dataset] = max(0, _RESERVED.get(self.dataset, 0) - len(todo))
        return [results[tx] for tx in ids if tx in results]

    def _record(self, res: PbcResult) -> None:
        if res.status == "error":
            return  # not cached: free to retry later
        payload = {"transaction_id": res.transaction_id, "status": res.status, "documents": res.documents,
                   "unavailable": res.unavailable, "raw": res.raw, "fetched_at": time.time()}
        text = json.dumps(payload, indent=1)
        now = time.time()
        with self._lock:
            self._cache_path(res.transaction_id).write_text(text)
            with open(self.spend_log, "a") as f:
                f.write(json.dumps({"tx": res.transaction_id, "units": res.charged_units,
                                    "status": res.status, "at": now}) + "\n")
            if self._ch is not None:
                ts = datetime.fromtimestamp(now, UTC)
                self._ch.insert("pbc_responses", [[res.transaction_id, res.status, text, ts]],
                                column_names=["transaction_id", "status", "payload", "fetched_at"])
                self._ch.insert("pbc_spend", [[res.transaction_id, res.charged_units, res.status, ts]],
                                column_names=["transaction_id", "units", "status", "at"])

    def find_document(self, document_id: str) -> dict | None:
        """Look up a received document's metadata (files first, then the shared ClickHouse cache)."""
        valid_doc_id(document_id)
        for f in self.pbc_dir.glob("*.json"):
            for d in json.loads(f.read_text())["documents"]:
                if d["document_id"] == document_id:
                    return d
        if self._ch is not None:
            rows = self._ch.query("SELECT payload FROM pbc_responses FINAL WHERE position(payload, {d:String}) > 0",
                                  parameters={"d": document_id}).result_rows
            for (payload,) in rows:
                for d in json.loads(payload)["documents"]:
                    if d["document_id"] == document_id:
                        return d
        return None

    def download(self, document: dict) -> Path:
        """Download a received document (not metered). Cached by document_id."""
        doc_id = valid_doc_id(document["document_id"])
        name = Path(str(document["filename"])).name  # strip any directory parts from the API's filename
        if not name or name.startswith("."):
            raise ValueError(f"unsafe filename for {doc_id}")
        if document["download_path"] != f"/api/{self.dataset}/documents/{doc_id}":
            raise ValueError(f"unexpected download_path for {doc_id}")
        target_dir = (self.doc_dir / doc_id).resolve()
        target = (target_dir / name).resolve()
        if target.parent != target_dir or target_dir.parent != self.doc_dir.resolve():
            raise ValueError("document path escapes the cache directory")
        if target.exists():
            return target
        target_dir.mkdir(parents=True, exist_ok=True)
        for attempt in range(10):  # downloads are free but rate-limited: be patient rather than lose the lead
            with self._sem:
                self._limiter.wait()
                r = self._http.get(document["download_path"])
            if r.status_code == 429:
                time.sleep(float(r.headers.get("Retry-After", "5")) + attempt)
                continue
            if r.status_code in (502, 503, 504):
                time.sleep(min(2**attempt, 30))
                continue
            r.raise_for_status()
            sha = r.headers.get("X-Content-SHA256")
            if sha and hashlib.sha256(r.content).hexdigest() != sha.lower():
                raise ValueError(f"checksum mismatch for {document['document_id']}")
            target.write_bytes(r.content)
            return target
        raise RuntimeError(f"could not download {document['document_id']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Request documents for ledger entries (metered!)")
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--dataset")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--download", action="store_true", help="also download the documents")
    ap.add_argument("--usage", action="store_true")
    ap.add_argument("--run", default="baseline", help="run to log these requests against (see runs.py)")
    a = ap.parse_args()
    c = PbcClient(a.dataset, dry_run=a.dry_run)
    if a.usage:
        print(json.dumps(c.usage(), indent=1), f"\nlocal spend log: {c.units_spent()} units")
        return
    results = c.fetch(a.ids)
    if not a.dry_run and results:
        from . import runs
        have = runs.requested(c.dataset, a.run)
        runs.record(c.dataset, a.run, [r for r in results if r.transaction_id not in have])
    for res in results:
        tag = "cache" if res.from_cache else f"{res.charged_units} unit(s)"
        print(f"{res.transaction_id}: {res.status} [{tag}] {len(res.documents)} docs")
        for d in res.documents:
            path = c.download(d) if a.download else ""
            print(f"   {d['document_id']}  {d['filename']}  {path}")
        for u in res.unavailable:
            print(f"   unavailable: {u}")


if __name__ == "__main__":
    main()
