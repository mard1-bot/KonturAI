import asyncio
import json
import os
import sqlite3
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .access import LOCAL_HOSTS, AccessPolicy, parse_origin, read_password
from .assistant import DEFAULT_CHAT_MODEL, DEFAULT_EMBED_MODEL, ModelError, Ollama
from .maintenance import workspace_lock
from .monitoring import MonitorRequests, ServiceMetrics
from .rate_limits import WorkspaceRateLimits
from .reports import REPORT_SCHEMA, report_router
from .retrieval import LibrarySearch
from .workspace import WORKSPACE_SCHEMA, workspace_router
from .extraction import DocumentError, MEDIA_TYPES, preview_sections
from .uploads import UPLOAD_SCHEMA, UploadQueue, extract_limited, read_upload, save_document

ROOT = Path(__file__).resolve().parents[2]
SUMMARY_FIELDS = "id, name, kind, size_bytes, created_at, skipped_pages"
SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    skipped_pages INTEGER NOT NULL,
    sections TEXT NOT NULL,
    original BLOB NOT NULL
);
"""


def create_app(
    data_dir: Path | None = None, web_dir: Path | None = None, runtime: Ollama | None = None,
) -> FastAPI:
    data_path = data_dir if data_dir is not None else Path(os.getenv("KONTURAI_DATA_DIR", ROOT / "data"))
    web_path = web_dir if web_dir is not None else ROOT / "frontend" / "dist"
    database = data_path / "konturai.sqlite3"
    server_mode = os.getenv("KONTURAI_MODE") == "server"
    public_origin = os.getenv("KONTURAI_PUBLIC_ORIGIN", "")
    password = read_password()
    if server_mode:
        origin = parse_origin(public_origin) if public_origin else None
        if origin is None or origin.scheme != "https" or origin.hostname in LOCAL_HOSTS or not password:
            raise ValueError("Серверный режим требует сетевой HTTPS-адрес и файл пароля. Подключите compose.auth.yaml.")
    engine = runtime if runtime is not None else Ollama()


    def connect() -> sqlite3.Connection:
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA secure_delete = ON")
        return connection

    uploads = UploadQueue(connect)
    metrics = ServiceMetrics()
    search = LibrarySearch(connect, engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with workspace_lock(data_path):
            with closing(connect()) as connection, connection:
                connection.executescript(SCHEMA + WORKSPACE_SCHEMA + UPLOAD_SCHEMA + REPORT_SCHEMA)
                uploads.recover(connection)
            worker = asyncio.create_task(uploads.run())
            app.state.upload_worker = worker
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    app = FastAPI(
        title="КонтурAI", lifespan=lifespan, docs_url=None, redoc_url=None,
        max_body_size=22 * 1024 * 1024, form_limits={"max_files": 1, "max_fields": 0},
    )
    app.add_middleware(WorkspaceRateLimits)
    app.add_middleware(MonitorRequests, metrics=metrics)
    app.add_middleware(
        AccessPolicy,
        public_origin=public_origin,
        password=password,
        local_gateway=os.getenv("KONTURAI_LOCAL_GATEWAY", ""),
    )
    app.include_router(workspace_router(connect, engine, search, metrics.generation_failed))
    app.include_router(report_router(connect, engine, search, metrics.generation_failed))

    @app.get("/api/health")
    def health():
        worker = getattr(app.state, "upload_worker", None)
        if worker is None or worker.done() or not uploads.ready:
            raise HTTPException(503, "Очередь загрузок временно недоступна.")
        try:
            with closing(connect()) as connection:
                connection.execute("SELECT 1 FROM documents LIMIT 1").fetchone()
        except sqlite3.Error as error:
            raise HTTPException(503, "Хранилище временно недоступно.") from error
        return {"status": "ok"}

    @app.get("/api/metrics", include_in_schema=False)
    def service_metrics():
        with closing(connect()) as connection:
            counts = dict(connection.execute("SELECT status, count(*) FROM uploads GROUP BY status").fetchall())
        return Response(
            json.dumps({**metrics.snapshot(), "uploads_by_status": counts}),
            media_type="application/json", headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/connection")
    def connection_info():
        return {
            "mode": "server" if server_mode else "local",
            "chat_model": getattr(engine, "chat_model", DEFAULT_CHAT_MODEL),
            "embedding_model": getattr(engine, "embedding_model", DEFAULT_EMBED_MODEL),
        }

    @app.get("/api/model-versions")
    def model_versions():
        if not isinstance(engine, Ollama):
            raise HTTPException(status_code=503, detail="Дайджесты доступны при подключении к Ollama.")
        try:
            versions = engine.model_versions()
        except ModelError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return Response(json.dumps(versions), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/documents")
    def list_documents():
        with closing(connect()) as connection:
            rows = connection.execute(f"SELECT {SUMMARY_FIELDS} FROM documents ORDER BY created_at DESC, id")
            return [dict(row) for row in rows]

    @app.post("/api/uploads", status_code=202)
    def queue_document(file: UploadFile):
        try:
            return uploads.enqueue(*read_upload(file))
        except DocumentError as error:
            raise HTTPException(status_code=error.status, detail=str(error)) from error

    @app.get("/api/uploads/{upload_id}")
    def upload_status(upload_id: str):
        status = uploads.status(upload_id)
        if status is None:
            raise HTTPException(status_code=404, detail="Загрузка не найдена.")
        return status

    @app.post("/api/documents", status_code=201)
    async def upload_document(file: UploadFile):
        try:
            if uploads.processing.locked():
                raise DocumentError("Обработчик занят. Повторите попытку или используйте очередь загрузок.", status=429)
            async with uploads.processing:
                name, extension, content = await asyncio.to_thread(read_upload, file)
                extracted = await extract_limited(content, extension)
        except DocumentError as error:
            raise HTTPException(status_code=error.status, detail=str(error)) from error

        def store():
            with closing(connect()) as connection, connection:
                return save_document(connection, name, extension, content, extracted)

        return await asyncio.to_thread(store)

    @app.get("/api/documents/{document_id}")
    def read_document(document_id: str):
        with closing(connect()) as connection:
            row = connection.execute(
                f"SELECT {SUMMARY_FIELDS}, sections FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        return {**dict(row), "sections": preview_sections(json.loads(row["sections"]))}

    @app.get("/api/documents/{document_id}/download")
    def download_document(document_id: str):
        with closing(connect()) as connection:
            row = connection.execute(
                "SELECT name, kind, original FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        return Response(
            content=row["original"],
            media_type=MEDIA_TYPES[f".{row['kind'].lower()}"],
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row['name'], safe='')}",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.delete("/api/documents/{document_id}", status_code=204)
    def delete_document(document_id: str):
        with closing(connect()) as connection, connection:
            deleted = connection.execute("DELETE FROM documents WHERE id = ?", (document_id,)).rowcount
            if not deleted:
                raise HTTPException(status_code=404, detail="Документ не найден.")

    if (web_path / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=web_path / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(web_path / "index.html", headers={
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'",
                "Referrer-Policy": "no-referrer",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                "X-Frame-Options": "DENY",
            })

    return app


app = create_app()
