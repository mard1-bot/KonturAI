import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from io import BytesIO
from xml.sax.saxutils import escape, quoteattr

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from PIL import Image, ImageDraw
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import HRFlowable, Image as PdfImage, Paragraph, SimpleDocTemplate, Table

BRAND = "КонтурAI"
TITLE = "Ответ по документам"
INK = "2B2925"
ACCENT = "8C4129"
MUTED = "514941"
RULE = "D7C9B8"
MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
HEADING = re.compile(r"^[ ]{0,3}#{1,6}\s+(.+)")
LIST_ITEM = re.compile(r"^[ ]{0,3}([-+*]|[0-9]{1,3}[.)])\s+(.+)")
BOLD = re.compile(r"\*\*([^*]+)\*\*")
DEFAULT_PDF_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
DEFAULT_PDF_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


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


def answer_blocks(answer: str) -> Iterator[tuple[str, str, str]]:
    for line in clean(answer).splitlines():
        if not line.strip():
            continue
        if heading := HEADING.fullmatch(line):
            yield "heading", "", heading[1]
        elif item := LIST_ITEM.fullmatch(line):
            marker = "•" if item[1] in "-+*" else item[1]
            yield "item", marker, item[2]
        else:
            yield "body", "", line


def inline_parts(text: str) -> Iterator[tuple[str, bool]]:
    for index, part in enumerate(BOLD.split(text)):
        if part:
            yield part, index % 2 == 1


@cache
def brand_logo() -> bytes:
    # Match the overlapping outlines and colors of the KonturAI browser mark.
    scale = 8
    logo = Image.new("RGBA", (32 * scale, 32 * scale))
    draw = ImageDraw.Draw(logo)
    draw.rounded_rectangle((0, 0, 32 * scale - 1, 32 * scale - 1), radius=7 * scale, fill="#E9E4DB")
    for origin, color in ((7, INK), (12, ACCENT)):
        start = origin * scale - 6
        end = (origin + 13) * scale + 6
        draw.rounded_rectangle((start, start, end, end), radius=3 * scale, outline=f"#{color}", width=13)
    output = BytesIO()
    logo.resize((128, 128), Image.Resampling.LANCZOS).save(output, format="PNG")
    return output.getvalue()


def docx_link(paragraph, label: str, url: str) -> None:
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    properties = OxmlElement("w:rPr")
    properties.append(OxmlElement("w:b"))
    color = OxmlElement("w:color")
    color.set(qn("w:val"), ACCENT)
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


def docx_rule(paragraph, side: str, color: str) -> None:
    border = OxmlElement("w:pBdr")
    edge = OxmlElement(f"w:{side}")
    for key, value in {"val": "single", "sz": "6", "space": "8", "color": color}.items():
        edge.set(qn(f"w:{key}"), value)
    border.append(edge)
    paragraph._p.get_or_add_pPr().insert_element_before(border, "w:tabs", "w:spacing", "w:ind", "w:jc")


def docx_layout(document) -> None:
    section = document.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(20)
    section.top_margin = section.bottom_margin = Mm(20)
    section.footer_distance = Mm(10)
    footer_style = document.styles["Footer"]
    footer_style.paragraph_format.tab_stops.clear_all()
    title_properties = document.styles["Title"]._element.get_or_add_pPr()
    default_border = title_properties.find(qn("w:pBdr"))
    if default_border is not None:
        title_properties.remove(default_border)

    for name, size, color, bold, before, after in (
        ("Normal", 11, INK, False, 0, 7),
        ("Title", 24, INK, True, 12, 14),
        ("Heading 1", 15, INK, True, 10, 5),
        ("Heading 2", 12, ACCENT, True, 8, 4),
        ("Quote", 10, MUTED, False, 0, 9),
        ("Footer", 9, MUTED, False, 0, 0),
    ):
        style = document.styles[name]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(color)
        style.font.bold = bold
        style.font.italic = False
        paragraph = style.paragraph_format
        paragraph.space_before = Pt(before)
        paragraph.space_after = Pt(after)
        paragraph.line_spacing = 1.32
        if name in {"Title", "Heading 1", "Heading 2"}:
            paragraph.keep_with_next = True

    document.styles["Quote"].paragraph_format.left_indent = Mm(4)
    footer = section.footer.paragraphs[0]
    footer.style = footer_style
    footer.paragraph_format.tab_stops.add_tab_stop(Mm(170), WD_TAB_ALIGNMENT.RIGHT)
    docx_rule(footer, "top", RULE)
    footer.add_run(f"{BRAND}\tСтр. ")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    field.append(footer.add_run("1")._r)
    footer._p.append(field)


