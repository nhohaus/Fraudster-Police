"""Ask about this case: a grounded, free chat for auditors.

Answers come only from data we hold: the case file, documents already received in this run, company records and fixed,
parameterised queries over the free ledger. The model never writes SQL, never requests documents (it proposes them as
buttons the auditor clicks) and never accuses. Every claim must cite an entry, a document or a record (rec:<path>);
citations the model did not actually see are dropped. Threads are kept per case or person so teammates share them.
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import ledger, runs
from .config import settings
from .db import client, query_dicts
from .download import ensure_records

router = APIRouter(prefix="/api")

DDL = """CREATE TABLE IF NOT EXISTS chat_messages (
    run_id String, thread String, case_id String, person_id String, role LowCardinality(String),
    author String, text String, citations String, at DateTime64(3)
) ENGINE = MergeTree ORDER BY (run_id, thread, at)"""
MAX_ROUNDS = 4        # tool-calling rounds per question
MAX_TOOL_CHARS = 12_000
_ensured: set[str] = set()


def ensure(dataset: str) -> None:
    if dataset not in _ensured:
        client(dataset).command(DDL)
        _ensured.add(dataset)


# ---------------------------------------------------------------- tools: fixed, parameterised, read-only

def _lim(n, hi=50) -> int:
    try:
        return max(1, min(int(n or 20), hi))
    except (TypeError, ValueError):
        return 20


def t_person_profile(d: str, run: str, person_id: str = "", name: str = "") -> dict:
    """Who a person is: title, department, manager, approval limit, how much they keyed and approved, rule hits."""
    p = query_dicts(d, """SELECT p.person_id AS person_id, p.name AS name, p.title AS title, p.department AS department,
                                 p.approval_limit AS approval_limit, p.unlimited AS unlimited, m.name AS manager, m.title AS manager_title
                          FROM people p LEFT JOIN people m ON m.person_id = p.manager_id
                          WHERE p.person_id = {p:String} OR (p.name ILIKE {n:String} AND {n:String} != '%%') LIMIT 3""",
                    {"p": person_id, "n": f"%{name}%"})
    if not p:
        return {"error": "no such person in the staff directory"}
    pid = p[0]["person_id"]
    act = query_dicts(d, """SELECT countIf(preparer_id = {p:String}) AS keyed, countIf(approver_id = {p:String}) AS approved,
                                   sumIf(abs(amount), approver_id = {p:String}) AS approved_amount, maxIf(abs(amount), approver_id = {p:String}) AS largest_approval,
                                   countIf(preparer_id = {p:String} AND approver_id = {p:String}) AS self_approved
                            FROM entries WHERE preparer_id = {p:String} OR approver_id = {p:String}""", {"p": pid})[0]
    hits = query_dicts(d, """SELECT s.rule AS rule, any(s.title) AS title, count() AS entries FROM signals_scored s
                             WHERE s.person_id = {p:String} GROUP BY s.rule ORDER BY entries DESC LIMIT 15""", {"p": pid})
    return {"person": p[0], "matches": len(p), "activity": act, "rule_hits": hits}


def t_person_entries(d: str, run: str, person_id: str, role: str = "either", source: str = "", sort: str = "amount_desc", limit: int = 20) -> dict:
    """A person's ledger entries (keyed, approved or either), with rules hit and whether this run holds the documents."""
    f = ledger.Filters(person_id=person_id, person_role=role if role in ("keyed", "approved") else "either",
                       sources=[source] if source else [], run_id=run)
    out = ledger.page(d, f, sort if sort in ledger.SORTS else "amount_desc", 0, _lim(limit))
    return _slim_page(out)


def t_peers_same_title(d: str, run: str, person_id: str) -> dict:
    """Everyone with the same job title: how much each keyed and approved, the largest approval and rule hits (what is normal)."""
    rows = query_dicts(d, """
        WITH (SELECT title FROM people WHERE person_id = {p:String} LIMIT 1) AS t
        SELECT p.person_id AS person_id, p.name AS name, p.title AS title, p.approval_limit AS approval_limit,
               countIf(e.preparer_id = p.person_id) AS keyed, countIf(e.approver_id = p.person_id) AS approved,
               maxIf(abs(e.amount), e.approver_id = p.person_id) AS largest_approval,
               countIf(e.preparer_id = p.person_id AND e.approver_id = p.person_id) AS self_approved,
               (SELECT count() FROM signals_scored s WHERE s.person_id = p.person_id) AS rule_hits
        FROM people p LEFT JOIN entries e ON e.preparer_id = p.person_id OR e.approver_id = p.person_id
        WHERE p.title = t GROUP BY p.person_id, p.name, p.title, p.approval_limit ORDER BY keyed DESC LIMIT 60""", {"p": person_id})
    return {"title": rows[0]["title"] if rows else "", "people": rows}


