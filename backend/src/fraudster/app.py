"""FastAPI backend for the investigation UI.

    mise run api    -> http://localhost:8000/docs
"""

import base64
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as FPath
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import runs
from .assist import router as assist_router
from .chat import router as chat_router
from .company import router as company_router
from .config import REPO_ROOT, settings
from .db import query_dicts
from .download import ensure_records
from .leads import router as leads_router
from .ledger import router as ledger_router
from .pbc_client import BudgetExceeded, PbcClient, valid_doc_id, valid_tx
from .review import router as review_router
from .voice import router as voice_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    # On Cloud Run the container starts empty: fetch the free records files the UI links to.
    # Started in the background and never fatal (the Final's files may not be released yet); retried on first use.
    from .download import ensure_records
    ensure_records(settings().dataset)
    yield


app = FastAPI(title="Fraudster Police", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"], allow_methods=["*"],
                   allow_headers=["*"])


app.include_router(leads_router)
app.include_router(assist_router)
app.include_router(company_router)
app.include_router(review_router)
app.include_router(ledger_router)
app.include_router(chat_router)
app.include_router(voice_router)


# Requests that change state or cost money (metered units, Gemini) must carry this header. Browsers do not
# let cross-site pages set custom headers, so this blocks CSRF even though Basic auth is sent automatically.
CSRF_HEADER = "x-fraudster-request"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
COSTLY_GETS = {"/api/health/llm"}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Strict-Transport-Security": "max-age=31536000",
}
# Evidence files (HTML from the API or the records zip) render in a sandbox: no scripts, no same-origin access.
# Our own pages may frame them (the inline viewer); no other site can.
SANDBOX_HEADERS = {"Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'self'",
                   "X-Frame-Options": "SAMEORIGIN"}
INLINE_TYPES = {".pdf": "application/pdf", ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
                ".csv": "text/csv; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}


def evidence_file(path: Path, download: bool = False) -> FileResponse:
    """An evidence file with its real type, shown inline (or saved, when asked), always inside the sandbox."""
    from urllib.parse import quote
    mime = INLINE_TYPES.get(path.suffix.lower(), "application/octet-stream")
    how = "attachment" if download or mime == "application/octet-stream" else "inline"
    return FileResponse(path, media_type=mime, headers={**SANDBOX_HEADERS,
                        "Content-Disposition": f"{how}; filename*=UTF-8''{quote(path.name)}", "Cache-Control": "private, max-age=3600"})


def on_cloud_run() -> bool:
    return bool(os.environ.get("K_SERVICE"))


@app.middleware("http")
async def security(request: Request, call_next):
    """CSRF guard + security headers. Runs inside basic_auth (registered later = outermost)."""
    path = request.url.path
    if path.startswith("/api/") and (request.method not in SAFE_METHODS or path in COSTLY_GETS) \
            and request.headers.get(CSRF_HEADER) != "1":
        return Response("missing X-Fraudster-Request header", status_code=403)
    response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    return response


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Password-protect the hosted app (it can spend our metered units).
    Off only for local dev; on Cloud Run a missing APP_PASSWORD fails closed instead of opening the app."""
    s = settings()
    if request.url.path == "/api/health":
        return await call_next(request)
    if not s.app_password:
        if on_cloud_run():
            return Response("APP_PASSWORD is not configured", status_code=503)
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
    ensure_records(d)  # any dataset a request asks for gets its records (background, cheap when present)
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
def ledger_entry(entry: str = FPath(max_length=40), dataset: str | None = None):
    rows = query_dicts(ds(dataset), "SELECT * FROM ledger WHERE entry_number = {e:String} ORDER BY line",
                       {"e": entry})
    if not rows:
        raise HTTPException(404, "unknown entry")
    return rows


@app.get("/api/ledger/latest")
def ledger_latest(dataset: str | None = None, limit: int = Query(200, ge=1, le=1000)):
    """Default list for the UI before anything is searched: the most recent entries."""
    return query_dicts(ds(dataset), """
        SELECT entry_number, any(l.posting_date) AS date, any(l.source) AS src, any(l.document_number) AS doc,
               any(l.memo) AS memo_text, sum(l.debit) AS amount, any(l.preparer) AS prep, any(l.approver) AS appr
        FROM ledger AS l
        GROUP BY entry_number ORDER BY date DESC, entry_number DESC LIMIT {limit:UInt32}
    """, {"limit": limit})


@app.get("/api/ledger/search")
def ledger_search(q: str = Query(min_length=2, max_length=200), dataset: str | None = None,
                  limit: int = Query(200, ge=1, le=1000)):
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
def record_file(path: str, dataset: str | None = None, download: bool = False):
    ensure_records(ds(dataset), wait=30)
    root = (settings().data_dir / ds(dataset) / "records").resolve()
    p = (root / path).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(404)
    return evidence_file(p, download)


class PbcRequest(BaseModel):
    transaction_ids: list[str] = Field(min_length=1, max_length=100)
    confirm_spend: bool = False  # the UI must explicitly confirm before units are spent
    run_id: str = runs.BASELINE_ID  # which run this request belongs to (see runs.py)


@app.post("/api/pbc")
def pbc(req: PbcRequest, dataset: str | None = None):
    """Documents behind entries, scoped to a run.

    Without confirm_spend nothing is requested: it returns what this run already holds, and for the rest
    whether asking would cost a real unit (never requested by the team) or only a run unit (in our cache).
    """
    d = ds(dataset)
    try:
        ids = [valid_tx(t) for t in dict.fromkeys(req.transaction_ids)]
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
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
    name: str = Field(min_length=1, max_length=120)
    notes: str = Field("", max_length=4000)
    owner: str = Field("", max_length=120)
    unit_budget: int = Field(0, ge=0, le=10_000)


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
def document(document_id: str, dataset: str | None = None, download: bool = False):
    try:
        valid_doc_id(document_id)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    c = PbcClient(ds(dataset))
    d = c.find_document(document_id)
    if d is None:
        raise HTTPException(404, "document not received yet")
    return evidence_file(c.download(d), download)


# Serve the built frontend in production (mise run build && mise run serve).
_dist = REPO_ROOT / "frontend" / "dist"
if Path(_dist).exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
