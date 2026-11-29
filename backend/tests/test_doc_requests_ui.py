"""What the document-request screens rely on: a rejection keeps the person's reason, lead origins are readable."""

import json

from fraudster import company, docrequests


def test_rejection_keeps_the_reason(monkeypatch):
    row = {"request_id": "r1", "status": "waiting", "entry": "GJ-1"}
    written = []
    monkeypatch.setattr(docrequests, "get", lambda d, run, rid: dict(row))
    monkeypatch.setattr(docrequests, "_set", lambda d, r, status, note="": written.append((status, note)))
    monkeypatch.setattr(docrequests, "listing", lambda d, run: {"waiting": 0, "requests": []})
    out = docrequests.decide("practice", "run", ["r1"], approve=False, note="already explained by the delegation email")
    assert out["decided"] == [{"request_id": "r1", "status": "rejected"}]
    assert written == [("rejected", "rejected by a person: already explained by the delegation email")]
    written.clear()
    docrequests.decide("practice", "run", ["r1"], approve=False)
    assert written == [("rejected", "rejected by a person")]


def test_lead_origins_report_actor_leads_only(monkeypatch):
    rows = [
        {"lead_type": "person", "lead_id": "p-1", "result": json.dumps({"branches": ["Pattern actor"], "entries": ["GJ-1", "GJ-2", "GJ-3"],
                                                                         "pattern": {"act": "HOLD_RELEASED_BY", "entries": ["GJ-1"], "counterparties": ["A", "B"]}})},
        {"lead_type": "person", "lead_id": "p-2", "result": json.dumps({"branches": ["Document actor"], "discovered_by": "Laura E. Winwood"})},
        {"lead_type": "person", "lead_id": "p-3", "result": json.dumps({"branches": []})},
        {"lead_type": "person", "lead_id": "p-4", "result": "{broken"},
    ]
    monkeypatch.setattr(company, "_ds", lambda d: "practice")
    monkeypatch.setattr(company, "_tables", lambda d: frozenset({"run_leads"}))
    monkeypatch.setattr(company, "query_dicts", lambda *a, **k: rows)
    out = company.lead_origins("run")
    assert set(out) == {"person:p-1", "person:p-2"}
    assert out["person:p-1"]["pattern"]["act"] == "HOLD_RELEASED_BY" and out["person:p-2"]["discovered_by"] == "Laura E. Winwood"


def test_lead_origins_without_runs_yet(monkeypatch):
    monkeypatch.setattr(company, "_ds", lambda d: "practice")
    monkeypatch.setattr(company, "_tables", lambda d: frozenset())
    assert company.lead_origins("run") == {}
