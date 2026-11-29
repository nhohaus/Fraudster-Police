"""Ledger paging/filters and the chat's fixed tools: user input only ever travels as bound parameters."""

from datetime import date

import pytest
from fastapi import HTTPException

from fraudster import chat, ledger

EVIL = "x' OR 1=1; DROP TABLE ledger --"


class Recorder:
    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, dataset, sql, params=None):
        self.calls.append((sql, params or {}))
        for key, rows in self.answers.items():
            if key in sql:
                return rows
        return []


def _no_input_in_sql(rec: Recorder, value: str):
    for sql, params in rec.calls:
        assert value not in sql, sql
    assert any(value in str(p) for _, p in rec.calls)


def test_ledger_where_uses_parameters_for_every_filter():
    f = ledger.Filters(q=EVIL, date_from=date(2025, 1, 1), date_to=date(2025, 2, 1), sources=[EVIL], account=EVIL, person_id=EVIL,
                       person_role="keyed", counterparty=EVIL, amount_min=10, amount_max=20, rules=[EVIL], held=True, run_id=EVIL)
    w, p = ledger.where(f)
    assert EVIL not in w
    assert "e.preparer_id = {pid:String}" in w and "signals_scored WHERE rule IN" in w and "run_requests" in w
    assert p["q"] == f"%{EVIL}%" and p["src"] == [EVIL] and p["rules"] == [EVIL] and p["amin"] == 10


def test_ledger_held_needs_a_run():
    with pytest.raises(HTTPException):
        ledger.where(ledger.Filters(held=True))


def test_ledger_page_totals_and_paging(monkeypatch):
    rows = [{"entry_number": f"GJ-{i}", "amount": -10.0 * i} for i in (1, 2)]
    rec = Recorder({"count() AS n": [{"n": 1234, "amount": 9999.5}], "FROM entries AS e WHERE": rows,
                    "groupUniqArray(rule)": [{"entry_number": "GJ-1", "rules": ["R2", "R1"]}],
                    "entry_counterparty": [{"entry_number": "GJ-2", "cp": "Acme"}], "run_requests": [{"transaction_id": "GJ-2"}]})
    monkeypatch.setattr(ledger, "query_dicts", rec)
    monkeypatch.setattr(ledger.runs, "ensure", lambda d: None)
    out = ledger.page("practice", ledger.Filters(run_id="r"), "amount_desc", 100, 2)
    assert out["total"] == 1234 and out["total_amount"] == 9999.5 and out["page_amount"] == 30.0
    assert out["rows"][0]["rules"] == ["R1", "R2"] and out["rows"][1]["counterparty"] == "Acme" and out["rows"][1]["held"]
    sql, params = next(c for c in rec.calls if "OFFSET" in c[0])
    assert "abs(e.amount) DESC" in sql and params["off"] == 100 and params["lim"] == 2


def test_ledger_rejects_unknown_sort():
    with pytest.raises(HTTPException):
        ledger.page("practice", ledger.Filters(), "amount; DROP TABLE x", 0, 10)


@pytest.mark.parametrize("tool,args,value", [
    ("person_profile", {"person_id": EVIL}, EVIL), ("person_profile", {"name": EVIL}, EVIL),
    ("peers_same_title", {"person_id": EVIL}, EVIL), ("rule_hits", {"entry_id": EVIL}, EVIL),
    ("links_by_person", {"name": EVIL}, EVIL), ("search_records", {"query": EVIL}, EVIL),
    ("entry_detail", {"entry_id": EVIL}, EVIL), ("read_record", {"path": EVIL}, EVIL),
])
def test_chat_tools_bind_user_input(monkeypatch, tool, args, value):
    rec = Recorder()
    monkeypatch.setattr(chat, "query_dicts", rec)
    chat.run_tool("practice", "r", tool, args)
    _no_input_in_sql(rec, value)


def test_chat_ledger_tools_go_through_the_parameterised_ledger(monkeypatch):
    rec = Recorder({"count() AS n": [{"n": 0, "amount": 0}]})
    monkeypatch.setattr(ledger, "query_dicts", rec)
    monkeypatch.setattr(chat, "query_dicts", rec)
    monkeypatch.setattr(ledger.runs, "ensure", lambda d: None)
    chat.run_tool("practice", "r", "person_entries", {"person_id": EVIL, "sort": "evil", "limit": 999})
    chat.run_tool("practice", "r", "counterparty_history", {"name": EVIL})
    _no_input_in_sql(rec, EVIL)
    assert all(p.get("lim", 0) <= 50 for _, p in rec.calls)


def test_unknown_tool_and_bad_arguments_are_answers_not_crashes():
    assert "unknown tool" in chat.run_tool("practice", "r", "drop_table", {})["error"]
    assert "bad arguments" in chat.run_tool("practice", "r", "entry_detail", {})["error"]


def test_read_record_refuses_paths_not_in_the_records(monkeypatch):
    monkeypatch.setattr(chat, "query_dicts", lambda *a, **k: [])
    assert "no such record" in chat.t_read_record("practice", "r", "../../etc/passwd")["error"]


def test_ground_keeps_only_seen_citations_and_unheld_real_requests():
    a = chat.Answer(answer="Paid twice [GJ-1] per [doc-abc123, doc-zzz999] and [rec:policy/POL.html].",
                    citations=["GJ-1"], request_entries=["GJ-2", "GJ-3", "GJ-9"], offer_accusation_draft=False)
    out = chat.ground(a, "GJ-1 doc-abc123 policy/POL.html GJ-2 GJ-3", held={"GJ-3"}, known_entries={"GJ-2", "GJ-3"}, tools=[])
    assert set(out["citations"]) == {"GJ-1", "doc-abc123", "rec:policy/POL.html"}
    assert out["unverified"] == ["doc-zzz999"]
    assert out["requests"] == ["GJ-2"]


def test_threads_are_per_case_or_person():
    assert chat.thread_key("person:p-1", "") == "case:person:p-1"
    assert chat.thread_key("", "p-1") == "person:p-1"
    with pytest.raises(HTTPException):
        chat.thread_key("", "")
