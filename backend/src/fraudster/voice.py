"""Voice for the case chat, through Gradium (speech to text and text to speech).

A thin proxy so the Gradium key never reaches the browser. Speech only ever becomes a normal chat question:
nothing here can request documents, spend units or send anything. Without GRADIUM_API_KEY voice is simply off.
"""

import json

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .config import settings

router = APIRouter(prefix="/api/voice")

MAX_AUDIO_BYTES = 6_000_000   # about two minutes of 24 kHz 16-bit mono WAV
MAX_SPEAK_CHARS = 1400        # Gradium's free plan reads up to 1,500 characters per request
TIMEOUT = httpx.Timeout(60, connect=10)


def _key() -> str:
    key = settings().gradium_api_key
    if not key:
        raise HTTPException(503, "voice is not switched on (no GRADIUM_API_KEY)")
    return key


def shorten(text: str, limit: int = MAX_SPEAK_CHARS) -> str:
    """The text to read out, cut at a sentence end when it is longer than the service reads in one go."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: stop + 1] if stop > limit // 2 else cut.rsplit(" ", 1)[0] + "…"


def transcript(ndjson: str) -> str:
    """Gradium answers one JSON object per line; the spoken words are the "text" messages in order."""
    words = []
    for line in ndjson.splitlines():
        if not line.strip():
            continue
        msg = json.loads(line)
        if msg.get("type") == "error":
            raise ValueError(str(msg.get("message", "speech service error")))
        if msg.get("type") == "text" and msg.get("text"):
            words.append(msg["text"].strip())
    return " ".join(words)


async def _post(path: str, **kw) -> httpx.Response:
    s = settings()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            r = await client.post(f"{s.gradium_base.rstrip('/')}/{path}", headers={"x-api-key": _key(), **kw.pop("headers", {})}, **kw)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"the voice service could not be reached ({type(e).__name__})") from e
    if r.status_code >= 400:
        # Never echo the upstream body: it can mention the key's state.
        raise HTTPException(502, f"the voice service refused the request (status {r.status_code})")
    return r


@router.get("/status")
def status():
    return {"enabled": bool(settings().gradium_api_key)}


@router.post("/transcribe")
async def transcribe(request: Request):
    """A recorded question (WAV) -> its text."""
    _key()
    audio = await request.body()
    if not audio:
        raise HTTPException(400, "no audio received")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "the recording is too long; keep it under two minutes")
    r = await _post("speech/asr", content=audio, headers={"Content-Type": "audio/wav"},
                    params={"json_config": json.dumps({"language": settings().gradium_language})})
    try:
        return {"text": transcript(r.text)}
    except ValueError as e:
        raise HTTPException(502, "the voice service could not understand the recording") from e


class SpeakBody(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


@router.post("/speak")
async def speak(body: SpeakBody):
    """Answer text -> spoken audio (WAV)."""
    _key()
    r = await _post("speech/tts", json={"text": shorten(body.text), "voice_id": settings().gradium_voice_id,
                                        "output_format": "wav", "only_audio": True})
    return Response(r.content, media_type="audio/wav", headers={"Cache-Control": "no-store"})
