import json
import sys
from dataclasses import asdict

from .extraction import MAX_UPLOAD_BYTES, DocumentError, extract


def main() -> None:
    if sys.platform == "linux":
        import resource

        memory = 768 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (90, 95))

    try:
        content = sys.stdin.buffer.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise DocumentError("Размер файла не должен превышать 20 МБ.", status=413)
        sections, skipped = extract(content, sys.argv[1])
        result = {"sections": [asdict(section) for section in sections], "skipped": skipped}
    except DocumentError as error:
        result = {"error": str(error), "status": error.status}
    except MemoryError:
        result = {"error": "Документ превысил лимит памяти обработки.", "status": 422}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
