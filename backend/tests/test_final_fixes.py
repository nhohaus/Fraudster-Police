"""Safety fixes before the Final: idempotent sends, the gate on the server, content-bound sign-off, records."""

import httpx
import pytest
from fastapi.testclient import TestClient

from fraudster import accusations, download, review
from fraudster import app as app_module
from fraudster.config import settings

CSRF = {"X-Fraudster-Request": "1"}
BODY = {"name": "Ann Example", "employee_id": "E1", "person_id": "p-00001", "transaction_ids": ["GJ-1", "GJ-2"],
        "document_ids": ["doc-a"], "reasoning": "x" * 60}


def test_idempotency_key_is_deterministic_and_order_free():
    a = accusations.idempotency_key("final", "p-1", ["GJ-2", "GJ-1"], ["doc-b", "doc-a"])
    b = accusations.idempotency_key("final", "p-1", ["GJ-1", "GJ-2"], ["doc-a", "doc-b"])
    assert a == b and a != accusations.idempotency_key("final", "p-2", ["GJ-1", "GJ-2"], ["doc-a", "doc-b"])


def test_records_move_into_the_reasoning():
    docs, reasoning = accusations.split_records(["doc-a", "rec:policy/POL-REV.html"], "Because.")
    assert docs == ["doc-a"]
    assert "policy/POL-REV.html" in reasoning
    assert accusations.split_records(["rec:policy/POL-REV.html"], reasoning)[1] == reasoning  # not added twice


class _Resp:
    def __init__(self, status: int, data: dict | None = None, headers: dict | None = None):
        self.status_code, self._data, self.headers, self.text = status, data or {}, headers or {}, ""

    def json(self):
        return self._data


@pytest.fixture
def sending(monkeypatch):
    recorded = []
    monkeypatch.setattr(accusations, "validate", lambda *a, **k: dict(BODY))
    monkeypatch.setattr(accusations, "duplicate_of", lambda *a, **k: None)
    monkeypatch.setattr(accusations, "_record", lambda *a, **k: recorded.append(a))
    monkeypatch.setattr(accusations.time, "sleep", lambda s: None)
    return recorded


def test_timeout_then_found_in_the_organisers_list_is_recorded_once(monkeypatch, sending):
    keys = []

    def post(url, headers, timeout, json):
        keys.append(headers["Idempotency-Key"])
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(accusations.httpx, "post", post)
    monkeypatch.setattr(accusations, "_remote_list", lambda d: [{"accusation_id": "acc-9", "employee_id": "E1", "transaction_ids": ["GJ-2", "GJ-1"]}])
    out = accusations.send("final", "run", "p-00001", [], [], "")
    assert out["accusation_id"] == "acc-9" and out["recovered"]
    assert len(set(keys)) == 1 and len(keys) == 3  # retried with the same key
    assert len(sending) == 1


def test_timeout_and_not_in_the_list_is_reported_as_not_sent(monkeypatch, sending):
    monkeypatch.setattr(accusations.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    monkeypatch.setattr(accusations, "_remote_list", lambda d: [])
    with pytest.raises(accusations.AccusationError, match="not sent"):
        accusations.send("final", "run", "p-00001", [], [], "")
    assert not sending


def test_503_is_retried(monkeypatch, sending):
    answers = [_Resp(503, headers={"Retry-After": "1"}), _Resp(200, {"accusation_id": "acc-1"})]
    monkeypatch.setattr(accusations.httpx, "post", lambda *a, **k: answers.pop(0))
    assert accusations.send("final", "run", "p-00001", [], [], "")["accusation_id"] == "acc-1"


def test_duplicate_is_refused(monkeypatch, sending):
    monkeypatch.setattr(accusations, "duplicate_of", lambda *a, **k: "acc-old")
    with pytest.raises(accusations.AccusationError, match="already accused"):
        accusations.send("final", "run", "p-00001", [], [], "")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings(), "app_password", "")
    return TestClient(app_module.app)


def test_server_gate_requires_an_override_reason(monkeypatch, client):
    monkeypatch.setattr(review, "gate_check", lambda *a: (False, "the case is 'review': no money link"))
    monkeypatch.setattr(review, "signoff_for", lambda *a: None)  # no database in tests
    sent = []
    monkeypatch.setattr(accusations, "send", lambda *a, **k: sent.append(a) or {"accusation_id": ""})
    body = {"person_id": "p-1", "transaction_ids": ["GJ-1"], "document_ids": ["doc-a"], "reasoning": "x" * 60, "confirm": True}
    r = client.post("/api/runs/r/accuse?dataset=practice", headers=CSRF, json=body)
    assert r.status_code == 400 and "gate" in r.text and not sent
    r = client.post("/api/runs/r/accuse?dataset=practice", headers=CSRF, json={**body, "override_reason": "y" * 40})
    assert r.status_code == 200 and sent


def test_final_needs_a_signoff_of_this_exact_draft(monkeypatch, client):
    monkeypatch.setattr(review, "gate_check", lambda *a: (True, ""))
    monkeypatch.setattr(review, "signoff_for", lambda *a: None)
    body = {"person_id": "p-1", "transaction_ids": ["GJ-1"], "document_ids": ["doc-a"], "reasoning": "x" * 60, "confirm": True, "sent_by": "Ann"}
    r = client.post("/api/runs/r/accuse?dataset=final", headers=CSRF, json=body)
    assert r.status_code == 400 and "sign off" in r.text


def test_signoff_key_changes_with_the_draft_or_the_case(monkeypatch):
    state = {"version": "1", "verdict": "suggested"}
    monkeypatch.setattr(review, "case_state", lambda *a: state)
    k1 = review.content_key("final", "r", "p-1", ["GJ-1"], ["doc-a"], "reason one")
    assert k1 == review.content_key("final", "r", "p-1", ["GJ-1"], ["doc-a"], "reason one")
    assert k1 != review.content_key("final", "r", "p-1", ["GJ-1"], ["doc-a"], "reason two")
    state["version"] = "2"
    assert k1 != review.content_key("final", "r", "p-1", ["GJ-1"], ["doc-a"], "reason one")


def test_records_download_failure_never_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(settings(), "data_dir_override", str(tmp_path))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(download, "download_records", lambda d: (_ for _ in ()).throw(httpx.ConnectError("not released")))
    download._failed_at.pop("final", None)
    assert download.ensure_records("final", wait=5) is False
    assert download.time.time() - download._failed_at["final"] < 10  # retried later, not crashed
