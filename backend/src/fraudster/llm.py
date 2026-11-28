"""Gemini access (Vertex AI by default).

    from fraudster.llm import gemini, generate
    generate("Summarise this invoice", files=[path])
"""

from functools import lru_cache
from pathlib import Path

from google import genai
from google.genai import types

from .config import settings

MIME = {".pdf": "application/pdf", ".html": "text/html", ".htm": "text/html", ".csv": "text/csv",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".txt": "text/plain"}


@lru_cache
def gemini() -> genai.Client:
    return new_client()


def new_client() -> genai.Client:
    """A client of its own (the cached one is shared by every thread; never close or replace it)."""
    s = settings()
    if s.gemini_use_vertex:
        return genai.Client(vertexai=True, project=s.gcp_project, location=s.gemini_location)
    return genai.Client(api_key=s.gemini_api_key)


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
    res = gemini().models.generate_content(
        model=model or settings().gemini_model, contents=[types.Content(role="user", parts=parts)], config=cfg)
    return res.text or ""


if __name__ == "__main__":
    print(generate("Reply with exactly: ok", model=settings().gemini_fast_model))
