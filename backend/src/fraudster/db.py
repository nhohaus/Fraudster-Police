"""ClickHouse access. One database per dataset: fraudster_practice, fraudster_final."""

from functools import lru_cache
from urllib.parse import urlparse

import clickhouse_connect
from clickhouse_connect.driver.client import Client
from clickhouse_connect.driver.exceptions import OperationalError

from .config import settings


def db_name(dataset: str) -> str:
    return f"{settings().clickhouse_database}_{dataset}"


@lru_cache
def client(dataset: str | None = None) -> Client:
    s = settings()
    u = urlparse(s.clickhouse_url)
    kwargs = {
        "host": u.hostname or "localhost",
        "port": u.port or (8443 if u.scheme == "https" else 8123),
        "username": u.username or s.clickhouse_user,
        "password": u.password or s.clickhouse_password,
        "secure": u.scheme == "https",
        "send_receive_timeout": 600,
        # No server session: the API shares this client across request threads, and a ClickHouse
        # session rejects concurrent queries. Nothing here relies on session state (temp tables etc.).
        "autogenerate_session_id": False,
    }
    if dataset:
        admin = clickhouse_connect.get_client(**kwargs)
        admin.command(f"CREATE DATABASE IF NOT EXISTS {db_name(dataset)}")
        kwargs["database"] = db_name(dataset)
    return clickhouse_connect.get_client(**kwargs)


def query_dicts(dataset: str, sql: str, params: dict | None = None) -> list[dict]:
    try:
        res = client(dataset).query(sql, parameters=params or {})
    except OperationalError:  # ClickHouse Cloud dropped an idle connection: one retry on a fresh one
        res = client(dataset).query(sql, parameters=params or {})
    return [dict(zip(res.column_names, row)) for row in res.result_rows]
