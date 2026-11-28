"""Check exact evidence on a PDF, its editions, a DOCX table and an OCR scan."""

import argparse
import json
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import httpx2
from docx import Document
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

DEFAULT_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


@dataclass(frozen=True)
class Check:
    question: str
    file: Path | None
    expected: str = ""
    evidence: str = ""
    forbidden: str = ""
    label: str = ""


def standards(directory: Path, font: str) -> Iterator[Check]:
    pdfmetrics.registerFont(TTFont("CheckFont", font))
    for year, minimum, other in [(2021, 11, 14), (2026, 14, 11)]:
        path = directory / f"Регламент {year}.pdf"
        pdf = canvas.Canvas(str(path))
        for page in range(1, 36):
            pdf.setFont("CheckFont", 14)
            pdf.drawString(36, 740, f"Редакция {year}. Общие положения. Раздел {page}.")
            pdf.showPage()
        pdf.setFont("CheckFont", 14)
        pdf.drawString(36, 740, f"6.1.1 Размер шрифта — не менее {minimum} пт.")
        pdf.drawString(36, 716, "6.1.2 Рисунки нумеруются сквозной нумерацией.")
        pdf.save()
        yield Check(
            f"Какой минимальный размер шрифта установлен в пункте 6.1.1 файла Регламент {year}.pdf?",
            path, rf"\b{minimum}\s*пт", rf"не менее {minimum}\s*пт", rf"\b{other}\s*пт", r"Страница 36 · п\. 6\.1\.1",
        )


def corpora(directory: Path, font: str, gost: Path | None) -> list[Check]:
    result = list(standards(directory, font))
    path = directory / "Таблица допусков.docx"
    document = Document()
    table = document.add_table(rows=0, cols=2)
    for device, pressure in (("Объект", "Рабочее давление"), ("Установка М14", "6 бар"), ("Установка М15", "9 бар")):
        cells = table.add_row().cells
        cells[0].text, cells[1].text = device, pressure
    document.save(path)
    result.append(Check(
        "Какое рабочее давление у М14 по файлу Таблица допусков.docx?", path,
        r"\b6\s*бар", r"М14\s*\|\s*6\s*бар", r"\b9\s*бар",
    ))
    path = directory / "Скан хранения.pdf"
    page = Image.new("RGB", (1100, 1550), "white")
    ImageDraw.Draw(page).multiline_text(
        (75, 100), "Лабораторный регламент\n\nСрок хранения контрольного образца\nсоставляет 27 дней.",
        font=ImageFont.truetype(font, 43), spacing=18, fill="black",
    )
    page.save(path, "PDF", resolution=130)
    result.append(Check(
        "Каков срок хранения контрольного образца в файле Скан хранения.pdf?", path,
        r"\b27\s*дн", r"срок хранения контрольного образца\s+составляет 27 дней", label=r"Страница 1",
    ))
    if gost:
        result.append(Check(
            f"Какой минимальный размер шрифта установлен согласно пункту 6.1.1 файла {gost.name}?",
            gost, r"\b12\s*пт", r"размер шрифта\s*[—–-]\s*не менее 12\s*пт", label=r"Страница 10 · п\. 6\.1\.1",
        ))
    result.append(Check("Как зовут автора неподписанного регламента лаборатории?", None))
    return result


def ask(client: httpx2.Client, question: str) -> tuple[dict, float]:
    created = client.post("/api/conversations").raise_for_status().json()
    path = f"/api/conversations/{created['id']}"
    start = monotonic()
    try:
        with client.stream("POST", f"{path}/messages", json={"text": question}) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                event = json.loads(line)
                if event["type"] == "error":
                    raise RuntimeError(event["text"])
                if event["type"] == "result":
                    return event["messages"][1], round(monotonic() - start, 3)
        raise RuntimeError("Поток ответа завершился без результата.")
    finally:
        client.delete(path).raise_for_status()


def evaluate(check: Check, answer: dict, document_id: str | None) -> bool:
    sources = answer["sources"]
    if document_id is None:
        return not sources and "недостаточно сведений" in answer["text"].lower()
    if not re.search(check.expected, answer["text"], re.I) or check.forbidden and re.search(check.forbidden, answer["text"], re.I):
        return False
    return any(
        source["document_id"] == document_id
        and bool(re.search(check.evidence, source.get("quote", ""), re.I))
        and bool(re.search(check.label, source["label"], re.I))
        for source in sources
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--font", default=DEFAULT_FONT)
    parser.add_argument("--gost", type=Path, help="Путь к экземпляру ГОСТ 7.32-2017 из испытания")
    parser.add_argument("--output", type=Path, help="JSON с вопросами, ответами и точными цитатами для сверки")
    parser.add_argument("--revision", help="SHA проверяемой сборки для записи вместе с дайджестами моделей")
    args = parser.parse_args()
    provenance = None
    with TemporaryDirectory() as directory, httpx2.Client(base_url=args.url, trust_env=False, timeout=360) as client:
        if args.revision:
            models = client.get("/api/model-versions").raise_for_status().json()
            if any(models[role]["status"] != "ready" for role in ("chat", "embedding")):
                parser.error("Для фиксированного прогона Ollama должна видеть обе модели нужной версии.")
            provenance = {"revision": args.revision, "models": models}
            print(json.dumps(provenance, ensure_ascii=False), flush=True)
        if client.get("/api/documents").raise_for_status().json() or client.get("/api/memory").raise_for_status().json():
            parser.error("Для проверки возьмите отдельный экземпляр с пустой библиотекой и памятью.")
        checks = corpora(Path(directory), args.font, args.gost)
        uploaded = {}
        results = []
        try:
            for path in dict.fromkeys(check.file for check in checks if check.file is not None):
                with path.open("rb") as file:
                    response = client.post("/api/documents", files={"file": (path.name, file)}).raise_for_status().json()
                uploaded[path] = response["id"]
            for check in checks:
                case = {**asdict(check), "file": check.file.name if check.file else None}
                try:
                    answer, seconds = ask(client, check.question)
                except (RuntimeError, httpx2.HTTPError, ValueError) as error:
                    results.append({**case, "passed": False, "error": str(error)})
                    print(f"FAIL | {check.question} → {error}", flush=True)
                    continue
                passed = evaluate(check, answer, uploaded.get(check.file))
                results.append({**case, "passed": passed, "seconds": seconds, "answer": answer["text"], "sources": answer["sources"]})
                print(f"{'PASS' if passed else 'FAIL'} {seconds:.2f} с | {check.question} → {answer['text']}", flush=True)
                for source in answer["sources"]:
                    quote = source.get("quote", source["text"])
                    print(f"  {source['name']} · {source['label']} | {quote}", flush=True)
        finally:
            for document_id in uploaded.values():
                client.delete(f"/api/documents/{document_id}").raise_for_status()
    if args.output:
        output = {**provenance, "checks": results} if provenance else results
        args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Совпадение с эталоном: {sum(item['passed'] for item in results)}/{len(results)}.")
    return 0 if all(item["passed"] for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