def t_counterparty_history(d: str, run: str, name: str, limit: int = 20) -> dict:
    """Entries with a supplier, customer or payee (name matched in part), who keyed and approved them, and totals."""
    f = ledger.Filters(counterparty=name, run_id=run)
    out = _slim_page(ledger.page(d, f, "date_asc", 0, _lim(limit)))
    out["by_person"] = query_dicts(d, """SELECT e.preparer AS keyed_by, e.approver AS approved_by, count() AS entries, sum(abs(e.amount)) AS amount
        FROM entries e WHERE e.entry_number IN (SELECT entry_number FROM entry_counterparty WHERE counterparty ILIKE {cp:String})
        GROUP BY keyed_by, approved_by ORDER BY entries DESC LIMIT 15""", {"cp": f"%{name}%"})
    return out


def t_rule_hits(d: str, run: str, person_id: str = "", entry_id: str = "", rule: str = "", limit: int = 30) -> dict:
    """What the rules flagged, for a person, an entry or one rule, with the rule's innocent explanation."""
    rows = query_dicts(d, """SELECT s.entry_number AS entry, s.rule AS rule, s.title AS title, s.detail AS detail, s.counterparty AS counterparty,
                                    c.innocent AS innocent_explanation
                             FROM signals_scored s LEFT JOIN rule_catalog c ON c.rule = s.rule
                             WHERE ({p:String} = '' OR s.person_id = {p:String}) AND ({e:String} = '' OR s.entry_number = {e:String})
                               AND ({r:String} = '' OR s.rule = {r:String}) AND ({p:String} != '' OR {e:String} != '' OR {r:String} != '')
                             ORDER BY s.weight DESC LIMIT {l:UInt32}""", {"p": person_id, "e": entry_id, "r": rule, "l": _lim(limit)})
    return {"hits": rows}


def t_entry_detail(d: str, run: str, entry_id: str) -> dict:
    """One entry: its ledger lines, hard links found in its documents, and the documents this run holds for it."""
    lines = query_dicts(d, """SELECT line, toString(posting_date) AS date, source, document_number, memo, account, debit, credit,
                                     preparer, approver, status FROM ledger WHERE entry_number = {e:String} ORDER BY line LIMIT 40""", {"e": entry_id})
    if not lines:
        return {"error": "no such entry"}
    links = query_dicts(d, """SELECT link_type, strength, person_hint, detail, document_ids FROM hard_links
                              WHERE transaction_id = {e:String} ORDER BY version DESC, extracted_at DESC LIMIT 20""", {"e": entry_id})
    held = entry_id in runs.requested(d, run)
    docs = []
    if held:
        from .pbc_client import PbcClient
        docs = [{"document_id": x["document_id"], "filename": x.get("filename", "")} for x in (PbcClient(d).cached(entry_id) or {}).get("documents", [])]
    return {"lines": lines, "hard_links": links, "documents_held_in_this_run": held, "documents": docs,
            **({} if held else {"note": "this run does not hold its documents; requesting them costs 1 unit (propose it, never assume)"})}


def t_links_by_person(d: str, run: str, name: str, link_type: str = "", limit: int = 30) -> dict:
    """Hard links (from documents) that name a person, e.g. who overrode a control or changed bank details, across all entries."""
    rows = query_dicts(d, """SELECT transaction_id AS entry, link_type, strength, person_hint, detail, document_ids FROM hard_links
                             WHERE person_hint ILIKE {n:String} AND ({t:String} = '' OR link_type = {t:String})
                             ORDER BY extracted_at DESC LIMIT {l:UInt32}""", {"n": f"%{name}%", "t": link_type, "l": _lim(limit)})
    return {"links": rows, "note": "only entries whose documents someone requested have links; others are unknown, not clean"}


