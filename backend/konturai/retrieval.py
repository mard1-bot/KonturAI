import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from threading import Lock

from .assistant import CHUNK_VERSION, Ollama, VectorIndex, chunks
from .extraction import preview_sections


class LibrarySearch:
    """Keep one reusable FAISS index per workspace and the vectors in SQLite."""

    def __init__(self, connect: Callable[[], sqlite3.Connection], runtime: Ollama):
        self.connect = connect
        self.runtime = runtime
        self.lock = Lock()
        self.key: tuple[str, tuple[str, ...]] | None = None
        self.index: VectorIndex | None = None
        self.items: list[dict] = []

    def search(self, question: str, *, document_ids: list[str] | None = None, diversify: bool = False) -> list[dict]:
        selection = json.dumps(document_ids) if document_ids is not None else None
        with closing(self.connect()) as connection:
            ids = tuple(row[0] for row in connection.execute(
                """SELECT id FROM documents WHERE ? IS NULL OR id IN (SELECT value FROM json_each(?))
                ORDER BY created_at, id""", (selection, selection),
            ))
        if not ids:
            with self.lock:
                if document_ids is None:
                    self.key, self.index, self.items = None, None, []
            return []
        model_key = f"{CHUNK_VERSION}:{self.runtime.embedding_key()}"
        key = (model_key, ids)
        with self.lock:
            if self.key != key:
                self.key, self.index, self.items = None, None, []
                self.index, self.items = self.build(model_key, ids)
                self.key = key
            index, items = self.index, self.items
        if index is None:
            return []
        query, = self.runtime.embed([question])
        groups = [item["document_id"] for item in items] if diversify else None
        return [items[position] for position in index.search(query, self.runtime.min_score, groups)]

    def build(self, model_key: str, ids: tuple[str, ...]) -> tuple[VectorIndex | None, list[dict]]:
        with closing(self.connect()) as connection:
            documents = connection.execute(
                """SELECT d.id, d.name, e.payload, CASE WHEN e.payload IS NULL THEN d.sections END AS sections
                FROM documents AS d LEFT JOIN document_embeddings AS e ON d.id = e.document_id AND e.model = ?
                WHERE d.id IN (SELECT value FROM json_each(?)) ORDER BY d.created_at, d.id""",
                (model_key, json.dumps(ids)),
            ).fetchall()
        items = []
        vectors = []
        for document in documents:
            if document["payload"]:
                data = json.loads(document["payload"])
            else:
                fragments = list(chunks(preview_sections(json.loads(document["sections"]))))
                embeddings = []
                for start in range(0, len(fragments), 16):
                    embeddings.extend(self.runtime.embed([item["text"] for item in fragments[start:start + 16]]))
                data = {"fragments": fragments, "vectors": embeddings}
                with closing(self.connect()) as connection, connection:
                    connection.execute(
                        """INSERT OR REPLACE INTO document_embeddings (document_id, model, payload)
                        SELECT id, ?, ? FROM documents WHERE id = ?""",
                        (model_key, json.dumps(data, ensure_ascii=False), document["id"]),
                    )
            items.extend({**fragment, "document_id": document["id"], "name": document["name"]} for fragment in data["fragments"])
            vectors.extend(data["vectors"])
        return (VectorIndex(vectors) if vectors else None), items
