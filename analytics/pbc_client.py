"""Audit Clue API client: PBC requests with cache, budget guard and rate limiting; downloads; accusations.

Verified against the live Practice API on 2026-11-28 (same logic, run from a browser):
  * POST /api/{dataset}/pbc -> {request_id, status, documents:[{document_id, filename, content_type,
    bytes, sha256, download_path}], unavailable:[...], usage:{metered_units, ...}}
  * The same Idempotency-Key + body replays the stored answer for FREE (re-requests cost 0 units).
  * GET /api/{dataset}/usage -> {metered_units, ...};  GET /api/{dataset}/team -> results incl. found list.
  * Rate limit: 60 requests/min per team INCLUDING document downloads (and 4 concurrent).
    A full scan of all employees/suppliers is therefore impossible in practice -- request on purpose.
  * Documents are HTML, CSV, PDF (Skia-generated, text extractable with pdfplumber) and JPG (receipts).

Design:
  * One transaction ID per PBC request (the response does not map documents to IDs; >50 docs = too_broad).
  * Idempotency-Key = "<dataset>:<transaction_id>"; pbc_log checked first anyway.
  * Hard budget (--budget) on metered units.
  * Only the document types that decide cases are downloaded by default (DOC_PRIORITY); --all-docs for the rest.
  * Everything is written to DuckDB immediately (pbc_log, documents) -- never keep state only in memory.

CLI:
  export AUDIT_TOKEN=...
  python pbc_client.py --db data/practice.duckdb --dataset practice --budget 20 request GJ-2025-0007439 --case person:p-00197
  python pbc_client.py --db data/practice.duckdb --dataset practice usage
  python pbc_client.py --db data/practice.duckdb --dataset practice team
"""
import argparse, collections, json, os, pathlib, re, time
import duckdb, requests

BASE = 'https://audit-clue.exe.xyz'

# Document types that decided the Practice cases (see LESSONS.md). Matched against the filename.
DOC_PRIORITY = re.compile(
    r'payee_setup|account_holder|entry_change_history|vendor_change_history|bank_change_history|'
    r'personnel_file|registry_extract|vendor_master|customer_master|timesheet|entry_correspondence|'
    r'purchase_order|goods_receipt|approval_record|journal_voucher|claim_form|expense_receipt|'
    r'incentive_statement|bonus_plan|dispatch_record|stock_count|asset_record|contract_file|'
    r'supplier_contract|payslip|wire_instruction')


class RateLimiter:
    """At most `per_minute` requests in any rolling 60 s window (the API counts downloads too)."""
    def __init__(self, per_minute=55):
        self.per_minute, self.stamps = per_minute, collections.deque()

    def wait(self):
        while True:
            now = time.time()
            while self.stamps and now - self.stamps[0] > 60:
                self.stamps.popleft()
            if len(self.stamps) < self.per_minute:
                self.stamps.append(now)
                return
            time.sleep(60 - (now - self.stamps[0]) + 0.05)


