"""Does the ledger parse the way practice did? First thing to run on the Final. Free (no units).

    DATASET=final mise run check-format

Needs `mise run load` and `mise run pipeline` first. Reports, per ledger source, how many entries the parsing
layer (sql/00_views.sql) understood, and shows a few unparsed memos. If a source drops below 95 %, adapt the
regex for it in 00_views.sql and re-run the pipeline. Exit code 1 when something needs fixing.
"""

import argparse
import sys

from .config import settings
from .db import query_dicts

OK_PCT = 95.0

# name: (table, "parsed" condition, example shown for unparsed rows: t = the table, e = its ledger entry)
CHECKS = {
    "Accounts Payable invoices (supplier + invoice no)": ("ap_invoices", "supplier_name != '' AND invoice_no != ''", "e.memo"),
    "Cash Disbursements (supplier + invoice no)": ("ap_payments", "supplier_name != '' AND invoice_no != ''", "e.memo"),
    "Payments matched to an invoice or opening item": (
        "ap_matched", "invoice_entry != '' OR invoice_base IN (SELECT Document FROM rec_opening_items WHERE Type = 'payable')",
        "concat(t.supplier_name, ' inv ', t.invoice_no)"),
    "Sales (customer)": ("sales_docs", "customer_name != ''", "e.memo"),
    "Sales invoices with a rep": ("sales_docs", "kind != 'invoice' OR rep_employee_no != ''", "e.memo"),
    "Cash Receipts (party)": ("receipts", "party_name != ''", "e.memo"),
    "Expense Claims (employee in staff directory)": ("expense_claims", "employee_id != ''", "e.memo"),
    "Payroll (period + employee)": ("payroll", "period != '' AND employee_no != ''", "e.memo"),
    "Payroll (employee in staff directory)": ("payroll", "employee_id != ''", "e.memo"),
    "Wire payments (payee)": ("wire_payments", "payee_raw != ''", "e.memo"),
    "Shipments (invoice no)": ("shipments", "invoice_no != ''", "e.memo"),
    "Entries: preparer in staff directory": (
        "entries", "preparer_id = '' OR preparer_id IN (SELECT person_id FROM people)", "t.preparer"),
}
KNOWN_SOURCES = ("Accounts Payable", "Cash Disbursements", "Sales", "Cash Receipts", "Expense Claims", "Payroll",
                 "Inventory", "General", "Bank", "Treasury", "Property")
RECORDS = ("rec_company_staff_directory", "rec_company_supplier_list", "rec_company_customer_list",
           "rec_company_authority_matrix", "rec_delegations", "rec_disclosures", "rec_opening_items")
# Optional records: rules still run without them (load.py creates them empty), but lose an exclusion or a source.
OPTIONAL = {"rec_tax_filings": "tax payees excluded from R07 by register",
            "rec_loan_statement": "lender payments excluded from R07 by register",
            "rec_rent_schedule": "rent wires excluded from R07 / R07c",
            "rec_policy_text": "expense second-approval threshold read from the policy (R09b)"}

# Memo wording that a rule or look-alike filter keys on, but that no coverage check above sees: if the Final words
# it differently the rule silently finds nothing. Zero matches is a warning to look at the memos, not a failure
# (a company may simply have no voids). name: (SQL count over entries, what stops working).
SILENT = {
    "Void duplicate / correction of keying error": (
        "countIf(match(memo, '^(Void duplicate entry|Correction of keying error) - '))", "look-alike hints for R02"),
    "Repayment of overclaimed expenses": ("countIf(startsWith(memo, 'Repayment of overclaimed'))", "look-alike hints for R09"),
    "Refund of duplicate payment (receipts)": ("countIf(match(memo, '^Refund - .+ duplicate'))", "look-alike hints, R13"),
    "Accrual / Reversal of GJ-...": ("countIf(match(memo, '^(Accrual - |Reversal of GJ)'))", "verified reversals, R17 filter"),
    "Monthly depreciation": ("countIf(startsWith(memo, 'Monthly depreciation'))", "R17 filter"),
    "Stock count adjustment": ("countIf(source = 'Inventory' AND startsWith(memo, 'Stock count adjustment'))", "R16"),
    "Cost of goods sold relief (shipments)": (
        "countIf(source = 'Inventory' AND startsWith(memo, 'Cost of goods sold relief'))", "shipments: R12 / R12b"),
    "Opening balances": ("countIf(match(memo, '(?i)opening balance'))", "opening entry excluded from anomalies"),
}


