"""Extract decisive facts from PBC documents and find HARD LINKS between money and a person. Free (no API calls).

Why: on Practice every confirmed culprit was tied to the money by a document, never by ledger signals alone:
  * Lucas K. Fairmore: payee setup showed the ghost employee's salary account was first paid for HIS payslip;
    change history showed he created the ghost's record; timesheet identical every month.
  * Callum E. Northwood: change history showed he filed the supplier bank notice; account holder of the new
    account was his partner (personnel file household).
Control breaches (self-approval, override) and policy-edge patterns (allowances just under 500) were decoys.

Usage:
  python extract_facts.py --db data/practice.duckdb            # all downloaded documents
  python extract_facts.py --db data/practice.duckdb --tid GJ-2025-0015702

Writes documents.facts_json and table hard_links(transaction_id, link_type, strength, person_hint, detail, document_ids).
An LLM can be added on top (e.g. for JPG receipts, documents.facts_json = {"needs_vision": true}); the rule-based
parsers cover the HTML/CSV/PDF formats seen on Practice.
"""
import argparse, csv, io, json, re
import duckdb

NAME = r'[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+'
WARNINGS = [  # phrases staff use when something is off (Practice) -> strong document signal
    (r'No delivery from .{0,60}? has been booked through stores', 'stores: no delivery booked'),
    (r'Delivered direct to site', 'requester: delivered direct to site'),
    (r'receipt total differs from the amount claimed', 'AP: receipt differs from claim'),
    (r'The amounts are as submitted', 'claimant insists on amounts'),
    (r'reissued', 'invoice said to be reissued'),
    (r'My bank details have changed', 'bank detail change request'),
    (r'asks for .{0,30}? to be dated this month', 'sales: invoice date request'),
]


def flat(t):
    return re.sub(r'\s+', ' ', t or '').strip()


def grab(pattern, t, flags=0):
    m = re.search(pattern, t, flags)
    v = m.group(1).strip() if m else None
    return None if v in (None, '', '-', 'None recorded') else v


def csv_rows(text, header_startswith):
    """Rows of the table inside a records-style CSV (metadata lines first, then a header line)."""
    lines = (text or '').splitlines()
    for i, l in enumerate(lines):
        if l.startswith(header_startswith):
            rows = list(csv.reader(io.StringIO('\n'.join(lines[i:]))))
            hdr = rows[0]
            return [dict(zip(hdr, r)) for r in rows[1:] if r and not r[0].startswith('None recorded')
                    and len(r) >= 2 and r[0] != hdr[0]]
    return []