def t_read_document(d: str, run: str, document_id: str) -> dict:
    """Read a document received in this run (text documents only)."""
    from .accusations import run_documents
    from .hard_links import doc_text
    from .pbc_client import PbcClient, valid_doc_id
    try:
        document_id = valid_doc_id(document_id)
    except ValueError:
        return {"error": "bad document id"}
    if document_id not in run_documents(d, run):
        return {"error": "this document was not received in this run"}
    c = PbcClient(d)
    doc = c.find_document(document_id)
    if doc is None:
        return {"error": "document not found"}
    path = c.download(doc)
    if path.suffix.lower() not in (".html", ".htm", ".csv", ".txt"):
        facts = query_dicts(d, "SELECT facts FROM doc_facts FINAL WHERE facts LIKE {i:String} LIMIT 1", {"i": f"%{document_id}%"})
        return {"filename": doc["filename"], "text": None, "facts": facts[0]["facts"][:6000] if facts else ""}
    return {"filename": doc["filename"], "text": doc_text(path)[:8000]}


def t_search_records(d: str, run: str, query: str, limit: int = 10) -> dict:
    """Search the company records (policies, authority matrix, registers…) by title, path or policy text. Cite as rec:<path>."""
    q = f"%{query}%"
    idx = query_dicts(d, "SELECT path, kind, title FROM records_index WHERE title ILIKE {q:String} OR path ILIKE {q:String} OR kind ILIKE {q:String} LIMIT {l:UInt32}",
                      {"q": q, "l": _lim(limit, 20)})
    pol = query_dicts(d, """SELECT _path AS path, substring(text, greatest(1, positionCaseInsensitive(text, {raw:String}) - 200), 600) AS snippet
                            FROM rec_policy_text WHERE text ILIKE {q:String} LIMIT 5""", {"q": q, "raw": query})
    return {"records": idx, "policy_passages": pol}


def t_read_record(d: str, run: str, path: str) -> dict:
    """Read one company record by its path (from search_records). Cite it as rec:<path>."""
    from . import records
    path = path.removeprefix("rec:")
    known = query_dicts(d, "SELECT path FROM records_index WHERE path = {p:String} UNION ALL SELECT _path FROM rec_policy_text WHERE _path = {p:String}",
                        {"p": path})
    if not known or ".." in path:
        return {"error": "no such record; use search_records to find its path"}
    try:
        return {"path": path, "text": records.text(d, path)[:8000]}
    except Exception as e:  # noqa: BLE001 - a missing record is an answer, not a crash
        return {"error": f"cannot read {path}: {type(e).__name__}"}


TOOLS = {f.__name__.removeprefix("t_"): f for f in [t_person_profile, t_person_entries, t_peers_same_title, t_counterparty_history,
                                                     t_rule_hits, t_entry_detail, t_links_by_person, t_read_document,
                                                     t_search_records, t_read_record]}
PARAMS = {  # name: (type, description); every tool's parameters, all optional unless listed in REQUIRED
    "person_id": ("STRING", "staff id such as p-00042"), "name": ("STRING", "a name or part of one"),
    "role": ("STRING", "keyed | approved | either"), "source": ("STRING", "ledger source, e.g. Accounts Payable"),
    "sort": ("STRING", "amount_desc | amount_asc | date_desc | date_asc"), "limit": ("INTEGER", "max rows (≤50)"),
    "entry_id": ("STRING", "ledger entry number"), "rule": ("STRING", "rule code"), "link_type": ("STRING", "hard link type, e.g. CONTROL_OVERRIDDEN_BY"),
    "document_id": ("STRING", "document id such as doc-…"), "query": ("STRING", "words to search for"), "path": ("STRING", "record path"),
}
REQUIRED = {"person_entries": ["person_id"], "peers_same_title": ["person_id"], "counterparty_history": ["name"], "entry_detail": ["entry_id"],
            "links_by_person": ["name"], "read_document": ["document_id"], "search_records": ["query"], "read_record": ["path"]}


def run_tool(d: str, run: str, name: str, args: dict) -> dict:
    f = TOOLS.get(name)
    if f is None:
        return {"error": f"unknown tool {name}"}
    import inspect
    allowed = set(inspect.signature(f).parameters) - {"d", "run"}
    try:
        return f(d, run, **{k: v for k, v in (args or {}).items() if k in allowed})
    except TypeError as e:
        return {"error": f"bad arguments: {e}"}


