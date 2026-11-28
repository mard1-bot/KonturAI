import sqlite3

import pytest
from fastapi.testclient import TestClient

from konturai.access import AccessPolicy
from konturai.extraction import DocumentError
from konturai.main import create_app
from konturai.rate_limits import REQUEST_LIMITS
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
    secret = tmp_path / "password"
    secret.write_text("example test password\n")
    monkeypatch.setenv("KONTURAI_PASSWORD_FILE", str(secret))
    with TestClient(create_app(tmp_path), base_url="https://konturai.example") as client:
        protected = client.get("/api/documents")
        assert protected.status_code == 401
        assert protected.headers["www-authenticate"].startswith("Basic ")
        assert client.get("/api/health").status_code == 200
        credentials = ("konturai", "example test password")
        assert client.get("/api/documents", auth=("konturai", "wrong")).status_code == 401
        assert client.post("/api/conversations", auth=credentials, headers={"Origin": "https://konturai.example"}).status_code == 201
        assert client.post("/api/conversations", auth=credentials, headers={"Origin": "http://konturai.example"}).status_code == 403
        assert client.get("/api/documents", auth=credentials, headers={"Host": "outside.example"}).status_code == 400
    with TestClient(create_app(tmp_path), base_url="http://konturai.example", client=("192.0.2.5", 50000)) as client:
        assert client.get("/api/documents", headers={"X-Forwarded-Proto": "https"}).status_code == 403

    monkeypatch.setenv("KONTURAI_LOCAL_GATEWAY", "127.0.0.2")
    with TestClient(create_app(tmp_path), base_url="http://konturai.example", client=("127.0.0.2", 50000)) as client:
        assert client.get("/api/documents", headers={"X-Forwarded-Proto": "https"}, auth=credentials).status_code == 200
    with pytest.raises(ValueError, match="HTTPS"):
        AccessPolicy(create_app(tmp_path), public_origin="http://localhost", password="example")
    with pytest.raises(ValueError, match="KONTURAI_PASSWORD"):
        AccessPolicy(create_app(tmp_path), public_origin="https://konturai.example", password="")


@pytest.mark.parametrize("through_gateway", [True, False])
def test_failed_logins_are_limited_by_trusted_client_address(tmp_path, monkeypatch, through_gateway):
    secret = tmp_path / "password"
    secret.write_text("test password\n")
    monkeypatch.setenv("KONTURAI_PASSWORD_FILE", str(secret))
    monkeypatch.setenv("KONTURAI_PUBLIC_ORIGIN", "https://konturai.example")
    monkeypatch.setenv("KONTURAI_LOCAL_GATEWAY", "127.0.0.2")
    monkeypatch.setattr("konturai.access.MAX_LOGIN_FAILURES", 2)
    clock = 100.0
    monkeypatch.setattr("konturai.access.monotonic", lambda: clock)

    base_url = "http://konturai.example" if through_gateway else "https://konturai.example"
    peer = "127.0.0.2" if through_gateway else "192.0.2.7"
    headers = {"X-Forwarded-Proto": "https", "X-Real-IP": "192.0.2.7"}
    valid = ("konturai", "test password")
    invalid = ("konturai", "invalid")
    with TestClient(create_app(tmp_path), base_url=base_url, client=(peer, 51000)) as client:
        assert client.get("/api/documents", headers=headers, auth=invalid).status_code == 401
        assert client.get("/api/documents", headers=headers, auth=valid).status_code == 200
        assert client.get("/api/documents", headers=headers, auth=invalid).status_code == 401

        limited = client.get("/api/documents", headers=headers, auth=valid)
        assert limited.status_code == 429
        assert limited.headers["Retry-After"] == "60"
        assert client.get("/api/health", headers=headers).status_code == 200
        other = client.get("/api/documents", headers={**headers, "X-Real-IP": "192.0.2.8"}, auth=valid)
        assert other.status_code == (200 if through_gateway else 429)

        clock += 60
        assert client.get("/api/documents", headers=headers, auth=valid).status_code == 200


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


def test_stale_password_environment_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("KONTURAI_LEGACY_PASSWORD_CONFIGURED", "1")
    with pytest.raises(ValueError, match="KONTURAI_PASSWORD_FILE"):
        create_app(tmp_path)


def test_write_rate_limit_returns_retry_delay(tmp_path, monkeypatch):
    monkeypatch.setitem(REQUEST_LIMITS, "conversations", 1)
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/conversations").status_code == 201
        rejected = client.post("/api/conversations")
        assert rejected.status_code == 429
        assert int(rejected.headers["Retry-After"]) > 0
        assert len(client.get("/api/conversations").json()) == 1


def test_interface_blocks_unneeded_browser_features(tmp_path):
    static = tmp_path / "web"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<main>КонтурAI</main>", encoding="utf-8")
    with TestClient(create_app(tmp_path, static), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        response = client.get("/")
        assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
        assert response.headers["x-frame-options"] == "DENY"


def test_only_one_chat_request_runs_at_a_time():
    import asyncio

    from konturai.rate_limits import WorkspaceRateLimits

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def endpoint(scope, receive, send):
            started.set()
            await finish.wait()

        limit = WorkspaceRateLimits(endpoint)
        scope = {"type": "http", "method": "POST", "path": "/api/conversations/example/messages"}
        events = []

        async def receive():
            return {"type": "http.disconnect"}

        async def send(event):
            events.append(event)

        first = asyncio.create_task(limit(scope, receive, send))
        await asyncio.wait_for(started.wait(), timeout=2)
        try:
            await limit(scope, receive, send)
            assert events[0]["status"] == 429
        finally:
            finish.set()
            await first
        events.clear()
        await limit(scope, receive, send)
        assert not events

    asyncio.run(run())


def test_connection_info_defaults_to_local(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/connection").json() == {
            "mode": "local", "chat_model": "qwen3:4b-q4_K_M", "embedding_model": "bge-m3:latest",
        }


def test_server_mode_rejects_missing_network_access_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("KONTURAI_MODE", "server")
    with pytest.raises(ValueError, match="Серверный режим"):
        create_app(tmp_path)

    password_file = tmp_path / "password"
    password_file.write_text("test password\n")
    monkeypatch.setenv("KONTURAI_PASSWORD_FILE", str(password_file))
    monkeypatch.setenv("KONTURAI_PUBLIC_ORIGIN", "https://localhost:8765")
    with pytest.raises(ValueError, match="Серверный режим"):
        create_app(tmp_path)


def test_server_requires_login_and_reports_configured_models(tmp_path, monkeypatch):
    monkeypatch.setenv("KONTURAI_MODE", "server")
    monkeypatch.setenv("KONTURAI_PUBLIC_ORIGIN", "https://konturai.example")
    monkeypatch.setenv("KONTURAI_CHAT_MODEL", "qwen3:1.7b")
    password_file = tmp_path / "password"
    password_file.write_text("test password\n")
    monkeypatch.setenv("KONTURAI_PASSWORD_FILE", str(password_file))
    with TestClient(create_app(tmp_path), base_url="https://konturai.example", client=("192.0.2.50", 50000)) as client:
        assert client.get("/api/connection").status_code == 401
        response = client.get("/api/connection", auth=("konturai", "test password"))
        assert response.json() == {
            "mode": "server", "chat_model": "qwen3:1.7b", "embedding_model": "bge-m3:latest",
        }
        assert response.headers["cache-control"] == "no-store"
