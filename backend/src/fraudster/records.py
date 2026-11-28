"""Company records from the free records zip, as evidence the investigation may cite at no unit cost.

    records.context(dataset, names=[...], counterparties=[...])  ->  {"documents": [...], "ids": {...}}

Three kinds, chosen by the records index (kind / path / title), never by practice-specific file names:
  * policies        - what the rules allow (limits, allowances without receipt, revenue recognition, approvals):
                      rules out or supports "the policy allows it"
  * disclosures     - declared interests of the people / counterparties in the case: "declared interest"
  * motive records  - board / management minutes, covenant certificates, board resolutions, budgets, incentive or
                      bonus schemes: the target a misstatement would serve

Each document gets a citable id "rec:<path>". HTML / CSV / text are read directly; a PDF is transcribed once by
the fast Gemini model and cached in ClickHouse table `record_texts` (shared by every run and instance).
"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from pathlib import Path

from . import hard_links
from .config import settings
from .db import client, query_dicts

DDL = """CREATE TABLE IF NOT EXISTS record_texts (
    path String, text String, model String, at DateTime64(3)
) ENGINE = ReplacingMergeTree(at) ORDER BY path"""

POLICY = re.compile(r"polic|procedure|manual|guideline|authority|delegation", re.IGNORECASE)
MOTIVE = re.compile(r"minute|covenant|resolution|budget|incentive|bonus|target|forecast|compensation", re.IGNORECASE)
INSURANCE = re.compile(r"insurance", re.IGNORECASE)
MAX_POLICY_CHARS = 6_000      # per policy
MAX_TOTAL_CHARS = 40_000

_ready: set[str] = set()


def ensure(dataset: str) -> None:
    if dataset not in _ready:
        client(dataset).command(DDL)
        _ready.add(dataset)


def _root(dataset: str) -> Path:
    from .download import ensure_records
    ensure_records(dataset, wait=60)  # trials and evidence need the policies and registers: fetch them if missing
    return settings().data_dir / dataset / "records"


def _index(dataset: str) -> list[dict]:
    try:
        return query_dicts(dataset, "SELECT path, kind, title FROM records_index")
    except Exception:  # noqa: BLE001 - records not loaded for this dataset
        return []


def text(dataset: str, path: str) -> str:
    """Plain text of one record ('' if the file is not available here)."""
    f = _root(dataset) / path
    if f.suffix.lower() in hard_links.TEXT_SUFFIXES:
        return hard_links.doc_text(f) if f.exists() else ""
    ensure(dataset)
    rows = query_dicts(dataset, "SELECT text FROM record_texts FINAL WHERE path = {p:String}", {"p": path})
    if rows:
        return rows[0]["text"]
    if not f.exists():
        return ""
    from .llm import generate
    try:
        t = generate("Transcribe this document as plain text: every heading, field, table row and signature. "
                     "No commentary.", files=[f], model=settings().gemini_fast_model).strip()
    except Exception as e:  # noqa: BLE001 - a record we cannot read is left out, never fatal
        print(f"[records] {path}: {e}")
        return ""
    client(dataset).insert("record_texts", [[path, t, settings().gemini_fast_model, datetime.fromtimestamp(time.time(), UTC)]],
                           column_names=["path", "text", "model", "at"])
    return t


def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip()


def disclosures(dataset: str, names: list[str], counterparties: list[str]) -> list[dict]:
    """Declared interests filed by the people named, or about the counterparties named."""
    try:
        cols = [c["name"] for c in query_dicts(dataset, "DESCRIBE rec_disclosures")]
        rows = query_dicts(dataset, "SELECT * FROM rec_disclosures")
    except Exception:  # noqa: BLE001
        return []
    keys = [k.lower() for k in [*names, *counterparties] if k]
    out = []
    for r in rows:
        line = " · ".join(f"{c}: {r[c]}" for c in cols if c != "_path" and r.get(c) not in (None, "", "-"))
        if any(k in line.lower() for k in keys):
            out.append({"path": r.get("_path", "disclosures"), "line": line})
    return out


def context(dataset: str, names: list[str] | None = None, counterparties: list[str] | None = None,
            motive: bool = True) -> dict:
    """Free records for a case: policies, the disclosures of its people / counterparties, motive records."""
    docs: list[dict] = []
    total = 0
    idx = _index(dataset)

    def add(kind: str, path: str, title: str, body: str, cap: int) -> None:
        nonlocal total
        body = _clean(body)[:cap]
        if body and total + len(body) <= MAX_TOTAL_CHARS:
            docs.append({"id": f"rec:{path}", "kind": kind, "title": title, "text": body})
            total += len(body)

    pols = [r for r in idx if POLICY.search(f"{r['kind']} {r['path']} {r['title']}") and not INSURANCE.search(r["kind"])]
    if any(not r["path"].lower().endswith(".pdf") and not r["path"].lower().endswith(".csv") for r in pols):
        pols = [r for r in pols if not r["path"].lower().endswith(".pdf")]  # text copies exist: skip the PDF duplicates
    for r in pols:
        add("policy", r["path"], r["title"], text(dataset, r["path"]), MAX_POLICY_CHARS)
    for d in disclosures(dataset, names or [], counterparties or []):
        add("disclosure", d["path"], "Declared interest", d["line"], 1_000)
    if motive:
        for r in idx:
            if MOTIVE.search(f"{r['kind']} {r['path']} {r['title']}") and not POLICY.search(r["kind"]):
                add("motive", r["path"], r["title"], text(dataset, r["path"]), 3_000)
    return {"documents": docs, "ids": {d["id"] for d in docs}}
