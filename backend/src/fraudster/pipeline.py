"""Detection pipeline: parsing -> rules -> anomalies -> scoring, all in ClickHouse SQL.

Free: it only reads the ledger and records already loaded (`mise run load`). Scores decide what to look at
first and which entries to request. They never decide guilt.

    mise run pipeline                  # practice
    DATASET=final mise run pipeline
    uv run python -m fraudster.pipeline practice --only 10_rules
"""

import argparse
import re
import time
from pathlib import Path

from .config import settings
from .db import client

SQL_DIR = Path(__file__).parent / "sql"


def statements(sql: str) -> list[str]:
    """Split on ';' at end of line; drop comment-only chunks."""
    out = []
    for chunk in re.split(r";\s*$", sql, flags=re.M):
        body = "\n".join(line for line in chunk.splitlines() if not line.strip().startswith("--")).strip()
        if body:
            out.append(chunk.strip())
    return out


def run(dataset: str, only: str | None = None, quiet: bool = False) -> dict[str, int]:
    ch = client(dataset)
    files = sorted(SQL_DIR.glob("*.sql"))
    if only:
        files = [f for f in files if f.stem.startswith(only)]
    t0 = time.time()
    for f in files:
        for stmt in statements(f.read_text()):
            m = re.search(r"CREATE OR REPLACE (?:TABLE|VIEW) (\w+)", stmt)
            try:
                ch.command(stmt, settings={"join_use_nulls": 0})
            except Exception as e:
                raise RuntimeError(f"{f.name}: {m.group(1) if m else stmt[:80]}: {e}") from e
        if not quiet:
            print(f"{f.name} done ({time.time() - t0:.1f}s)")
    counts = {}
    for t in ("signals", "entry_scores", "person_scores", "counterparty_scores", "pbc_candidates"):
        try:
            counts[t] = ch.query(f"SELECT count() FROM {t}").result_rows[0][0]
        except Exception:  # noqa: BLE001 - table not built yet
            pass
    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", nargs="?", default=settings().dataset)
    ap.add_argument("--only", help="run only SQL files whose name starts with this, e.g. 10_rules")
    a = ap.parse_args()
    for k, v in run(a.dataset, a.only).items():
        print(f"{k}: {v:,}")


if __name__ == "__main__":
    main()
