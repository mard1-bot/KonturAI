import sqlite3

import pytest
from fastapi.testclient import TestClient

from konturai.access import AccessPolicy
from konturai.extraction import DocumentError
from konturai.main import create_app
from konturai.uploads import UPLOAD_SCHEMA, UploadQueue


def test_local_api_checks_host_and_browser_origin(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/documents").status_code == 200
        assert client.get("/api/documents", headers={"Host": "outside.example"}).status_code == 400
        assert client.post("/api/conversations", headers={"Origin": "https://outside.example"}).status_code == 403
        assert client.post("/api/conversations", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.post("/api/conversations", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 201

    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("192.0.2.1", 50000)) as client:
        assert client.get("/api/documents").status_code == 403


def test_network_mode_requires_auth_and_uses_configured_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("KONTURAI_PUBLIC_ORIGIN", "https://konturai.example")
    monkeypatch.setenv("KONTURAI_PASSWORD", "example test password")
    with TestClient(create_app(tmp_path), base_url="http://konturai.example") as client:
        protected = client.get("/api/documents")
        assert protected.status_code == 401
        assert protected.headers["www-authenticate"].startswith("Basic ")
        assert client.get("/api/health").status_code == 200
        credentials = ("konturai", "example test password")
        assert client.get("/api/documents", auth=("konturai", "wrong")).status_code == 401
        assert client.post("/api/conversations", auth=credentials, headers={"Origin": "https://konturai.example"}).status_code == 201
        assert client.post("/api/conversations", auth=credentials, headers={"Origin": "http://konturai.example"}).status_code == 403
        assert client.get("/api/documents", auth=credentials, headers={"Host": "outside.example"}).status_code == 400
    with pytest.raises(ValueError, match="HTTPS"):
        AccessPolicy(create_app(tmp_path), public_origin="http://konturai.example", password="")
    with pytest.raises(ValueError, match="KONTURAI_PASSWORD"):
        AccessPolicy(create_app(tmp_path), public_origin="https://konturai.example", password="")


def test_body_and_multipart_limits(tmp_path, monkeypatch):
    def unexpected_upload(*args):
        pytest.fail("The server reached upload handling before rejecting the request")

    monkeypatch.setattr("konturai.main.read_upload", unexpected_upload)
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        response = client.post("/api/uploads", content=b"", headers={
            "Content-Type": "multipart/form-data; boundary=example",
            "Content-Length": str(23 * 1024 * 1024),
        })
        assert response.status_code == 413
        response = client.post("/api/uploads", files=[("file", ("a.txt", b"a")), ("file", ("b.txt", b"b"))])
        assert response.status_code == 400


def test_pending_uploads_have_count_and_byte_quotas(tmp_path, monkeypatch):
    database = tmp_path / "queue.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript("CREATE TABLE documents (id TEXT PRIMARY KEY);" + UPLOAD_SCHEMA)
    queue = UploadQueue(lambda: sqlite3.connect(database))
    monkeypatch.setattr("konturai.uploads.MAX_PENDING_UPLOADS", 2)
    monkeypatch.setattr("konturai.uploads.MAX_PENDING_BYTES", 8)
    first = queue.enqueue("first.txt", ".txt", b"hello")
    with pytest.raises(DocumentError) as error:
        queue.enqueue("bytes.txt", ".txt", b"world")
    assert error.value.status == 429
    queue.enqueue("second.txt", ".txt", b"ok")
    with pytest.raises(DocumentError) as error:
        queue.enqueue("count.txt", ".txt", b"x")
    assert error.value.status == 429
    queue.fail(first["id"], "Cancelled")
    assert queue.enqueue("retry.txt", ".txt", b"yes")["status"] == "queued"


def test_document_worker_timeout_allows_next_document(monkeypatch):
    import asyncio

    from konturai.uploads import extract_limited

    async def run():
        with monkeypatch.context() as patched:
            patched.setattr("konturai.uploads.EXTRACTION_TIMEOUT", 0.001)
            with pytest.raises(DocumentError, match="лимит времени"):
                await asyncio.wait_for(extract_limited(b"first", ".txt"), timeout=5)
        sections, skipped = await extract_limited(b"second", ".txt")
        assert ([section.text for section in sections], skipped) == (["second"], 0)

    asyncio.run(run())
