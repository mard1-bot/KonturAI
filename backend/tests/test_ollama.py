import json

import httpx2
import pytest

from konturai.assistant import ModelError, Ollama


@pytest.mark.parametrize("answer_size", [20, 4001])
def test_chat_schema_works_with_ollama_repetition_limit(monkeypatch, answer_size):
    client_class = httpx2.Client

    def chat(request):
        assert request.url.path == "/api/chat"
        schema = json.loads(request.content)["format"]
        assert schema["required"] == ["answer", "citations"]
        assert "maxLength" not in schema["properties"]["answer"]
        assert schema["$defs"]["Citation"]["properties"]["quote"]["minLength"] == 12
        assert schema["$defs"]["Citation"]["properties"]["quote"]["maxLength"] == 650

        payload = json.dumps({
            "answer": "я" * answer_size,
            "citations": [{"source": 1, "quote": "Текст из подтверждающего фрагмента."}],
        }, ensure_ascii=False)
        event = json.dumps({"message": {"content": payload}, "done": True, "prompt_eval_count": 180}, ensure_ascii=False)
        return httpx2.Response(200, text=event + "\n")

    monkeypatch.setattr(httpx2, "Client", lambda **kwargs: client_class(
        transport=httpx2.MockTransport(chat), **kwargs,
    ))
    answer = Ollama().generate("Контрольный вопрос")
    next(answer)
    if answer_size > 4000:
        with pytest.raises(ModelError):
            next(answer)
    else:
        with pytest.raises(StopIteration) as completed:
            next(answer)
        assert completed.value.value.answer == "я" * answer_size


def test_retries_when_ollama_cannot_reserve_the_answer_tokens(monkeypatch):
    from konturai.assistant import INPUT_TOKENS, generate_within_context, verified_sources

    client_class = httpx2.Client
    prompts = []

    def chat(request):
        body = json.loads(request.content)
        assert body["truncate"] is False
        assert body["shift"] is False
        prompts.append(json.loads(body["messages"][-1]["content"]))
        if len(prompts) == 2:
            return httpx2.Response(400, json={"error": "the input length exceeds the context length"})
        event = {
            "message": {"content": json.dumps({"answer": "Срок — два дня.", "citations": [
                {"source": 3, "quote": "Третий источник подтверждает срок."},
            ]})},
            "done": True, "prompt_eval_count": INPUT_TOKENS + 1 if len(prompts) == 1 else INPUT_TOKENS,
        }
        return httpx2.Response(200, text=json.dumps(event) + "\n")

    monkeypatch.setattr(httpx2, "Client", lambda **kwargs: client_class(transport=httpx2.MockTransport(chat), **kwargs))
    sources = [{"text": f"Источник {index}. Третий источник подтверждает срок."} for index in range(4)]
    stream = generate_within_context(Ollama(), "Вопрос", [{"role": "user", "text": "История"}], ["Память"], sources)
    with pytest.raises(StopIteration) as finished:
        while True:
            next(stream)
    answer, supplied = finished.value.value
    assert [len(request["текущие источники"]) for request in prompts] == [4, 4, 2]
    assert prompts[0]["история"] and prompts[0]["память"]
    assert prompts[1]["история"] == prompts[1]["память"] == []
    assert supplied == sources[:2]
    assert not verified_sources(answer, supplied)


def test_model_versions_record_local_digest_and_enforce_pin(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from konturai.main import create_app

    client_class = httpx2.Client
    chat_digest = "a" * 64
    embedding_digest = "b" * 64
    monkeypatch.setenv("KONTURAI_CHAT_MODEL_DIGEST", "sha256:" + "c" * 64)
    monkeypatch.setenv("KONTURAI_EMBED_MODEL_DIGEST", embedding_digest)

    def catalog(request):
        if request.url.path == "/api/version":
            return httpx2.Response(200, json={"version": "0.13.5"})
        assert request.url.path == "/api/tags"
        return httpx2.Response(200, json={"models": [
            {"name": "qwen3:4b-q4_K_M", "digest": chat_digest},
            {"name": "bge-m3:latest", "digest": embedding_digest},
        ]})

    monkeypatch.setattr(httpx2, "Client", lambda **kwargs: client_class(transport=httpx2.MockTransport(catalog), **kwargs))
    engine = Ollama()
    with TestClient(create_app(tmp_path, runtime=engine), base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        versions = client.get("/api/model-versions").raise_for_status().json()
    assert versions["ollama"] == "0.13.5"
    assert versions["chat"]["digest"] == chat_digest
    assert versions["chat"]["status"] == "mismatch"
    assert versions["embedding"]["status"] == "ready"
    assert engine.embedding_key().endswith(embedding_digest)
    with pytest.raises(ModelError, match="отличается от зафиксированной"):
        next(engine.generate("Вопрос"))
