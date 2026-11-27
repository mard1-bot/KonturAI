import json
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .extraction import DocumentError, MAX_UPLOAD_BYTES, MEDIA_TYPES, document_name, extract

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
)
"""


def create_app(data_dir: Path | None = None, web_dir: Path | None = None) -> FastAPI:
    data_path = data_dir if data_dir is not None else Path(os.getenv("KONTURAI_DATA_DIR", ROOT / "data"))
    web_path = web_dir if web_dir is not None else ROOT / "frontend" / "dist"
    database = data_path / "konturai.sqlite3"

    def connect() -> sqlite3.Connection:
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        return connection

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        data_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(connect()) as connection, connection:
            connection.execute(SCHEMA)
        yield

    app = FastAPI(title="КонтурAI", lifespan=lifespan)

    @app.get("/api/health")
    def health():
        with closing(connect()) as connection:
            connection.execute("SELECT 1 FROM documents LIMIT 1").fetchone()
        return {"status": "ok"}

    @app.get("/api/documents")
    def list_documents():
        with closing(connect()) as connection:
            rows = connection.execute(f"SELECT {SUMMARY_FIELDS} FROM documents ORDER BY created_at DESC, id")
            return [dict(row) for row in rows]

    @app.post("/api/documents", status_code=201)
    def upload_document(file: UploadFile):
        try:
            name, extension = document_name(file.filename or "")
            content = file.file.read(MAX_UPLOAD_BYTES + 1)
            if len(content) > MAX_UPLOAD_BYTES:
                raise DocumentError("Размер файла не должен превышать 20 МБ.", status=413)
            sections, skipped_pages = extract(content, extension)
        except DocumentError as error:
            raise HTTPException(status_code=error.status, detail=str(error)) from error

        summary = {
            "id": uuid4().hex,
            "name": name,
            "kind": extension[1:].upper(),
            "size_bytes": len(content),
            "created_at": datetime.now(UTC).isoformat(),
            "skipped_pages": skipped_pages,
        }
        preview = [asdict(section) for section in sections]
        with closing(connect()) as connection, connection:
            connection.execute(
                """INSERT INTO documents
                    (id, name, kind, size_bytes, created_at, skipped_pages, sections, original)
                    VALUES (:id, :name, :kind, :size_bytes, :created_at, :skipped_pages, :sections, :original)""",
                {**summary, "sections": json.dumps(preview, ensure_ascii=False), "original": content},
            )
        return {**summary, "sections": preview}

    @app.get("/api/documents/{document_id}")
    def read_document(document_id: str):
        with closing(connect()) as connection:
            row = connection.execute(
                f"SELECT {SUMMARY_FIELDS}, sections FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Документ не найден.")
        return {**dict(row), "sections": json.loads(row["sections"])}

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
            return FileResponse(web_path / "index.html")

    return app


app = create_app()