def _slim_page(out: dict) -> dict:
    keep = ("entry_number", "date", "source", "memo", "amount", "prep", "appr", "counterparty", "rules", "held")
    return {"total": out["total"], "total_amount": out["total_amount"], "entries": [{k: r[k] for k in keep} for r in out["rows"]]}


def declarations():
    from google.genai import types
    out = []
    for name, f in TOOLS.items():
        import inspect
        ps = [p for p in inspect.signature(f).parameters if p not in ("d", "run")]
        props = {p: types.Schema(type=PARAMS[p][0], description=PARAMS[p][1]) for p in ps}
        out.append(types.FunctionDeclaration(name=name, description=(f.__doc__ or "").strip(),
                                             parameters=types.Schema(type="OBJECT", properties=props, required=REQUIRED.get(name, []))))
    return [types.Tool(function_declarations=out)]


# ---------------------------------------------------------------- context, answer, thread

def _json(x) -> str:
    return json.dumps(x, default=str, ensure_ascii=False)


def case_context(d: str, run: str, case_id: str, person_id: str) -> str:
    parts = []
    if case_id:
        from . import casefile
        try:
            c = casefile.case(d, run, case_id)
            c.pop("assessment", None)
            parts.append("CASE FILE:\n" + _json(c)[:30_000])
        except KeyError:
            parts.append(f"(no case {case_id} in this run)")
    if person_id:
        parts.append("PERSON:\n" + _json(t_person_profile(d, run, person_id=person_id)))
    held = sorted(runs.requested(d, run))
    parts.append(f"ENTRIES WHOSE DOCUMENTS THIS RUN HOLDS ({len(held)}): " + ", ".join(held[:400]))
    return "\n\n".join(parts)


SYSTEM = """You help an auditor investigate possible fraud. Answer ONLY from the case file, the tool results and the records
you are given. Use the tools to look things up; they are free. Never guess: if the data does not show it, say you do not know
and which entry or document would settle it. You cannot request documents, spend units or send accusations. Plain language,
short (at most ~120 words; answer the question first, then the citations), no jargon. Every factual claim cites its source in square brackets right after it: an entry number
[GJ-2025-0001650], a document id [doc-…] or a company record [rec:policy/POL-PAY.html]. Only cite ids you saw in the data."""


class Answer(BaseModel):
    answer: str = Field(description="the reply, with [id] citations after each claim")
    citations: list[str] = Field(description="every id cited: entry numbers, doc-… ids and rec:<path>")
    request_entries: list[str] = Field(description="entry numbers whose documents (not held yet) would settle the question; at most 3")
    offer_accusation_draft: bool = Field(description="true only if the evidence already supports accusing the person of this case/view")


def _cited(text: str) -> list[str]:
    """Ids cited inline as [id] or [id1, id2]."""
    return [x.strip() for grp in re.findall(r"\[([^\[\]]{3,200})\]", text) for x in re.split(r"[,;]\s*", grp) if x.strip()]


