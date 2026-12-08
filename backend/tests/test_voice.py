"""Voice: a mocked provider turns recordings into text and text into speech; recordings are
checked, never kept unless asked for, and keys never leak; real providers are called the
OpenAI-compatible way."""

from __future__ import annotations

import io
import json
import wave
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import login, make_user
from tests.test_knowledge import new_chat
from vero.models import VoiceClip
from vero.voice import FakeSTT, FakeTTS, OpenAISTT, OpenAITTS, Voice, VoiceError, build_voice


def _wav(seconds: float = 0.5, rate: int = 16_000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return out.getvalue()


@pytest.fixture
def voice(app: FastAPI) -> Voice:
    v = Voice(FakeSTT(), FakeTTS(), "server")
    app.state.voice = v
    return v


def _say(c: TestClient, data: bytes, ctype: str = "audio/wav", **params: str) -> Any:
    return c.post(
        "/api/voice/transcribe", content=data, headers={"content-type": ctype}, params=params
    )


# -- transcript ---------------------------------------------------------------------------------
def test_recording_becomes_text_and_is_not_kept(
    app: FastAPI, owner: TestClient, voice: Voice
) -> None:
    status = owner.get("/api/voice").json()
    assert (
        status["stt"] is True and status["tts"] == "server" and status["keep_recordings"] is False
    )
    cid = new_chat(owner)
    r = _say(owner, _wav(), conversation_id=cid)
    assert r.status_code == 200, r.text
    assert r.json() == {"text": FakeSTT.TEXT, "kept": False}
    assert voice.stt.calls[-1][1] == "wav"  # type: ignore[union-attr]
    with app.state.db.session() as db:
        assert db.scalars(select(VoiceClip)).all() == []
    # Nothing written to the data folder either.
    assert not [p for p in app.state.settings.data_dir.rglob("*") if p.suffix in (".wav", ".webm")]


def test_recordings_are_kept_only_when_the_user_asks(
    app: FastAPI, owner: TestClient, voice: Voice
) -> None:
    owner.put("/api/settings/voice.keep_recordings", json={"value": True})
    cid = new_chat(owner)
    audio = _wav()
    r = _say(owner, audio, conversation_id=cid)
    assert r.json()["kept"] is True
    # Live (partial) transcripts of the same recording are never kept.
    assert _say(owner, audio, conversation_id=cid, partial="true").json()["kept"] is False
    with app.state.db.session() as db:
        clip = db.scalars(select(VoiceClip)).one()
        assert (
            clip.data == audio and clip.conversation_id == cid and clip.transcript == FakeSTT.TEXT
        )
    # Deleted with the chat.
    owner.delete(f"/api/chats/{cid}")
    with app.state.db.session() as db:
        assert db.scalars(select(VoiceClip)).all() == []


def test_bad_recordings_are_refused(owner: TestClient, voice: Voice, app: FastAPI) -> None:
    cases = [
        (b"MZ\x90\x00" + b"\x00" * 100, "audio/wav"),  # a program
        (b"<html><script>alert(1)</script>", "audio/webm"),
        (_wav(), "audio/webm"),  # a WAV that says it's WebM
        (_wav(), "text/plain"),
        (b"", "audio/wav"),
        (_wav()[:30], "audio/wav"),  # damaged
        (_wav(seconds=130, rate=8000), "audio/wav"),  # longer than 120 s
    ]
    for data, ctype in cases:
        r = _say(owner, data, ctype)
        assert r.status_code == 400, (ctype, r.text)
    big = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 10_000_100
    assert _say(owner, big).status_code == 413
    assert voice.stt.calls == []  # type: ignore[union-attr]  # nothing reached the provider


def test_voice_needs_a_session_and_csrf(client: TestClient, app: FastAPI, voice: Voice) -> None:
    assert client.get("/api/voice").status_code == 401
    assert _say(client, _wav()).status_code in (401, 403)
    make_user(app, "eve")
    eve = login(app, "eve")
    raw = TestClient(app)
    raw.cookies.update(eve.cookies)
    r = raw.post("/api/voice/transcribe", content=_wav(), headers={"content-type": "audio/wav"})
    assert r.status_code == 403  # no CSRF token: refused before any audio is read


def test_off_unless_configured(app: FastAPI, owner: TestClient) -> None:
    settings = app.state.settings
    app.state.voice = build_voice(settings)
    status = owner.get("/api/voice").json()
    assert status["stt"] is False and status["tts"] == "browser"
    assert _say(owner, _wav()).status_code == 404
    assert owner.post("/api/voice/speak", json={"text": "hi"}).status_code == 404
    # The test providers can't be switched on without the test switch.
    fake = settings.model_copy(
        update={"voice_stt": "fake", "voice_tts": "fake", "enable_fake_provider": False}
    )
    v = build_voice(fake)
    assert v.stt is None and v.tts is None and v.tts_mode == "off"


# -- speech ----------------------------------------------------------------------------------
def test_speech_streams_audio(owner: TestClient, voice: Voice) -> None:
    r = owner.post("/api/voice/speak", json={"text": "First sentence. \x07Second one."})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF" and len(r.content) > 16_384  # several streamed pieces
    assert voice.tts.calls == ["First sentence.  Second one."]  # type: ignore[union-attr]
    assert owner.post("/api/voice/speak", json={"text": "x" * 4001}).status_code == 422
    assert owner.post("/api/voice/speak", json={"text": "\x00\x01"}).status_code == 400


def test_a_failing_speech_service_is_an_error_not_a_silent_stream(
    owner: TestClient, app: FastAPI
) -> None:
    class Broken(FakeTTS):
        async def speak(self, text: str):  # type: ignore[no-untyped-def,override]
            raise VoiceError("Speech service error (500)")
            yield b""

    app.state.voice = Voice(None, Broken(), "server")
    r = owner.post("/api/voice/speak", json={"text": "hello"})
    assert r.status_code == 502 and "500" in r.json()["detail"]


# -- the real providers, against a mock server --------------------------------------------------
async def test_openai_compatible_requests_and_no_key_in_errors() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": " hi there "})
        if json.loads(req.content)["input"] == "fail":
            return httpx.Response(401, text="bad key sk-secret-123")
        return httpx.Response(200, content=b"ID3mp3data")

    t = httpx.MockTransport(handler)
    stt = OpenAISTT("http://stt.local/v1/", "whisper-1", "sk-secret-123", transport=t)
    assert await stt.transcribe(b"RIFF", "wav", "en") == "hi there"
    req = seen[-1]
    assert str(req.url) == "http://stt.local/v1/audio/transcriptions"
    assert req.headers["authorization"] == "Bearer sk-secret-123"
    body = req.content
    assert b'name="model"' in body and b"whisper-1" in body and b'filename="speech.wav"' in body
    assert b'name="language"' in body

    tts = OpenAITTS("http://tts.local/v1", "kokoro", "af_bella", None, transport=t)
    audio = b"".join([c async for c in tts.speak("hello")])
    assert audio == b"ID3mp3data" and "authorization" not in seen[-1].headers
    assert json.loads(seen[-1].content) == {
        "model": "kokoro",
        "voice": "af_bella",
        "input": "hello",
        "response_format": "mp3",
    }
    with pytest.raises(VoiceError) as err:
        _ = [c async for c in tts.speak("fail")]
    assert "sk-secret" not in str(err.value) and "401" in str(err.value)

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused to http://user:sk-secret-123@x")

    stt_down = OpenAISTT(
        "http://stt.local/v1", "m", "sk-secret-123", transport=httpx.MockTransport(down)
    )
    with pytest.raises(VoiceError) as err:
        await stt_down.transcribe(b"RIFF", "wav", None)
    assert "sk-secret" not in str(err.value)
