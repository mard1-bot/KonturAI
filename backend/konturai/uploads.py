import asyncio
import json
import logging
import os
import signal
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from .extraction import DocumentError, MAX_UPLOAD_BYTES, TextSection, document_name

MAX_PENDING_UPLOADS = 8
MAX_PENDING_BYTES = 64 * 1024 * 1024
EXTRACTION_TIMEOUT = 180
WORKER_DIR = Path(__file__).resolve().parents[1]
logger = logging.getLogger("uvicorn.error")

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
CREATE INDEX IF NOT EXISTS uploads_by_status ON uploads (status, created_at, id);
"""


def read_upload(file: UploadFile) -> tuple[str, str, bytes]:
    name, extension = document_name(file.filename or "")
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise DocumentError("Размер файла не должен превышать 20 МБ.", status=413)
    return name, extension, content


async def extract_limited(content: bytes, extension: str) -> tuple[list[TextSection], int]:
    grouped = os.name == "posix"
    worker_env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "LANG",
                    "LC_ALL", "TESSDATA_PREFIX", "KONTURAI_OCR_LANGUAGES")
        if key in os.environ
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "konturai.document_worker", extension,
        cwd=WORKER_DIR, env=worker_env, start_new_session=grouped,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(EXTRACTION_TIMEOUT):
            output, _ = await process.communicate(content)
    except (TimeoutError, asyncio.CancelledError) as error:
        with suppress(ProcessLookupError):
            if grouped:
                os.killpg(process.pid, signal.SIGKILL)
            elif process.returncode is None:
                process.kill()
        await process.communicate()
        if isinstance(error, TimeoutError):
            raise DocumentError("Документ превысил лимит времени обработки.") from error
        raise

    if process.returncode != 0:
        raise DocumentError("Не удалось обработать документ в пределах установленных лимитов.")
    result = json.loads(output)
    if "error" in result:
        raise DocumentError(result["error"], result["status"])
    return [TextSection(**section) for section in result["sections"]], result["skipped"]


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
        self.processing = asyncio.Semaphore(1)
        self.ready = True

    def enqueue(self, name: str, extension: str, content: bytes) -> dict:
        queued = {"id": uuid4().hex, "status": "queued"}
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            count, size = connection.execute(
                """SELECT count(*), coalesce(sum(length(original)), 0) FROM uploads
                WHERE status IN ('queued', 'processing')"""
            ).fetchone()
            if count >= MAX_PENDING_UPLOADS or size + len(content) > MAX_PENDING_BYTES:
                raise DocumentError("Очередь загрузок заполнена. Повторите попытку позже.", status=429)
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

    async def retry_database[T](self, operation: Callable[..., T], *args) -> T:
        delay = 0.4
        while True:
            pending = asyncio.create_task(asyncio.to_thread(operation, *args))
            try:
                result = await asyncio.shield(pending)
            except asyncio.CancelledError:
                # Let the transaction finish before releasing the workspace lock on shutdown.
                with suppress(sqlite3.Error):
                    await pending
                raise
            except sqlite3.OperationalError:
                if self.ready:
                    logger.warning("Upload queue storage unavailable; retrying")
                self.ready = False
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5)
            else:
                self.ready = True
                return result

    async def run(self) -> None:
        while True:
            job = await self.retry_database(self.claim)
            if job is None:
                await asyncio.sleep(0.4)
                continue

            try:
                async with self.processing:
                    extracted = await extract_limited(job["original"], job["extension"])
                await self.retry_database(self.complete, job, extracted)
            except DocumentError as error:
                await self.retry_database(self.fail, job["id"], str(error))
            except Exception:
                await self.retry_database(self.fail, job["id"], "Не удалось обработать документ.")
