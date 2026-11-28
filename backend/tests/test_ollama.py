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
        event = json.dumps({"message": {"content": payload}, "done": True}, ensure_ascii=False)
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