# ----------------------------------------------------------------------------- per document type
def parse(filename, text):
    t = flat(text)
    f = {}
    if filename.startswith('payee_setup'):
        f = {'account': grab(r'Account\s*(ACCT-\d+)', t),
             'payee_name': grab(r'Payee name as keyed\s*(.+?)\s*Address as keyed', t),
             'address': grab(r'Address as keyed\s*(.+?)\s*Set up from', t),
             'set_up_from': grab(r'Set up from\s*(.+?)\s*First paid on', t),
             'first_paid_on': grab(r'First paid on\s*(\S+)', t),
             'first_payment': grab(r'First payment\s*(GJ-\d{4}-\d+)', t),
             'keyed_by': grab(r'Account entered on that payment by\s*(' + NAME + r' \(p-\d+\))', t)}
    elif filename.startswith('account_holder'):
        f = {'account': grab(r'Account\s*(ACCT-\d+)', t),
             'holder': grab(r'Account holder\s*(.+?)\s*Holder address', t),
             'address': grab(r'Holder address\s*(.+?)\s*Bank', t)}
    elif filename.startswith('personnel_file'):
        hh_part = grab(r'Emergency contacts and household(.*?)HR actions', t) or ''
        f = {'employee': grab(r'Employee\s*(' + NAME + r')\s*Person ID', t),
             'person_id': grab(r'Person ID\s*(p-\d+)', t),
             'title': grab(r'Title\s*(.+?)\s*Department', t),
             'manager': grab(r'Manager\s*(' + NAME + r' \(p-\d+\))', t),
             'hire_date': grab(r'Hire date\s*(\S+)', t),
             'leave_date': grab(r'Leave date\s*(.+?)\s*Approval limit', t),
             'home_address': grab(r'Home address\s*(.+?)\s*Payroll account', t),
             'payroll_account': grab(r'Payroll account\s*(ACCT-\d+)', t),
             'expense_account': grab(r'Expense reimbursement account\s*(ACCT-\d+)', t),
             'gross': grab(r'Monthly gross pay\s*([\d,.]+)', t),
             'household': [{'name': m[0], 'relation': m[1], 'address': m[2]} for m in re.findall(
                 r'(' + NAME + r'?)\s*(partner|spouse|sibling|parent|child|son|daughter|brother|sister|mother|'
                 r'father|relative|friend|cousin)\s*(\d+ [A-Z][a-z]+ [A-Za-z]+; [A-Za-z ]+?)(?=\s*[A-Z][a-z]+ [A-Z]\.|\s*$)',
                 hh_part)]}
    elif filename.startswith(('entry_change_history', 'vendor_change_history', 'bank_change_history')):
        f = {'onboarded_by': grab(r'Supplier onboarded by,\s*(' + NAME + r' \(p-\d+\))', text or ''),
             'changes': csv_rows(text, 'Changed at') or csv_rows(text, 'Effective on') or csv_rows(text, 'Changed on'),
             'hr_actions': csv_rows((text or '').split('HR actions on the employee record')[-1], 'HR action')
             if 'HR actions on the employee record' in (text or '') else []}
    elif filename.startswith('registry_extract'):
        f = {'entity': grab(r'Entity\s*(.+?)\s*Legal form', t),
             'address': grab(r'Registered address\s*(.+?)\s*(?:Shareholders|Members|SH|$)', t),
             'people': sorted(set(re.findall(NAME, t)))}
    elif filename.startswith('vendor_master') or filename.startswith('customer_master'):
        rows = csv_rows(text, 'Supplier ID') or csv_rows(text, 'Customer ID')
        f = rows[0] if rows else {}
    elif filename.startswith('timesheet'):
        rows = csv_rows(text, 'Period')
        pattern = {(r.get('Regular hours'), r.get('Overtime hours')) for r in rows}
        f = {'months': len(rows), 'identical_hours': len(rows) >= 4 and len(pattern) == 1}
    elif filename.startswith('entry_correspondence'):
        f = {'warnings': sorted({label for pat, label in WARNINGS if re.search(pat, t, re.I)}),
             'people': sorted(set(re.findall(NAME + r' \(p-\d+\)', t)))}
    elif filename.startswith('purchase_order'):
        f = {'requested_by': grab(r'Requested by\s*(' + NAME + r' \(p-\d+\))', t),
             'terms_days': grab(r'Payment terms\s*(\d+) days', t)}
    elif filename.startswith('goods_receipt'):
        f = {'accepted_by': grab(r'Accepted by\s*\.*:?\s*(' + NAME + r' \(p-\d+\))', t),
             'logged_by': grab(r'Logged by\s*Bay\s*Carrier\s*Site\s*\S+\s*(' + NAME + r' \(p-\d+\))', t)}
    elif filename.startswith('approval_record'):
        f = {'approved_by': grab(r'Approved by\s*(' + NAME + r' \(p-\d+\))', t),
             'receipt_signed_by': grab(r'receipt confirmation signed by\s*(p-\d+)', t)}
    elif filename.startswith('claim_form'):
        f = {'claimant': grab(r'Claimant\s*(' + NAME + r')', t),
             'total_claimed': grab(r'Total claimed\s*USD\s*([\d,.]+)', t),
             'lines': [float(x.replace(',', '')) for x in re.findall(r'\d{4}-\d{2}-\d{2}\s*([\d,]+\.\d{2})', t)]}
    elif filename.startswith('expense_receipt'):
        f = {'total': grab(r'Total\s*USD\s*([\d,.]+)', t)}
    elif filename.startswith('incentive_statement'):
        rows = csv_rows(text, 'Period,Prior year booked')
        f = rows[0] if rows else {}
    return f


