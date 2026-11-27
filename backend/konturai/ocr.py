import os
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory


class OcrError(RuntimeError):
    pass


def run_tool(command: list[str], content: bytes | None = None) -> bytes:
    try:
        return subprocess.run(
            command, input=content, capture_output=True, check=True, timeout=25,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        ).stdout
    except FileNotFoundError as error:
        raise OcrError("Для OCR установите Tesseract и Poppler.") from error
    except subprocess.TimeoutExpired as error:
        raise OcrError("Распознавание страницы заняло слишком много времени.") from error
    except subprocess.CalledProcessError as error:
        raise OcrError("Не удалось распознать файл. Проверьте его и языковые пакеты Tesseract rus и eng.") from error


def recognize_image(content: bytes) -> str:
    languages = os.getenv("KONTURAI_OCR_LANGUAGES", "rus+eng")
    return run_tool(["tesseract", "stdin", "stdout", "-l", languages], content).decode().strip()


def recognize_pages(content: bytes, pages: list[int]) -> dict[int, str]:
    with TemporaryDirectory(prefix="konturai-ocr-") as directory:
        with NamedTemporaryFile(dir=directory, suffix=".pdf", delete=False) as source:
            source.write(content)
        return {
            page: recognize_image(run_tool(
                ["pdftoppm", "-f", str(page), "-l", str(page), "-scale-to", "2400", "-png", "-singlefile", source.name]
            ))
            for page in pages
        }