def render_docx(
    answer: str, sources: list[ExportSource], *, question: str | None = None,
    title_text: str = TITLE, answer_heading: str | None = "Ответ",
) -> bytes:
    output = BytesIO()
    document = Document()
    document.core_properties.title = clean(title_text)
    document.core_properties.author = BRAND
    docx_layout(document)

    brand = document.add_table(rows=1, cols=2)
    brand.autofit = False
    cell_margins = OxmlElement("w:tblCellMar")
    left_margin = OxmlElement("w:left")
    left_margin.set(qn("w:w"), "0")
    left_margin.set(qn("w:type"), "dxa")
    cell_margins.append(left_margin)
    brand._tbl.tblPr.insert_element_before(cell_margins, "w:tblLook")
    logo_cell, name_cell = brand.rows[0].cells
    for column, cell, width in zip(brand.columns, (logo_cell, name_cell), (Mm(16), Mm(154)), strict=True):
        column.width = cell.width = width
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        cell.paragraphs[0].paragraph_format.space_after = Pt(0)
    logo_cell.paragraphs[0].add_run().add_picture(BytesIO(brand_logo()), width=Pt(32))
    name = name_cell.paragraphs[0].add_run(BRAND)
    name.bold = True
    name.font.size = Pt(17)
    title = document.add_heading(clean(title_text), level=0)
    docx_rule(title, "top", ACCENT)

    if question:
        document.add_heading("Запрос", level=1)
        document.add_paragraph(clean(question))
    if answer_heading:
        document.add_heading(clean(answer_heading), level=1)
    for kind, marker, text in answer_blocks(answer):
        paragraph = document.add_paragraph(style="Heading 2" if kind == "heading" else "Normal")
        if marker:
            paragraph.paragraph_format.left_indent = Mm(10)
            paragraph.paragraph_format.first_line_indent = Mm(-10)
            paragraph.paragraph_format.tab_stops.add_tab_stop(Mm(10))
            paragraph.add_run(f"{marker}\t")
        for part, emphasized in inline_parts(text):
            run = paragraph.add_run(part)
            if emphasized:
                run.bold = True

    if sources:
        document.add_heading("Источники", level=1)
        for number, source in enumerate(sources, start=1):
            heading = document.add_paragraph()
            heading.paragraph_format.keep_with_next = True
            label = source_title(number, source)
            if source.url:
                docx_link(heading, label, source.url)
            else:
                heading.add_run(label).bold = True
            document.add_paragraph(clean(source.excerpt), style="Quote")

    document.save(output)
    return output.getvalue()


@cache
def pdf_font() -> tuple[str, str]:
    regular, bold = "KonturAI", "KonturAI"
    path = os.getenv("KONTURAI_PDF_FONT", DEFAULT_PDF_FONT)
    try:
        pdfmetrics.registerFont(TTFont(regular, path))
    except (OSError, TTFError) as error:
        raise PdfFontError("Для экспорта PDF установите DejaVu Sans или задайте путь KONTURAI_PDF_FONT.") from error
    if path == DEFAULT_PDF_FONT:
        try:
            pdfmetrics.registerFont(TTFont("KonturAI-Bold", DEFAULT_PDF_BOLD))
            bold = "KonturAI-Bold"
        except (OSError, TTFError):
            pass
    pdfmetrics.registerFontFamily(regular, normal=regular, bold=bold)
    return regular, bold


