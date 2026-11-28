"""Regression tests for the Aikido findings fixed in app.py / pbc_client.py."""

import threading

import pytest
from fastapi.testclient import TestClient

from fraudster import app as app_module
from fraudster import pbc_client
from fraudster.config import settings

AUTH = ("auditor", "pw")
CSRF = {"X-Fraudster-Request": "1"}


@pytest.fixture
def client(monkeypatch):
    s = settings()
    monkeypatch.setattr(s, "app_password", "pw")
    monkeypatch.setattr(s, "app_user", "auditor")
    return TestClient(app_module.app)  # no context manager: lifespan (data download) does not run


def test_health_is_open_and_has_security_headers(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"


def test_requires_password(client):
    assert client.get("/api/people").status_code == 401


def test_empty_password_fails_closed_on_cloud_run(monkeypatch):
    monkeypatch.setattr(settings(), "app_password", "")
    monkeypatch.setenv("K_SERVICE", "fraudster-police")
    c = TestClient(app_module.app)
    assert c.get("/api/people").status_code == 503
    assert c.get("/api/health").status_code == 200


def test_post_without_csrf_header_is_rejected(client):
    r = client.post("/api/pbc", json={"transaction_ids": ["GJ-2025-0000001"]}, auth=AUTH)
    assert r.status_code == 403
    assert client.post("/api/pipeline/run", auth=AUTH).status_code == 403
    assert client.post("/api/runs", json={"name": "x"}, auth=AUTH).status_code == 403


def test_costly_get_needs_csrf_header(client):
    assert client.get("/api/health/llm", auth=AUTH).status_code == 403


def test_pbc_rejects_bad_ids_and_oversized_batches(client):
    r = client.post("/api/pbc", json={"transaction_ids": ["../../etc/passwd"]}, auth=AUTH, headers=CSRF)
    assert r.status_code == 422
    r = client.post("/api/pbc", json={"transaction_ids": [f"GJ-2025-{i:07d}" for i in range(101)]},
                    auth=AUTH, headers=CSRF)
    assert r.status_code == 422


def test_limits_are_capped(client):
    assert client.get("/api/ledger/latest?limit=100000", auth=AUTH).status_code == 422
    assert client.get("/api/leads?limit=100000", auth=AUTH).status_code == 422


def test_document_id_is_validated(client):
    assert client.get("/api/documents/..%2F..%2Fsecret", auth=AUTH).status_code in (404, 422)
    assert client.get("/api/documents/a b", auth=AUTH).status_code == 422


def test_cache_path_rejects_traversal(tmp_path, monkeypatch):
    s = settings()
    monkeypatch.setattr(type(s), "cache_dir", property(lambda self: tmp_path))
    monkeypatch.setattr(s, "pbc_cache_clickhouse", False)
    c = pbc_client.PbcClient("practice", token="t")
    with pytest.raises(ValueError):
        c._cache_path("../../x")
    with pytest.raises(ValueError):
        c.download({"document_id": "doc-abc", "filename": "../../evil.html",
                    "download_path": "/api/final/documents/doc-abc"})
    assert c._cache_path("GJ-2025-0017409").name == "GJ-2025-0017409.json"


def test_parallel_fetches_cannot_overspend(tmp_path, monkeypatch):
    s = settings()
    monkeypatch.setattr(type(s), "cache_dir", property(lambda self: tmp_path))
    monkeypatch.setattr(s, "pbc_cache_clickhouse", False)
    monkeypatch.setattr(s, "unit_budget_practice", 3)
    calls = []

    def fake_post(self, tx):
        calls.append(tx)
        return pbc_client.PbcResult(tx, "ready", [], [], 1, False, {})

    monkeypatch.setattr(pbc_client.PbcClient, "_post_one", fake_post)
    errors = []

    def worker(i):
        c = pbc_client.PbcClient("practice", token="t")
        try:
            c.fetch([f"GJ-2025-{i:07d}", f"GJ-2025-{i + 100:07d}"])
        except pbc_client.BudgetExceeded:
            errors.append(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) <= 3  # 4 x 2 IDs requested against a budget of 3
    assert errors
