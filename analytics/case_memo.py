"""Draft a case file (markdown) per lead from the scored database. Free: reads only the DB.

Usage:
  python case_memo.py --db data/anron.duckdb --top 10 --out out/memos          # top persons + counterparties
  python case_memo.py --db data/anron.duckdb --person p-00197 --out out/memos   # one person

A memo is a STARTING POINT for the human reviewer and for the LLM that reads the PBC documents.
It never says someone is guilty: it lists signals, innocent explanations to rule out first,
which documents to request, and the attribution checklist (knowledge / motive / outside role).
"""
import argparse, pathlib, re, duckdb

ap = argparse.ArgumentParser()
ap.add_argument('--db', required=True)
ap.add_argument('--out', default='out/memos')
ap.add_argument('--top', type=int, default=10)
ap.add_argument('--person')
ap.add_argument('--counterparty')
a = ap.parse_args()
con = duckdb.connect(a.db, read_only=True)
out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)


def rows(sql, *params):
    cur = con.execute(sql, list(params))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def md_table(items, cols):
    if not items:
        return '_none_\n'
    head = '| ' + ' | '.join(cols) + ' |\n| ' + ' | '.join('---' for _ in cols) + ' |\n'
    body = ''.join('| ' + ' | '.join(str(i.get(c, '') if i.get(c) is not None else '').replace('|', '/')
                                     for c in cols) + ' |\n' for i in items)
    return head + body


CHECKLIST = """## Attribution checklist (fill in after reading the documents)

- [ ] **Knowledge**: did this person request, approve, receive, or own the counterparty?
- [ ] **Motive / benefit**: do they gain personally, or does a target depend on it?
- [ ] **Outside role / concealment**: control bypassed, interest not declared, pressure applied?

Accuse only with at least 2 of 3 backed by a document ID. If the person only *processed* the
transaction (AP/GL/payroll clerk doing their job), find who initiated it instead.
"""


def person_memo(pid):
    p = rows("SELECT * FROM person_scores WHERE person_id = ?", pid)
    if not p:
        return None
    p = p[0]
    mgr = rows("SELECT name, title FROM people WHERE person_id = ?", p['manager_id'] or '')
    sig = rows("""SELECT sub_rule, rule_name, acfe_branch, weight, count(*) AS n, any_value(detail) AS example,
                         any_value(harmless) AS harmless, any_value(evidence) AS evidence
                  FROM signals_scored WHERE person_id = ? GROUP BY ALL ORDER BY weight DESC, n DESC""", pid)
    picks = rows("""SELECT pick, entry_id, source, posting_date, amount, entry_score, entry_rules,
                           counterparty_rules, harmless_hint, memo
                    FROM pbc_candidates WHERE lead_type = 'person' AND lead = ? ORDER BY pick""", pid)
    md = f"# Case file: {p['name']} ({pid})\n\n"
    md += f"**Role:** {p['title']}, {p['department']} · employee no {p['employee_no']}"
    md += f" · manager: {mgr[0]['name'] + ' (' + mgr[0]['title'] + ')' if mgr else '-'}\n\n"
    md += f"**Score:** {p['score']} (raw {p['raw_score']}) · {p['n_sub_rules']} rules across {p['n_branches']} ACFE branches"
    md += f" · {p['n_entries'] or 0} flagged entries · flagged amount {p['amount_flagged'] or 0:,.2f}\n\n"
    if p['processor_role']:
        md += "> **Trap warning:** this is a processing role (AP/AR/GL/payroll/stores). Signals may only show that the person did their job. Look for who initiated or approved.\n\n"
    if p['declared_interests']:
        md += f"> **Declared interest (innocent look-alike):** {p['declared_interests']}\n\n"
    md += "## Signals\n\n" + md_table(sig, ['sub_rule', 'rule_name', 'acfe_branch', 'weight', 'n', 'example']) + "\n"
    md += "## Innocent explanations to rule out first\n\n"
    md += ''.join(f"- **{s['sub_rule']}** {s['rule_name']}: {s['harmless']}\n" for s in sig if s['weight'] > 0) + "\n"
    md += "## Suggested PBC requests (max 3, one per hypothesis)\n\n"
    md += md_table(picks, ['pick', 'entry_id', 'source', 'posting_date', 'amount', 'entry_score', 'entry_rules', 'harmless_hint']) + "\n"
    md += "Documents that settle it: " + '; '.join(sorted({s['evidence'] for s in sig if s['weight'] > 0 and s['evidence'] != '-'})) + "\n\n"
    return md + CHECKLIST