# ----------------------------------------------------------------------------- hard-link checks
DOC_TYPES = ['payee_setup', 'account_holder', 'personnel_file', 'entry_change_history', 'vendor_change_history',
             'bank_change_history', 'registry_extract', 'vendor_master', 'customer_master', 'timesheet',
             'entry_correspondence', 'purchase_order', 'goods_receipt', 'approval_record', 'claim_form',
             'expense_receipt', 'incentive_statement']


def doc_type(filename):
    return next((t for t in DOC_TYPES if filename.startswith(t)), filename.split('-')[0])

def hard_links(con, tid, docs):
    """docs: list of (document_id, filename, facts). Returns list of link dicts."""
    by = {}
    for did, fn, fc in docs:
        by.setdefault(doc_type(fn), []).append((did, fn, fc))
    links = []

    def add(kind, strength, person, detail, ids):
        links.append({'transaction_id': tid, 'link_type': kind, 'strength': strength,
                      'person_hint': person, 'detail': detail, 'document_ids': ids})

    staff = {n.lower(): p for p, n in con.execute("SELECT person_id, name FROM people").fetchall()}
    personnel = [x for x in by.get('personnel_file', [])]
    subject = personnel[0][2] if personnel else {}
    household = {h['name'].lower(): h for h in subject.get('household', [])}

    # 1. salary/payment account first paid for SOMEONE ELSE (ghost employee / diverted payments)
    for did, _, f in by.get('payee_setup', []):
        fp = f.get('first_payment')
        if fp and fp != tid:
            row = con.execute("""SELECT p.person_id, p.name FROM payroll y JOIN people p USING (employee_no)
                                 WHERE y.entry_id = ?""", [fp]).fetchall()
            if row and subject.get('person_id') and row[0][0] != subject.get('person_id'):
                add('ACCOUNT_FIRST_PAID_FOR_OTHER', 'hard', f'{row[0][1]} ({row[0][0]})',
                    f"account {f.get('account')} first paid on {f.get('first_paid_on')} for {row[0][1]}'s payslip {fp}",
                    [did])
        if f.get('payee_name') == 'name as keyed on the payment' and not f.get('address'):
            add('PAYEE_WITHOUT_NAME', 'soft', None, f"account {f.get('account')} has no keyed name or address", [did])
        if f.get('keyed_by'):
            add('ACCOUNT_KEYED_BY', 'soft', f['keyed_by'], f"payee account {f.get('account')} keyed by {f['keyed_by']}", [did])

    # 2. account holder is not the payee, or is staff / household / lives at a staff member's address
    for did, _, f in by.get('account_holder', []):
        h = (f.get('holder') or '').lower()
        payee = (subject.get('employee') or '').lower()
        if h in staff and h != payee:
            add('HOLDER_IS_OTHER_STAFF', 'hard', f"{f['holder']} ({staff[h]})", f"account {f.get('account')} held by staff member", [did])
        if h in household:
            add('HOLDER_IS_HOUSEHOLD', 'hard', None, f"account held by {f['holder']} ({household[h]['relation']})", [did])
        if subject.get('home_address') and f.get('address') == subject.get('home_address') and h != payee:
            add('HOLDER_AT_SUBJECT_ADDRESS', 'hard', None, f"{f['holder']} at {f['address']}", [did])

    # 3. who created records / changed bank details / overrode controls
    for did, fn, f in by.get('entry_change_history', []) + by.get('vendor_change_history', []) + by.get('bank_change_history', []):
        for ch in f.get('changes', []):
            field = (ch.get('Field') or '') + ' ' + (ch.get('New value') or '')
            who = ch.get('Changed by')
            if re.search(r'record.*created|created', field) and who:
                add('RECORD_CREATED_BY', 'hard' if 'people' in (ch.get('Record type') or '') else 'soft', who,
                    f"{ch.get('Record')} created by {who} on {ch.get('Changed at')}", [did])
            if re.search(r'bank_notice|payroll_bank_ref|remittance', field) and who:
                add('BANK_DETAILS_CHANGED_BY', 'hard', who, f"{ch.get('Field')} {ch.get('Old value')} -> {ch.get('New value')} by {who}", [did])
            if 'overridden' in field and who:
                add('CONTROL_OVERRIDDEN_BY', 'soft', who, f"{ch.get('Field')} overridden by {who} (often the processor -- check who instructed)", [did])

    # 4. registry: owners/officers who are staff or household
    for did, _, f in by.get('registry_extract', []):
        for n in f.get('people', []):
            if n.lower() in staff:
                add('OWNER_IS_STAFF', 'hard', f'{n} ({staff[n.lower()]})', f"{f.get('entity')}: {n} in registry", [did])
            if n.lower() in household:
                add('OWNER_IS_HOUSEHOLD', 'hard', None, f"{f.get('entity')}: {n} ({household[n.lower()]['relation']})", [did])

    # 5. fabricated timesheet, staff warnings, claim vs receipts
    for did, _, f in by.get('timesheet', []):
        if f.get('identical_hours'):
            add('IDENTICAL_TIMESHEET', 'soft', None, f"same hours in all {f.get('months')} months", [did])
    for did, _, f in by.get('entry_correspondence', []):
        for w in f.get('warnings', []):
            add('STAFF_WARNING', 'soft', None, w, [did])
    claims = by.get('claim_form', [])
    receipts = [(did, f) for did, _, f in by.get('expense_receipt', []) if f.get('total')]
    if claims and receipts:
        lines = claims[0][2].get('lines', [])
        totals = [float(f['total'].replace(',', '')) for _, f in receipts]
        unmatched = [l for l in lines if not any(abs(l - x) < 0.01 for x in totals)]
        if unmatched:
            add('CLAIM_EXCEEDS_RECEIPT', 'hard' if len(receipts) == len(lines) else 'soft', claims[0][2].get('claimant'),
                f"claimed lines without matching receipt total: {unmatched}; receipts {totals}",
                [claims[0][0]] + [d for d, _ in receipts])
    return links


