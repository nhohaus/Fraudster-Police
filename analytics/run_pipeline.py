"""One command: raw files -> DuckDB with all signals, scores and PBC candidates.

Usage:
  python run_pipeline.py --ledger data/raw/ledger.csv --records data/records --db data/anron.duckdb
  python run_pipeline.py --ledger data/final/ledger.csv.gz --records data/final/records --db data/final.duckdb

Steps: load_db.py (tables) -> 00_views -> 10_rules -> 20_anomalies -> 30_scoring (materialised)
       -> 40_cases (work tables, created once, never dropped).
Re-running is safe: views/score tables are rebuilt, case/PBC/accusation tables keep their rows.
"""
import argparse, subprocess, sys, time, pathlib, duckdb

ap = argparse.ArgumentParser()
ap.add_argument('--ledger', required=True)
ap.add_argument('--records', required=True)
ap.add_argument('--db', required=True)
ap.add_argument('--skip-load', action='store_true', help='keep existing ledger/records tables')
a = ap.parse_args()
here = pathlib.Path(__file__).parent

if not a.skip_load:
    subprocess.run([sys.executable, str(here / 'load_db.py'), a.ledger, a.records, a.db], check=True,
                   stdout=subprocess.DEVNULL)

con = duckdb.connect(a.db)
for f in ['00_views.sql', '10_rules.sql', '20_anomalies.sql', '30_scoring.sql', '40_cases.sql']:
    t = time.time()
    con.execute((here / 'sql' / f).read_text())
    print(f'{f:<18} {time.time() - t:5.1f}s')

for t in ['ledger', 'signals_mat', 'entry_scores', 'person_scores', 'counterparty_scores', 'pbc_candidates']:
    print(f'{t:<20} {con.sql(f"SELECT count(*) FROM {t}").fetchall()[0][0]:>8} rows')
print('\nTop leads (person, processor roles halved):')
print(con.sql("SELECT name, title, score, sub_rules FROM person_scores LIMIT 10").df().to_string(index=False))
print('\nTop leads (counterparty):')
print(con.sql("SELECT counterparty, score, sub_rules FROM counterparty_scores LIMIT 10").df().to_string(index=False))
