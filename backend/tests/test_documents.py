from io import BytesIO

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from konturai.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, tmp_path / "no-web")) as session:
        yield session


def test_document_lifecycle_survives_restart(tmp_path):
    original = "Первый абзац.\n\nВторой абзац.".encode()
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        response = client.post("/api/documents", files={"file": ("Регламент.txt", original)})
        assert response.status_code == 201
        document = response.json()
        assert document["name"] == "Регламент.txt"
        assert document["sections"] == [{"label": "Текст документа", "text": original.decode()}]

    with TestClient(create_app(tmp_path)) as client:
        path = f"/api/documents/{document['id']}"
        [summary] = client.get("/api/documents").json()
        assert summary["id"] == document["id"]
        assert "sections" not in summary
        assert client.get(path).json() == document
        download = client.get(f"{path}/download")
        assert download.content == original
        assert "filename*=UTF-8''" in download.headers["content-disposition"]
        assert client.delete(path).status_code == 204
        assert client.get(path).status_code == 404
        assert client.get(f"{path}/download").status_code == 404
        assert client.get("/api/documents").json() == []


def test_docx_extracts_paragraphs_and_table(client):
    document = Document()
    document.add_paragraph("Порядок работ")
    row = document.add_table(rows=1, cols=2).rows[0]
    row.cells[0].text = "Ответственный"
    row.cells[1].text = "Инженер"
    document.add_paragraph("Согласование")
    content = BytesIO()
    document.save(content)

    response = client.post("/api/documents", files={"file": ("Порядок.DOCX", content.getvalue())})
    assert response.status_code == 201
    assert response.json()["sections"][0]["text"] == "Порядок работ\n\nОтветственный | Инженер\n\nСогласование"


def test_pdf_keeps_page_numbers_and_reports_unreadable_pages(client):
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    page = writer.add_blank_page(width=300, height=300)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 10 Td (Page two) Tj ET")
    page[NameObject("/Contents")] = stream
    content = BytesIO()
    writer.write(content)

    response = client.post("/api/documents", files={"file": ("Manual.pdf", content.getvalue())})
    assert response.status_code == 201
    assert response.json()["skipped_pages"] == 1
    assert response.json()["sections"] == [{"label": "Страница 2", "text": "Page two"}]


@pytest.mark.parametrize(("name", "data", "status"), [
    ("notes.csv", b"name,value", 415),
    ("empty.txt", b"  \n", 422),
    ("encoding.txt", b"\xff", 422),
    ("damaged.docx", b"not a docx", 422),
    ("damaged.pdf", b"not a pdf", 422),
    ("large.txt", b"x" * (20 * 1024 * 1024 + 1), 413),
])
def test_failed_upload_does_not_create_document(client, name, data, status):
    assert client.post("/api/documents", files={"file": (name, data)}).status_code == status
    assert client.get("/api/documents").json() == []
