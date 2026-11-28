import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from .assistant import ModelError, Ollama, generate_within_context, verified_sources
from .exports import MEDIA_TYPES, ExportSource, PdfFontError, render_docx, render_pdf
from .retrieval import LibrarySearch
from .workspace import event, now

logger = logging.getLogger("uvicorn.error")
MAX_REPORTS = 100
REPORT_SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    template TEXT NOT NULL,
    document_ids TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_sections (
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    title TEXT NOT NULL,
    focus TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    sources TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'draft',
    revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (report_id, position)
);
"""
TEMPLATES = {
    "summary": ("Сводный отчёт", (
        ("Цель и материалы", "Опиши цель по исходным материалам и какие вопросы они охватывают."),
        ("Основные сведения", "Собери существенные факты из материалов, сохраняя условия и ограничения."),
        ("Выводы", "Дай выводы, которые следуют из материалов, и отметь пробелы."),
    )),
    "requirements": ("Отчёт по требованиям", (
        ("Область применения", "Определи, к чему применяются приведённые требования и в каких условиях."),
        ("Требования и ограничения", "Перечисли требования с точными сроками, значениями и пунктами, где они указаны."),
        ("Проверка выполнения", "Опиши задокументированные условия и способы проверки выполнения."),
    )),
    "comparison": ("Сравнение документов", (
        ("Предмет сравнения", "Определи, что сравнивается, и укажи редакции только при наличии подтверждения."),
        ("Совпадения и различия", "Сопоставь требования из разных источников. Разделяй редакции и противоречия."),
        ("Выводы", "Подведи итоги сравнения и отметь то, что имеющихся данных недостаточно подтвердить."),
    )),
}

DocumentId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class NewReport(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160, pattern=r"^[^\r\n]+$")]
    template: str
    document_ids: list[DocumentId] = Field(min_length=1, max_length=8)


class SectionEdit(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=6000)]
    revision: int = Field(ge=0)


class GenerationRequest(BaseModel):
    revision: int = Field(ge=0)


def report_router(
    connect: Callable[[], sqlite3.Connection], runtime: Ollama, search: LibrarySearch, count_error: Callable[[], None],
) -> APIRouter:
    router = APIRouter(prefix="/api/reports")

    def get_report(connection, report_id):
        row = connection.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Отчёт не найден.")
        return {**dict(row), "document_ids": json.loads(row["document_ids"])}

    def get_sections(connection, report_id):
        rows = connection.execute(
            "SELECT * FROM report_sections WHERE report_id = ? ORDER BY position", (report_id,),
        )
        return [{**dict(row), "sources": json.loads(row["sources"])} for row in rows]

    def get_section(connection, report_id, position, revision):
        row = connection.execute(
            "SELECT * FROM report_sections WHERE report_id = ? AND position = ?", (report_id, position),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Раздел не найден.")
        if row["revision"] != revision:
            raise HTTPException(409, "Раздел изменился. Откройте отчёт заново.")
        return {**dict(row), "sources": json.loads(row["sources"])}

    def update_section(connection, report_id, position, revision, text, sources, status):
        row = connection.execute(
            """UPDATE report_sections SET text = ?, sources = ?, status = ?, revision = revision + 1
            WHERE report_id = ? AND position = ? AND revision = ? RETURNING *""",
            (text, json.dumps(sources, ensure_ascii=False), status, report_id, position, revision),
        ).fetchone()
        if row is None:
            raise ModelError("Раздел изменился или был удалён. Откройте отчёт заново.")
        connection.execute("UPDATE reports SET updated_at = ? WHERE id = ?", (now(), report_id))
        return {**dict(row), "sources": sources}

    @router.get("/templates")
    def list_templates():
        return [
            {"id": key, "label": name, "sections": [title for title, _ in sections]}
            for key, (name, sections) in TEMPLATES.items()
        ]

    @router.get("")
    def list_reports():
        with closing(connect()) as connection:
            return [dict(row) for row in connection.execute(
                "SELECT id, title, template, updated_at FROM reports ORDER BY updated_at DESC, id",
            )]

    @router.post("", status_code=201)
    def create_report(data: NewReport):
        if data.template not in TEMPLATES:
            raise HTTPException(422, "Выберите шаблон отчёта.")
        ids = list(dict.fromkeys(data.document_ids))
        if data.template == "comparison" and len(ids) < 2:
            raise HTTPException(422, "Для сравнения выберите хотя бы два документа.")
        report_id = uuid4().hex
        with closing(connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            encoded_ids = json.dumps(ids)
            present = connection.execute(
                "SELECT count(*) FROM documents WHERE id IN (SELECT value FROM json_each(?))", (encoded_ids,),
            ).fetchone()[0]
            if present != len(ids):
                raise HTTPException(404, "Один из выбранных документов удалён.")
            if connection.execute("SELECT count(*) FROM reports").fetchone()[0] >= MAX_REPORTS:
                raise HTTPException(409, "Достигнут лимит отчётов. Удалите ненужные черновики.")
            connection.execute(
                "INSERT INTO reports (id, title, template, document_ids, updated_at) VALUES (?, ?, ?, ?, ?)",
                (report_id, data.title, data.template, encoded_ids, now()),
            )
            connection.executemany(
                "INSERT INTO report_sections (report_id, position, title, focus) VALUES (?, ?, ?, ?)",
                [(report_id, number, title, focus) for number, (title, focus) in enumerate(TEMPLATES[data.template][1])],
            )
            return {**get_report(connection, report_id), "sections": get_sections(connection, report_id)}

    @router.get("/{report_id}")
    def read_report(report_id: str):
        with closing(connect()) as connection:
            connection.execute("BEGIN")
            return {**get_report(connection, report_id), "sections": get_sections(connection, report_id)}

    @router.delete("/{report_id}", status_code=204)
    def delete_report(report_id: str):
        with closing(connect()) as connection, connection:
            if not connection.execute("DELETE FROM reports WHERE id = ?", (report_id,)).rowcount:
                raise HTTPException(404, "Отчёт не найден.")

    @router.put("/{report_id}/sections/{position}")
    def edit_section(report_id: str, position: int, update: SectionEdit):
        with closing(connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            section = get_section(connection, report_id, position, update.revision)
            if update.text == section["text"]:
                return section
            return update_section(
                connection, report_id, position, update.revision, update.text,
                section["sources"] if update.text else [], "edited" if update.text else "draft",
            )

    @router.post("/{report_id}/sections/{position}/generate")
    def generate_section(report_id: str, position: int, data: GenerationRequest):
        with closing(connect()) as connection:
            report = get_report(connection, report_id)
            section = get_section(connection, report_id, position, data.revision)

        def stream() -> Iterator[str]:
            yield event("progress", text="Ищем подтверждения в выбранных документах…")
            try:
                context = f'{report["title"]}\n{section["focus"]}'
                candidates = search.search(
                    context, document_ids=report["document_ids"], diversify=True,
                )
                if not candidates:
                    yield event("error", text="В выбранных документах не найдено материала для раздела.")
                    return
                generator = generate_within_context(
                    runtime,
                    f'Подготовь один короткий раздел отчёта «{report["title"]}». '
                    f'Раздел «{section["title"]}». {section["focus"]} '
                    'Верни текст раздела без повторения его названия.', [], [], candidates,
                )
                try:
                    while True:
                        yield event("progress", text=next(generator))
                except StopIteration as end:
                    answer, supplied_sources = end.value
                finally:
                    generator.close()
                sources = verified_sources(answer, supplied_sources)
                if not answer.answer.strip() or not sources:
                    yield event("error", text="Модель не привела подтверждающую цитату для раздела.")
                    return
                with closing(connect()) as connection, connection:
                    connection.execute("BEGIN IMMEDIATE")
                    if any(not connection.execute(
                        "SELECT 1 FROM documents WHERE id = ?", (source["document_id"],),
                    ).fetchone() for source in sources):
                        raise ModelError("Источник удалён во время подготовки раздела. Повторите запрос.")
                    saved = update_section(
                        connection, report_id, position, data.revision, answer.answer.strip(), sources, "generated",
                    )
                yield event("result", section=saved)
            except ModelError as error:
                count_error()
                logger.warning("Report generation failed")
                yield event("error", text=str(error))

        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    @router.get("/{report_id}/export/{file_format}")
    def export_report(request: Request, report_id: str, file_format: str):
        if file_format not in MEDIA_TYPES:
            raise HTTPException(404, "Доступны форматы DOCX и PDF.")
        with closing(connect()) as connection:
            connection.execute("BEGIN")
            report = get_report(connection, report_id)
            text = []
            sources = []
            for section in get_sections(connection, report_id):
                if not section["text"]:
                    continue
                text.append(f'## {section["title"]}')
                if section["status"] == "edited" and section["sources"]:
                    text.append("Текст изменён вручную. Источники указаны для первоначального черновика.")
                text.append(section["text"])
                for source in section["sources"]:
                    document_id = source["document_id"]
                    available = connection.execute("SELECT 1 FROM documents WHERE id = ?", (document_id,)).fetchone()
                    path = request.app.url_path_for("download_document", document_id=document_id)
                    url = f"{request.state.export_origin}{path}" if available else None
                    sources.append(ExportSource(
                        source["name"], f'{source["label"]} · {section["title"]}', source.get("quote", source["text"]), url,
                    ))
        if not text:
            raise HTTPException(409, "Заполните хотя бы один раздел для экспорта.")
        render = render_docx if file_format == "docx" else render_pdf
        try:
            content = render("\n".join(text), sources, title_text=report["title"], answer_heading=None)
        except PdfFontError as error:
            raise HTTPException(503, str(error)) from error
        return Response(content, media_type=MEDIA_TYPES[file_format], headers={
            "Content-Disposition": f'attachment; filename="konturai-report-{report_id}.{file_format}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    return router
