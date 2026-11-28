"""Queries built with placeholders must have them filled before they reach ClickHouse."""

from fraudster import runs


def test_list_runs_query_has_no_unfilled_placeholders(monkeypatch):
    seen = {}
    monkeypatch.setattr(runs, "ensure", lambda d: None)
    monkeypatch.setattr(runs, "query_dicts", lambda d, sql, params=None: seen.setdefault("sql", sql) and [])
    runs.list_runs("practice")
    assert "{NOT_WITHDRAWN}" not in seen["sql"]
    assert runs.NOT_WITHDRAWN in seen["sql"]
