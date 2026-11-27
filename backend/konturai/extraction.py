from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from pypdf import PdfReader
from pypdf.errors import PyPdfError

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
MEDIA_TYPES = {
    ".txt": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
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
        raise DocumentError("Поддерживаются PDF, DOCX и TXT.", status=415)
    return name, extension


def extract(content: bytes, extension: str) -> tuple[list[TextSection], int]:
    try:
        if extension == ".pdf":
            sections, skipped = pdf_sections(content)
        elif extension == ".docx":
            sections, skipped = docx_sections(content), 0
        else:
            value = content.decode("utf-8-sig").strip()
            if "\0" in value:
                raise DocumentError("Выберите текстовый файл в кодировке UTF-8.")
            sections, skipped = [TextSection("Текст документа", value)] if value else [], 0
    except DocumentError:
        raise
    except UnicodeDecodeError as error:
        raise DocumentError("Сохраните TXT в кодировке UTF-8.") from error
    except (PyPdfError, BadZipFile, PackageNotFoundError, KeyError, SyntaxError, ValueError) as error:
        raise DocumentError("Не удалось прочитать файл. Проверьте, открывается ли он.") from error

    if not sections:
        if extension == ".pdf":
            raise DocumentError("В PDF не найден текстовый слой. Распознавание сканов пока недоступно.")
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

    sections = []
    for number, page in enumerate(reader.pages, start=1):
        value = page.extract_text().strip()
        if value:
            sections.append(TextSection(f"Страница {number}", value))
    return sections, len(reader.pages) - len(sections)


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
