import json
import sqlite3

from fastapi.testclient import TestClient

from konturai.assistant import UNCERTAIN, Answer, Citation, ModelError, compose_prompt
from konturai.main import create_app


class ModelFixture:
    embedding_model = "fixture"
    min_score = 0.45

    def __init__(self):
        self.batches = []
        self.prompts = []
        self.citations = [Citation(source=1, quote="Срок согласования заявки — два дня.")]
        self.unavailable = False

    def embedding_key(self):
        return self.embedding_model

    def embed(self, texts):
        if self.unavailable:
            raise ModelError("Модель недоступна.")
        self.batches.append(texts)
        return [[1.0, 0.0] if "заявк" in text.casefold() else [0.0, 1.0] for text in texts]

    def generate(self, prompt):
        self.prompts.append(json.loads(prompt))
        yield "Формируем ответ по источникам…"
        return Answer(answer="Заявку согласуют за два дня.", citations=self.citations)


def ask(client, path, text):
    result = client.post(f"{path}/messages", json={"text": text})
    assert result.status_code == 200
    return [json.loads(line) for line in result.iter_lines()]


def test_grounded_chat_caches_embeddings_and_persists_messages(tmp_path):
    runtime = ModelFixture()
    question = "Каков срок согласования заявки?"
    with TestClient(create_app(tmp_path, runtime=runtime), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        document = client.post("/api/documents", files={
            "file": ("Регламент.txt", "Срок согласования заявки — два дня.".encode())
        }).json()
        memory = client.post("/api/memory", json={"text": "Краткие ответы"}).json()
        client.put(f"/api/memory/{memory['id']}", json={"text": "Ответы без вступления"}).raise_for_status()
        conversation = client.post("/api/conversations").json()
        path = f"/api/conversations/{conversation['id']}"
        events = ask(client, path, question)
        assert [item["type"] for item in events] == ["progress", "progress", "result"]
        answer = events[-1]["messages"][1]
        assert answer["text"] == "Заявку согласуют за два дня."
        assert answer["sources"] == [{
            "document_id": document["id"], "name": "Регламент.txt",
            "label": "Фрагмент 1", "section_index": 0, "text": "Срок согласования заявки — два дня.",
            "quote": "Срок согласования заявки — два дня.",
        }]
        assert runtime.prompts[0]["память"] == ["Ответы без вступления"]

    with TestClient(create_app(tmp_path, runtime=runtime), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        assert client.get(path).json()[1] == answer
        assert client.get("/api/conversations").json()[0]["title"] == question
        ask(client, path, "Уточни срок.")
        assert len(runtime.batches) == 3
        assert question in runtime.batches[-1][0]
        assert runtime.prompts[-1]["история"][0]["text"] == question
        assert client.delete(f"/api/documents/{document['id']}").status_code == 204
        assert client.delete(f"/api/memory/{memory['id']}").status_code == 204
        assert client.get("/api/memory").json() == []
        assert client.delete(path).status_code == 204
        assert client.get(path).status_code == 404
    with sqlite3.connect(tmp_path / "konturai.sqlite3") as connection:
        assert connection.execute("SELECT COUNT(*) FROM document_embeddings").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM messages").fetchone() == (0,)


def test_missing_evidence_invalid_citation_and_model_failure(tmp_path):
    runtime = ModelFixture()
    with TestClient(create_app(tmp_path, runtime=runtime), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        conversation = client.post("/api/conversations").json()
        path = f"/api/conversations/{conversation['id']}"
        assert ask(client, path, "Кто подписывает заявку?")[-1]["messages"][1]["text"] == UNCERTAIN
        assert not runtime.batches
        client.post("/api/documents", files={
            "file": ("Регламент.txt", "Срок согласования заявки — два дня.".encode())
        }).raise_for_status()
        runtime.citations = [Citation(source=4, quote="Срок согласования заявки — два дня.")]
        answer = ask(client, path, "Каков срок согласования заявки?")[-1]["messages"][1]
        assert answer["text"] == UNCERTAIN
        assert answer["sources"] == []
        runtime.citations = [Citation(source=1, quote="Другая фраза, отсутствующая в исходном фрагменте.")]
        answer = ask(client, path, "Каков срок согласования заявки?")[-1]["messages"][1]
        assert answer["text"] == UNCERTAIN
        assert answer["sources"] == []
        runtime.unavailable = True
        assert ask(client, path, "Другой вопрос")[-1] == {"type": "error", "text": "Модель недоступна."}
        assert len(client.get(path).json()) == 6


def test_export_saved_answer_as_docx_and_pdf(tmp_path, monkeypatch):
    from io import BytesIO

    from docx import Document
    from pypdf import PdfReader

    monkeypatch.setenv("KONTURAI_PUBLIC_ORIGIN", "https://konturai.example")
    secret = tmp_path / "password"
    secret.write_text("test export password\n")
    monkeypatch.setenv("KONTURAI_PASSWORD_FILE", str(secret))
    with TestClient(create_app(tmp_path, runtime=ModelFixture()), base_url="https://konturai.example") as client:
        client.auth = ("konturai", "test export password")
        name = "Заявка & согласование.txt"
        excerpt = "Срок согласования заявки — два дня."
        original = client.post("/api/documents", files={"file": (name, excerpt.encode())}).json()
        conversation = client.post("/api/conversations").json()
        path = f"/api/conversations/{conversation['id']}"
        question, answer = ask(client, path, "Каков срок согласования заявки?")[-1]["messages"]
        later_question = "Где можно найти номер поданной заявки?"
        ask(client, path, later_question)
        export_path = f"{path}/messages/{answer['id']}/export"
        source_url = f"https://konturai.example/api/documents/{original['id']}/download"
        contents = ("Ответ по документам", "Запрос", question["text"], "Ответ", answer["text"], "Источники", name, excerpt)

        response = client.get(f"{export_path}/docx")
        assert response.status_code == 200
        assert response.headers["content-disposition"].endswith(f'konturai-answer-{answer["id"]}.docx"')
        assert response.headers["cache-control"] == "no-store"
        document = Document(BytesIO(response.content))
        docx_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        assert all(item in docx_text for item in contents)
        assert later_question not in docx_text
        assert document.tables[0].cell(0, 1).text == "КонтурAI"
        assert len(document.inline_shapes) == 1
        assert any(relation.is_external and relation.target_ref == source_url for relation in document.part.rels.values())

        response = client.get(f"{export_path}/pdf")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        pdf = PdfReader(BytesIO(response.content))
        pdf_text = "\n".join(page.extract_text() for page in pdf.pages)
        assert all(item in pdf_text for item in contents)
        assert later_question not in pdf_text
        assert len(pdf.pages[0].images) == 1
        assert pdf.pages[0]["/Annots"][0].get_object()["/A"]["/URI"] == source_url

        assert client.get(f"{path}/messages/{question['id']}/export/pdf").status_code == 404
        assert client.get(f"{export_path}/txt").status_code == 404
        other = client.post("/api/conversations").json()["id"]
        assert client.get(f"/api/conversations/{other}/messages/{answer['id']}/export/pdf").status_code == 404

        client.delete(f"/api/documents/{original['id']}").raise_for_status()
        deleted = PdfReader(BytesIO(client.get(f"{export_path}/pdf").content))
        assert excerpt in deleted.pages[0].extract_text()
        assert "/Annots" not in deleted.pages[0]


def test_report_export_forms_headings_and_lists_and_paginates():
    from io import BytesIO

    from docx import Document
    from pypdf import PdfReader

    from konturai.exports import render_docx, render_pdf

    prose = "Согласование должно завершиться до передачи записи в архив."
    answer = (
        "## Краткие выводы\n"
        "Срок согласования — **два дня**. Поле <номер> & дата регистрации.\n"
        "- Уточнить дату подачи.\n"
        f"1. {prose}\n"
        + (f"{prose}\n" * 55)
        + "Последний абзац отчёта."
    )
    document = Document(BytesIO(render_docx(answer, [])))
    heading = next(paragraph for paragraph in document.paragraphs if paragraph.text == "Краткие выводы")
    assert heading.style.name == "Heading 2"
    assert any(run.text == "два дня" and run.bold for paragraph in document.paragraphs for run in paragraph.runs)
    assert "•\tУточнить дату подачи." in [paragraph.text for paragraph in document.paragraphs]
    assert document.paragraphs[-1].text == "Последний абзац отчёта."
    assert 'w:instr="PAGE"' in document.sections[0].footer.paragraphs[0]._p.xml

    pdf = PdfReader(BytesIO(render_pdf(answer, [])))
    assert len(pdf.pages) >= 2
    first_page = pdf.pages[0].extract_text()
    assert "Краткие выводы" in first_page
    assert "Срок согласования — два дня. Поле <номер> & дата регистрации." in first_page
    assert "• Уточнить дату подачи." in first_page
    assert "Последний абзац отчёта." in pdf.pages[-1].extract_text()
    assert all(f"Стр. {number}" in page.extract_text() for number, page in enumerate(pdf.pages, start=1))


def test_document_markup_is_transmitted_as_text():
    from xml.etree import ElementTree

    text = 'Подпись <формат> & дата'
    prompt = json.loads(compose_prompt("Вопрос?", [], [], [{"text": text}]))
    raw, = prompt["текущие источники"]
    document = ElementTree.fromstring(raw)
    assert document.attrib == {"source": "1"}
    assert document.text == text
    assert len(document) == 0


def test_chat_and_memory_storage_quotas(tmp_path, monkeypatch):
    monkeypatch.setattr("konturai.workspace.MAX_CONVERSATIONS", 2)
    monkeypatch.setattr("konturai.workspace.MAX_MEMORY_ENTRIES", 1)
    monkeypatch.setattr("konturai.workspace.MAX_MESSAGES_PER_CONVERSATION", 2)
    monkeypatch.setattr("konturai.workspace.MAX_MESSAGES", 2)
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        first = client.post("/api/conversations").json()["id"]
        second = client.post("/api/conversations").json()["id"]
        assert client.post("/api/conversations").status_code == 409
        entries = client.post("/api/memory", json={"text": "Справка"})
        assert entries.status_code == 201
        assert client.post("/api/memory", json={"text": "Дополнение"}).status_code == 409

        def send(conversation_id):
            return client.post(f"/api/conversations/{conversation_id}/messages", json={"text": "Вопрос?"})

        assert send(first).status_code == 200
        assert send(first).status_code == 409
        assert send(second).status_code == 409
        assert client.delete(f"/api/conversations/{first}").status_code == 204
        assert send(second).status_code == 200


def test_question_about_numbered_clause_reaches_evidence_past_first_chunk(tmp_path):
    from xml.etree import ElementTree

    from konturai.assistant import CHUNK_SIZE

    filler = "Подготовку отчёта выполняют в соответствии с требованиями организации. " * 11
    evidence = "Размер шрифта — не менее 12 пт."
    text = f"6.1.1 {filler}{evidence}\n6.1.2 Соседний пункт содержит другой текст."

    class ClauseFixture(ModelFixture):
        def generate(self, prompt):
            sources = [ElementTree.fromstring(source) for source in json.loads(prompt)["текущие источники"]]
            assert sources[0].get("clause") == "6.1.1"
            assert evidence in sources[0].text
            assert all("Соседний пункт" not in source.text for source in sources)
            assert all(len(source.text) <= CHUNK_SIZE for source in sources)
            yield "Формируем ответ по источникам…"
            return Answer(answer="Шрифт должен быть не менее 12 пт.", citations=[Citation(source=1, quote=evidence)])

    runtime = ClauseFixture()
    runtime.unavailable = True
    with TestClient(create_app(tmp_path, runtime=runtime), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        document = client.post("/api/documents", files={"file": ("Положение.txt", text.encode())})
        document.raise_for_status()
        conversation = client.post("/api/conversations").json()
        path = f"/api/conversations/{conversation['id']}"
        reply = ask(client, path, "Какой размер шрифта установлен согласно пункту 6.1.1?")[-1]["messages"][1]
        assert reply["text"] == "Шрифт должен быть не менее 12 пт."
        assert reply["sources"][0]["label"] == "Фрагмент 1 · п. 6.1.1"
        assert evidence in reply["sources"][0]["text"]
        assert not runtime.batches


def test_numbered_clause_can_continue_on_next_pdf_page():
    from konturai.assistant import clause_chunks

    sections = [
        {"label": "Страница 10", "text": "6.1.1 Начало пункта"},
        {"label": "Страница 11", "text": "Продолжение пункта\n6.1.2 Следующий пункт"},
        {"label": "Страница 12", "text": "Другой текст\n6.1.3 Конец"},
    ]
    assert list(clause_chunks(sections, "6.1.1")) == [
        {"label": "Страница 10", "text": "6.1.1 Начало пункта", "section_index": 0},
        {"label": "Страница 11", "text": "Продолжение пункта", "section_index": 1},
    ]
    assert list(clause_chunks([sections[0], sections[2]], "6.1.1")) == [
        {"label": "Страница 10", "text": "6.1.1 Начало пункта", "section_index": 0},
    ]


def test_numbered_bound_has_verbatim_fallback_if_model_declines(tmp_path):
    class DecliningModel(ModelFixture):
        def generate(self, prompt):
            self.prompts.append(json.loads(prompt))
            yield "Проверяем ответ"
            return Answer(answer=UNCERTAIN, citations=[])

    evidence = "Размер \nшрифта — не менее 12 пт. Цвет шрифта — чёрный."
    text = f"6.1.1 {evidence}\n6.1.2 Следующий пункт."
    runtime = DecliningModel()
    with TestClient(create_app(tmp_path, runtime=runtime), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        document = client.post("/api/documents", files={"file": ("Регламент.txt", text.encode())})
        document.raise_for_status()
        conversation = client.post("/api/conversations").json()
        path = f"/api/conversations/{conversation['id']}"

        result = ask(client, path, "Какой минимальный размер шрифта указан в пункте 6.1.1?")[-1]["messages"][1]
        assert result["text"] == "В пункте 6.1.1 указано: «Размер шрифта — не менее 12 пт»."
        assert result["sources"][0]["label"] == "Фрагмент 1 · п. 6.1.1"
        assert result["sources"][0]["text"] == f"6.1.1 {evidence}"
        assert len(runtime.prompts) == 1

        result = ask(client, path, "Какой максимальный размер шрифта указан в пункте 6.1.1?")[-1]["messages"][1]
        assert result["text"] == UNCERTAIN
        assert not result["sources"]


def test_numbered_bound_ignores_conflicting_values_and_incomplete_units():
    from konturai.assistant import quoted_clause_bound

    question = "Какова максимальная плотность материала согласно пункту 3.1.2?"
    first = {"clause": "3.1.2", "text": "Плотность материала — не более 5 г."}
    second = {"clause": "3.1.2", "text": "Плотность материала — не более 12 г."}
    assert quoted_clause_bound(question, [first, second]) is None
    compound = {"clause": "3.1.2", "text": "Плотность материала — не более 5 г/см³."}
    assert quoted_clause_bound(question, [compound]) is None


def test_faiss_index_is_reused_until_library_or_embedding_digest_changes(tmp_path, monkeypatch):
    from konturai import retrieval

    class ChangingModel(ModelFixture):
        digest = "first"

        def embedding_key(self):
            return self.digest

    model = ChangingModel()
    index_class = retrieval.VectorIndex
    builds = []

    def index(vectors):
        builds.append(len(vectors))
        return index_class(vectors)

    monkeypatch.setattr(retrieval, "VectorIndex", index)
    with TestClient(create_app(tmp_path, runtime=model), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        created = client.post("/api/conversations").raise_for_status().json()
        path = f'/api/conversations/{created["id"]}'
        client.post("/api/documents", files={"file": ("Основной.txt", "Срок согласования заявки — два дня.".encode())}).raise_for_status()
        question = "Каков срок согласования заявки?"
        ask(client, path, question)
        ask(client, path, question)
        assert builds == [1]
        second = client.post("/api/documents", files={"file": ("Запасной.txt", "Другая заявка.".encode())}).raise_for_status().json()
        ask(client, path, question)
        client.delete(f'/api/documents/{second["id"]}').raise_for_status()
        ask(client, path, question)
        model.digest = "second"
        ask(client, path, question)
        assert builds == [1, 2, 1, 1]
