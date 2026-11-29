"""Voice (Gradium) proxy: off without a key, never leaks the key or the upstream error, parses the transcript."""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from fraudster import app as app_module
from fraudster import voice
from fraudster.config import settings

CSRF = {"X-Fraudster-Request": "1"}
BASE = "https://api.gradium.ai/api"


@pytest.fixture
def client(monkeypatch):
    s = settings()
    monkeypatch.setattr(s, "app_password", "")
    monkeypatch.setattr(s, "gradium_api_key", "test-key")
    monkeypatch.setattr(s, "gradium_base", BASE)
    return TestClient(app_module.app)


def test_voice_is_off_without_a_key(client, monkeypatch):
    monkeypatch.setattr(settings(), "gradium_api_key", "")
    assert client.get("/api/voice/status").json() == {"enabled": False}
    assert client.post("/api/voice/speak", headers=CSRF, json={"text": "hello"}).status_code == 503
    assert client.post("/api/voice/transcribe", headers=CSRF, content=b"RIFF").status_code == 503


def test_voice_posts_need_the_csrf_header(client):
    assert client.post("/api/voice/speak", json={"text": "hello"}).status_code == 403


@respx.mock
def test_transcribe_joins_the_text_messages(client):
    route = respx.post(f"{BASE}/speech/asr").mock(return_value=httpx.Response(200, text=(
        '{"type": "text", "text": "Is this normal", "start_s": 0.5}\n'
        '{"type": "end_text", "stop_s": 1.2}\n\n'
        '{"type": "text", "text": "for their job?", "start_s": 1.3}\n')))
    r = client.post("/api/voice/transcribe", headers={**CSRF, "Content-Type": "audio/wav"}, content=b"RIFFxxxx")
    assert r.status_code == 200 and r.json() == {"text": "Is this normal for their job?"}
    sent = route.calls.last.request
    assert sent.headers["x-api-key"] == "test-key" and sent.content == b"RIFFxxxx"
    assert '"language"' in sent.url.params["json_config"]


@respx.mock
def test_speak_returns_audio_and_hides_upstream_errors(client):
    route = respx.post(f"{BASE}/speech/tts").mock(return_value=httpx.Response(200, content=b"RIFFwav"))
    r = client.post("/api/voice/speak", headers=CSRF, json={"text": "The money went to a payee tied to them."})
    assert r.status_code == 200 and r.content == b"RIFFwav" and r.headers["content-type"] == "audio/wav"
    assert b'"only_audio":true' in route.calls.last.request.content.replace(b" ", b"")
    route.mock(return_value=httpx.Response(500, text="error from server 1008: API key test-key is revoked"))
    r = client.post("/api/voice/speak", headers=CSRF, json={"text": "hello"})
    assert r.status_code == 502 and "test-key" not in r.text and "revoked" not in r.text


def test_transcribe_rejects_empty_and_oversized_audio(client):
    assert client.post("/api/voice/transcribe", headers=CSRF, content=b"").status_code == 400
    big = b"0" * (voice.MAX_AUDIO_BYTES + 1)
    assert client.post("/api/voice/transcribe", headers=CSRF, content=big).status_code == 413


def test_long_answers_are_cut_at_a_sentence():
    text = "First sentence. " * 200
    out = voice.shorten(text)
    assert len(out) <= voice.MAX_SPEAK_CHARS and out.endswith(".")
    assert voice.shorten("short  text") == "short text"


def test_transcript_raises_on_an_error_message():
    with pytest.raises(ValueError):
        voice.transcript('{"type": "error", "message": "bad audio"}')
