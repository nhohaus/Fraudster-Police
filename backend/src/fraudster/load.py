"""Load a downloaded dataset into ClickHouse.

Tables created in fraudster_<dataset>:
  ledger          every journal line, typed
  records_index   the records zip's index.csv
  rec_<kind>      every CSV record in the zip (all String columns + _path), one table per kind,
                  e.g. rec_company_staff_directory, rec_disclosures, rec_trial_balance
  record_meta     the metadata header block of each CSV record
  rec_policy_text the plain text of every policy document (records/policy/*.html), for thresholds the
                  rules derive (e.g. "Second approval from USD 500.00"; see the params table in 00_views.sql)
Optional records the rules read are created empty when a dataset lacks them (OPTIONAL_RECORDS), so the
pipeline still runs; the rule that needs them then simply finds nothing.

    mise run load                # practice
    DATASET=final mise run load
"""

import csv
import html
import io
import re
import sys
from pathlib import Path

from .config import settings
from .db import client

LEDGER_DDL = """
CREATE TABLE ledger (
    entry_number   LowCardinality(String),
    line           UInt32,
    line_id        String,
    parent_line_id String,
    posting_date   Date,
    source         LowCardinality(String),
    document_number String,
    memo           String,
    account        LowCardinality(String),
    debit          Decimal(18, 2),
    credit         Decimal(18, 2),
    amount         Decimal(18, 2) MATERIALIZED debit - credit,
    preparer       LowCardinality(String),
    approver       LowCardinality(String),
    status         LowCardinality(String),
    company        LowCardinality(String),
    company_code   LowCardinality(String),
    preparer_id    LowCardinality(String),
    approver_id    LowCardinality(String)
) ENGINE = MergeTree ORDER BY (entry_number, line)
"""

LEDGER_COLUMNS = [
    "Entry number", "Line", "Line ID", "Parent line ID", "Posting date", "Source", "Document number",
    "Memo", "Account", "Debit", "Credit", "Preparer", "Approver", "Status", "Company", "Company code",
    "Preparer ID", "Approver ID",
]


def load_ledger(dataset: str, path: Path) -> int:
    ch = client(dataset)
    ch.command("DROP TABLE IF EXISTS ledger_stage")
    cols = ", ".join(f"`{c}` String" for c in LEDGER_COLUMNS)
    ch.command(f"CREATE TABLE ledger_stage ({cols}) ENGINE = Memory")
    gz = path.parent / "raw" / "ledger.csv.gz"
    if gz.exists():  # ~10x smaller upload; matters for ClickHouse Cloud
        ch.raw_insert("ledger_stage", insert_block=gz.read_bytes(), fmt="CSVWithNames", compression="gzip")
    else:
        ch.raw_insert("ledger_stage", insert_block=path.read_bytes(), fmt="CSVWithNames")
    ch.command("DROP TABLE IF EXISTS ledger")
    ch.command(LEDGER_DDL)
    ch.command("""
        INSERT INTO ledger SELECT
            `Entry number`, toUInt32(`Line`), `Line ID`, `Parent line ID`,
            parseDateTimeBestEffortUS(`Posting date`)::Date, `Source`, `Document number`, `Memo`, `Account`,
            toDecimal64OrZero(`Debit`, 2), toDecimal64OrZero(`Credit`, 2),
            `Preparer`, `Approver`, `Status`, `Company`, `Company code`, `Preparer ID`, `Approver ID`
        FROM ledger_stage
    """)
    ch.command("DROP TABLE ledger_stage")
    return ch.query("SELECT count() FROM ledger").result_rows[0][0]


def parse_record_csv(text: str) -> tuple[dict[str, str], list[str], list[list[str]]]:
    """Record CSVs start with a 'key,value' metadata block, a blank line, then the table.
    Files without the block (e.g. index.csv) are a plain table."""
    rows = list(csv.reader(io.StringIO(text)))
    meta: dict[str, str] = {}
    if rows and rows[0] and rows[0][0] == "Record":
        i = 0
        while i < len(rows) and rows[i]:
            meta[rows[i][0]] = rows[i][1] if len(rows[i]) > 1 else ""
            i += 1
        rows = rows[i + 1:]
    rows = [r for r in rows if r]
    if not rows:
        return meta, [], []
    header, body = rows[0], rows[1:]
    body = [(r + [""] * len(header))[: len(header)] for r in body]
    return meta, header, body