def answer(d: str, run: str, case_id: str, person_id: str, question: str, history: list[dict]) -> dict:
    from google.genai import types

    from .llm import call
    s = settings()
    ctx = case_context(d, run, case_id, person_id)
    convo = "\n".join(f"{m['role'].upper()}: {m['text']}" for m in history[-10:])
    contents = [types.Content(role="user", parts=[types.Part.from_text(text=f"{ctx}\n\nEARLIER IN THIS THREAD:\n{convo or '(none)'}\n\nQUESTION: {question}")])]
    cfg = types.GenerateContentConfig(system_instruction=SYSTEM + "\nFirst gather what you need with the tools, then reply 'READY'.",
                                      tools=declarations(), automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
    trace = []
    for _ in range(MAX_ROUNDS):
        res = call(s.gemini_fast_model, contents, cfg)
        calls = res.function_calls or []
        if not calls:
            break
        contents.append(res.candidates[0].content)
        parts = []
        for fc in calls:
            out = run_tool(d, run, fc.name, dict(fc.args or {}))
            text = _json(out)[:MAX_TOOL_CHARS]
            trace.append({"tool": fc.name, "args": dict(fc.args or {}), "result": text})
            parts.append(types.Part.from_function_response(name=fc.name, response={"result": text}))
        contents.append(types.Content(role="user", parts=parts))
    evidence = "\n\n".join(f"TOOL {t['tool']}({_json(t['args'])}):\n{t['result']}" for t in trace)
    final = call(s.gemini_model, [types.Content(role="user", parts=[types.Part.from_text(
        text=f"{ctx}\n\nTOOL RESULTS:\n{evidence or '(none)'}\n\nEARLIER IN THIS THREAD:\n{convo or '(none)'}\n\nQUESTION: {question}")])],
        types.GenerateContentConfig(system_instruction=SYSTEM, response_mime_type="application/json", response_schema=Answer))
    a = Answer.model_validate_json(final.text or "{}")
    known = {r["entry_number"] for r in query_dicts(d, "SELECT entry_number FROM entries WHERE entry_number IN {e:Array(String)}",
                                                     {"e": list(a.request_entries)[:10] or [""]})}
    return ground(a, ctx + evidence, runs.requested(d, run), known, [t["tool"] for t in trace])


def ground(a: Answer, seen_text: str, held: set[str], known_entries: set[str], tools: list[str]) -> dict:
    """Keep only citations the model actually saw in the data, and proposed requests for real entries not held yet."""
    cands = list(dict.fromkeys(_cited(a.answer) + list(a.citations)))
    ok = lambda c: len(c) >= 4 and (c.removeprefix("rec:") in seen_text)
    req = [e for e in dict.fromkeys(a.request_entries) if e in known_entries and e not in held][:3]
    return {"text": a.answer, "citations": [c for c in cands if ok(c)], "unverified": [c for c in cands if not ok(c)],
            "requests": req, "open_draft": a.offer_accusation_draft, "tools": tools}


def thread_key(case_id: str, person_id: str) -> str:
    if case_id:
        return f"case:{case_id}"
    if person_id:
        return f"person:{person_id}"
    raise HTTPException(400, "give a case_id or a person_id")


def messages(d: str, run: str, thread: str) -> list[dict]:
    ensure(d)
    rows = query_dicts(d, """SELECT role, author, text, citations, toString(at) AS at FROM chat_messages
                             WHERE run_id = {r:String} AND thread = {t:String} ORDER BY at LIMIT 200""", {"r": run, "t": thread})
    for r in rows:
        r["meta"] = json.loads(r.pop("citations") or "{}")
    return rows


def save(d: str, run: str, thread: str, case_id: str, person_id: str, role: str, author: str, text: str, meta: dict) -> None:
    ensure(d)
    client(d).insert("chat_messages", [[run, thread, case_id, person_id, role, author, text, _json(meta), datetime.fromtimestamp(time.time(), UTC)]],
                     column_names=["run_id", "thread", "case_id", "person_id", "role", "author", "text", "citations", "at"])


def _ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    ensure_records(d)
    return d


class AskBody(BaseModel):
    case_id: str = Field("", max_length=200)
    person_id: str = Field("", max_length=40)
    question: str = Field(min_length=3, max_length=1000)
    by: str = Field("", max_length=60)


@router.get("/runs/{run_id}/chat")
def get_thread(run_id: str, dataset: str | None = None, case_id: str = Query("", max_length=200), person_id: str = Query("", max_length=40)):
    return {"messages": messages(_ds(dataset), run_id, thread_key(case_id, person_id))}


@router.post("/runs/{run_id}/chat")
def ask(run_id: str, body: AskBody, dataset: str | None = None):
    d = _ds(dataset)
    thread = thread_key(body.case_id, body.person_id)
    history = messages(d, run_id, thread)
    save(d, run_id, thread, body.case_id, body.person_id, "auditor", body.by, body.question.strip(), {})
    try:
        out = answer(d, run_id, body.case_id, body.person_id, body.question.strip(), history)
    except Exception as e:
        raise HTTPException(502, f"the assistant could not answer ({type(e).__name__}); try again") from e
    meta = {k: out[k] for k in ("citations", "unverified", "requests", "open_draft", "tools")}
    save(d, run_id, thread, body.case_id, body.person_id, "assistant", "", out["text"], meta)
    return {"role": "assistant", "text": out["text"], "meta": meta}
