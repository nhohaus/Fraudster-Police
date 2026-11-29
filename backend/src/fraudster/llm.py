"""Gemini access (Vertex AI by default).

    from fraudster.llm import gemini, generate
    generate("Summarise this invoice", files=[path])
"""

import random
import threading
import time
from pathlib import Path

from google import genai
from google.genai import types

from .config import settings

MIME = {".pdf": "application/pdf", ".html": "text/html", ".htm": "text/html", ".csv": "text/csv",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".txt": "text/plain"}


_lock = threading.Lock()
_client: genai.Client | None = None


def gemini() -> genai.Client:
    """One client per process. Built under a lock: concurrent first calls used to build several, and the ones
    discarded closed the connection pool the kept one shares ("client has been closed")."""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = new_client()
    return _client


TIMEOUT_MS = 150_000   # one Gemini call; a hung call must not block a worker for ever
MAX_TIMEOUT_MS = 300_000  # after a deadline / timeout the next attempt gets 1.6x the time, up to this
RETRIES = 3            # our retries only (the SDK's own hidden retries are switched off): worst case ~10 min


def call(model: str, contents, config: types.GenerateContentConfig):
    """generate_content with retries and backoff on rate limits, overload, timeouts and dropped connections."""
    timeout = TIMEOUT_MS
    for attempt in range(RETRIES):
        try:
            cfg = config if timeout == TIMEOUT_MS else config.model_copy(update={"http_options": types.HttpOptions(
                timeout=timeout, retry_options=types.HttpRetryOptions(attempts=1))})
            return gemini().models.generate_content(model=model, contents=contents, config=cfg)
        except Exception as e:
            text = f"{type(e).__name__} {e}".lower()
            if any(k in text for k in ("504", "deadline", "timeout", "timed out")):
                timeout = min(MAX_TIMEOUT_MS, int(timeout * 1.6))  # a long call: give the next attempt more time
            transient = any(k in text for k in ("429", "resource_exhausted", "rate", "quota", "503", "500", "502", "504",
                                                 "unavailable", "overloaded", "deadline", "timeout", "timed out",
                                                 "connection", "reset", "closed", "internal"))
            if not transient or attempt == RETRIES - 1:
                raise
            time.sleep(min(30, 5 * 2**attempt) + random.uniform(0, 2))
    raise RuntimeError("unreachable")


def new_client() -> genai.Client:
    """Build a client. Use gemini() (one shared client per process): discarding extra clients closes the shared
    connection pool under other threads."""
    s = settings()
    opts = types.HttpOptions(timeout=TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1))
    if s.gemini_use_vertex:
        return genai.Client(vertexai=True, project=s.gcp_project, location=s.gemini_location, http_options=opts)
    return genai.Client(api_key=s.gemini_api_key, http_options=opts)


def file_part(path: Path) -> types.Part:
    mime = MIME.get(path.suffix.lower(), "application/octet-stream")
    if mime.startswith("text/"):
        return types.Part.from_text(text=f"--- file: {path.name} ---\n{path.read_text(errors='replace')}")
    return types.Part.from_bytes(data=path.read_bytes(), mime_type=mime)


def generate(prompt: str, files: list[Path] | None = None, model: str | None = None,
             schema: type | None = None, system: str | None = None) -> str:
    """One Gemini call. Pass a pydantic model as `schema` to get JSON back."""
    parts = [file_part(p) for p in files or []] + [types.Part.from_text(text=prompt)]
    cfg = types.GenerateContentConfig(system_instruction=system)
    if schema is not None:
        cfg.response_mime_type = "application/json"
        cfg.response_schema = schema
    res = call(model or settings().gemini_model, [types.Content(role="user", parts=parts)], cfg)
    return res.text or ""


if __name__ == "__main__":
    print(generate("Reply with exactly: ok", model=settings().gemini_fast_model))