class AuditClue:
    def __init__(self, db, dataset, token=None, budget=None, files_dir='data/pbc', per_minute=55):
        self.con = duckdb.connect(db)
        self.dataset = dataset
        self.s = requests.Session()
        self.s.headers['Authorization'] = f"Bearer {token or os.environ['AUDIT_TOKEN']}"
        self.budget = budget
        self.files = pathlib.Path(files_dir) / dataset
        self.files.mkdir(parents=True, exist_ok=True)
        self.rl = RateLimiter(per_minute)

    def _q(self, sql, params=()):
        # always drain results (newer DuckDB versions refuse new work while a result is unfinished)
        return self.con.execute(sql, list(params)).fetchall()

    # ---------------- low level ----------------
    def _call(self, method, path, **kw):
        r = None
        for attempt in range(8):
            self.rl.wait()
            r = self.s.request(method, BASE + path, timeout=60, **kw)
            if r.status_code == 429:
                time.sleep(float(r.headers.get('Retry-After', 3)))
                continue
            if r.status_code == 503:          # safe to retry with the same Idempotency-Key
                time.sleep(2 * (attempt + 1))
                continue
            return r
        r.raise_for_status()
        return r

    def units_used(self):
        r = self._call('GET', f'/api/{self.dataset}/usage')
        r.raise_for_status()
        return r.json().get('metered_units')

    def team(self):
        r = self._call('GET', f'/api/{self.dataset}/team')
        r.raise_for_status()
        return r.json()

    # ---------------- PBC ----------------
    def request(self, transaction_id, case_id=None, all_docs=False):
        """Return cached response if we already paid for this ID; otherwise request (1 unit)."""
        hit = self._q("SELECT response_json FROM pbc_log WHERE transaction_id = ? AND dataset = ?",
                      [transaction_id, self.dataset])
        if hit:
            return json.loads(hit[0][0])
        if self.budget is not None:
            used = self._q("SELECT coalesce(max(units_after), 0) FROM pbc_log WHERE dataset = ?", [self.dataset])[0][0]
            if used >= self.budget:
                raise RuntimeError(f'Budget reached: {used} units used, budget {self.budget}')
        key = f'{self.dataset}:{transaction_id}'
        r = self._call('POST', f'/api/{self.dataset}/pbc', json={'transaction_ids': [transaction_id]},
                       headers={'Idempotency-Key': key})
        body = r.json()
        status = body.get('status', 'error') if r.ok else 'rejected'
        units = (body.get('usage') or {}).get('metered_units')
        self._q("""INSERT OR REPLACE INTO pbc_log
            (transaction_id, dataset, request_id, idempotency_key, case_id, status, response_json, units_after)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [transaction_id, self.dataset, body.get('request_id'), key, case_id, status, json.dumps(body), units])
        if case_id:
            self._q("INSERT INTO case_events (case_id, actor, action, note) VALUES (?, 'pipeline', 'pbc_request', ?)",
                    [case_id, f'{transaction_id}: {status}, units after {units}'])
        if r.ok:
            for d in body.get('documents', []):
                self._q("""INSERT OR IGNORE INTO documents
                    (document_id, transaction_id, dataset, filename, content_type, sha256)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                    [d['document_id'], transaction_id, self.dataset, d['filename'], d['content_type'], d.get('sha256')])
            self.download(transaction_id, all_docs=all_docs)
            try:                                   # parse facts + hard links right away (free)
                from extract_facts import process
                process(self.con, transaction_id)
            except Exception as e:
                print(f'fact extraction failed for {transaction_id}: {e}')
        return body

    def download(self, transaction_id, all_docs=False):
        """Download documents of a transaction (no units, but each download counts toward the rate limit)."""
        docs = self._q("""SELECT document_id, filename, content_type FROM documents
                          WHERE transaction_id = ? AND dataset = ? AND local_path IS NULL""",
                       [transaction_id, self.dataset])
        for doc_id, filename, ctype in docs:
            if not all_docs and not DOC_PRIORITY.search(filename):
                continue
            r = self._call('GET', f'/api/{self.dataset}/documents/{doc_id}')
            r.raise_for_status()
            path = self.files / f'{doc_id}_{filename}'
            path.write_bytes(r.content)
            text = extract_text(path, ctype)
            facts = None if text is not None else json.dumps({'needs_vision': True})
            self._q("""UPDATE documents SET local_path = ?, sha256 = coalesce(?, sha256), text = ?,
                       facts_json = coalesce(?, facts_json), downloaded_at = current_timestamp
                       WHERE document_id = ?""",
                    [str(path), r.headers.get('X-Content-SHA256'), text, facts, doc_id])

    # ---------------- accuse ----------------
    def accuse(self, name, employee_id, transaction_ids, document_ids, reasoning, case_id=None):
        # Real checks, not asserts: asserts vanish when Python runs with -O.
        if not 1 <= len(transaction_ids) <= 100:
            raise ValueError('1..100 transaction ids')
        if not 1 <= len(document_ids) <= 20:
            raise ValueError('1..20 document ids')
        if not 50 <= len(reasoning) <= 4000:
            raise ValueError('reasoning must be 50..4000 characters')
        known = {r[0] for r in self._q("SELECT document_id FROM documents WHERE dataset = ?", [self.dataset])}
        missing = set(document_ids) - known
        if missing:
            raise ValueError(f'documents not received from PBC: {missing}')
        payload = {'name': name, 'employee_id': employee_id, 'transaction_ids': transaction_ids,
                   'document_ids': document_ids, 'reasoning': reasoning}
        r = self._call('POST', f'/api/{self.dataset}/accuse', json=payload)
        body = r.json()
        self._q("""INSERT INTO accusations (accusation_id, dataset, case_id, name, employee_id,
                   transaction_ids, document_ids, reasoning, correct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [body.get('accusation_id'), self.dataset, case_id, name, employee_id,
                 json.dumps(transaction_ids), json.dumps(document_ids), reasoning, body.get('correct')])
        if case_id:
            self._q("INSERT INTO case_events (case_id, actor, action, note) VALUES (?, 'pipeline', 'accuse', ?)",
                    [case_id, json.dumps(body)[:500]])
        return body

    def withdraw(self, accusation_id):     # Final only
        r = self._call('DELETE', f'/api/{self.dataset}/accuse/{accusation_id}')
        if r.ok:
            self._q("UPDATE accusations SET withdrawn = true WHERE accusation_id = ?", [accusation_id])
        return r.status_code


def extract_text(path, ctype):
    """Text for PDF/HTML/CSV; None for images (send those to a vision model)."""
    try:
        if 'pdf' in ctype:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                text = '\n'.join(p.extract_text() or '' for p in pdf.pages)
            return text if text.strip() else None        # scanned PDF -> vision
        if 'html' in ctype:
            from bs4 import BeautifulSoup
            return BeautifulSoup(path.read_text(errors='ignore'), 'html.parser').get_text('\n')
        if 'csv' in ctype or 'text' in ctype:
            return path.read_text(errors='ignore')
    except Exception as e:      # keep going; the file is still on disk
        return f'[text extraction failed: {e}]'
    return None


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True)
    ap.add_argument('--dataset', default='practice', choices=['practice', 'final'])
    ap.add_argument('--budget', type=int)
    ap.add_argument('--all-docs', action='store_true')
    sub = ap.add_subparsers(dest='cmd', required=True)
    rq = sub.add_parser('request'); rq.add_argument('transaction_id'); rq.add_argument('--case')
    sub.add_parser('usage'); sub.add_parser('team')
    a = ap.parse_args()
    c = AuditClue(a.db, a.dataset, budget=a.budget)
    if a.cmd == 'request':
        body = c.request(a.transaction_id, a.case, all_docs=a.all_docs)
        print(json.dumps({k: body.get(k) for k in ('status', 'usage', 'unavailable')}, indent=2))
        print(f"{len(body.get('documents', []))} documents")
    elif a.cmd == 'usage':
        print(c.units_used())
    else:
        print(json.dumps(c.team(), indent=2))
