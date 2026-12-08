"""Voice: speech to text and text to speech behind a small provider interface.

Providers (chosen by the operator, see config.py):
  stt  openai  any OpenAI-compatible POST {url}/audio/transcriptions (OpenAI, Groq, or a
               local faster-whisper / Speaches server: nothing leaves the house)
       fake    tests only
  tts  openai  any POST {url}/audio/speech (OpenAI, Kokoro-FastAPI, Speaches/Piper)
       browser the web app speaks with on-device voices only (no server involved)
       fake    tests only

Audio is checked before it is sent anywhere: an allowed type, magic bytes that match, a size
and (for WAV) a length limit. It is held in memory only; it is kept afterwards only when the
user turned on "Keep voice recordings" (api/voice.py).
"""

from __future__ import annotations

import io
import math
import struct
import wave
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

import httpx

from vero.config import Settings
from vero.security.redact import redact

MAX_AUDIO_BYTES = 10_000_000
MAX_TTS_CHARS = 1_000
AUDIO_TYPES = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/x-m4a": "mp4",
    "audio/mpeg": "mp3",
}


class VoiceError(Exception):
    """Shown to the user; never contains a key or a provider's raw response."""


class AudioRejected(VoiceError):
    pass


def check_audio(data: bytes, media_type: str, max_seconds: int) -> str:
    """The audio's real format (by its bytes), or AudioRejected."""
    kind = AUDIO_TYPES.get(media_type.split(";")[0].strip().lower())
    if kind is None:
        raise AudioRejected("Unsupported audio type")
    if not data:
        raise AudioRejected("No audio")
    if len(data) > MAX_AUDIO_BYTES:
        raise AudioRejected("Recording too long")
    sniffed = (
        "wav" if data[:4] == b"RIFF" and data[8:12] == b"WAVE"
        else "webm" if data[:4] == b"\x1a\x45\xdf\xa3"
        else "ogg" if data[:4] == b"OggS"
        else "mp4" if data[4:8] == b"ftyp"
        else "mp3" if data[:3] == b"ID3" or (data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
        else None
    )  # fmt: skip
    if sniffed != kind:
        raise AudioRejected("The file is not the audio it claims to be")
    if kind == "wav":
        try:
            with wave.open(io.BytesIO(data)) as w:
                seconds = w.getnframes() / max(1, w.getframerate())
        except (wave.Error, EOFError, struct.error):
            raise AudioRejected("Damaged WAV file") from None
        if seconds > max_seconds:
            raise AudioRejected(f"Recording too long (max {max_seconds} seconds)")
    return kind


def speakable(text: str) -> str:
    """Control characters out, length capped."""
    clean = "".join(c if c.isprintable() or c in "\n " else " " for c in text).strip()
    return clean[:MAX_TTS_CHARS]


class SpeechToText(Protocol):
    async def transcribe(self, audio: bytes, kind: str, language: str | None) -> str: ...


class TextToSpeech(Protocol):
    media_type: str

    def speak(self, text: str) -> AsyncIterator[bytes]: ...


@dataclass
class OpenAISTT:
    url: str
    model: str
    api_key: str | None
    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = 60.0

    async def transcribe(self, audio: bytes, kind: str, language: str | None) -> str:
        headers = {"authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = {"model": self.model, "response_format": "json"}
        if language:
            data["language"] = language
        files = {"file": (f"speech.{kind}", audio, f"audio/{kind}")}
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=self.timeout, follow_redirects=False
            ) as c:
                r = await c.post(
                    f"{self.url.rstrip('/')}/audio/transcriptions",
                    headers=headers,
                    data=data,
                    files=files,
                )
        except httpx.HTTPError as exc:
            raise VoiceError(f"Speech service unreachable ({type(exc).__name__})") from None
        if r.status_code != 200:
            raise VoiceError(f"Speech service error ({r.status_code})")
        try:
            text = r.json().get("text", "")
        except ValueError:
            raise VoiceError("Speech service sent an unexpected answer") from None
        return str(text).strip()


@dataclass
class OpenAITTS:
    url: str
    model: str
    voice: str
    api_key: str | None
    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = 60.0
    media_type: str = "audio/mpeg"

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        body = {"model": self.model, "voice": self.voice, "input": text, "response_format": "mp3"}
        try:
            async with (
                httpx.AsyncClient(
                    transport=self.transport, timeout=self.timeout, follow_redirects=False
                ) as c,
                c.stream(
                    "POST", f"{self.url.rstrip('/')}/audio/speech", headers=headers, json=body
                ) as r,
            ):
                if r.status_code != 200:
                    raise VoiceError(f"Speech service error ({r.status_code})")
                async for chunk in r.aiter_bytes():
                    yield chunk
        except httpx.HTTPError as exc:
            raise VoiceError(f"Speech service unreachable ({type(exc).__name__})") from None


class FakeSTT:
    """Tests: a fixed sentence, so a test can tell what was "heard"."""

    TEXT = "Hello Vero, this is the test microphone."

    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []

    async def transcribe(self, audio: bytes, kind: str, language: str | None) -> str:
        self.calls.append((len(audio), kind))
        return self.TEXT


class FakeTTS:
    """Tests: a quiet tone, a quarter second per word, as WAV."""

    media_type = "audio/wav"

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        self.calls.append(text)
        rate = 16_000
        frames = int(rate * 0.25 * max(1, len(text.split())))
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(
                b"".join(
                    struct.pack("<h", int(1500 * math.sin(2 * math.pi * 440 * i / rate)))
                    for i in range(frames)
                )
            )
        data = out.getvalue()
        for i in range(0, len(data), 16_384):  # streamed in pieces, like a real service
            yield data[i : i + 16_384]


@dataclass
class Voice:
    stt: SpeechToText | None
    tts: TextToSpeech | None
    tts_mode: str  # off | browser | server


def build_voice(settings: Settings) -> Voice:
    stt: SpeechToText | None = None
    if settings.voice_stt == "openai":
        key = settings.voice_stt_api_key
        secret = key.get_secret_value() if key else None
        stt = OpenAISTT(settings.voice_stt_url, settings.voice_stt_model, secret)
    elif settings.voice_stt == "fake" and settings.enable_fake_provider:
        stt = FakeSTT()
    tts: TextToSpeech | None = None
    mode = "browser" if settings.voice_tts == "browser" else "off"
    if settings.voice_tts == "openai":
        key = settings.voice_tts_api_key
        tts = OpenAITTS(
            settings.voice_tts_url,
            settings.voice_tts_model,
            settings.voice_tts_voice,
            key.get_secret_value() if key else None,
        )
        mode = "server"
    elif settings.voice_tts == "fake" and settings.enable_fake_provider:
        tts = FakeTTS()
        mode = "server"
    return Voice(stt, tts, mode)


def safe_error(exc: Exception) -> str:
    return redact(str(exc))[:200]
