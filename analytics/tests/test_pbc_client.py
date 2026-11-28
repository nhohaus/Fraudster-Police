"""Offline tests for pbc_client with a mocked HTTP layer (no API calls)."""
import sys, pathlib, shutil, json, duckdb, pytest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pbc_client as pc


class R:
    def __init__(s, code, body=None, content=b'', headers=None):
        s.status_code, s._b, s.content, s.headers, s.ok = code, body, content, headers or {}, 200 <= code < 300
    def json(s): return s._b
    def raise_for_status(s):
        if not s.ok: raise RuntimeError(s.status_code)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / 't.duckdb'
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE people (person_id VARCHAR, name VARCHAR, employee_no VARCHAR)")
    con.execute("CREATE TABLE payroll (entry_id VARCHAR, employee_no VARCHAR)")
    con.execute((ROOT / 'sql' / '40_cases.sql').read_text().split('-- Evidence chain')[0])
    con.close()
    calls = []
    def fake(self, method, url, **kw):
        calls.append((method, url, kw.get('headers')))
        if url.endswith('/pbc'):
            return R(200, {'request_id': 'r1', 'status': 'ready', 'unavailable': [],
                           'documents': [{'document_id': 'd-1', 'filename': 'entry_correspondence-1.html',
                                          'content_type': 'text/html', 'download_path': '/x'},
                                         {'document_id': 'd-2', 'filename': 'dispatch_noise-1.png',
                                          'content_type': 'image/png', 'download_path': '/y'}],
                           'usage': {'metered_units': sum(1 for c in calls if c[1].endswith('/pbc'))}})
        if '/documents/' in url:
            return R(200, content=b'<p>One receipt total differs from the amount claimed</p>', headers={'X-Content-SHA256': 'abc'})
        if url.endswith('/accuse'):
            return R(200, {'correct': True, 'accusation_id': 'a-1'})
    monkeypatch.setattr(pc.requests.Session, 'request', fake)
    c = pc.AuditClue(str(db), 'practice', token='x', budget=1, files_dir=str(tmp_path / 'pbc'))
    return c, calls


def test_cache_budget_priority_and_links(client):
    c, calls = client
    c.request('GJ-1')
    c.request('GJ-1')                                   # cached: no second PBC call
    assert sum(1 for x in calls if x[1].endswith('/pbc')) == 1
    assert calls[0][2] == {'Idempotency-Key': 'practice:GJ-1'}
    assert sum(1 for x in calls if '/documents/' in x[1]) == 1   # png not in DOC_PRIORITY -> not downloaded
    with pytest.raises(RuntimeError):
        c.request('GJ-2')                               # budget 1 reached
    links = c._q("SELECT link_type, detail FROM hard_links")
    assert ('STAFF_WARNING', 'AP: receipt differs from claim') in links


def test_accuse_guards(client):
    c, _ = client
    c.request('GJ-1')
    assert c.accuse('Zara Example', '1', ['GJ-1'], ['d-1'], 'x' * 60)['correct'] is True
    with pytest.raises(AssertionError):
        c.accuse('Zara Example', '1', ['GJ-1'], ['d-404'], 'x' * 60)
