"""Load the Audit Clue ledger + company records into one DuckDB file.

Usage:  python load_db.py <ledger.csv|ledger.csv.gz> <records_dir> <out.duckdb>

Every records CSV starts with a metadata block (key,value lines), a blank
line, then the actual table. We keep the metadata in table `rec_meta` and
load each table as `rec_<folder>_<file>`.
"""
import csv, io, sys, re, pathlib, duckdb

ledger, rec_dir, out = sys.argv[1], pathlib.Path(sys.argv[2]), sys.argv[3]
con = duckdb.connect(out)

# ---------- ledger ----------
con.execute(f"""
CREATE OR REPLACE TABLE ledger AS
SELECT
  "Entry number"            AS entry_id,
  "Line"::INT               AS line_no,
  "Line ID"                 AS line_id,
  "Parent line ID"          AS parent_line_id,
  strptime("Posting date", '%m/%d/%Y')::DATE AS posting_date,
  "Source"                  AS source,
  "Document number"         AS doc_no,
  "Memo"                    AS memo,
  regexp_replace("Account", '^Source account ', '') AS account,
  regexp_extract(regexp_replace("Account", '^Source account ', ''), '^(.*? \\d{{3}})', 1) AS account_code,
  coalesce(try_cast("Debit" AS DOUBLE), 0)  AS debit,
  coalesce(try_cast("Credit" AS DOUBLE), 0) AS credit,
  "Preparer"                AS preparer,
  "Approver"                AS approver,
  "Status"                  AS status,
  "Preparer ID"             AS preparer_id,
  "Approver ID"             AS approver_id
FROM read_csv('{ledger}', header=true, all_varchar=true)
""")

# ---------- records ----------
meta_rows = []
def norm(s):
    return re.sub(r'[^a-z0-9]+', '_', s.lower()).strip('_')

for path in sorted(rec_dir.rglob('*.csv')):
    rel = path.relative_to(rec_dir)
    if rel.name == 'index.csv':
        con.execute(f"CREATE OR REPLACE TABLE rec_index AS SELECT * FROM read_csv('{path}', header=true, all_varchar=true)")
        continue
    text = path.read_text(encoding='utf-8')
    head, _, body = text.partition('\n\n') if '\n\n' in text else text.partition('\r\n\r\n')
    for row in csv.reader(io.StringIO(head)):
        if len(row) >= 2:
            meta_rows.append((str(rel), row[0], ','.join(row[1:])))
    body = body.strip()
    if not body:
        continue
    rows = list(csv.reader(io.StringIO(body)))
    cols = [norm(c) or f'col{i}' for i, c in enumerate(rows[0])]
    tname = 'rec_' + norm(str(rel.with_suffix('')))
    con.execute(f"CREATE OR REPLACE TABLE {tname} ({', '.join(f'\"{c}\" VARCHAR' for c in cols)})")
    data = [r + [None] * (len(cols) - len(r)) for r in rows[1:]]
    if data:
        con.executemany(f"INSERT INTO {tname} VALUES ({', '.join('?' * len(cols))})", [r[:len(cols)] for r in data])

con.execute("CREATE OR REPLACE TABLE rec_meta (file VARCHAR, key VARCHAR, value VARCHAR)")
con.executemany("INSERT INTO rec_meta VALUES (?, ?, ?)", meta_rows)

# ---------- convenience views ----------
con.execute("""
CREATE OR REPLACE VIEW people AS
SELECT person_id, employee_no, name, title, department, site, manager AS manager_id
FROM rec_company_staff_directory
""")
con.execute("""
CREATE OR REPLACE VIEW entries AS
SELECT entry_id, min(posting_date) AS posting_date, any_value(source) AS source,
       any_value(doc_no) AS doc_no, any_value(memo) AS memo,
       any_value(preparer) AS preparer, any_value(preparer_id) AS preparer_id,
       any_value(approver) AS approver, any_value(approver_id) AS approver_id,
       sum(debit) AS amount, count(*) AS n_lines,
       string_agg(DISTINCT account_code, ' | ' ORDER BY account_code) AS accounts
FROM ledger GROUP BY entry_id
""")
print(con.execute("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall())
