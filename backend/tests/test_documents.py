import sqlite3
import time
from io import BytesIO
from threading import Event

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from konturai.main import create_app
from konturai.uploads import UploadQueue, save_document


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, tmp_path / "no-web"), base_url="http://localhost", client=("127.0.0.1", 50000)) as session:
        yield session


def test_document_lifecycle_survives_restart(tmp_path):
    original = "Первый абзац.\n\nВторой абзац.".encode()
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        response = client.post("/api/documents", files={"file": ("Регламент.txt", original)})
        assert response.status_code == 201
        document = response.json()
        assert document["name"] == "Регламент.txt"
        assert document["sections"] == [{"label": "Фрагмент 1", "text": original.decode()}]

    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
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


@pytest.mark.parametrize("format_name", ["PNG", "JPEG", "PDF"])
def test_real_russian_ocr(client, format_name):
    import shutil
    import subprocess

    from PIL import Image, ImageDraw, ImageFont

    if not shutil.which("tesseract") or not shutil.which("pdftoppm"):
        pytest.skip("OCR tools unavailable")
    languages = subprocess.check_output(["tesseract", "--list-langs"], text=True).splitlines()
    if "rus" not in languages or "eng" not in languages:
        pytest.skip("Tesseract rus+eng not installed")
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 68)
    except OSError:
        pytest.skip("DejaVu Sans unavailable for a generated scan")
    image = Image.new("RGB", (1200, 420), "white")
    ImageDraw.Draw(image).text((80, 160), "Согласование 24 дня", font=font, fill="black")
    content = BytesIO()
    image.save(content, format=format_name)
    response = client.post("/api/documents", files={
        "file": (f"Скан.{format_name.lower()}", content.getvalue()),
    })
    assert response.status_code == 201, response.text
    document = response.json()
    assert "Согласование 24 дня" in document["sections"][0]["text"]
    assert document["sections"][0]["label"] == ("Страница 1" if format_name == "PDF" else "Изображение")


def wait_for_upload(client, job_id):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        response = client.get(f"/api/uploads/{job_id}")
        response.raise_for_status()
        job = response.json()
        if job["status"] in {"completed", "failed"}:
            return job
        time.sleep(0.1)
    pytest.fail("Upload worker did not finish")


def test_upload_worker_recovers_queued_job_and_reports_errors(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)):
        pass
    with sqlite3.connect(tmp_path / "konturai.sqlite3") as connection:
        connection.execute(
            """INSERT INTO uploads (id, name, extension, created_at, status, original)
            VALUES ('interrupted', 'Скан.txt', '.txt', '2000-01-01', 'processing', ?)""",
            ("Текст после перезапуска".encode(),),
        )

    with TestClient(create_app(tmp_path), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        recovered = wait_for_upload(client, "interrupted")
        assert recovered["status"] == "completed", recovered
        assert client.get(f"/api/documents/{recovered['document_id']}").json()["sections"][0]["text"] == "Текст после перезапуска"

        pending = client.post("/api/uploads", files={"file": ("bad.txt", b"\xff")})
        assert pending.status_code == 202
        failed = wait_for_upload(client, pending.json()["id"])
        assert failed["status"] == "failed"
        assert "UTF-8" in failed["error"]
        assert len(client.get("/api/documents").json()) == 1
    with sqlite3.connect(tmp_path / "konturai.sqlite3") as connection:
        assert connection.execute("SELECT COUNT(*) FROM uploads WHERE original IS NOT NULL").fetchone() == (0,)


def test_upload_worker_retries_storage_errors_without_duplicating_documents(client, monkeypatch):
    storage_available = Event()
    claim = UploadQueue.claim
    fail = UploadQueue.fail
    complete_attempts = 0
    fail_attempts = 0

    def claim_after_recovery(queue):
        if not storage_available.is_set():
            raise sqlite3.OperationalError("database is locked")
        return claim(queue)

    def save_with_transient_error(*args):
        nonlocal complete_attempts
        complete_attempts += 1
        document = save_document(*args)
        if complete_attempts == 1:
            raise sqlite3.OperationalError("temporary write failure")
        return document

    def fail_with_transient_error(queue, job_id, error):
        nonlocal fail_attempts
        fail_attempts += 1
        if fail_attempts == 1:
            raise sqlite3.OperationalError("temporary write failure")
        return fail(queue, job_id, error)

    monkeypatch.setattr(UploadQueue, "claim", claim_after_recovery)
    monkeypatch.setattr(UploadQueue, "fail", fail_with_transient_error)
    monkeypatch.setattr("konturai.uploads.save_document", save_with_transient_error)
    try:
        deadline = time.monotonic() + 5
        health = client.get("/api/health")
        while health.status_code == 200 and time.monotonic() < deadline:
            time.sleep(0.05)
            health = client.get("/api/health")
        assert health.status_code == 503
        accepted = client.post("/api/uploads", files={"file": ("notes.txt", b"Test text")})
        assert accepted.status_code == 202
        assert client.get(f'/api/uploads/{accepted.json()["id"]}').json()["status"] == "queued"
    finally:
        storage_available.set()

    completed = wait_for_upload(client, accepted.json()["id"])
    assert completed["status"] == "completed"
    assert complete_attempts == 2
    [document] = client.get("/api/documents").json()
    assert document["id"] == completed["document_id"]
    assert client.get("/api/health").status_code == 200

    invalid = client.post("/api/uploads", files={"file": ("invalid.txt", b"\xff")}).raise_for_status()
    assert wait_for_upload(client, invalid.json()["id"])["status"] == "failed"
    assert fail_attempts == 2


def test_docx_sections_retain_headings_and_legacy_txt_gets_numbered_fragments(client):
    from konturai.extraction import preview_sections

    document = Document()
    document.add_heading("Требования", level=1)
    document.add_paragraph("Срок проверки — два дня.")
    document.add_heading("Подтверждение", level=2)
    document.add_paragraph("Протокол подписывает инженер.")
    content = BytesIO()
    document.save(content)
    response = client.post("/api/documents", files={"file": ("Порядок.docx", content.getvalue())})
    sections = response.raise_for_status().json()["sections"]
    assert [section["label"] for section in sections] == ["Раздел «Требования»", "Раздел «Подтверждение»"]
    legacy = preview_sections([{"label": "Текст документа", "text": "Первая часть. " * 120 + "\n\nВторая часть."}])
    assert [section["label"] for section in legacy] == ["Фрагмент 1", "Фрагмент 2"]
    assert legacy[-1]["text"].endswith("Вторая часть.")
