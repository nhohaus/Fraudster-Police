"""Accusing a person with no suggested case (or no case at all): the gate fails cleanly and asks for an override."""

import pytest
from fastapi.testclient import TestClient

from fraudster import accusations, company, review
from fraudster import app as app_module
from fraudster.config import settings

CSRF = {"X-Fraudster-Request": "1"}


@pytest.fixture
def no_db(monkeypatch):
    monkeypatch.setattr(review.runs, "ensure", lambda *a, **k: None)


def test_gate_with_no_case_at_all(monkeypatch, no_db):
    monkeypatch.setattr(review, "query_dicts", lambda *a, **k: [])
    ok, why = review.gate_check("practice", "r", "p-00042")
    assert not ok and "no case" in why


def test_gate_with_no_person(no_db):
    ok, why = review.gate_check("practice", "r", "  ")
    assert not ok and "no person" in why


def test_gate_with_an_unreadable_assessment(monkeypatch, no_db):
    monkeypatch.setattr(review, "query_dicts", lambda *a, **k: [{"verdict": "suggested", "reason": "", "assessment": "{oops", "version": "1"}])
    assert review.gate_check("practice", "r", "p-1") == (True, "")


def test_accusing_someone_with_no_case_needs_an_override(monkeypatch, no_db):
    monkeypatch.setattr(settings(), "app_password", "")
    monkeypatch.setattr(review, "query_dicts", lambda *a, **k: [])
    sent = []
    monkeypatch.setattr(accusations, "send", lambda *a, **k: sent.append(a) or {"accusation_id": ""})
    c = TestClient(app_module.app)
    body = {"person_id": "p-00042", "transaction_ids": ["GJ-1"], "document_ids": ["doc-a"], "reasoning": "x" * 60, "confirm": True}
    r = c.post("/api/runs/r/accuse?dataset=practice", headers=CSRF, json=body)
    assert r.status_code == 400 and "no case" in r.text and not sent
    r = c.post("/api/runs/r/accuse?dataset=practice", headers=CSRF, json={**body, "override_reason": "z" * 35})
    assert r.status_code == 200 and sent


def test_person_draft_uses_held_entries_and_their_documents(monkeypatch):
    def q(d, sql, params=None):
        if "FROM people" in sql:
            return [{"person_id": "p-1", "name": "Ann", "title": "Clerk", "department": "AP"}]
        if "FROM entries" in sql:
            return [{"entry_number": "GJ-1", "date": "2024-01-02", "amount": 10.0, "how": "keyed"},
                    {"entry_number": "GJ-2", "date": "2024-01-03", "amount": 5.0, "how": "approved"}]
        return []
    monkeypatch.setattr(company, "_ds", lambda d: "practice")
    monkeypatch.setattr(company, "query_dicts", q)
    monkeypatch.setattr(company, "_tables", lambda d: frozenset())
    monkeypatch.setattr(company.runs, "requested", lambda d, r: {"GJ-1"})

    class Pbc:
        def __init__(self, d): pass
        def cached(self, tx): return {"documents": [{"document_id": "doc-a", "kind": "invoice", "filename": "a.pdf"}]}
    monkeypatch.setattr(company, "PbcClient", Pbc)
    out = company.person_draft("r", "p-1")
    assert out["transaction_ids"] == ["GJ-1"] and out["document_ids"] == ["doc-a"]
    assert [e["transaction_id"] for e in out["not_held"]] == ["GJ-2"]
