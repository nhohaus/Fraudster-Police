"""Documents are served inline with their real type, framable only by our own pages, always sandboxed."""

import pytest
from fastapi.testclient import TestClient

from fraudster import app as app_module
from fraudster.config import settings

CSRF = {"X-Fraudster-Request": "1"}


@pytest.fixture
def held(monkeypatch, tmp_path):
    monkeypatch.setattr(settings(), "app_password", "")
    files = {}
    for name, data in {"registry.pdf": b"%PDF-1.4", "receipt.jpg": b"\xff\xd8\xff", "list.csv": b"a,b\n1,2\n",
                       "claim.html": b"<p>hi</p>", "blob.bin": b"\x00"}.items():
        (tmp_path / name).write_bytes(data)
        files[f"doc-{len(files):06x}abcdef"] = tmp_path / name

    class Fake:
        def __init__(self, d): pass
        def find_document(self, i): return {"document_id": i, "filename": files[i].name} if i in files else None
        def download(self, d): return files[d["document_id"]]
    monkeypatch.setattr(app_module, "PbcClient", Fake)
    return TestClient(app_module.app), files


@pytest.mark.parametrize("name,mime", [("registry.pdf", "application/pdf"), ("receipt.jpg", "image/jpeg"),
                                       ("list.csv", "text/csv"), ("claim.html", "text/html")])
def test_inline_with_the_real_type_and_the_sandbox(held, name, mime):
    client, files = held
    doc = next(i for i, p in files.items() if p.name == name)
    r = client.get(f"/api/documents/{doc}")
    assert r.status_code == 200 and r.headers["content-type"].startswith(mime)
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["content-security-policy"].startswith("sandbox") and "frame-ancestors 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "SAMEORIGIN"


def test_download_and_unknown_types_are_attachments(held):
    client, files = held
    pdf = next(i for i, p in files.items() if p.suffix == ".pdf")
    blob = next(i for i, p in files.items() if p.suffix == ".bin")
    assert client.get(f"/api/documents/{pdf}?download=1").headers["content-disposition"].startswith("attachment")
    r = client.get(f"/api/documents/{blob}")
    assert r.headers["content-disposition"].startswith("attachment") and r.headers["content-type"] == "application/octet-stream"


def test_documents_we_do_not_hold_are_not_served(held):
    client, _ = held
    assert client.get("/api/documents/doc-ffffffffffff").status_code == 404


def test_app_pages_still_refuse_framing(held):
    client, _ = held
    assert client.get("/api/health").headers["x-frame-options"] == "DENY"
