"""Document request queue and the extras policy (ClickHouse and the PBC client stubbed)."""

import json

from fraudster import autorun, docrequests


class _Store:
    def __init__(self):
        self.rows = {}

    def write(self, dataset, rows):
        for r in rows:
            self.rows[r["request_id"]] = dict(r)


def _stub(monkeypatch):
    store = _Store()
    monkeypatch.setattr(docrequests, "_write", store.write)
    monkeypatch.setattr(docrequests, "get", lambda d, run, rid: store.rows.get(rid))
    monkeypatch.setattr(docrequests, "ensure", lambda d: None)
    return store


class _Job:
    dataset, run_id, job_id = "practice", "r", "j"

    def __init__(self):
        self.events, self.cap_reached, self.requested = [], False, []

    def event(self, text):
        self.events.append(text)


class _Client:
    budget = 1000

    def __init__(self, cached=(), spent=0):
        self._cached, self._spent = set(cached), spent

    def cached(self, tx):
        return {} if tx in self._cached else None

    def units_spent(self):
        return self._spent


def _setup(monkeypatch, verdict="review", ledger=("GJ-1", "GJ-2", "GJ-3", "GJ-4", "GJ-5", "GJ-6")):
    store = _stub(monkeypatch)
    monkeypatch.setattr(autorun.runs, "requested", lambda d, r: {"GJ-0"})
    monkeypatch.setattr(autorun, "_annotate", lambda d, results: None)
    monkeypatch.setattr(autorun, "_verdict", lambda a, require_trial=None: (verdict, ""))
    monkeypatch.setattr(autorun, "_in_ledger", lambda d, txs: set(txs) & set(ledger))
    monkeypatch.setattr(autorun, "_allowed_next", lambda d, lead, a, entries: set(ledger))
    monkeypatch.setattr(autorun, "_read", lambda job, name, tx: None)
    monkeypatch.setattr(autorun, "_pattern_context", lambda d, lead: None)
    monkeypatch.setattr(autorun.settings(), "trial_enabled", False)
    got = []
    monkeypatch.setattr(autorun, "_request", lambda job, c, tx: got.append(tx) or True)
    monkeypatch.setattr(autorun.investigator, "assess", lambda *a, **k: {"summary": "re-assessed", "transaction_ids": []})
    return store, got


LEAD = {"lead_type": "person", "lead_id": "p-1", "lead_name": "Ann", "entries": ["GJ-0"]}


def test_live_candidate_gets_free_and_up_to_four_paid_extras_and_queues_the_rest(monkeypatch):
    store, got = _setup(monkeypatch)
    a = {"next_entries": ["GJ-1", "GJ-2", "GJ-3", "GJ-4", "GJ-5", "GJ-0", "GJ-404"],
         "trial": {"settling_entry": {"transaction_id": "GJ-6", "why": "who changed the bank details"}}}
    b, spent = autorun._extras(_Job(), _Client(cached={"GJ-5"}), LEAD, a, 2)
    assert got == ["GJ-6", "GJ-1", "GJ-2", "GJ-3", "GJ-5"]  # judge first; GJ-5 free (cached); GJ-0 held already
    assert spent == 7 and b["extra_documents"] == got
    status = {r["entry"]: (r["status"], r["asked_by"]) for r in store.rows.values()}
    assert status == {"GJ-4": ("waiting", "ai"), "GJ-404": ("rejected", "ai")}  # 5th paid one queued, invented rejected


def test_dismissed_lead_only_takes_free_documents_and_reserve_stops_paid_extras(monkeypatch):
    store, got = _setup(monkeypatch, verdict="dismissed")
    a = {"next_entries": ["GJ-1", "GJ-2"]}
    autorun._extras(_Job(), _Client(cached={"GJ-2"}), LEAD, a, 0)
    assert got == ["GJ-2"] and {r["entry"]: r["status"] for r in store.rows.values()} == {"GJ-1": "waiting"}
    store, got = _setup(monkeypatch, verdict="suggested")
    autorun._extras(_Job(), _Client(spent=850), LEAD, {"next_entries": ["GJ-1"]}, 0)  # 85 % of the cap spent
    assert got == [] and store.rows[docrequests.request_id("r", "person", "p-1", "GJ-1")]["status"] == "waiting"


def test_unfinished_lead_does_not_queue_what_the_follow_up_pass_will_ask_for(monkeypatch):
    store, got = _setup(monkeypatch, verdict="unfinished")
    autorun._extras(_Job(), _Client(), LEAD, {"next_entries": ["GJ-1"]}, 0)
    assert got == [] and store.rows == {}


def test_decide_rejects_and_sweep_picks_up_entries_requested_anyway(monkeypatch):
    store = _stub(monkeypatch)
    row = docrequests.queue("practice", "r", "j", LEAD, {"responsible_name": "Ann"}, "GJ-1", "settle", "judge", "waiting", "review")
    row2 = docrequests.queue("practice", "r", "j", LEAD, {}, "GJ-2", "settle", "ai", "waiting", "review")
    monkeypatch.setattr(docrequests, "listing", lambda d, r: {"waiting": 0, "requests": []})
    docrequests.decide("practice", "r", [row["request_id"]], approve=False)
    assert store.rows[row["request_id"]]["status"] == "rejected"
    # a decided request is never asked again
    assert docrequests.queue("practice", "r", "j", LEAD, {}, "GJ-1", "x", "ai", "waiting", "review")["status"] == "rejected"
    reworked = []
    monkeypatch.setattr(docrequests, "query_dicts", lambda d, sql, params=None: [store.rows[row2["request_id"]]])
    monkeypatch.setattr(docrequests.runs, "requested", lambda d, r: {"GJ-2"})
    monkeypatch.setattr(docrequests, "_rework_async", lambda d, r, rw: reworked.append(rw["entry"]))
    assert docrequests.sweep("practice", "r") == 1 and reworked == ["GJ-2"]
    assert json.loads(store.rows[row2["request_id"]]["lead"])["lead_id"] == "p-1"