def process(con, tid=None):
    """Parse documents (all, or one transaction) and rebuild their hard links. Returns number of links."""
    con.execute("""CREATE TABLE IF NOT EXISTS hard_links (transaction_id VARCHAR, link_type VARCHAR, strength VARCHAR,
                   person_hint VARCHAR, detail VARCHAR, document_ids JSON)""")
    where, params = ("WHERE transaction_id = ?", [tid]) if tid else ("", [])
    rows = con.execute(f"SELECT document_id, transaction_id, filename, text FROM documents {where}", params).fetchall()
    per_tid = {}
    for did, t, fn, text in rows:
        facts = parse(fn, text) if text else {'needs_vision': True}
        con.execute("UPDATE documents SET facts_json = ? WHERE document_id = ?", [json.dumps(facts), did]).fetchall()
        per_tid.setdefault(t, []).append((did, fn, facts))
    con.execute(f"DELETE FROM hard_links {where}", params).fetchall()
    n = 0
    for t, docs in per_tid.items():
        for l in hard_links(con, t, docs):
            con.execute("INSERT INTO hard_links VALUES (?, ?, ?, ?, ?, ?)",
                        [l['transaction_id'], l['link_type'], l['strength'], l['person_hint'], l['detail'],
                         json.dumps(l['document_ids'])]).fetchall()
            n += 1
    return len(rows), n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--tid')
    a = ap.parse_args()
    con = duckdb.connect(a.db)
    docs, links = process(con, a.tid)
    print(f'{docs} documents parsed, {links} links written')
    print(con.sql("SELECT link_type, strength, count(*) n FROM hard_links GROUP BY ALL ORDER BY strength, n DESC").df().to_string(index=False))


if __name__ == '__main__':
    main()
