"""Measure API and model contention on an isolated KonturAI instance."""

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from math import ceil
from statistics import median
from time import monotonic
from urllib.parse import urlsplit

import httpx2


def request_once(client: httpx2.Client, question: str | None) -> tuple[str, float]:
    start = monotonic()
    path = None
    try:
        if question:
            conversation = client.post("/api/conversations")
            if conversation.status_code != 201:
                return str(conversation.status_code), monotonic() - start
            path = f'/api/conversations/{conversation.json()["id"]}'
            response = client.post(f"{path}/messages", json={"text": question})
            outcome = str(response.status_code)
            if response.is_success:
                events = [json.loads(line) for line in response.text.splitlines() if line]
                outcome = "result" if any(event["type"] == "result" for event in events) else "generation_error"
        else:
            response = client.get("/api/documents")
            outcome = str(response.status_code)
        return outcome, monotonic() - start
    except (httpx2.HTTPError, ValueError):
        return "request_error", monotonic() - start
    finally:
        if path:
            client.delete(path).raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--clients", type=int, choices=range(1, 9), default=4, metavar="1–8")
    parser.add_argument("--requests", type=int, choices=range(1, 41), default=20, metavar="1–40")
    parser.add_argument("--question", help="Вопрос по тестовому документу для проверки генерации и конкуренции")
    parser.add_argument("--auth", action="store_true", help="Запросить пароль серверного режима")
    args = parser.parse_args()
    target = urlsplit(args.url)
    if target.scheme not in {"http", "https"} or not target.hostname or target.username or target.password:
        parser.error("Укажите адрес своего тестового экземпляра.")
    if args.auth and target.scheme != "https":
        parser.error("Для запроса с паролем требуется HTTPS.")
    auth = ("konturai", getpass("Пароль КонтурAI: ")) if args.auth else None
    with httpx2.Client(base_url=args.url, trust_env=False, timeout=300, auth=auth) as client:
        if client.get("/api/health").raise_for_status().json() != {"status": "ok"}:
            parser.error("По этому адресу не удалось подтвердить доступность КонтурAI.")
        start = monotonic()
        with ThreadPoolExecutor(max_workers=args.clients) as pool:
            samples = list(pool.map(lambda _: request_once(client, args.question), range(args.requests)))
        elapsed = monotonic() - start
    durations = sorted(duration for _, duration in samples)
    outcomes = Counter(outcome for outcome, _ in samples)
    print(json.dumps({
        "clients": args.clients, "requests": args.requests, "outcomes": outcomes,
        "seconds": round(elapsed, 2), "requests_per_second": round(args.requests / elapsed, 2),
        "p50_ms": round(1000 * median(durations), 1), "p95_ms": round(1000 * durations[ceil(len(durations) * .95) - 1], 1),
    }, ensure_ascii=False, indent=2))
    expected = {"result", "429"} if args.question else {"200"}
    success = "result" if args.question else "200"
    return 0 if success in outcomes and set(outcomes) <= expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