def table_for(rel_path: str) -> str:
    parts = Path(rel_path).with_suffix("").parts
    # company/*.csv are distinct record types; elsewhere the folder is the kind.
    key = "_".join(parts) if parts[0] == "company" else parts[0]
    return "rec_" + re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")


# Records the SQL reads but a dataset may not have: table -> columns the rules use.
OPTIONAL_RECORDS = {
    "rec_delegations": ["To", "Valid from", "Valid to"],
    "rec_disclosures": ["Supplier ID", "Filed on", "Employee", "Nature", "Supplier"],
    "rec_opening_items": ["Document", "Type"],
    "rec_rent_schedule": ["Journal entry"],
    "rec_tax_filings": ["Journal entry", "Tax authority"],
    "rec_loan_statement": ["Journal entry"],
}


def html_text(raw: str) -> str:
    """Visible text of an HTML record: no styles or scripts, tags removed, whitespace collapsed."""
    raw = re.sub(r"<(style|script)\b.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def load_policies(dataset: str, root: Path) -> int:
    ch = client(dataset)
    ch.command("DROP TABLE IF EXISTS rec_policy_text")
    ch.command("CREATE TABLE rec_policy_text (_path String, text String) ENGINE = MergeTree ORDER BY _path")
    rows = [[p.relative_to(root).as_posix(), html_text(p.read_text(encoding="utf-8", errors="replace"))]
            for p in sorted(root.glob("policy/*.htm*"))]
    if rows:
        ch.insert("rec_policy_text", rows, column_names=["_path", "text"])
    return len(rows)


def load_records(dataset: str, root: Path) -> dict[str, int]:
    ch = client(dataset)
    grouped: dict[str, list[tuple[str, dict, list[str], list[list[str]]]]] = {}
    for p in sorted(root.rglob("*.csv")):
        rel = p.relative_to(root).as_posix()
        meta, header, body = parse_record_csv(p.read_text(encoding="utf-8-sig"))
        name = "records_index" if rel == "index.csv" else table_for(rel)
        grouped.setdefault(name, []).append((rel, meta, header, body))

    counts: dict[str, int] = {}
    meta_rows = []
    for name, files in grouped.items():
        header: list[str] = []
        for _, _, h, _ in files:
            header += [c for c in h if c not in header]
        cols = ["_path"] + header
        ch.command(f"DROP TABLE IF EXISTS `{name}`")
        ch.command(
            f"CREATE TABLE `{name}` ({', '.join(f'`{c}` String' for c in cols)}) ENGINE = MergeTree ORDER BY _path"
        )
        data = []
        for rel, meta, h, body in files:
            meta_rows.append([rel, name, str(meta)])
            idx = [h.index(c) if c in h else None for c in header]
            data += [[rel] + [r[i] if i is not None else "" for i in idx] for r in body]
        if data:
            ch.insert(name, data, column_names=cols)
        counts[name] = len(data)

    for name, cols in OPTIONAL_RECORDS.items():
        if name not in grouped:
            ch.command(f"DROP TABLE IF EXISTS `{name}`")
            ch.command(f"CREATE TABLE `{name}` (`_path` String, {', '.join(f'`{c}` String' for c in cols)}) "
                       "ENGINE = MergeTree ORDER BY _path")
            counts[name] = 0
    counts["rec_policy_text"] = load_policies(dataset, root)

    ch.command("DROP TABLE IF EXISTS record_meta")
    ch.command("CREATE TABLE record_meta (path String, table String, meta String) ENGINE = MergeTree ORDER BY path")
    ch.insert("record_meta", meta_rows, column_names=["path", "table", "meta"])
    return counts


def main(dataset: str) -> None:
    base = settings().data_dir / dataset
    n = load_ledger(dataset, base / "ledger.csv")
    print(f"ledger: {n:,} lines")
    for name, c in sorted(load_records(dataset, base / "records").items()):
        print(f"{name}: {c:,} rows")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else settings().dataset)
