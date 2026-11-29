from google.genai import types

from fraudster import llm


def test_deadline_is_retried_with_more_time(monkeypatch):
    seen = []

    class Models:
        def generate_content(self, model, contents, config):
            seen.append(config.http_options.timeout if config.http_options else llm.TIMEOUT_MS)
            if len(seen) < 3:
                raise RuntimeError("504 DEADLINE_EXCEEDED. Deadline expired before operation could complete.")
            return "ok"
    monkeypatch.setattr(llm, "gemini", lambda: type("G", (), {"models": Models()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    assert llm.call("m", [], types.GenerateContentConfig()) == "ok"
    assert seen[0] == llm.TIMEOUT_MS and seen[1] > seen[0] and seen[2] > seen[1] and seen[2] <= llm.MAX_TIMEOUT_MS


def test_a_real_error_is_not_retried(monkeypatch):
    n = []

    class Models:
        def generate_content(self, model, contents, config):
            n.append(1)
            raise ValueError("400 INVALID_ARGUMENT")
    monkeypatch.setattr(llm, "gemini", lambda: type("G", (), {"models": Models()})())
    try:
        llm.call("m", [], types.GenerateContentConfig())
    except ValueError:
        pass
    assert len(n) == 1
