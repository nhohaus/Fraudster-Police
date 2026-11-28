"""First thing on Sunday: does the Final ledger still parse the way Practice did? Free, no API calls.

Usage: python check_format.py --db data/final.duckdb

Reports, per ledger source, how many entries the parsing layer (sql/00_views.sql) understood, and shows
unparsed memo patterns. If a source drops below ~95 %, adapt the regex for it in 00_views.sql and re-run.
"""
import argparse, duckdb

CHECKS = {
    'Accounts Payable': ("SELECT count(*) FILTER (WHERE supplier_name <> '' AND invoice_no IS NOT NULL), count(*) FROM ap_invoices",
                         "SELECT memo FROM ap_invoices WHERE supplier_name = '' OR invoice_no IS NULL"),
    'Cash Disbursements': ("SELECT count(*) FILTER (WHERE supplier_name <> ''), count(*) FROM ap_payments",
                           "SELECT payment_ref FROM ap_payments WHERE supplier_name = ''"),
    'Sales': ("SELECT count(*) FILTER (WHERE customer_name <> ''), count(*) FROM sales_docs",
              "SELECT memo FROM sales_docs WHERE customer_name = ''"),
    'Cash Receipts': ("SELECT count(*) FILTER (WHERE customer_name <> ''), count(*) FROM receipts",
                      "SELECT doc_no FROM receipts WHERE customer_name = ''"),
    'Expense Claims': ("SELECT count(*) FILTER (WHERE employee_no <> ''), count(*) FROM expense_claims",
                       "SELECT claim_no FROM expense_claims WHERE employee_no = ''"),
    'Payroll': ("SELECT count(*) FILTER (WHERE employee_no <> '' AND period <> ''), count(*) FROM payroll",
                "SELECT doc_no FROM payroll WHERE employee_no = '' OR period = ''"),
    'Shipments (Inventory)': ("SELECT count(*) FILTER (WHERE invoice_no <> ''), count(*) FROM shipments",
                              "SELECT dn_no FROM shipments WHERE invoice_no = ''"),
    'Journal wires': ("SELECT count(*) FILTER (WHERE payee <> ''), count(*) FROM wire_payments",
                      "SELECT memo FROM wire_payments WHERE payee = ''"),
    'People join (preparer/approver IDs)': (
        "SELECT count(*) FILTER (WHERE preparer_title IS NOT NULL OR preparer_id IS NULL), count(*) FROM entries_x", None),
}

ap = argparse.ArgumentParser()
ap.add_argument('--db', required=True)
a = ap.parse_args()
con = duckdb.connect(a.db, read_only=True)
print(con.sql("SELECT source, count(DISTINCT entry_id) AS entries FROM ledger GROUP BY 1 ORDER BY 2 DESC").df().to_string(index=False))
print()
for name, (q, bad) in CHECKS.items():
    ok, total = con.execute(q).fetchall()[0]
    pct = 100.0 * ok / total if total else 100.0
    flag = 'OK ' if pct >= 95 else 'FIX'
    print(f'{flag} {name:<38} {ok:>8}/{total:<8} {pct:5.1f} %')
    if pct < 95 and bad:
        for (m,) in con.execute(bad + " LIMIT 5").fetchall():
            print(f'      unparsed: {m}')
known = "('Accounts Payable','Cash Disbursements','Sales','Cash Receipts','Expense Claims','Payroll','Inventory','General','Bank','Treasury','Property')"
new = con.execute(f"SELECT DISTINCT source FROM ledger WHERE source NOT IN {known}").fetchall()
if new:
    print('\nNEW ledger sources not covered by any rule:', [s for (s,) in new])
