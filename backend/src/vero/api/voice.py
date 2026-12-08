"""Voice API: turn a recording into text, and text into speech.

The microphone is opened only by the web app, after the user presses the mic button. A
recording is checked (type, magic bytes, size, length), sent to the configured speech
service, and dropped: it is kept only when the user turned on "Keep voice recordings".
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vero.api.deps import current_user, get_db
from vero.api.schemas import In
from vero.models import Conversation, User, VoiceClip
from vero.voice import MAX_AUDIO_BYTES, AudioRejected, VoiceError, check_audio, speakable

router = APIRouter(prefix="/api/voice", tags=["voice"])

# Per user, per window: enough for a conversation, not for running up the speech bill.
# Live transcripts send the recording so far every few seconds, hence the higher count.
LIMITS = {"transcribe": (300, 600.0), "speak": (600, 600.0)}
_recent: dict[tuple[str, str], deque[float]] = defaultdict(deque)


def _not_private(request: Request, user_id: str, conversation_id: str | None) -> None:
    """Speech services may be in the cloud: a private chat never uses them."""
    if not conversation_id:
        return
    with request.app.state.db.session() as db:
        conv = db.get(Conversation, conversation_id)
        if conv is not None and conv.user_id == user_id and conv.private:
            raise HTTPException(400, "Server voice isn't available in a private chat.")


def _limit(user_id: str, what: str) -> None:
    count, window = LIMITS[what]
    q = _recent[(user_id, what)]
    now = time.monotonic()
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= count:
        raise HTTPException(429, "Too many voice requests; wait a few minutes")
    q.append(now)


class VoiceStatus(BaseModel):
    stt: bool
    tts: str  # off | browser | server
    max_seconds: int
    keep_recordings: bool
    read_aloud: bool


class TranscriptOut(BaseModel):
    text: str
    kept: bool


class SpeakIn(In):
    text: str = Field(min_length=1, max_length=4000)


@router.get("", response_model=VoiceStatus)
def status(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> VoiceStatus:
    v = request.app.state.voice
    prefs = request.app.state.prefs
    return VoiceStatus(
        stt=v.stt is not None,
        tts=v.tts_mode,
        max_seconds=request.app.state.settings.voice_max_seconds,
        keep_recordings=bool(prefs.value(db, user, "voice.keep_recordings")),
        read_aloud=bool(prefs.value(db, user, "voice.read_aloud")),
    )


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Recording too long")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Recording too long")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/transcribe", response_model=TranscriptOut)
async def transcribe(
    request: Request,
    conversation_id: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
    language: str | None = Query(default=None, pattern=r"^[a-z]{2}$"),
    # A live (interim) transcript of a recording still going on: never kept.
    partial: bool = False,
    user: User = Depends(current_user),
) -> TranscriptOut:
    v = request.app.state.voice
    if v.stt is None:
        raise HTTPException(404, "Speech to text is not set up on this server")
    _not_private(request, user.id, conversation_id)
    _limit(user.id, "transcribe")
    data = await _body(request)
    try:
        kind = check_audio(
            data,
            request.headers.get("content-type", ""),
            request.app.state.settings.voice_max_seconds,
        )
    except AudioRejected as exc:
        raise HTTPException(400, str(exc)) from None
    try:
        text = await v.stt.transcribe(data, kind, language)
    except VoiceError as exc:
        raise HTTPException(502, str(exc)) from None
    kept = False
    with request.app.state.db.session() as db:
        if not partial and bool(request.app.state.prefs.value(db, user, "voice.keep_recordings")):
            conv = db.get(Conversation, conversation_id) if conversation_id else None
            db.add(
                VoiceClip(
                    user_id=user.id,
                    conversation_id=conv.id if conv and conv.user_id == user.id else None,
                    media_type=f"audio/{kind}",
                    data=data,
                    transcript=text,
                )
            )
            db.commit()
            kept = True
    return TranscriptOut(text=text, kept=kept)


@router.post("/speak")
async def speak(
    request: Request,
    body: SpeakIn,
    conversation_id: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
    user: User = Depends(current_user),
) -> StreamingResponse:
    v = request.app.state.voice
    if v.tts is None:
        raise HTTPException(404, "Server speech is not set up; the app uses on-device voices")
    _not_private(request, user.id, conversation_id)
    _limit(user.id, "speak")
    text = speakable(body.text)
    if not text:
        raise HTTPException(400, "Nothing to say")
    stream = v.tts.speak(text).__aiter__()
    try:
        first = await stream.__anext__()  # errors become an HTTP error, not a cut-off stream
    except StopAsyncIteration:
        raise HTTPException(502, "The speech service sent no audio") from None
    except VoiceError as exc:
        raise HTTPException(502, str(exc)) from None

    async def rest() -> AsyncIterator[bytes]:
        yield first
        try:
            async for chunk in stream:
                yield chunk
        except VoiceError:
            return  # the client plays what arrived

    return StreamingResponse(
        rest(), media_type=v.tts.media_type, headers={"cache-control": "no-store"}
    )
