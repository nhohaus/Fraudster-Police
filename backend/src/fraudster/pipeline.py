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
    for chunk in re.split(r";\s*$", sql, flags=re.MULTILINE):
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
        if f.stem.startswith("10_rules"):
            try:  # the target test on statements already held (free): R19t, and R19 dropped where it was missed
                from .targets import apply_rules
                done = apply_rules(dataset)
                if not quiet:
                    print(f"target test: {done}")
            except Exception as e:  # noqa: BLE001 - no documents read yet in this dataset
                if not quiet:
                    print(f"target test skipped ({e})")
        if not quiet:
            print(f"{f.name} done ({time.time() - t0:.1f}s)")
    built = {r[0] for r in ch.query("SELECT name FROM system.tables WHERE database = currentDatabase()").result_rows}
    wanted = ("signals_rules", "signals", "entry_scores", "person_scores", "counterparty_scores", "pbc_candidates",
              "hypotheses")
    return {t: ch.query(f"SELECT count() FROM {t}").result_rows[0][0] for t in wanted if t in built}


def params(dataset: str) -> list[dict]:
    """The company parameters the rules use (table `params`, see 00_views.sql), with where each came from."""
    rows = client(dataset).query("SELECT key, num, nums, day, names, source FROM params ORDER BY key").result_rows
    out = []
    for key, num, nums, day, names, source in rows:
        value = (f"{len(names)} entries/names: {', '.join(sorted(names)[:4])}{' ...' if len(names) > 4 else ''}" if names
                 else ", ".join(f"{x:g}" for x in nums) if nums else f"{num:g}" if num else str(day))
        out.append({"key": key, "value": value, "source": source})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", nargs="?", default=settings().dataset)
    ap.add_argument("--only", help="run only SQL files whose name starts with this, e.g. 10_rules")
    a = ap.parse_args()
    for k, v in run(a.dataset, a.only).items():
        print(f"{k}: {v:,}")
    print("parameters derived from this dataset (check them on a new company):")
    for p in params(a.dataset):
        print(f"  {p['key']}: {p['value']}  ({p['source']})")


if __name__ == "__main__":
    main()
