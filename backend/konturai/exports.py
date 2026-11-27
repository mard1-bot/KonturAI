import os
import re
from dataclasses import dataclass
from functools import cache
from io import BytesIO
from xml.sax.saxutils import escape, quoteattr

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import Paragraph, SimpleDocTemplate

TITLE = "Ответ КонтурAI"
MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


@dataclass(frozen=True)
class ExportSource:
    name: str
    label: str
    excerpt: str
    url: str | None


class PdfFontError(RuntimeError):
    pass


def clean(value: str) -> str:
    return INVALID_XML.sub("", value)


def source_title(number: int, source: ExportSource) -> str:
    return clean(f"{number}. {source.name} — {source.label}")


def docx_link(paragraph, label: str, url: str) -> None:
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    properties = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "225AD2")
    properties.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    properties.append(underline)
    run.append(properties)
    text = OxmlElement("w:t")
    text.text = label
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def render_docx(answer: str, sources: list[ExportSource]) -> bytes:
    output = BytesIO()
    document = Document()
    document.core_properties.title = TITLE
    document.core_properties.author = "КонтурAI"
    document.styles["Normal"].font.size = Pt(11)
    document.add_heading(TITLE, level=0)
    for line in clean(answer).splitlines():
        document.add_paragraph(line)

    if sources:
        document.add_heading("Источники", level=1)
        for number, source in enumerate(sources, start=1):
            title = document.add_paragraph()
            title.paragraph_format.keep_with_next = True
            label = source_title(number, source)
            if source.url:
                docx_link(title, label, source.url)
            else:
                title.add_run(label).bold = True
            document.add_paragraph(clean(source.excerpt))

    document.save(output)
    return output.getvalue()


@cache
def pdf_font() -> str:
    font = "KonturAI"
    path = os.getenv("KONTURAI_PDF_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    try:
        pdfmetrics.registerFont(TTFont(font, path))
    except (OSError, TTFError) as error:
        raise PdfFontError("Для экспорта PDF установите DejaVu Sans или задайте путь KONTURAI_PDF_FONT.") from error
    return font


def render_pdf(answer: str, sources: list[ExportSource]) -> bytes:
    output = BytesIO()
    font = pdf_font()
    body = ParagraphStyle("Body", fontName=font, fontSize=11, leading=16, alignment=TA_LEFT, spaceAfter=8)
    title = ParagraphStyle("Title", parent=body, fontSize=21, leading=27, spaceAfter=16, keepWithNext=True)
    heading = ParagraphStyle("Sources", parent=body, fontSize=15, leading=21, spaceBefore=12, keepWithNext=True)
    source_style = ParagraphStyle("Source", parent=body, keepWithNext=True)
    story = [Paragraph(TITLE, title)]
    for line in clean(answer).splitlines():
        story.append(Paragraph(escape(line) or "&#160;", body))
    if sources:
        story.append(Paragraph("Источники", heading))
        for number, source in enumerate(sources, start=1):
            label = escape(source_title(number, source))
            if source.url:
                label = f'<link href={quoteattr(source.url)} color="#225AD2">{label}</link>'
            story.append(Paragraph(label, source_style))
            excerpt = "<br/>".join(escape(line) for line in clean(source.excerpt).splitlines())
            story.append(Paragraph(excerpt, body))
    SimpleDocTemplate(output, pagesize=A4, title=TITLE, author="КонтурAI").build(story)
    return output.getvalue()