def pdf_footer(canvas, document) -> None:
    font, _ = pdf_font()
    left, right = document.leftMargin, document.pagesize[0] - document.rightMargin
    canvas.setStrokeColor(colors.HexColor(f"#{RULE}"))
    canvas.setLineWidth(0.7)
    canvas.line(left, 15 * mm, right, 15 * mm)
    canvas.setFillColor(colors.HexColor(f"#{MUTED}"))
    canvas.setFont(font, 9)
    canvas.drawString(left, 10 * mm, BRAND)
    canvas.drawRightString(right, 10 * mm, f"Стр. {document.page}")


def pdf_lines(text: str) -> str:
    return "<br/>".join(escape(line) or "&#160;" for line in clean(text).splitlines())


def render_pdf(
    answer: str, sources: list[ExportSource], *, question: str | None = None,
    title_text: str = TITLE, answer_heading: str | None = "Ответ",
) -> bytes:
    output = BytesIO()
    font, bold = pdf_font()
    ink, accent, muted = (colors.HexColor(f"#{color}") for color in (INK, ACCENT, MUTED))
    body = ParagraphStyle("Body", fontName=font, fontSize=11, leading=15, spaceAfter=7, textColor=ink)
    brand = ParagraphStyle("Brand", parent=body, fontName=bold, fontSize=17, leading=21, spaceAfter=0)
    title = ParagraphStyle(
        "Title", parent=body, fontName=bold, fontSize=24, leading=29, spaceAfter=14, keepWithNext=True,
    )
    section = ParagraphStyle(
        "Section", parent=body, fontName=bold, fontSize=15, leading=19,
        spaceBefore=10, spaceAfter=5, keepWithNext=True,
    )
    heading = ParagraphStyle(
        "Heading", parent=body, fontName=bold, fontSize=12, leading=16,
        spaceBefore=8, spaceAfter=4, textColor=accent, keepWithNext=True,
    )
    item = ParagraphStyle("List", parent=body, leftIndent=28, bulletIndent=0, bulletFontName=font)
    source_style = ParagraphStyle("Source", parent=body, fontName=bold, keepWithNext=True)
    quote_style = ParagraphStyle("Quote", parent=body, fontSize=10, leading=14, leftIndent=11, textColor=muted, spaceAfter=9)
    brand_row = Table(
        [[PdfImage(BytesIO(brand_logo()), width=32, height=32), Paragraph(BRAND, brand)]],
        colWidths=[44, None], hAlign="LEFT",
        style=[("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)],
    )
    story = [
        brand_row,
        HRFlowable(width="100%", thickness=0.8, color=accent, spaceBefore=7, spaceAfter=9),
        Paragraph(escape(clean(title_text)), title),
    ]
    if question:
        story.extend([Paragraph("Запрос", section), Paragraph(pdf_lines(question), body)])
    if answer_heading:
        story.append(Paragraph(escape(clean(answer_heading)), section))
    styles = {"body": body, "heading": heading, "item": item}
    for kind, marker, text in answer_blocks(answer):
        markup = "".join(
            f"<b>{escape(part)}</b>" if emphasized else escape(part)
            for part, emphasized in inline_parts(text)
        )
        story.append(Paragraph(markup, styles[kind], bulletText=marker or None))

    if sources:
        story.append(Paragraph("Источники", section))
        for number, source in enumerate(sources, start=1):
            label = escape(source_title(number, source))
            if source.url:
                label = f'<u><link href={quoteattr(source.url)} color="#{ACCENT}">{label}</link></u>'
            story.append(Paragraph(label, source_style))
            story.append(Paragraph(pdf_lines(source.excerpt), quote_style))

    margin = 20 * mm
    document = SimpleDocTemplate(
        output, pagesize=A4, title=clean(title_text), author=BRAND,
        leftMargin=margin, rightMargin=margin, topMargin=margin, bottomMargin=margin,
    )
    document.build(story, onFirstPage=pdf_footer, onLaterPages=pdf_footer)
    return output.getvalue()
