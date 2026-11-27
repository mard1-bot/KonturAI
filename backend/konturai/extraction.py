from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from PIL import Image, UnidentifiedImageError

from .ocr import OcrError, recognize_image, recognize_pages

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
MEDIA_TYPES = {
    ".txt": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


class DocumentError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class TextSection:
    label: str
    text: str


def document_name(filename: str) -> tuple[str, str]:
    name = PurePosixPath(filename.replace("\\", "/")).name.strip()
    if not name or len(name) > 255 or not name.isprintable():
        raise DocumentError("Укажите корректное имя файла.")
    extension = PurePosixPath(name).suffix.lower()
    if extension not in MEDIA_TYPES:
        raise DocumentError("Поддерживаются PDF, DOCX, TXT, PNG и JPEG.", status=415)
    return name, extension


def extract(content: bytes, extension: str) -> tuple[list[TextSection], int]:
    try:
        if extension == ".pdf":
            sections, skipped = pdf_sections(content)
        elif extension == ".docx":
            sections, skipped = docx_sections(content), 0
        elif extension in {".png", ".jpg", ".jpeg"}:
            sections, skipped = image_sections(content, extension), 0
        else:
            value = content.decode("utf-8-sig").strip()
            if "\0" in value:
                raise DocumentError("Выберите текстовый файл в кодировке UTF-8.")
            sections, skipped = [TextSection("Текст документа", value)] if value else [], 0
    except DocumentError:
        raise
    except OcrError as error:
        raise DocumentError(str(error), status=503) from error
    except UnicodeDecodeError as error:
        raise DocumentError("Сохраните TXT в кодировке UTF-8.") from error
    except (PyPdfError, BadZipFile, PackageNotFoundError, KeyError, SyntaxError, ValueError) as error:
        raise DocumentError("Не удалось прочитать файл. Проверьте, открывается ли он.") from error

    if not sections:
        if extension == ".pdf":
            raise DocumentError("В PDF не найден текст после распознавания.")
        raise DocumentError("В документе нет текста.")
    if sum(len(section.text) for section in sections) > MAX_TEXT_CHARS:
        raise DocumentError("В документе слишком много текста. Разделите его на несколько файлов.")
    return sections, skipped


def pdf_sections(content: bytes) -> tuple[list[TextSection], int]:
    reader = PdfReader(BytesIO(content))
    if reader.is_encrypted:
        raise DocumentError("Загрузите PDF без шифрования.")
    if len(reader.pages) > 300:
        raise DocumentError("PDF должен содержать не больше 300 страниц.")

    text_by_page = {number: page.extract_text().strip() for number, page in enumerate(reader.pages, start=1)}
    scanned_pages = [page for page, text in text_by_page.items() if not text]
    if len(scanned_pages) > 25:
        raise DocumentError("За один раз можно распознать до 25 страниц без текстового слоя. Разделите PDF.")
    if scanned_pages:
        try:
            text_by_page.update(recognize_pages(content, scanned_pages))
        except OcrError:
            if len(scanned_pages) == len(text_by_page):
                raise

    sections = [TextSection(f"Страница {page}", text) for page, text in text_by_page.items() if text]
    return sections, len(text_by_page) - len(sections)


def image_sections(content: bytes, extension: str) -> list[TextSection]:
    expected_format = "PNG" if extension == ".png" else "JPEG"
    try:
        with Image.open(BytesIO(content), formats=[expected_format]) as image:
            if image.width * image.height > 24_000_000:
                raise DocumentError("Максимальный размер изображения — 24 мегапикселя.")
            image.verify()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise DocumentError("Не удалось прочитать изображение.") from error
    text = recognize_image(content)
    return [TextSection("Изображение", text)] if text else []


def docx_sections(content: bytes) -> list[TextSection]:
    with ZipFile(BytesIO(content)) as archive:
        if sum(member.file_size for member in archive.infolist()) > 80 * 1024 * 1024:
            raise DocumentError("Распакованный DOCX слишком велик.")
    document = Document(BytesIO(content))
    paragraphs = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            paragraphs.extend(" | ".join(cell.text for cell in row.cells).strip(" |") for row in block.rows)
        else:
            paragraphs.append(block.text.strip())
    text = "\n\n".join(paragraph for paragraph in paragraphs if paragraph)
    return [TextSection("Текст документа", text)] if text else []
