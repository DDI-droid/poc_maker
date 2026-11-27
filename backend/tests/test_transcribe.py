"""Voice input: the chat composer records speech, POST /api/transcribe turns it into text through the `transcribe`
role's model (OpenAI-compatible /audio/transcriptions). Without that role the server says voice input is unavailable."""

from email.parser import BytesParser
from email.policy import default as email_policy

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from pocmaker import config, llm as llm_mod
from pocmaker.config import ModelConfig
from pocmaker.llm import LLM, LLMError, TranscriptionUnavailable
from tests.test_core import FakeLLM

KEY = "sk-test-transcribe-key-0123456789"
AUDIO = b"\x1aE\xdf\xa3fake-webm-opus-bytes"
PROVIDERS = {"p": {"base_url": "http://model.test/v1", "api_key_env": "TRANSCRIBE_TEST_KEY", "timeout_s": 77}}
CHAT_ROLE = {"orchestrator": {"provider": "p", "model": "chat-model"}}
WITH_TRANSCRIBE = {**CHAT_ROLE, "transcribe": {"provider": "p", "model": "gpt-4o-transcribe"}}
REAL_ASYNC_CLIENT = httpx.AsyncClient


def _config(roles=WITH_TRANSCRIBE) -> ModelConfig:
    return ModelConfig.model_validate({"providers": PROVIDERS, "roles": roles, "default_role": "orchestrator"})


def _provider(monkeypatch, reply=None):
    """Route the clients LLM._client builds to a fake provider; returns the list of requests it received."""
    seen: list[httpx.Request] = []
    monkeypatch.setenv("TRANSCRIBE_TEST_KEY", KEY)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        if reply:
            return reply(request)
        return httpx.Response(200, json={"text": "  Add a vendor filter, aur CSV export bhi.  ",
                                         "usage": {"input_tokens": 12, "output_tokens": 9}})

    def mocked(**kw):
        return REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", mocked)
    return seen


def _form(request: httpx.Request) -> dict[str, tuple[str | None, str, bytes]]:
    """multipart/form-data fields as {name: (filename, content type, bytes)}."""
    head = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    msg = BytesParser(policy=email_policy).parsebytes(head + request.content)
    assert msg.is_multipart()
    return {p.get_param("name", header="content-disposition"): (p.get_filename(), p.get_content_type(),
                                                                p.get_payload(decode=True)) for p in msg.iter_parts()}


# ---------- LLM.transcribe ----------

async def test_transcribe_posts_the_audio_and_the_role_model_with_the_provider_client(monkeypatch):
    seen = _provider(monkeypatch)
    client = LLM(_config())
    assert client.can_transcribe()
    text = await client.transcribe(AUDIO, "speech.webm", "audio/webm;codecs=opus")
    await client.aclose()
    assert text == "Add a vendor filter, aur CSV export bhi."
    [req] = seen
    assert req.method == "POST" and str(req.url) == "http://model.test/v1/audio/transcriptions"
    assert req.headers["authorization"] == f"Bearer {KEY}"  # same key header as chat
    assert req.extensions["timeout"]["read"] == 77  # the provider's timeout
    form = _form(req)
    assert form["model"][2] == b"gpt-4o-transcribe"  # the transcribe role's model, not the chat default
    assert form["file"] == ("speech.webm", "audio/webm", AUDIO)
    assert b"Hindi and English" in form["prompt"][2]
    assert "language" not in form  # auto-detect by default (mixed Hindi/English speech)


async def test_language_setting_and_a_file_name_without_extension(monkeypatch):
    seen = _provider(monkeypatch)
    monkeypatch.setenv("POCMAKER_TRANSCRIBE_LANGUAGE", "hi")
    config.get_settings.cache_clear()
    client = LLM(_config())
    await client.transcribe(AUDIO, "blob", "audio/mp4")
    await client.aclose()
    form = _form(seen[0])
    assert form["language"][2] == b"hi"
    assert form["file"][:2] == ("blob.mp4", "audio/mp4")  # the endpoint picks the decoder from the extension


async def test_provider_errors_are_short_and_never_echo_the_key(monkeypatch):
    _provider(monkeypatch, reply=lambda r: httpx.Response(401, json={"error": {"message": f"Incorrect API key {KEY}"}}))
    client = LLM(_config())
    with pytest.raises(LLMError) as e:
        await client.transcribe(AUDIO, "speech.webm", "audio/webm")
    await client.aclose()
    assert "HTTP 401" in str(e.value) and KEY not in str(e.value) and "Incorrect" not in str(e.value)

    _provider(monkeypatch, reply=lambda r: httpx.Response(200, json={"oops": True}))
    client = LLM(_config())
    with pytest.raises(LLMError, match="unreadable"):
        await client.transcribe(AUDIO, "speech.webm", "audio/webm")
    await client.aclose()