def report(dataset: str) -> list[str]:
    """Print the coverage report; return the names of checks that need fixing."""
    bad: list[str] = []
    tables = {r["name"] for r in query_dicts(dataset, "SELECT name FROM system.tables WHERE database = currentDatabase()")}
    print("Entries per ledger source:")
    for r in query_dicts(dataset, "SELECT source, uniqExact(entry_number) AS n FROM ledger GROUP BY source ORDER BY n DESC"):
        flag = "" if r["source"] in KNOWN_SOURCES else "   <- NEW source, no rule covers it"
        if flag:
            bad.append(f"new source {r['source']}")
        print(f"  {r['source']:<22} {r['n']:>9,}{flag}")
    print("\nParsing coverage:")
    for name, (table, cond, example) in CHECKS.items():
        if table not in tables:
            print(f"  FIX {name:<52} table {table} missing (run mise run pipeline)")
            bad.append(name)
            continue
        r = query_dicts(dataset, f"SELECT countIf({cond}) AS ok, count() AS n FROM {table}")[0]
        pct = 100.0 * r["ok"] / r["n"] if r["n"] else 100.0
        flag = "OK " if pct >= OK_PCT else "FIX"
        print(f"  {flag} {name:<52} {r['ok']:>8,}/{r['n']:<8,} {pct:5.1f} %")
        if pct < OK_PCT:
            bad.append(name)
            join = "LEFT JOIN entries e ON e.entry_number = t.entry_number" if example.startswith("e.") else ""
            for x in query_dicts(dataset, f"SELECT {example} AS example FROM {table} t {join} WHERE NOT ({cond}) LIMIT 5"):
                print(f"        unparsed: {x['example']}")
    print("\nRecords loaded:")
    for t in RECORDS:
        n = query_dicts(dataset, f"SELECT count() AS n FROM {t}")[0]["n"] if t in tables else 0
        print(f"  {'OK ' if n else 'FIX'} {t:<34} {n:>7,} rows")
        if not n:
            bad.append(t)
    print("\nOptional records:")
    for t, what in OPTIONAL.items():
        n = query_dicts(dataset, f"SELECT count() AS n FROM {t}")[0]["n"] if t in tables else 0
        print(f"  {'OK  ' if n else 'WARN'} {t:<34} {n:>7,} rows   {'' if n else 'missing: ' + what}")
    print("\nMemo wording rules key on (0 = check the memos):")
    counts = query_dicts(dataset, "SELECT " + ", ".join(f"{q} AS c{i}" for i, (q, _) in enumerate(SILENT.values()))
                         + " FROM entries")[0]
    for i, (name, (_, what)) in enumerate(SILENT.items()):
        n = counts[f"c{i}"]
        print(f"  {'OK  ' if n else 'WARN'} {name:<46} {n:>7,}   {'' if n else 'nothing matches: ' + what}")
    if "params" in tables:
        print("\nParameters derived from this dataset (WARN = a fallback was used, check the value):")
        for r in query_dicts(dataset, "SELECT key, source, num, length(nums) + length(names) AS k, day FROM params ORDER BY key"):
            fallback = r["source"].startswith("no ")
            empty = not (r["num"] or r["k"] or str(r["day"]) > "1970-01-01")
            print(f"  {'WARN' if fallback or empty else 'OK  '} {r['key']:<26} {r['source']}{' (EMPTY)' if empty else ''}")
    return bad


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset", nargs="?", default=settings().dataset)
    bad = report(ap.parse_args().dataset)
    print("\nAll good." if not bad else f"\nNeeds a look: {', '.join(bad)}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
