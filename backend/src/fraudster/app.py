"""FastAPI backend for the investigation UI.

    mise run api    -> http://localhost:8000/docs
"""

import base64
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import runs
from .config import REPO_ROOT, settings
from .db import query_dicts
from .leads import router as leads_router
from .pbc_client import BudgetExceeded, PbcClient


@asynccontextmanager
async def lifespan(_: FastAPI):
    # On Cloud Run the container starts empty: fetch the free records files the UI links to.
    s = settings()
    if not (s.data_dir / s.dataset / "records").exists():
        from .download import download
        download(s.dataset)
    yield


app = FastAPI(title="Fraudster Police", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"], allow_methods=["*"],
                   allow_headers=["*"])


app.include_router(leads_router)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Password-protect the hosted app (it can spend our metered units). Off when APP_PASSWORD is empty."""
    s = settings()
    if not s.app_password or request.url.path == "/api/health":
        return await call_next(request)
    try:
        scheme, _, cred = request.headers.get("authorization", "").partition(" ")
        user, _, pw = base64.b64decode(cred).decode().partition(":")
        ok = scheme.lower() == "basic" and secrets.compare_digest(user, s.app_user) \
            and secrets.compare_digest(pw, s.app_password)
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Fraudster Police"'})
    return await call_next(request)


def ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    return d


@app.get("/api/health")
def health():
    return {"ok": True, "dataset": settings().dataset}


@app.get("/api/health/llm")
def health_llm():
    """Checks that Gemini (Vertex AI) is reachable with this runtime's credentials."""
    from .llm import generate
    s = settings()
    return {"model": s.gemini_fast_model, "reply": generate("Reply with exactly: ok", model=s.gemini_fast_model)}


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


@app.get("/api/ledger/latest")
def ledger_latest(dataset: str | None = None, limit: int = 200):
    """Default list for the UI before anything is searched: the most recent entries."""
    return query_dicts(ds(dataset), """
        SELECT entry_number, any(l.posting_date) AS date, any(l.source) AS src, any(l.document_number) AS doc,
               any(l.memo) AS memo_text, sum(l.debit) AS amount, any(l.preparer) AS prep, any(l.approver) AS appr
        FROM ledger AS l
        GROUP BY entry_number ORDER BY date DESC, entry_number DESC LIMIT {limit:UInt32}
    """, {"limit": limit})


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
    run_id: str = runs.BASELINE_ID  # which run this request belongs to (see runs.py)


@app.post("/api/pbc")
def pbc(req: PbcRequest, dataset: str | None = None):
    """Documents behind entries, scoped to a run.

    Without confirm_spend nothing is requested: it returns what this run already holds, and for the rest
    whether asking would cost a real unit (never requested by the team) or only a run unit (in our cache).
    """
    d = ds(dataset)
    ids = list(dict.fromkeys(req.transaction_ids))
    c = PbcClient(d, dry_run=not req.confirm_spend)
    have = runs.requested(d, req.run_id)
    new = [t for t in ids if t not in have]
    if new and not req.confirm_spend:
        cached = [t for t in new if c.cached(t) is not None]
        held = [r.__dict__ | {"raw": None} for r in c.fetch([t for t in ids if t in have])] if len(new) < len(ids) else []
        return {"needs_confirmation": True, "new_ids": new, "run_units": len(new),
                "real_units": len(new) - len(cached), "cached_ids": cached, "results": held}
    try:
        results = c.fetch(ids)
    except BudgetExceeded as e:
        raise HTTPException(402, str(e)) from e
    runs.record(d, req.run_id, [r for r in results if r.transaction_id in new])
    return {"needs_confirmation": False, "results": [r.__dict__ | {"raw": None} for r in results]}


# ---------- runs (strategies compared from an empty start) ----------
class RunCreate(BaseModel):
    name: str
    notes: str = ""
    owner: str = ""
    unit_budget: int = 0


@app.get("/api/runs")
def runs_list(dataset: str | None = None, include_archived: bool = False):
    return runs.list_runs(ds(dataset), include_archived)


@app.post("/api/runs")
def runs_create(body: RunCreate, dataset: str | None = None):
    return runs.create(ds(dataset), body.name, body.notes, body.owner, body.unit_budget)


@app.get("/api/runs/{run_id}/requests")
def runs_requests(run_id: str, dataset: str | None = None):
    return query_dicts(ds(dataset), """
        SELECT q.transaction_id AS transaction_id, max(q.at) AS at, max(q.fresh) AS fresh, max(q.documents) AS documents,
               any(e.source) AS source, any(e.memo) AS memo
        FROM run_requests q LEFT JOIN entries e ON e.entry_number = q.transaction_id
        WHERE q.run_id = {r:String} AND q.status = 'ready' GROUP BY q.transaction_id ORDER BY at DESC
    """, {"r": run_id})


@app.post("/api/runs/{run_id}/archive")
def runs_archive(run_id: str, archived: bool = True, dataset: str | None = None):
    if run_id == runs.BASELINE_ID:
        raise HTTPException(400, "the baseline run cannot be archived")
    try:
        return runs.archive(ds(dataset), run_id, archived)
    except KeyError as e:
        raise HTTPException(404, "unknown run") from e


@app.get("/api/documents/{document_id}")
def document(document_id: str, dataset: str | None = None):
    c = PbcClient(ds(dataset))
    d = c.find_document(document_id)
    if d is None:
        raise HTTPException(404, "document not received yet")
    return FileResponse(c.download(d))


# Serve the built frontend in production (mise run build && mise run serve).
_dist = REPO_ROOT / "frontend" / "dist"
if Path(_dist).exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
