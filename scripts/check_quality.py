"""Run the charter's 30 source-grounded checks against an empty KonturAI instance."""

import argparse
import json
import re
import sys
from http.client import HTTPResponse
from urllib.request import Request, urlopen
from uuid import uuid4

CORPUS = {
    "Пропускной режим": (
        ("Временный пропуск действует 8 часов.", "Сколько действует временный пропуск?", r"\b8\b|восемь"),
        ("Заявку на пропуск подают в бюро доступа.", "Куда подают заявку на пропуск?", r"бюро доступа"),
        ("Посетителя встречают у входа номер 3.", "У какого входа встречают посетителя?", r"\b3\b|треть"),
        ("Журнал посещений хранится 90 дней.", "Сколько хранят журнал посещений?", r"\b90\b|девяносто"),
        ("Пропуск возвращают охраннику.", "Кому возвращают пропуск?", r"охранник"),
        ("Бюро доступа открывается в 09:15.", "Когда открывается бюро доступа?", r"0?9[:.]15"),
    ),
    "Обслуживание М14": (
        ("Фильтр установки М14 меняют каждые 120 часов.", "Как часто меняют фильтр М14?", r"\b120\b|сто двадцать"),
        ("Рабочее давление М14 равно 6 бар.", "Какое рабочее давление М14?", r"\b6\b|шесть"),
        ("Перед запуском М14 проверяют заземление.", "Что проверяют перед запуском М14?", r"заземлен"),
        ("Запасной фильтр М14 хранится в шкафу Б.", "Где лежит запасной фильтр М14?", r"шкаф.{0,8}\bБ\b"),
        ("Узел М14 смазывают составом Литол-24.", "Чем смазывают узел М14?", r"литол[-– ]24"),
        ("Допустимая температура М14 составляет 65 °C.", "Какая допустимая температура М14?", r"\b65\b|шестьдесят пять"),
    ),
    "Отгрузка": (
        ("На отгрузочном участке коробку маркируют зелёной этикеткой.", "Какого цвета этикетка на отгрузочной коробке?", r"зел[ёе]н"),
        ("Максимальная масса отгрузочной коробки — 18 кг.", "Какова максимальная масса отгрузочной коробки?", r"\b18\b|восемнадцать"),
        ("Отгрузочная машина заезжает через ворота номер 7.", "Через какие ворота заезжает отгрузочная машина?", r"\b7\b|седьм"),
        ("Отгрузочную накладную подписывает кладовщик.", "Кто подписывает отгрузочную накладную?", r"кладовщик"),
        ("Окно приёмки отгрузочных машин закрывается в 16:30.", "Когда закрывается окно приёмки отгрузочных машин?", r"16[:.]30"),
        ("Повреждённую отгрузочную тару ставят на стеллаж Р.", "Куда ставят повреждённую отгрузочную тару?", r"стеллаж.{0,8}\bР\b"),
    ),
    "Лаборатория": (
        ("Контрольную пробу лаборатория хранит 14 суток.", "Сколько хранится контрольная лабораторная проба?", r"\b14\b|четырнадцать"),
        ("Референсные образцы лаборатории лежат в морозильнике Л2.", "Где лежат референсные образцы лаборатории?", r"Л[ -]?2"),
        ("Для анализа требуется 25 миллилитров образца.", "Какой объём образца нужен для анализа?", r"\b25\b|двадцать пять"),
        ("Контроль весов выполняют гирей массой 100 граммов.", "Какой гирей проверяют лабораторные весы?", r"\b100\b|сто"),
        ("Протокол анализа утверждает заведующий лабораторией.", "Кто утверждает протокол анализа?", r"заведующ"),
        ("Лабораторную пробу перевозят при температуре 4 °C.", "При какой температуре перевозят лабораторную пробу?", r"\b4\b|четыр"),
    ),
    "Резервное копирование": (
        ("Резервная копия создаётся в 02:40.", "Во сколько создаётся резервная копия?", r"0?2[:.]40"),
        ("Полную резервную копию создают по субботам.", "В какой день создают полную резервную копию?", r"суббот"),
        ("Резервные копии проверяют раз в 30 дней.", "Как часто проверяют резервные копии?", r"\b30\b|тридцать"),
        ("Резервные копии хранятся на томе Архив-5.", "На каком томе хранятся резервные копии?", r"архив[-– ]5"),
        ("Восстановление из резервной копии согласует дежурный администратор.", "Кто согласует восстановление из резервной копии?", r"дежурн.{0,8}администратор"),
        ("Хранят 12 версий резервной копии.", "Сколько версий резервной копии хранят?", r"\b12\b|двенадцать"),
    ),
}

