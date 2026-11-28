import httpx
import pytest
import respx

from fraudster import pbc_client
from fraudster.config import settings

BASE = "https://audit-clue.test"


@pytest.fixture
def client(tmp_path, monkeypatch):
    s = settings()
    monkeypatch.setattr(s, "audit_clue_base", BASE)
    monkeypatch.setattr(type(s), "cache_dir", property(lambda self: tmp_path))
    monkeypatch.setattr(s, "unit_budget_practice", 3)
    monkeypatch.setattr(s, "pbc_cache_clickhouse", False)
    monkeypatch.setattr(pbc_client, "MIN_INTERVAL_S", 0)
    c = pbc_client.PbcClient("practice", token="t")
    c._limiter.interval = 0
    return c


def ready(tx):
    return {"status": "ready", "documents": [{"document_id": f"d-{tx}", "filename": "a.pdf",
            "content_type": "application/pdf", "bytes": 1, "sha256": None,
            "download_path": f"/api/practice/documents/d-{tx}"}],
            "unavailable": [], "metered": {"transaction_units": 1}, "usage": {}}


@respx.mock
def test_cache_prevents_second_charge(client):
    route = respx.post(f"{BASE}/api/practice/pbc").mock(return_value=httpx.Response(200, json=ready("GJ-2025-0000001")))
    first = client.fetch(["GJ-2025-0000001"])
    second = client.fetch(["GJ-2025-0000001"])
    assert route.call_count == 1
    assert first[0].charged_units == 1 and not first[0].from_cache
    assert second[0].from_cache and second[0].charged_units == 0
    assert client.units_spent() == 1


@respx.mock
def test_one_id_per_request_and_stable_idempotency_key(client):
    route = respx.post(f"{BASE}/api/practice/pbc").mock(
        side_effect=lambda req: httpx.Response(200, json=ready("x")))
    client.fetch(["GJ-2025-0000001", "GJ-2025-0000002", "GJ-2025-0000001"])
    assert route.call_count == 2
    bodies = sorted(r.request.content for r in route.calls)
    assert all(b.count(b"GJ-") == 1 for b in bodies)  # exactly one ID per body
    assert client._idempotency_key("GJ-2025-0000001") == pbc_client.PbcClient("practice", token="t")._idempotency_key("GJ-2025-0000001")


@respx.mock
def test_budget_blocks_spending(client):
    respx.post(f"{BASE}/api/practice/pbc").mock(return_value=httpx.Response(200, json=ready("x")))
    with pytest.raises(pbc_client.BudgetExceeded):
        client.fetch(["GJ-2025-0000001", "GJ-2025-0000002", "GJ-2025-0000003", "GJ-2025-0000004"])


@respx.mock
def test_rejections_are_free_and_cached(client):
    respx.post(f"{BASE}/api/practice/pbc").mock(
        return_value=httpx.Response(422, json={"code": "UNKNOWN_TRANSACTION", "message": "", "retryable": False}))
    res = client.fetch(["GJ-2025-9999999"])
    assert res[0].status == "unknown_transaction" and res[0].charged_units == 0
    assert client.fetch(["GJ-2025-9999999"])[0].from_cache


@respx.mock
def test_429_retries_with_same_key(client, monkeypatch):
    monkeypatch.setattr(pbc_client.time, "sleep", lambda s: None)
    route = respx.post(f"{BASE}/api/practice/pbc").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200, json=ready("GJ-2025-0000001"))])
    res = client.fetch(["GJ-2025-0000001"])
    assert res[0].status == "ready"
    keys = {c.request.headers["Idempotency-Key"] for c in route.calls}
    assert len(keys) == 1
