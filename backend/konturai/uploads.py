import asyncio
import json
import sqlite3
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import UploadFile

from .extraction import DocumentError, MAX_UPLOAD_BYTES, document_name, extract

UPLOAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    extension TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    original BLOB,
    document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    error TEXT
);
"""


def read_upload(file: UploadFile) -> tuple[str, str, bytes]:
    name, extension = document_name(file.filename or "")
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise DocumentError("Размер файла не должен превышать 20 МБ.", status=413)
    return name, extension, content


def save_document(connection: sqlite3.Connection, name: str, extension: str, content: bytes, extracted) -> dict:
    sections, skipped_pages = extracted
    summary = {
        "id": uuid4().hex,
        "name": name,
        "kind": extension[1:].upper(),
        "size_bytes": len(content),
        "created_at": datetime.now(UTC).isoformat(),
        "skipped_pages": skipped_pages,
    }
    preview = [asdict(section) for section in sections]
    connection.execute(
        """INSERT INTO documents
            (id, name, kind, size_bytes, created_at, skipped_pages, sections, original)
            VALUES (:id, :name, :kind, :size_bytes, :created_at, :skipped_pages, :sections, :original)""",
        {**summary, "sections": json.dumps(preview, ensure_ascii=False), "original": content},
    )
    return {**summary, "sections": preview}


class UploadQueue:
    def __init__(self, connect: Callable[[], sqlite3.Connection]):
        self.connect = connect

    def enqueue(self, name: str, extension: str, content: bytes) -> dict:
        queued = {"id": uuid4().hex, "status": "queued"}
        with closing(self.connect()) as connection, connection:
            connection.execute(
                """INSERT INTO uploads (id, name, extension, created_at, status, original)
                VALUES (?, ?, ?, ?, 'queued', ?)""",
                (queued["id"], name, extension, datetime.now(UTC).isoformat(), content),
            )
        return queued

    def status(self, upload_id: str) -> dict | None:
        with closing(self.connect()) as connection:
            row = connection.execute(
                "SELECT id, status, document_id, error FROM uploads WHERE id = ?", (upload_id,),
            ).fetchone()
        return dict(row) if row else None

    def recover(self, connection: sqlite3.Connection) -> None:
        connection.execute("UPDATE uploads SET status = 'queued' WHERE status = 'processing'")

    def claim(self) -> sqlite3.Row | None:
        with closing(self.connect()) as connection, connection:
            return connection.execute(
                """UPDATE uploads SET status = 'processing'
                WHERE id = (SELECT id FROM uploads WHERE status = 'queued' ORDER BY created_at, id LIMIT 1)
                RETURNING id, name, extension, original"""
            ).fetchone()

    def complete(self, job: sqlite3.Row, extracted) -> None:
        with closing(self.connect()) as connection, connection:
            document = save_document(connection, job["name"], job["extension"], job["original"], extracted)
            connection.execute(
                """UPDATE uploads SET status = 'completed', original = NULL, document_id = ?
                WHERE id = ?""",
                (document["id"], job["id"]),
            )

    def fail(self, job_id: str, error: str) -> None:
        with closing(self.connect()) as connection, connection:
            connection.execute(
                "UPDATE uploads SET status = 'failed', original = NULL, error = ? WHERE id = ?", (error, job_id),
            )

    async def run(self, pool: ProcessPoolExecutor) -> None:
        loop = asyncio.get_running_loop()
        while True:
            job = await asyncio.to_thread(self.claim)
            if job is None:
                await asyncio.sleep(0.4)
                continue

            try:
                extracted = await loop.run_in_executor(pool, extract, job["original"], job["extension"])
                await asyncio.to_thread(self.complete, job, extracted)
            except DocumentError as error:
                await asyncio.to_thread(self.fail, job["id"], str(error))
            except Exception:
                await asyncio.to_thread(self.fail, job["id"], "Не удалось обработать документ.")