NEGATIVE = [
    "Какова стоимость замены фильтра М14 в рублях?",
    "Как зовут заведующего лабораторией?",
    "Какой производитель поставляет зелёные этикетки?",
]


def connect(base: str, path: str, method: str = "GET", body: bytes | None = None, content_type: str = "") -> HTTPResponse:
    return urlopen(Request(base + path, body, {"Content-Type": content_type} if content_type else {}, method=method), timeout=600)


def read(base: str, path: str, method: str = "GET", data: dict | None = None):
    with connect(base, path, method, json.dumps(data).encode() if data is not None else None, "application/json") as response:
        return json.load(response) if response.status != 204 else None


def upload(base: str, name: str, contents: str) -> str:
    boundary = uuid4().hex
    part = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
    body = f"{part}Content-Type: text/plain\r\n\r\n{contents}\r\n--{boundary}--\r\n".encode()
    with connect(base, "/api/documents", "POST", body, f"multipart/form-data; boundary={boundary}") as response:
        return json.load(response)["id"]


def ask(base: str, question: str) -> dict:
    conversation = read(base, "/api/conversations", "POST")
    path = f"/api/conversations/{conversation['id']}"
    try:
        with connect(base, path + "/messages", "POST", json.dumps({"text": question}).encode(), "application/json") as response:
            for line in response:
                event = json.loads(line)
                if event["type"] == "error":
                    raise RuntimeError(event["text"])
                if event["type"] == "result":
                    return event["messages"][1]
        raise RuntimeError("Поток завершился без результата")
    finally:
        read(base, path, "DELETE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--revision", help="SHA проверяемой сборки для записи вместе с дайджестами моделей")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    if args.revision:
        models = read(base, "/api/model-versions")
        if any(models[role]["status"] != "ready" for role in ("chat", "embedding")):
            parser.error("Для фиксированного прогона Ollama должна видеть обе модели нужной версии.")
        print(json.dumps({"revision": args.revision, "models": models}, ensure_ascii=False), flush=True)
    if read(base, "/api/documents") or read(base, "/api/memory"):
        parser.error("Для оценки используйте отдельный экземпляр с пустой библиотекой и памятью.")

    uploaded = []
    try:
        passed = 0
        for index, (_, tests) in enumerate(CORPUS.items(), 1):
            uploaded.append(upload(base, f"quality-{index}.txt", "\n".join(fact for fact, _, _ in tests)))

        for index, tests in enumerate(CORPUS.values()):
            for fact, question, expected in tests:
                answer = ask(base, question)
                matched = any(
                    source["document_id"] == uploaded[index] and fact in source["text"]
                    for source in answer["sources"]
                )
                correct = bool(re.search(expected, answer["text"], re.IGNORECASE)) and matched
                passed += correct
                print(f"{'PASS' if correct else 'FAIL'} {question} → {answer['text']}", flush=True)

        negatives = 0
        for question in NEGATIVE:
            answer = ask(base, question)
            correct = not answer["sources"] and "недостаточно сведений" in answer["text"]
            negatives += correct
            print(f"{'PASS' if correct else 'FAIL'} {question} → {answer['text']}", flush=True)

        print(f"Ответы с подтверждением: {passed}/30. Отказы на вопросы без ответа: {negatives}/3.")
        return 0 if passed >= 24 and negatives == 3 else 1
    finally:
        for document in uploaded:
            read(base, f"/api/documents/{document}", "DELETE")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print(f"Оценка прервана: {error}", file=sys.stderr)
        raise SystemExit(2) from None
