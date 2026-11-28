import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, StringConstraints

from .assistant import (
    UNCERTAIN, ModelError, Ollama, chunks, clause_chunks, clause_reference, clause_relevance,
    compose_prompt, find_sources, quoted_clause_bound, verified_sources,
)
from .exports import MEDIA_TYPES, ExportSource, PdfFontError, render_docx, render_pdf

logger = logging.getLogger("uvicorn.error")

MAX_CONVERSATIONS = 500
MAX_MEMORY_ENTRIES = 500
MAX_MESSAGES_PER_CONVERSATION = 200
MAX_MESSAGES = 10_000

WORKSPACE_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    sources TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages (conversation_id, id);
CREATE TABLE IF NOT EXISTS memory (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_embeddings (
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (document_id, model)
);
"""


class Question(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1600)]


class MemoryEntry(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]


def now() -> str:
    return datetime.now(UTC).isoformat()


def event(kind: str, **fields) -> str:
    return json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n"


def named_documents(connect: Callable[[], sqlite3.Connection], question: str) -> list[str] | None:
    # Explicit filenames disambiguate revisions of a standard that repeat its clause numbers.
    with closing(connect()) as connection:
        documents = connection.execute("SELECT id, name FROM documents").fetchall()
    phrasing = question.casefold()
    occurrences = []
    for document in documents:
        stem = PurePath(document["name"]).stem.casefold()
        if len(stem) >= 5:
            occurrences.extend(
                (match.start(), match.end(), document["id"])
                for match in re.finditer(rf"(?<!\w){re.escape(stem)}(?!\w)", phrasing)
            )
    matches = dict.fromkeys(
        document_id for start, end, document_id in occurrences
        if not any(
            other_start <= start and other_end >= end and other_end - other_start > end - start
            for other_start, other_end, _ in occurrences
        )
    )
    return list(matches) or None


def numbered_sources(
    connect: Callable[[], sqlite3.Connection], question: str, document_ids: list[str] | None = None,
) -> list[dict]:
    clause = clause_reference(question)
    if clause is None:
        return []
    selection = json.dumps(document_ids) if document_ids is not None else None
    with closing(connect()) as connection:
        rows = connection.execute(
            """SELECT id, name, sections FROM documents
            WHERE ? IS NULL OR id IN (SELECT value FROM json_each(?)) ORDER BY created_at, id""",
            (selection, selection),
        ).fetchall()
    matches = [
        {**fragment, "document_id": document["id"], "name": document["name"], "clause": clause}
        for document in rows
        for fragment in clause_chunks(json.loads(document["sections"]), clause)
    ]
    matches.sort(key=lambda source: clause_relevance(question, source), reverse=True)
    return matches[:4]


def cache_sources(
    connect: Callable[[], sqlite3.Connection], runtime: Ollama, question: str, *,
    document_ids: list[str] | None = None, diversify: bool = False,
) -> list[dict]:
    selection = json.dumps(document_ids) if document_ids is not None else None
    with closing(connect()) as connection:
        if connection.execute(
            "SELECT 1 FROM documents WHERE ? IS NULL OR id IN (SELECT value FROM json_each(?)) LIMIT 1",
            (selection, selection),
        ).fetchone() is None:
            return []
    model_key = runtime.embedding_key()
    with closing(connect()) as connection:
        documents = connection.execute(
            """SELECT d.id, d.name, d.sections, e.payload FROM documents AS d
            LEFT JOIN document_embeddings AS e ON d.id = e.document_id AND e.model = ?
            WHERE ? IS NULL OR d.id IN (SELECT value FROM json_each(?))
            ORDER BY d.created_at, d.id""",
            (model_key, selection, selection),
        ).fetchall()
    items = []
    vectors = []
    for document in documents:
        if document["payload"]:
            data = json.loads(document["payload"])
        else:
            fragments = list(chunks(json.loads(document["sections"])))
            embeddings = []
            for start in range(0, len(fragments), 16):
                embeddings.extend(runtime.embed([item["text"] for item in fragments[start:start + 16]]))
            data = {"fragments": fragments, "vectors": embeddings}
            with closing(connect()) as connection, connection:
                connection.execute(
                    """INSERT OR REPLACE INTO document_embeddings (document_id, model, payload)
                    SELECT id, ?, ? FROM documents WHERE id = ?""",
                    (model_key, json.dumps(data, ensure_ascii=False), document["id"]),
                )

        items.extend(
            {**fragment, "document_id": document["id"], "name": document["name"]}
            for fragment in data["fragments"]
        )
        vectors.extend(data["vectors"])
    if not vectors:
        return []

    query, = runtime.embed([question])
    groups = [item["document_id"] for item in items] if diversify else None
    return [items[index] for index in find_sources(vectors, query, runtime.min_score, document_ids=groups)]


def workspace_router(
    connect: Callable[[], sqlite3.Connection], runtime: Ollama, count_error: Callable[[], None],
) -> APIRouter:
    router = APIRouter(prefix="/api")

    def require_conversation(connection, conversation_id):
        row = connection.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Диалог не найден.")
        return row

    @router.get("/conversations")
    def list_conversations():
        with closing(connect()) as connection:
            return [dict(row) for row in connection.execute(
                "SELECT id, title, updated_at FROM conversations ORDER BY updated_at DESC, id"
            )]

    @router.post("/conversations", status_code=201)
    def new_conversation():
        row = {"id": uuid4().hex, "title": "Новый диалог", "updated_at": now()}
        with closing(connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT count(*) FROM conversations").fetchone()[0] >= MAX_CONVERSATIONS:
                raise HTTPException(status_code=409, detail="Лимит диалогов исчерпан. Удалите ненужные диалоги.")
            connection.execute("INSERT INTO conversations (id, title, updated_at) VALUES (:id, :title, :updated_at)", row)
        return row

    @router.get("/conversations/{conversation_id}")
    def conversation_detail(conversation_id: str):
        with closing(connect()) as connection:
            require_conversation(connection, conversation_id)
            rows = connection.execute(
                "SELECT id, role, text, sources FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,),
            )
            return [{**dict(row), "sources": json.loads(row["sources"])} for row in rows]

    @router.get("/conversations/{conversation_id}/messages/{message_id}/export/{file_format}")
    def export_message(request: Request, conversation_id: str, message_id: int, file_format: str):
        if file_format not in MEDIA_TYPES:
            raise HTTPException(status_code=404, detail="Доступны форматы DOCX и PDF.")
        with closing(connect()) as connection:
            message = connection.execute(
                """SELECT answer.text, answer.sources, (
                    SELECT question.text FROM messages AS question
                    WHERE question.conversation_id = answer.conversation_id
                    AND question.id < answer.id AND question.role = 'user'
                    ORDER BY question.id DESC LIMIT 1
                ) AS question
                FROM messages AS answer
                WHERE answer.conversation_id = ? AND answer.id = ? AND answer.role = 'assistant'""",
                (conversation_id, message_id),
            ).fetchone()
            if message is None:
                raise HTTPException(status_code=404, detail="Ответ не найден.")
            sources = []
            for source in json.loads(message["sources"]):
                document_id = source["document_id"]
                available = connection.execute("SELECT 1 FROM documents WHERE id = ?", (document_id,)).fetchone()
                download_path = request.app.url_path_for("download_document", document_id=document_id)
                url = f"{request.state.export_origin}{download_path}" if available else None
                sources.append(ExportSource(source["name"], source["label"], source.get("quote", source["text"]), url))

        try:
            render = render_docx if file_format == "docx" else render_pdf
            content = render(message["text"], sources, question=message["question"])
        except PdfFontError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return Response(content, media_type=MEDIA_TYPES[file_format], headers={
            "Content-Disposition": f'attachment; filename="konturai-answer-{message_id}.{file_format}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @router.delete("/conversations/{conversation_id}", status_code=204)
    def delete_conversation(conversation_id: str):
        with closing(connect()) as connection, connection:
            if not connection.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,)).rowcount:
                raise HTTPException(status_code=404, detail="Диалог не найден.")

    @router.post("/conversations/{conversation_id}/messages")
    def send_question(conversation_id: str, question: Question):
        with closing(connect()) as connection:
            conversation = require_conversation(connection, conversation_id)
            in_conversation = connection.execute(
                "SELECT count(*) FROM messages WHERE conversation_id = ?", (conversation_id,),
            ).fetchone()[0]
            if in_conversation + 2 > MAX_MESSAGES_PER_CONVERSATION:
                raise HTTPException(status_code=409, detail="Лимит сообщений в диалоге исчерпан. Начните новый диалог.")
            if connection.execute("SELECT count(*) FROM messages").fetchone()[0] + 2 > MAX_MESSAGES:
                raise HTTPException(status_code=409, detail="Лимит истории исчерпан. Удалите ненужные диалоги.")
            history = list(reversed(connection.execute(
                "SELECT role, text FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 4",
                (conversation_id,),
            ).fetchall()))
            memory = [row["text"] for row in connection.execute(
                "SELECT text FROM memory ORDER BY updated_at DESC, id LIMIT 5"
            )]

        def stream() -> Iterator[str]:
            yield event("progress", text="Ищем фрагменты в библиотеке…")
            try:
                search_question = question.text
                if len(question.text.split()) <= 5:
                    previous = next((item for item in reversed(history) if item["role"] == "user"), None)
                    if previous is not None:
                        search_question = f"{question.text}\n{previous['text'][:300]}"
                document_ids = named_documents(connect, question.text)
                sources = numbered_sources(connect, question.text, document_ids) or cache_sources(
                    connect, runtime, search_question, document_ids=document_ids,
                )
                selected = []
                answer = UNCERTAIN
                outcome = "no_sources"
                if sources:
                    outcome = "no_verified_quote"
                    generator = runtime.generate(compose_prompt(question.text, history, memory, sources))
                    while True:
                        try:
                            yield event("progress", text=next(generator))
                        except StopIteration as result:
                            response = result.value
                            break
                    if response.answer.strip():
                        selected = verified_sources(response, sources)
                        if selected:
                            answer = response.answer.strip()
                            outcome = "model_quote"
                    if not selected:
                        excerpt_answer = quoted_clause_bound(question.text, sources)
                        if excerpt_answer is not None:
                            selected = verified_sources(excerpt_answer, sources)
                            if selected:
                                answer = excerpt_answer.answer
                                outcome = "clause_excerpt"
                logger.info("Document chat outcome=%s sources=%d", outcome, len(sources))

                with closing(connect()) as connection, connection:
                    title = question.text[:72] if not conversation["revision"] else conversation["title"]
                    updated = connection.execute(
                        """UPDATE conversations SET updated_at = ?, title = ?, revision = revision + 1
                        WHERE id = ? AND revision = ?""",
                        (now(), title, conversation_id, conversation["revision"]),
                    ).rowcount
                    if not updated:
                        raise ModelError("Диалог изменился во время ответа. Обновите его и повторите запрос.")
                    if any(not connection.execute(
                        "SELECT 1 FROM documents WHERE id = ?", (source["document_id"],),
                    ).fetchone() for source in selected):
                        raise ModelError("Источник удалён во время ответа. Повторите запрос.")
                    user = connection.execute(
                        "INSERT INTO messages (conversation_id, role, text, sources) VALUES (?, 'user', ?, '[]')",
                        (conversation_id, question.text),
                    ).lastrowid
                    assistant = connection.execute(
                        "INSERT INTO messages (conversation_id, role, text, sources) VALUES (?, 'assistant', ?, ?)",
                        (conversation_id, answer, json.dumps(selected, ensure_ascii=False)),
                    ).lastrowid
                yield event("result", messages=[
                    {"id": user, "role": "user", "text": question.text, "sources": []},
                    {"id": assistant, "role": "assistant", "text": answer, "sources": selected},
                ])
            except ModelError as error:
                count_error()
                logger.warning("Document chat generation failed")
                yield event("error", text=str(error))

        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    @router.get("/memory")
    def list_memory():
        with closing(connect()) as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM memory ORDER BY updated_at DESC, id")]

    @router.post("/memory", status_code=201)
    def add_memory(entry: MemoryEntry):
        row = {"id": uuid4().hex, "text": entry.text, "updated_at": now()}
        with closing(connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT count(*) FROM memory").fetchone()[0] >= MAX_MEMORY_ENTRIES:
                raise HTTPException(status_code=409, detail="Лимит памяти исчерпан. Удалите ненужные записи.")
            connection.execute("INSERT INTO memory (id, text, updated_at) VALUES (:id, :text, :updated_at)", row)
        return row

    @router.put("/memory/{entry_id}")
    def update_memory(entry_id: str, entry: MemoryEntry):
        row = {"id": entry_id, "text": entry.text, "updated_at": now()}
        with closing(connect()) as connection, connection:
            if not connection.execute("UPDATE memory SET text = :text, updated_at = :updated_at WHERE id = :id", row).rowcount:
                raise HTTPException(status_code=404, detail="Запись не найдена.")
        return row

    @router.delete("/memory/{entry_id}", status_code=204)
    def delete_memory(entry_id: str):
        with closing(connect()) as connection, connection:
            if not connection.execute("DELETE FROM memory WHERE id = ?", (entry_id,)).rowcount:
                raise HTTPException(status_code=404, detail="Запись не найдена.")

    return router