def counterparty_memo(name):
    c = rows("SELECT * FROM counterparty_scores WHERE counterparty = ?", name)
    if not c:
        return None
    c = c[0]
    sig = rows("""SELECT sub_rule, rule_name, acfe_branch, weight, count(*) AS n, any_value(detail) AS example,
                         any_value(harmless) AS harmless, any_value(evidence) AS evidence, any_value(culprit_role) AS culprit_role
                  FROM signals_scored WHERE counterparty = ? GROUP BY ALL ORDER BY weight DESC, n DESC""", name)
    picks = rows("""SELECT pick, entry_id, source, posting_date, amount, entry_score, entry_rules,
                           counterparty_rules, harmless_hint
                    FROM pbc_candidates WHERE lead_type = 'counterparty' AND lead = ? ORDER BY pick""", name)
    people = rows("""SELECT p.name, p.title, count(*) AS n FROM entry_scores e JOIN people p
                     ON p.person_id IN (e.preparer_id, e.approver_id)
                     WHERE e.counterparty = ? GROUP BY ALL ORDER BY n DESC LIMIT 8""", name)
    disc = rows("""SELECT employee, nature, filed_on FROM rec_disclosures_all d
                   JOIN rec_company_supplier_list s ON s.supplier_id = d.supplier_id WHERE s.name = ?""", name)
    md = f"# Case file: {name}\n\n"
    md += f"**IDs:** supplier {c['supplier_id'] or '-'} · customer {c['customer_id'] or '-'}\n\n"
    md += f"**Score:** {c['score']} · rules {c['sub_rules']} · {c['n_entries'] or 0} flagged entries · flagged amount {c['amount_flagged'] or 0:,.2f}\n\n"
    if disc:
        md += "> **Declared interests:** " + '; '.join(f"{d['employee']} ({d['nature']}, filed {d['filed_on']})" for d in disc) + "\n\n"
    md += "## Signals\n\n" + md_table(sig, ['sub_rule', 'rule_name', 'acfe_branch', 'weight', 'n', 'example']) + "\n"
    md += "## People on these entries (in the ledger)\n\n" + md_table(people, ['name', 'title', 'n']) + "\n"
    md += "These are preparers/approvers. For billing schemes the responsible person is usually the requester, goods receiver or owner, who only appears in the PBC documents.\n\n"
    md += "## Innocent explanations to rule out first\n\n"
    md += ''.join(f"- **{s['sub_rule']}** {s['rule_name']}: {s['harmless']}\n" for s in sig if s['weight'] > 0) + "\n"
    md += "## Suggested PBC requests\n\n" + md_table(picks, ['pick', 'entry_id', 'source', 'posting_date', 'amount', 'entry_score', 'entry_rules', 'harmless_hint']) + "\n"
    md += "Typical responsible role: " + '; '.join(sorted({s['culprit_role'] for s in sig if s['weight'] > 0 and s['culprit_role'] != '-'})) + "\n\n"
    return md + CHECKLIST


def slug(s):
    return re.sub(r'[^A-Za-z0-9]+', '-', s).strip('-')[:60]


targets = []
if a.person:
    targets.append(('person', a.person))
if a.counterparty:
    targets.append(('counterparty', a.counterparty))
if not targets:
    targets += [('person', r['person_id']) for r in rows("SELECT person_id FROM person_scores LIMIT ?", a.top)]
    targets += [('counterparty', r['counterparty']) for r in rows("SELECT counterparty FROM counterparty_scores LIMIT ?", a.top)]

for kind, key in targets:
    md = person_memo(key) if kind == 'person' else counterparty_memo(key)
    if md:
        f = out / f"{kind}_{slug(key)}.md"
        f.write_text(md)
        print('wrote', f)
