"""FastAPI backend for the investigation UI.

    mise run api    -> http://localhost:8000/docs
"""

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import REPO_ROOT, settings
from .db import query_dicts
from .pbc_client import BudgetExceeded, PbcClient

app = FastAPI(title="Fraudster Police")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"], allow_methods=["*"],
                   allow_headers=["*"])


def ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    return d


@app.get("/api/health")
def health():
    return {"ok": True, "dataset": settings().dataset}


@app.get("/api/usage")
def usage(dataset: str | None = None):
    c = PbcClient(ds(dataset))
    return {"remote": c.usage(), "local_units": c.units_spent(), "budget": c.budget}


@app.get("/api/ledger/entry/{entry}")
def ledger_entry(entry: str, dataset: str | None = None):
    rows = query_dicts(ds(dataset), "SELECT * FROM ledger WHERE entry_number = {e:String} ORDER BY line",
                       {"e": entry})
    if not rows:
        raise HTTPException(404, "unknown entry")
    return rows


@app.get("/api/ledger/search")
def ledger_search(q: str = Query(min_length=2), dataset: str | None = None, limit: int = 200):
    return query_dicts(ds(dataset), """
        SELECT entry_number, any(l.posting_date) AS date, any(l.source) AS src, any(l.document_number) AS doc,
               any(l.memo) AS memo_text, sum(l.debit) AS amount, any(l.preparer) AS prep, any(l.approver) AS appr
        FROM ledger AS l
        WHERE l.memo ILIKE {q:String} OR l.document_number ILIKE {q:String} OR l.entry_number = {raw:String}
           OR l.preparer ILIKE {q:String} OR l.approver ILIKE {q:String}
        GROUP BY entry_number ORDER BY entry_number LIMIT {limit:UInt32}
    """, {"q": f"%{q}%", "raw": q, "limit": limit})


@app.get("/api/people")
def people(dataset: str | None = None):
    return query_dicts(ds(dataset), """
        SELECT s.`Person ID` person_id, s.`Employee no` employee_no, s.Name name, s.Title title,
               s.Department department, s.Manager manager,
               countIf(l.preparer_id = s.`Person ID`) prepared_lines,
               countIf(l.approver_id = s.`Person ID`) approved_lines
        FROM rec_company_staff_directory s
        LEFT JOIN ledger l ON l.preparer_id = s.`Person ID` OR l.approver_id = s.`Person ID`
        GROUP BY ALL ORDER BY name
    """)


@app.get("/api/records")
def records(dataset: str | None = None):
    return query_dicts(ds(dataset), "SELECT * FROM records_index ORDER BY path")


@app.get("/api/records/file/{path:path}")
def record_file(path: str, dataset: str | None = None):
    root = (settings().data_dir / ds(dataset) / "records").resolve()
    p = (root / path).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


class PbcRequest(BaseModel):
    transaction_ids: list[str]
    confirm_spend: bool = False  # the UI must explicitly confirm before units are spent


@app.post("/api/pbc")
def pbc(req: PbcRequest, dataset: str | None = None):
    c = PbcClient(ds(dataset), dry_run=not req.confirm_spend)
    new = [t for t in dict.fromkeys(req.transaction_ids) if c.cached(t) is None]
    if new and not req.confirm_spend:
        return {"needs_confirmation": True, "new_ids": new, "units": len(new)}
    try:
        results = c.fetch(req.transaction_ids)
    except BudgetExceeded as e:
        raise HTTPException(402, str(e)) from e
    return {"needs_confirmation": False, "results": [r.__dict__ | {"raw": None} for r in results]}


@app.get("/api/documents/{document_id}")
def document(document_id: str, dataset: str | None = None):
    c = PbcClient(ds(dataset))
    for f in c.pbc_dir.glob("*.json"):
        for d in json.loads(f.read_text())["documents"]:
            if d["document_id"] == document_id:
                return FileResponse(c.download(d))
    raise HTTPException(404, "document not received yet")


# Serve the built frontend in production (mise run build && mise run serve).
_dist = REPO_ROOT / "frontend" / "dist"
if Path(_dist).exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
