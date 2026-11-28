import json
from io import BytesIO
from xml.etree import ElementTree

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader

from konturai.assistant import UNCERTAIN, Answer, Citation, ModelError
from konturai.main import create_app
from konturai.maintenance import DATABASE_NAME, MaintenanceError, copy_database, restore_database


class ReportModel:
    min_score = 0.4
    facts = ("Срок проверки установки М14 — два дня.", "Версию журнала утверждает руководитель лаборатории.")
    fail = False

    def embedding_key(self):
        return "reports-test"

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def generate(self, prompt):
        yield "Готовим черновик…"
        if self.fail:
            raise ModelError("Модель недоступна.")
        sources = [ElementTree.fromstring(source) for source in json.loads(prompt)["текущие источники"]]
        assert all("Секретное третье досье" not in source.text for source in sources)
        citations = [
            Citation(source=int(source.attrib["source"]), quote=fact)
            for source in sources for fact in self.facts if fact in source.text
        ]
        assert len(citations) == 2
        return Answer(answer="Установка проходит проверку, а журнал утверждается руководителем.", citations=citations)


def client_for(path, model=None):
    return TestClient(create_app(path, runtime=model), base_url="http://localhost", client=("127.0.0.1", 50000))


def upload(client, name, text):
    return client.post("/api/documents", files={"file": (name, text.encode())}).raise_for_status().json()["id"]


def test_report_draft_uses_selected_documents_and_saved_edits(tmp_path):
    data = tmp_path / "data"
    model = ReportModel()
    with client_for(data, model) as client:
        one = upload(client, "Регламент.txt", model.facts[0])
        two = upload(client, "Журнал.txt", model.facts[1])
        upload(client, "Лишний.txt", "Секретное третье досье.")
        assert {item["id"] for item in client.get("/api/reports/templates").json()} >= {"summary", "comparison"}
        assert client.post("/api/reports", json={"title": "Отчёт", "template": "comparison", "document_ids": [one]}).status_code == 422
        report = client.post("/api/reports", json={
            "title": "Проверка установки", "template": "comparison", "document_ids": [one, two],
        }).raise_for_status().json()
        path = f'/api/reports/{report["id"]}'
        assert client.get(f"{path}/export/docx").status_code == 409
        route = f"{path}/sections/0"
        response = client.post(f"{route}/generate", json={"revision": 0}).raise_for_status()
        generated = json.loads(response.text.splitlines()[-1])["section"]
        assert {source["document_id"] for source in generated["sources"]} == {one, two}
        assert {source["quote"] for source in generated["sources"]} == set(model.facts)
        updated = client.put(route, json={"revision": 1, "text": "Исправленный текст отчёта."}).raise_for_status().json()
        assert updated["status"] == "edited"
        assert client.put(route, json={"revision": 1, "text": "Устаревшая правка"}).status_code == 409
        model.fail = True
        failed = client.post(f"{route}/generate", json={"revision": 2}).raise_for_status().text.splitlines()
        assert json.loads(failed[-1])["type"] == "error"
        assert client.get("/api/metrics").json()["model_errors"] == 1
        assert client.get(path).json()["sections"][0]["text"] == updated["text"]

    with client_for(data, model) as client:
        assert client.get("/api/reports").json()[0]["id"] == report["id"]
        docx = Document(BytesIO(client.get(f"{path}/export/docx").raise_for_status().content))
        pdf = PdfReader(BytesIO(client.get(f"{path}/export/pdf").raise_for_status().content))
        for text in ["\n".join(p.text for p in docx.paragraphs), pdf.pages[0].extract_text()]:
            assert "Проверка установки" in text
            assert "Исправленный текст отчёта" in text
            assert "первоначального черновика" in text
        assert client.delete(path).status_code == 204
        assert client.get(path).status_code == 404


def test_live_backup_and_restore_keep_data_and_refuse_active_workspace(tmp_path):
    data = tmp_path / "data"
    snapshot = tmp_path / "copies" / "checkpoint.sqlite3"
    with client_for(data) as client:
        original = upload(client, "Проверка.txt", "Оригинальный текст документа.")
        memory = client.post("/api/memory", json={"text": "Сохранить рекомендации"}).raise_for_status().json()
        copy_database(data / DATABASE_NAME, snapshot)
        with pytest.raises(MaintenanceError, match="уже существует"):
            copy_database(data / DATABASE_NAME, snapshot)
        with pytest.raises(MaintenanceError, match="Остановите"):
            restore_database(data, snapshot)
        assert client.delete(f"/api/documents/{original}").status_code == 204
    previous = restore_database(data, snapshot)
    assert previous and previous.is_file()
    with client_for(data) as client:
        assert client.get(f"/api/documents/{original}/download").content == "Оригинальный текст документа.".encode()
        assert client.get("/api/memory").json()[0]["id"] == memory["id"]
        assert client.get("/api/docs-does-not-exist").status_code == 404
        metrics = client.get("/api/metrics")
        assert metrics.headers["cache-control"] == "no-store"
        assert metrics.json()["responses_by_status"]["404"] == 1


def test_explicit_document_name_disambiguates_shared_clause_numbers(tmp_path):
    class NoVerifiedQuote:
        def generate(self, prompt):
            yield "Проверяем пункт…"
            return Answer(answer="", citations=[])

    with client_for(tmp_path, NoVerifiedQuote()) as client:
        upload(client, "Регламент.txt", "6.1.1 Размер шрифта — не менее 10 пт.")
        upload(client, "Регламент 2021.txt", "6.1.1 Размер шрифта — не менее 11 пт.")
        latest = upload(client, "Регламент 2026.txt", "6.1.1 Размер шрифта — не менее 14 пт.")
        document = Document()
        document.add_paragraph("6.1.1 Размер шрифта — не менее 18 пт.")
        content = BytesIO()
        document.save(content)
        for name in ("Регламент 2026.docx", "Регламент 2026.txt.docx"):
            client.post("/api/documents", files={"file": (name, content.getvalue())}).raise_for_status()

        conversation = client.post("/api/conversations").raise_for_status().json()
        path = f'/api/conversations/{conversation["id"]}/messages'
        response = client.post(path, json={
            "text": "Какой минимальный размер шрифта указан в пункте 6.1.1 файла Регламент 2026.txt?",
        }).raise_for_status()
        reply = json.loads(response.text.splitlines()[-1])["messages"][1]
        assert "14 пт" in reply["text"]
        assert [(source["document_id"], source["quote"]) for source in reply["sources"]] == [
            (latest, "Размер шрифта — не менее 14 пт"),
        ]
        missing = client.post(path, json={
            "text": "Какой минимальный размер шрифта указан в пункте 6.1.1 файла Регламент 2026.pdf?",
        }).raise_for_status()
        reply = json.loads(missing.text.splitlines()[-1])["messages"][1]
        assert reply["text"] == UNCERTAIN
        assert reply["sources"] == []
