"""Evidence reader: Gemini reads the documents behind a ledger entry and extracts who did what.

Free in units: it only reads documents we already received. Results are cached per entry in ClickHouse
(`doc_facts`) and shared by every run, so each entry is read once. Every fact cites a document_id, because
an accusation may only cite documents we received.

Alongside the AI reading, the rule-based parser in hard_links.py (free, deterministic) adds `hard_links`:
documents that tie money to a person (account holder, registry owner, record or bank change created by ...)
and staff warnings from correspondence. They are recomputed from stored rows, not cached in doc_facts.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

from google.genai import types
from pydantic import BaseModel, Field

from . import hard_links
from .config import settings
from .db import client, query_dicts
from .llm import gemini
from .pbc_client import PbcClient

DDL = """CREATE TABLE IF NOT EXISTS doc_facts (
    transaction_id String, extracted_at DateTime64(3), model String, facts String
) ENGINE = ReplacingMergeTree(extracted_at) ORDER BY transaction_id"""

MAX_TEXT_PER_DOC = 12_000


class Person(BaseModel):
    name: str = Field(description="Full name exactly as written in the documents")
    person_id: str = Field("", description="p-xxxxx id if the document prints it, else empty")
    involvement: str = Field(description="What this person did here, in one sentence (requested, approved, received goods, changed bank details, created the record, owns the supplier, was paid...)")
    knowing_involvement: bool = Field(description="True only if the documents show a deliberate act beyond routine processing")


class Fact(BaseModel):
    statement: str = Field(description="One concrete fact the documents establish, plain English")
    document_id: str = Field(description="The doc-... id of the document that shows it")
    red_flag: bool = Field(description="True if this fact points to wrongdoing (control bypassed, interest not declared, own account, no record, pressure...)")


class EntryFacts(BaseModel):
    summary: str = Field(description="Two or three sentences: what happened in this entry and whether anything is wrong")
    facts: list[Fact]
    people: list[Person]
    accounts_or_owners: list[str] = Field(description="Bank accounts, registry owners or addresses that tie a person to money, with document_id")
    innocent_explanation: str = Field(description="If the documents support an ordinary explanation, say it; else empty")


SYSTEM = """You are a forensic auditor reading the paperwork behind one ledger entry of a fictional company.
Extract only what the documents actually show. Never guess or invent names, ids or amounts.
Distinguish knowing involvement from routine processing: a clerk who keyed or paid an entry that looked
approved is not responsible. Ownership of a supplier, a bank account tied to an employee, a record the person
created themselves, an undeclared interest, missing receipts of goods or pressure for quick payment are what
make involvement knowing. Cite the document_id for every fact."""


def _doc_text(path: Path) -> str:
    return hard_links.doc_text(path)[:MAX_TEXT_PER_DOC]


def _parts(c: PbcClient, documents: list[dict]) -> list[types.Part]:
    parts: list[types.Part] = []
    for d in documents:
        path = c.download(d)
        header = f"\n=== document_id {d['document_id']} · {d['filename']} ===\n"
        if d.get("content_type", "").startswith(("text/", "application/json")) or path.suffix.lower() in (".html", ".htm", ".csv", ".txt"):
            parts.append(types.Part.from_text(text=header + _doc_text(path)))
        else:  # PDF / image: Gemini reads it natively
            parts.append(types.Part.from_text(text=header + "(attached file follows)"))
            parts.append(types.Part.from_bytes(data=path.read_bytes(), mime_type=d.get("content_type") or "application/pdf"))
    return parts


_ready: set[str] = set()


def ensure(dataset: str) -> None:
    if dataset not in _ready:  # once per process
        client(dataset).command(DDL)
        _ready.add(dataset)


def cached(dataset: str, tx: str) -> dict | None:
    ensure(dataset)
    rows = query_dicts(dataset, "SELECT facts FROM doc_facts FINAL WHERE transaction_id = {t:String}", {"t": tx})
    return json.loads(rows[0]["facts"]) if rows else None


def with_hard_links(dataset: str, tx: str, facts: dict, refresh: bool = False) -> dict:
    """Attach the rule-based hard links. A parser failure must never block the AI reading."""
    try:
        facts["hard_links"] = hard_links.extract(dataset, tx, refresh=refresh)
    except Exception as e:  # noqa: BLE001
        print(f"[evidence] hard links for {tx} failed: {e}")
        facts["hard_links"] = []
    return facts


def extract(dataset: str, tx: str, refresh: bool = False) -> dict | None:
    """Facts for one entry we already hold documents for. None if we hold none (nothing is requested here)."""
    if not refresh and (hit := cached(dataset, tx)) is not None:
        return with_hard_links(dataset, tx, hit)
    c = PbcClient(dataset)
    payload = c.cached(tx)
    if not payload or not payload.get("documents"):
        return None
    entry = query_dicts(dataset, "SELECT * FROM entries WHERE entry_number = {t:String}", {"t": tx})
    context = json.dumps(entry[0], default=str) if entry else "{}"
    s = settings()
    model = s.gemini_fast_model
    prompt = (f"Ledger entry {tx}: {context}\n\nRead every document below and fill the schema. "
              f"Unavailable or partial originals: {json.dumps(payload.get('unavailable', []))}")
    res = gemini().models.generate_content(
        model=model,
        contents=[types.Content(role="user", parts=[*_parts(c, payload["documents"]), types.Part.from_text(text=prompt)])],
        config=types.GenerateContentConfig(system_instruction=SYSTEM, response_mime_type="application/json",
                                           response_schema=EntryFacts, temperature=0),
    )
    facts = json.loads(res.text or "{}")
    known = {d["document_id"] for d in payload["documents"]}
    facts["facts"] = [f for f in facts.get("facts", []) if f.get("document_id") in known]  # drop invented ids
    facts["transaction_id"] = tx
    facts["documents"] = [{"document_id": d["document_id"], "filename": d["filename"]} for d in payload["documents"]]
    client(dataset).insert("doc_facts", [[tx, datetime.fromtimestamp(time.time(), UTC), model, json.dumps(facts)]],
                           column_names=["transaction_id", "extracted_at", "model", "facts"])
    return with_hard_links(dataset, tx, facts, refresh=refresh)


def main() -> None:
    import sys
    d = settings().dataset
    for tx in sys.argv[1:]:
        print(json.dumps(extract(d, tx, refresh="--refresh" in sys.argv), indent=1)[:4000])


if __name__ == "__main__":
    main()
