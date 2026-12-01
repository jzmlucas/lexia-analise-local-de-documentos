"""Testa a integração com o Ollama usando um servidor HTTP falso (sem modelo real)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import llm
from app.ingestion import Chunk
from app.schemas import Extraction

ITEM = {
    "categoria": "alegacao", "titulo": "T" * 400, "descricao": "d", "data": None,
    "atores": None, "importancia": "alta", "natureza": "alegado",
    "fonte_id": "D001-TXT-T01", "citacao_literal": "texto do documento", "ressalva": None,
}


class FakeOllama:
    def __init__(self, handler):
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                status, payload = handler(body, len(outer.requests))
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake(monkeypatch):
    servers = []

    def make(handler):
        s = FakeOllama(handler)
        servers.append(s)
        monkeypatch.setattr(llm, "OLLAMA_URL", s.url)
        return s

    yield make
    for s in servers:
        s.close()


CHUNK = Chunk("D001-TXT-T01", "D001", "a.txt", "trecho 1", "texto do documento " * 200)


def ok(content, **extra):
    return 200, {"message": {"content": content}, "done_reason": "stop", **extra}


def test_request_disables_thinking_and_inlines_schema(fake):
    s = fake(lambda body, n: ok(json.dumps({"itens": [ITEM], "lacunas": None})))
    result = llm.extract_chunk("m", CHUNK)
    body = s.requests[0]
    assert body["think"] is False
    assert "$defs" not in json.dumps(body["format"]) and "$ref" not in json.dumps(body["format"])
    assert "maxLength" not in json.dumps(body["format"])
    # null e textos acima do limite são normalizados em vez de derrubar a leitura
    assert result.itens[0].data == "" and result.itens[0].atores == [] and len(result.itens[0].titulo) == 240
    assert result.lacunas == []


def test_thinking_model_empty_content_gets_clear_error(fake):
    fake(lambda body, n: ok(""))
    with pytest.raises(ValueError, match="incompatível"):
        llm.extract_chunk("m", CHUNK)


def test_json_in_code_fence_is_accepted(fake):
    fake(lambda body, n: ok("```json\n" + json.dumps({"itens": [ITEM]}) + "\n```"))
    assert len(llm.extract_chunk("m", CHUNK).itens) == 1


def test_retry_after_bad_json(fake):
    s = fake(lambda body, n: ok("{quebrado") if n == 1 else ok(json.dumps({"itens": []})))
    assert llm.extract_chunk("m", CHUNK) == Extraction()
    assert len(s.requests) == 2


def test_truncated_output_splits_chunk(fake):
    def handler(body, n):
        if n == 1:
            return 200, {"message": {"content": '{"itens": [{"cat'}, "done_reason": "length"}
        return ok(json.dumps({"itens": [ITEM]}))
    s = fake(handler)
    result = llm.extract_chunk("m", CHUNK)
    assert len(s.requests) == 3 and len(result.itens) == 1  # dividiu em 2; item duplicado removido


def test_model_not_found_is_fatal_with_clear_message(fake):
    fake(lambda body, n: (404, {"error": "model 'm' not found"}))
    with pytest.raises(llm.LLMFatalError, match="ollama pull m"):
        llm.extract_chunk("m", CHUNK)


def test_ollama_down_is_fatal(monkeypatch):
    monkeypatch.setattr(llm, "OLLAMA_URL", "http://127.0.0.1:9")
    with pytest.raises(llm.LLMFatalError, match="conectar ao Ollama"):
        llm.extract_chunk("m", CHUNK)


def test_think_unsupported_retries_without_it(fake):
    def handler(body, n):
        if "think" in body:
            return 400, {"error": "\"m\" does not support thinking"}
        return ok(json.dumps({"itens": []}))
    s = fake(handler)
    llm.extract_chunk("m", CHUNK)
    assert "think" not in s.requests[-1]


def test_server_error_includes_ollama_message(fake):
    fake(lambda body, n: (500, {"error": "boom específico"}))
    with pytest.raises(llm.LLMError, match="boom específico"):
        llm.extract_chunk("m", CHUNK)


def test_gemini_primary_skips_ollama(monkeypatch):
    monkeypatch.setattr(llm, "PRIMARY_PROVIDER", "gemini")
    monkeypatch.setattr(llm, "_request_ollama", lambda *args: pytest.fail("Ollama não deve ser chamado"))
    monkeypatch.setattr(llm, "_cloud_request",
                        lambda system, user, schema, provider: (provider, schema))
    assert llm._request("gemini-2.5-flash", "sistema", "trecho", Extraction) == ("gemini", Extraction)


def test_gemini_primary_can_fallback_to_ollama(monkeypatch):
    monkeypatch.setattr(llm, "PRIMARY_PROVIDER", "gemini")
    monkeypatch.setenv("LEXIA_FALLBACK_PROVIDER", "ollama")
    monkeypatch.setattr(llm, "_cloud_request",
                        lambda *args: (_ for _ in ()).throw(llm.LLMError("Gemini indisponível")))
    monkeypatch.setattr(llm, "_request_ollama", lambda model, *args: model)
    assert llm._request("gemini-2.5-flash", "sistema", "trecho", Extraction) == llm.os.getenv("OLLAMA_MODEL", "qwen3.5:9b")


def test_gemini_rate_limit_has_clear_error(monkeypatch):
    class Response:
        status_code = 429
        headers = {"retry-after": "30"}
        text = "quota exceeded"
        def json(self): return {"error": "quota exceeded"}

    class Client:
        def post(self, *args, **kwargs): return Response()
        def __enter__(self): return self
        def __exit__(self, *args): return False

    monkeypatch.setattr(llm.httpx, "Client", lambda **kwargs: Client())
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("LEXIA_ALLOW_CLOUD", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    with pytest.raises(llm.LLMRateLimitError, match="HTTP 429.*30 segundos"):
        llm._cloud_request("system", "user", Extraction, "gemini")


def test_cloud_rate_limit_retries_after_provider_delay(monkeypatch):
    class Response:
        def __init__(self, status, payload, headers=None):
            self.status_code, self._payload = status, payload
            self.headers, self.text = headers or {}, json.dumps(payload)
        def json(self): return self._payload

    class Client:
        calls = 0
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def post(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return Response(429, {"error": "quota exceeded"}, {"retry-after": "7"})
            return Response(200, {"choices": [{"message": {"content": json.dumps({"itens": []})}}]})

    waits = []
    monkeypatch.setattr(llm.httpx, "Client", Client)
    monkeypatch.setattr(llm.time, "sleep", waits.append)
    monkeypatch.setenv("LEXIA_ALLOW_CLOUD", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    assert llm._cloud_request("system", "user", Extraction, "gemini") == Extraction()
    assert waits == [7]


def test_gemini_rate_limit_falls_back_to_ollama(monkeypatch):
    monkeypatch.setattr(llm, "PRIMARY_PROVIDER", "gemini")
    monkeypatch.setenv("LEXIA_FALLBACK_PROVIDER", "ollama")
    monkeypatch.setattr(llm, "_cloud_request", lambda *args: (_ for _ in ()).throw(llm.LLMRateLimitError("HTTP 429")))
    monkeypatch.setattr(llm, "_request_ollama", lambda model, *args: model)
    assert llm._request("gemini", "sistema", "trecho", Extraction) == llm.os.getenv("OLLAMA_MODEL", "qwen3.5:9b")



def test_cloud_invalid_structured_response_is_retried_with_correction(monkeypatch):
    class Response:
        status_code = 200
        headers = {}
        def __init__(self, content):
            self.content = content
        def json(self):
            return {"choices": [{"message": {"content": self.content}}]}

    class Client:
        calls = 0
        payloads = []
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def post(self, url, headers=None, json=None):
            Client.calls += 1
            self.payloads.append(json)
            if Client.calls == 1:
                return Response("{json quebrado")
            return Response('{"itens": [], "lacunas": []}')

    monkeypatch.setattr(llm.httpx, "Client", Client)
    monkeypatch.setenv("LEXIA_ALLOW_CLOUD", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    result = llm._cloud_request("system", "user", Extraction, "gemini")
    assert result == Extraction()
    assert Client.calls == 2
    assert len(Client.payloads[-1]["messages"]) == 4
