"""API for guided runs: AI-proposed steps, approvals, autopilot, case assessments, accusations."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import accusations, autorun, casefile, docrequests, evidence, hard_links, investigator, review
from .config import settings
from .download import ensure_records
from .pbc_client import valid_tx

router = APIRouter(prefix="/api")


def _ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    ensure_records(d)
    return d


@router.get("/runs/{run_id}/steps")
def list_steps(run_id: str, dataset: str | None = None):
    return investigator.steps(_ds(dataset), run_id)


@router.post("/runs/{run_id}/propose")
def propose(run_id: str, dataset: str | None = None):
    return investigator.propose(_ds(dataset), run_id)


@router.post("/runs/{run_id}/steps/{step_id}/approve")
def approve(run_id: str, step_id: str, dataset: str | None = None):
    try:
        return investigator.approve(_ds(dataset), run_id, step_id)
    except KeyError as e:
        raise HTTPException(404, "unknown step") from e


@router.post("/runs/{run_id}/steps/{step_id}/skip")
def skip(run_id: str, step_id: str, dataset: str | None = None):
    try:
        return investigator.skip(_ds(dataset), run_id, step_id)
    except KeyError as e:
        raise HTTPException(404, "unknown step") from e


class Autopilot(BaseModel):
    max_steps: int = Field(5, ge=1, le=15)


@router.post("/runs/{run_id}/autopilot")
def autopilot(run_id: str, body: Autopilot, dataset: str | None = None):
    return investigator.autopilot(_ds(dataset), run_id, body.max_steps)


class AssessBody(BaseModel):
    lead_type: str
    lead_id: str
    lead_name: str = ""


@router.post("/runs/{run_id}/assess")
def assess(run_id: str, body: AssessBody, dataset: str | None = None):
    d = _ds(dataset)
    investigator.ensure(d)
    return investigator.assess(d, run_id, body.lead_type, body.lead_id, body.lead_name)


@router.get("/facts/{transaction_id}")
def facts(transaction_id: str, dataset: str | None = None):
    f = evidence.extract(_ds(dataset), transaction_id)
    if f is None:
        raise HTTPException(404, "no documents held for this entry")
    return f


@router.get("/hard-links/{transaction_id}")
def entry_hard_links(transaction_id: str, dataset: str | None = None):
    """Rule-based hard links + staff warnings in the documents we hold for one entry (free, no AI)."""
    try:
        tx = valid_tx(transaction_id)
    except ValueError as e:
        raise HTTPException(400, "not a ledger entry number") from e
    return hard_links.extract(_ds(dataset), tx)


class AccuseBody(BaseModel):
    person_id: str
    transaction_ids: list[str] = Field(max_length=100)
    document_ids: list[str] = Field(max_length=20)
    reasoning: str = Field(max_length=4000)
    confirm: bool = False  # a person must tick "I reviewed this" in the UI
    sent_by: str = Field("", max_length=80)  # who sends it (required in the Final, with a second person's sign-off)
    override_reason: str = Field("", max_length=1000)  # required when the current case does not pass the gate


@router.post("/runs/{run_id}/accuse/check")
def accuse_check(run_id: str, body: AccuseBody, dataset: str | None = None):
    try:
        return accusations.validate(_ds(dataset), run_id, body.person_id, body.transaction_ids, body.document_ids, body.reasoning)
    except accusations.AccusationError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/runs/{run_id}/accuse")
def accuse(run_id: str, body: AccuseBody, dataset: str | None = None):
    if not body.confirm:
        raise HTTPException(400, "a person must confirm before an accusation is sent")
    d = _ds(dataset)
    # The gate, re-checked on the server: the case must be 'suggested' (and the trial agree) unless a person overrides it.
    gate_ok, gate_why = review.gate_check(d, run_id, body.person_id)
    if not gate_ok and len(body.override_reason.strip()) < 30:
        raise HTTPException(400, f"this case does not pass the gate ({gate_why}); an override reason of at least 30 characters is required")
    so = review.signoff_for(d, run_id, body.person_id, body.transaction_ids, body.document_ids, body.reasoning)
    if d == "final":  # four eyes: a named second teammate signed off this exact draft of the current case
        if len(body.sent_by.strip()) < 2:
            raise HTTPException(400, "say who is sending the accusation")
        if not so or so["by"].strip().lower() == body.sent_by.strip().lower():
            raise HTTPException(400, "a second teammate must sign off this exact draft before it is sent "
                                     "(a sign-off no longer counts once the entries, documents, reasoning or the case change)")
    try:
        out = accusations.send(d, run_id, body.person_id, body.transaction_ids, body.document_ids, body.reasoning)
    except accusations.AccusationError as e:
        raise HTTPException(422, str(e)) from e
    if out.get("accusation_id"):
        review.record(d, out["accusation_id"], "sent", body.sent_by or "unknown")
        if so:
            review.record(d, out["accusation_id"], "signoff", so["by"], so["reason"])
        if not gate_ok:
            review.record(d, out["accusation_id"], "override", body.sent_by or "unknown", f"{body.override_reason.strip()} [gate: {gate_why}]")
    return out


@router.post("/accusations/sync")
def accusations_sync(dataset: str | None = None):
    return {"added": accusations.sync(_ds(dataset))}


# ---------- full automated investigation ----------
class InvestigateBody(BaseModel):
    target: int = Field(3, ge=1, le=40, description="new people to find (Practice 6, Final 20 in total)")
    budget: int | None = Field(None, ge=1, le=2000, description="optional unit cap; none by default")
    max_leads: int = Field(120, ge=1, le=300)
    new_only: bool = Field(True, description="skip people already accused and leads examined before")


@router.post("/runs/{run_id}/investigate")
def investigate(run_id: str, body: InvestigateBody, dataset: str | None = None):
    """Start the whole investigation in the background. It requests documents within the budget but never accuses."""
    return autorun.start(_ds(dataset), run_id, body.target, body.budget, body.max_leads, body.new_only)


@router.get("/runs/{run_id}/investigation")
def investigation(run_id: str, dataset: str | None = None):
    d = _ds(dataset)
    accused = autorun.accused_people(d)
    team = {"confirmed": sum(1 for v in accused.values() if v == 1), "wrong": sum(1 for v in accused.values() if v == 0),
            "pending": sum(1 for v in accused.values() if v is None),
            "people_to_find": 20 if d == "final" else 6}
    return {"job": autorun.status(d, run_id), "cases": autorun.cases(d, run_id), "team": team}


# ---------- extra supporting documents a case wants (see docrequests.py) ----------
@router.get("/runs/{run_id}/doc-requests")
def doc_requests(run_id: str, dataset: str | None = None):
    """Every document request of the run (waiting first): {"waiting": n, "requests": [...]}."""
    return docrequests.listing(_ds(dataset), run_id)


class DecideBody(BaseModel):
    request_ids: list[str] = Field(..., min_length=1, max_length=50)
    approve: bool
    note: str = Field("", max_length=300, description="why a person rejected it (shown in the history)")


@router.post("/runs/{run_id}/doc-requests/decide")
def doc_requests_decide(run_id: str, body: DecideBody, dataset: str | None = None):
    """Approve (request through the normal path, logged to the run; the case is then re-assessed and re-tried in
    the background) or reject waiting requests."""
    return docrequests.decide(_ds(dataset), run_id, body.request_ids, body.approve, body.note)


@router.post("/runs/{run_id}/investigation/stop")
def investigation_stop(run_id: str, dataset: str | None = None):
    """Stop starting new leads and requests; the job writes up the leads it finished."""
    return autorun.stop(_ds(dataset), run_id)


@router.get("/runs/{run_id}/cases/{case_id}")
def case_detail(run_id: str, case_id: str, dataset: str | None = None):
    """The full trail behind one case: lead -> entries -> documents -> checks -> verdict."""
    try:
        return casefile.case(_ds(dataset), run_id, case_id)
    except KeyError as e:
        raise HTTPException(404, "unknown case") from e


@router.get("/documents/{document_id}/text")
def document_text(document_id: str, dataset: str | None = None):
    """Readable text of a received document (HTML/CSV as plain text, never rendered as a page). PDFs/images: no text."""
    from .hard_links import doc_text, doc_type
    from .pbc_client import PbcClient, valid_doc_id
    try:
        document_id = valid_doc_id(document_id)
    except ValueError as e:
        raise HTTPException(400, "bad document id") from e
    c = PbcClient(_ds(dataset))
    d = c.find_document(document_id)
    if d is None:
        raise HTTPException(404, "document not received yet")
    path = c.download(d)
    is_text = path.suffix.lower() in (".html", ".htm", ".csv", ".txt")
    return {"document_id": document_id, "filename": d["filename"], "kind": doc_type(d["filename"]),
            "content_type": d.get("content_type", ""), "text": doc_text(path)[:20000] if is_text else None}
