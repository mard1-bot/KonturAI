from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from PIL import Image, UnidentifiedImageError

from .ocr import OcrError, recognize_image, recognize_pages

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 400_000
PREVIEW_FRAGMENT_SIZE = 1600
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


def text_fragments(text: str) -> list[TextSection]:
    sections = []
    remaining = text.strip()
    while remaining:
        end = PREVIEW_FRAGMENT_SIZE
        if len(remaining) > end:
            for separator in ("\n\n", "\n", " "):
                boundary = remaining.rfind(separator, end // 2, end)
                if boundary >= 0:
                    end = boundary + len(separator)
                    break
        sections.append(TextSection(f"Фрагмент {len(sections) + 1}", remaining[:end].strip()))
        remaining = remaining[end:].lstrip()
    return sections


def preview_sections(sections: list[dict[str, str]]) -> list[dict[str, str]]:
    # Workspaces created before section labels used one block for DOCX and TXT.
    if len(sections) == 1 and sections[0]["label"] == "Текст документа":
        return [asdict(section) for section in text_fragments(sections[0]["text"])]
    return sections


def is_heading(paragraph) -> bool:
    style = paragraph.style
    elements = (paragraph._p, style.element) if style is not None else (paragraph._p,)
    for element in elements:
        properties = element.find(qn("w:pPr"))
        if properties is not None:
            outline = properties.find(qn("w:outlineLvl"))
            if outline is not None:
                return outline.get(qn("w:val")) in {"0", "1", "2", "3", "4", "5", "6", "7", "8"}
    return False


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
            sections, skipped = text_fragments(value), 0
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
    sections = []
    paragraphs = []
    label = None

    def flush():
        text = "\n\n".join(paragraphs)
        if not text:
            return
        if label is None:
            sections.extend(text_fragments(text))
        else:
            sections.append(TextSection(label, text))
        paragraphs.clear()

    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                if text := " | ".join(cell.text for cell in row.cells).strip(" |"):
                    paragraphs.append(text)
        elif text := block.text.strip():
            if is_heading(block):
                flush()
                label = f"Раздел «{' '.join(text.split())[:120]}»"
            paragraphs.append(text)
    flush()
    return sections