async def test_without_a_transcribe_role_transcription_is_unavailable(monkeypatch):
    seen = _provider(monkeypatch)
    client = LLM(_config(CHAT_ROLE))
    assert not client.can_transcribe()
    assert client.config.role("transcribe").model == "chat-model"  # role() would fall back to chat: never used here
    with pytest.raises(TranscriptionUnavailable):
        await client.transcribe(AUDIO, "speech.webm", "audio/webm")
    assert seen == []
    bad = LLM(_config({**CHAT_ROLE, "transcribe": {"provider": "nowhere", "model": "x"}}))
    assert not bad.can_transcribe()  # a role naming an unknown provider is unavailable, not a crash


def test_models_files_with_and_without_the_transcribe_role_load(tmp_path, monkeypatch):
    shipped = yaml.safe_load((config.BACKEND_DIR / "models.yaml").read_text(encoding="utf-8"))
    transcribe = shipped["roles"]["transcribe"]
    assert (transcribe["provider"], transcribe["model"]) == ("openai", "gpt-4o-transcribe")
    old = dict(shipped, roles={k: v for k, v in shipped["roles"].items() if k != "transcribe"})
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(old), encoding="utf-8")
    monkeypatch.setenv("POCMAKER_MODELS_FILE", str(path))
    config.get_settings.cache_clear()
    config.get_models.cache_clear()
    try:
        assert not LLM().can_transcribe()
        assert LLM().config.role("coder").model == shipped["roles"]["coder"]["model"]
    finally:
        config.get_models.cache_clear()


# ---------- POST /api/transcribe ----------

class FakeTranscriber(FakeLLM):
    def __init__(self, text="Add a vendor filter"):
        super().__init__()
        self.text, self.calls = text, []

    def can_transcribe(self):
        return True

    async def transcribe(self, audio, filename, mime):
        self.calls.append((audio, filename, mime))
        return self.text


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as c:
        api.state["orch"].run = lambda pid, step: None
        yield c, api
    config.get_settings.cache_clear()


def _post(c, data=AUDIO, name="speech.webm", mime="audio/webm", **kw):
    return c.post("/api/transcribe", files={"file": (name, data, mime)}, **kw)


def test_endpoint_returns_the_text_and_health_reports_it(client):
    c, api = client
    fake = api.state["llm"] = FakeTranscriber()
    r = _post(c)
    assert r.status_code == 200 and r.json() == {"text": "Add a vendor filter"}
    assert fake.calls == [(AUDIO, "speech.webm", "audio/webm")]
    assert c.get("/api/health").json()["transcription"] is True
    assert _post(c, data=b"").status_code == 400
    assert c.post("/api/transcribe").status_code == 422  # no file field


def test_endpoint_is_501_without_a_transcribe_role(client, monkeypatch):
    c, api = client
    seen = _provider(monkeypatch)
    api.state["llm"] = LLM(_config(CHAT_ROLE))
    r = _post(c)
    assert r.status_code == 501 and "transcribe" in r.json()["detail"]
    assert c.get("/api/health").json()["transcription"] is False
    assert not [q for q in seen if q.url.path.endswith("/audio/transcriptions")]


def test_endpoint_is_413_over_25_mb(client):
    c, api = client
    fake = api.state["llm"] = FakeTranscriber()
    assert api.TRANSCRIBE_MAX_BYTES == 25 * 1024 * 1024
    r = _post(c, data=b"\0" * (api.TRANSCRIBE_MAX_BYTES + 1))
    assert r.status_code == 413 and "25 MB" in r.json()["detail"]
    assert fake.calls == []


def test_provider_failure_is_502_without_the_key(client, monkeypatch):
    c, api = client
    _provider(monkeypatch, reply=lambda r: httpx.Response(500, text=f"upstream broke near {KEY}"))
    api.state["llm"] = LLM(_config())
    r = _post(c)
    assert r.status_code == 502 and "HTTP 500" in r.json()["detail"] and KEY not in r.text


def test_agents_cannot_transcribe(tmp_path, monkeypatch):
    monkeypatch.setenv("POCMAKER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("POCMAKER_AUTH_REQUIRED", "true")
    config.get_settings.cache_clear()
    from pocmaker import api

    with TestClient(api.app) as person:
        fake = api.state["llm"] = FakeTranscriber()
        assert _post(person).status_code == 401  # logged out
        r = person.post("/api/auth/register", json={"email": "a@dpa.test", "name": "A", "password": "correct horse 1"})
        assert r.status_code == 200
        assert _post(person).status_code == 200
        token = person.post("/api/me/agents", json={"name": "bot"}).json()["token"]
        bot = TestClient(api.app, headers={"Authorization": f"Bearer {token}"})
        assert _post(bot).status_code == 403
        assert len(fake.calls) == 1
    config.get_settings.cache_clear()
