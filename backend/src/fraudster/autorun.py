"""Full automated investigation for one run, driven by how many people we need to find. Never accuses.

    start(dataset, run_id, target=3)   # returns at once; the work runs in a background thread

It works down the ranked leads (4 at a time) until `target` NEW people are suggested for accusation or the
leads run out. No unit budget by default (it only cut runs short); the client's hard cap still applies.
By default it skips people the team already accused and leads examined in earlier investigations, so a new
run explores new ground and finds the people still missing (Practice 6 in total, Final 20).

Phases (progress is written to `run_jobs`, results to `run_cases`, so any instance and the UI can follow):
  1. plan     - choose hypotheses: top person and counterparty leads with their best entries to request
  2. gather   - in parallel (4 leads at a time): request the first entry (team cache first: free in real units),
                Gemini extracts facts from its documents
  3. assess   - Gemini assesses each lead on its documents; if it needs more and the lead's budget allows
                (max PER_LEAD units), request one more entry and assess again
  4. conclude - merge by responsible person; sort into suggested accusations / needs review / dismissed

A suggestion needs: a named employee, knowing involvement (they acted: requested, approved, changed, created) AND
a money link (a document ties the money to them), and confidence >= 0.6. Anything short of that goes to "needs review" with the reason. People send accusations.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
import traceback
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from itertools import zip_longest

from . import docrequests, evidence, hard_links, investigator, runs, trial
from .config import settings
from .db import client, query_dicts
from .pbc_client import BudgetExceeded, PbcClient

DDL = [
    """CREATE TABLE IF NOT EXISTS run_jobs (
        run_id String, job_id String, status LowCardinality(String), phase String, params String, progress String,
        started_at DateTime64(3), updated_at DateTime64(3), error String
    ) ENGINE = ReplacingMergeTree(updated_at) ORDER BY (run_id, job_id)""",
    """CREATE TABLE IF NOT EXISTS run_cases (
        run_id String, job_id String, case_id String, lead_type String, lead_id String, lead_name String,
        verdict LowCardinality(String), person_id String, person_name String, confidence Float64,
        reason String, assessment String, entries Array(String), updated_at DateTime64(3)
    ) ENGINE = ReplacingMergeTree(updated_at) ORDER BY (run_id, case_id)""",
    # Each lead's result, saved the moment it is done: survives crashes, stops and redeploys.
    """CREATE TABLE IF NOT EXISTS run_leads (
        run_id String, job_id String, lead_type String, lead_id String, lead_name String, spent UInt16,
        result String, at DateTime64(3)
    ) ENGINE = ReplacingMergeTree(at) ORDER BY (run_id, job_id, lead_type, lead_id)""",
    """CREATE TABLE IF NOT EXISTS run_job_stops (run_id String, job_id String, at DateTime64(3))
    ENGINE = MergeTree ORDER BY (run_id, job_id)""",
]
ALIVE_SECONDS = 300  # silence longer than this = the job is gone
HEARTBEAT_SECONDS = 60  # a running job reports at least this often while a lead is in a long step

PER_LEAD = 2
WORKERS = 10          # most leads worked on at once (early on, when many people are still missing)
MIN_WORKERS = 6       # at the end: the shared throttled client keeps requests under the rate limit anyway
NOBODY_CONFIDENCE = 0.85  # an unfinished lead with nobody named this sure in its last two assessments stops


def workers_for(missing: int) -> int:
    """Parallelism follows how many people are still missing: ~2 leads per missing person, 6..10.
    Document requests stay under the organisers' rate limit through the one shared, throttled client."""
    return max(MIN_WORKERS, min(WORKERS, 2 * max(0, missing)))
MIN_CONFIDENCE = 0.6


def _now() -> datetime:
    return datetime.fromtimestamp(time.time(), UTC)


_ready: set[str] = set()


def ensure(dataset: str) -> None:
    """Create tables once per process (not on every request)."""
    if dataset in _ready:
        return
    investigator.ensure(dataset)
    for ddl in DDL:
        client(dataset).command(ddl)
    _ready.add(dataset)


class Job:
    """Thread-safe bookkeeping for one investigation: budget, progress, events."""

    def __init__(self, dataset: str, run_id: str, params: dict):
        self.dataset, self.run_id, self.params = dataset, run_id, params
        self.job_id = uuid.uuid4().hex[:10]
        self.lock = threading.Lock()
        self.started = _now()
        used = int(runs.get(dataset, run_id)["run_units"])
        budget = params.get("budget")
        self.budget_left = max(0, int(budget) - used) if budget else 10**9  # no budget: only the client's hard cap
        self.progress = {"target": int(params.get("target", 0)), "found": 0, "leads_total": 0, "leads_done": 0, "units_used": 0, "real_units": 0, "documents": 0,
                         "suggested": 0, "review": 0, "dismissed": 0, "events": []}
        self.status, self.phase = "running", "plan"
        self.cap_reached = False
        self._steps: dict[int, tuple[str, float]] = {}  # worker thread -> (what it is doing, since)
        self._last_event = time.time()
        self._stop_checked, self._stopped = 0.0, False
        self.save("running", "plan")

    def stop_requested(self) -> bool:
        """True once a person pressed Stop (checked at most every 5 s)."""
        if not self._stopped and time.time() - self._stop_checked > 5:
            self._stop_checked = time.time()
            self._stopped = bool(query_dicts(self.dataset, "SELECT 1 FROM run_job_stops WHERE job_id = {j:String} LIMIT 1",
                                             {"j": self.job_id}))
        return self._stopped

    @contextmanager
    def step(self, label: str):
        """Mark a long step (request, AI reading, assessment, trial) so the heartbeat can report it."""
        me = threading.get_ident()
        with self.lock:
            self._steps[me] = (label, time.time())
        try:
            yield
        finally:
            with self.lock:
                self._steps.pop(me, None)

    def heartbeat(self, every: float = HEARTBEAT_SECONDS) -> None:
        """Background: while the job runs, a "still working" event whenever nothing was reported for `every` s."""
        while self.status == "running":
            time.sleep(min(every / 3, 20))
            with self.lock:
                quiet = time.time() - self._last_event
                steps = sorted(self._steps.values(), key=lambda s: s[1])
            if steps and quiet >= every:
                now = time.time()
                self.event("Still working: " + "; ".join(f"{label} ({int(now - since)} s)" for label, since in steps[:4]))

    def event(self, text: str) -> None:
        with self.lock:
            self._last_event = time.time()
            self.progress["events"] = ([*self.progress["events"], {"at": _now().strftime("%H:%M:%S"), "text": text}])[-80:]
        self.save(self.status, self.phase)  # persist at once so the UI moves live

    def reserve(self, n: int = 1) -> bool:
        with self.lock:
            if self.budget_left >= n:
                self.budget_left -= n
                return True
            return False

    def bump(self, **kw: int) -> None:
        with self.lock:
            for k, v in kw.items():
                self.progress[k] = self.progress.get(k, 0) + v

    def save(self, status: str, phase: str, error: str = "") -> None:
        with self.lock:
            self.status, self.phase = status, phase
            progress = json.dumps(self.progress)
        client(self.dataset).insert("run_jobs", [[self.run_id, self.job_id, status, phase, json.dumps(self.params), progress,
                                                  self.started, _now(), error]],
                                    column_names=["run_id", "job_id", "status", "phase", "params", "progress",
                                                  "started_at", "updated_at", "error"])


# ---------- phases ----------
def accused_people(dataset: str) -> dict[str, int | None]:
    """People the team already accused (any run, withdrawn ones excluded) -> latest result (1 correct, 0 wrong, None pending)."""
    runs.ensure(dataset)
    return {r["person_id"]: r["correct"] for r in query_dicts(
        dataset, f"SELECT person_id, argMax(correct, at) AS correct FROM run_accusations WHERE person_id != '' AND {runs.NOT_WITHDRAWN} GROUP BY person_id")}


def _examined_leads(dataset: str, job_id: str) -> set[tuple[str, str]]:
    """Leads already worked on in earlier investigations, including earlier ones in the same run, so a stopped or
    interrupted run that is started again continues where it left off."""
    return {(r["lead_type"], r["lead_id"]) for r in query_dicts(
        dataset, "SELECT DISTINCT lead_type, lead_id FROM run_leads WHERE job_id != {j:String}", {"j": job_id})}


def _examined_entries(dataset: str, job_id: str) -> set[str]:
    """Entries requested by leads of earlier investigations (each lead requests its first `spent` entries)."""
    out: set[str] = set()
    for r in query_dicts(dataset, "SELECT result FROM run_leads FINAL WHERE job_id != {j:String}", {"j": job_id}):
        res = json.loads(r["result"])
        out.update(res.get("entries", [])[: int(res.get("spent") or 0)])
    return out


COVERAGE_ROUNDS = 3  # the top hypotheses of every fraud branch are planned before anything else


def _order(streams: list[list[dict]], head: int) -> list[dict]:
    """Coverage first, then score: the first `head` items of every stream round-robin (so a big branch such as
    Billing cannot crowd out the one stock write-off or price-drift hypothesis), then the first stream (leads by
    person / counterparty score) alternating with the remaining hypotheses, still round-robin by branch: branch
    scores are not comparable (expense rules weigh less than billing rules), ranks within a branch are."""
    out = [s[i] for i in range(head) for s in streams if i < len(s)]
    by_score = streams[0][head:] if streams else []
    tails = [s[head:] for s in streams[1:]]
    rest = [t[i] for i in range(max(map(len, tails), default=0)) for t in tails if i < len(t)]
    for i in range(max(len(by_score), len(rest))):
        out += [x[i] for x in (by_score, rest) if i < len(x)]
    return out


def plan_leads(streams: list[list[dict]], n: int, skip_people: set[str], skip_leads: set[tuple[str, str]],
               skip_entries: set[str], head: int = COVERAGE_ROUNDS) -> list[dict]:
    """Merge lead streams into one plan of at most n leads (pure: no database, so it is unit-tested).

    streams: streams[0] = leads by person / counterparty score; then one stream per fraud branch (from
             `hypotheses`, best first). Items: {lead_type, lead_id, lead_name, score, branches, entries}.
    One lead per target: a target reached again through another branch gets that branch's best entry as its
    second entry (the second unit then tests the other scheme rather than a weaker entry of the same one).
    No two leads start with the same entry.
    new_only (skip_*): people already accused are skipped and entries requested by earlier leads are dropped.
    A target examined before is not lost: it comes back in a second tier after every fresh target, but only
    with an entry nobody has tested yet (the earlier lead may have requested the wrong entry, e.g. the expense
    claim of a person whose scheme runs through a supplier)."""
    def usable(h: dict) -> dict | None:
        if h["lead_type"] == "person" and h["lead_id"] in skip_people:
            return None
        # Document-actor leads re-read entries already held on purpose (free): only they bypass skip_entries.
        entries = [e for e in h.get("entries", []) if e and (h.get("reuse_held") or e not in skip_entries)]
        return {**h, "entries": entries, "branches": list(h.get("branches", []))} if entries else None

    tiers: list[list[list[dict]]] = [[], []]  # fresh targets, then targets examined before
    for stream in streams:
        kept = [u for u in map(usable, stream) if u]
        # Document-actor leads cost no units, so they stay in the first tier even if the person was examined.
        again = [(h["lead_type"], h["lead_id"]) in skip_leads and not h.get("reuse_held") for h in kept]
        tiers[0].append([h for h, a in zip(kept, again, strict=True) if not a])
        tiers[1].append([h for h, a in zip(kept, again, strict=True) if a])

    leads: dict[tuple[str, str], dict] = {}
    seen: set[str] = set()
    for h in [*_order(tiers[0], head), *_order(tiers[1], head)]:
        key = (h["lead_type"], h["lead_id"])
        entries = [e for e in h["entries"] if e not in seen]
        if not entries:
            continue
        if key in leads:
            lead = leads[key]
            lead["entries"] = list(dict.fromkeys([lead["entries"][0], entries[0], *lead["entries"][1:], *entries[1:]]))
            lead["branches"] += [b for b in h["branches"] if b not in lead["branches"]]
        else:
            leads[key] = {**h, "entries": entries}
        seen.add(entries[0])  # the first entry is what gets requested: never test it twice under two leads
    return list(leads.values())[:n]


def _document_actors(dataset: str) -> list[dict]:
    """People the documents we already hold show ACTING (changed bank details, created a record, onboarded a
    supplier, accepted their own order, reactivated a leaver, claimed more than the receipt), from the free
    rule-based `hard_links`. Many have no ledger score at all: the clerk is on the ledger line, the person behind
    it only in the documents (processors included: a documented act outweighs volume). Their entries are held already, so re-assessing them for this person costs no units;
    their scored picks (if any) come after. Ranked by distinct kinds of act, then entries."""
    try:
        rows = query_dicts(dataset, f"""
            SELECT extract(h.person_hint, 'p-[0-9]+') AS pid, any(p.name) AS name,
                   uniqExact(h.link_type) AS kinds, groupUniqArray(h.transaction_id) AS txs
            FROM {hard_links.current_sql()} h JOIN people p ON p.person_id = extract(h.person_hint, 'p-[0-9]+')
            WHERE h.link_type IN {{t:Array(String)}}
            GROUP BY pid ORDER BY kinds DESC, length(txs) DESC, pid""", {"t": sorted(ACTOR_LINKS)})
    except Exception:  # noqa: BLE001 - no documents read yet in this database: no such stream
        return []
    return [{"lead_type": "person", "lead_id": r["pid"], "lead_name": r["name"], "score": 10.0 * r["kinds"],
             "branches": ["Document actor"], "entries": sorted(r["txs"])[:3], "reuse_held": True} for r in rows]


def _plan(job: Job) -> list[dict]:
    """Hypotheses, one stream per fraud branch (fraud type x target from the `hypotheses` table), plus the
    strongest counterparty and person leads by score, interleaved as before (billing schemes hide behind suppliers;
    processors are skipped as leads because they collect signals by volume, and so are people whose only ledger
    signals are control breaches with no money link: never accused on that alone, so not worth units; the same
    holds for the Control override branch). Pattern hypotheses (e.g. stock write-offs, no person or counterparty
    named) become leads of type 'pattern' with the rule as id.
    With new_only, people already accused are skipped and entries examined in earlier investigations are not
    requested again (see plan_leads)."""
    n = int(job.params["max_leads"])
    new_only = bool(job.params.get("new_only"))
    skip_people = set(accused_people(job.dataset)) if new_only else set()
    skip_leads = _examined_leads(job.dataset, job.job_id) if new_only else set()
    skip_entries = _examined_entries(job.dataset, job.job_id) if new_only else set()
    picks = query_dicts(job.dataset, "SELECT lead_type, lead_id, entry_number FROM pbc_candidates ORDER BY lead_type, lead_id, pick")
    by_lead: dict[tuple, list[str]] = {}
    for p in picks:
        by_lead.setdefault((p["lead_type"], p["lead_id"]), []).append(p["entry_number"])
    # People never worth a lead of their own (processors, control-breach-only): same rule for every stream.
    bystanders = {r["person_id"] for r in query_dicts(job.dataset, """
        SELECT person_id FROM person_scores WHERE is_processor OR control_breach_only""")}

    hyps = query_dicts(job.dataset, """
        SELECT acfe_branch, target_type AS lead_type, target_id AS lead_id, target_name AS lead_name, score, entries
        FROM hypotheses WHERE NOT control_breach_only AND notEmpty(entries)
        ORDER BY acfe_branch, rank_in_branch""")
    branches: dict[str, list[dict]] = {}
    for h in hyps:
        if h["lead_type"] == "person" and h["lead_id"] in bystanders:
            continue
        extra = by_lead.get((h["lead_type"], h["lead_id"]), [])
        branches.setdefault(h["acfe_branch"], []).append(
            {"lead_type": h["lead_type"], "lead_id": h["lead_id"], "lead_name": h["lead_name"], "score": h["score"],
             "branches": [h["acfe_branch"]], "entries": [*h["entries"], *[e for e in extra if e not in h["entries"]]]})

    people = query_dicts(job.dataset, """
        SELECT 'person' AS lead_type, person_id AS lead_id, name AS lead_name, score FROM person_scores
        WHERE NOT is_processor AND NOT control_breach_only ORDER BY score DESC""")
    cps = query_dicts(job.dataset, """
        SELECT 'counterparty' AS lead_type, counterparty AS lead_id, counterparty AS lead_name, score FROM counterparty_scores
        ORDER BY score DESC""")
    # No LIMIT before the new_only filters and zip_longest, not zip: a plain zip stopped at the shorter list, so
    # once the people ran out most counterparties (incl. the unlisted wire payees) were never planned.
    scored = [lead for pair in zip_longest(cps, people) for lead in pair if lead]
    for lead in scored:
        lead["entries"] = by_lead.get((lead["lead_type"], lead["lead_id"]), [])
        lead["branches"] = ["Score"]
    # The score stream goes first so the strongest leads by score still start the run.
    try:  # links parsed by an older version are invisible to _document_actors: bring them up to date first
        if (n_fresh := hard_links.refresh_stale(job.dataset)):
            job.event(f"Re-read {n_fresh} held entries with the current document rules")
    except Exception as e:  # noqa: BLE001 - planning goes on with what is current
        print(f"[autorun] refresh of held links failed: {e}")
    return plan_leads([scored, _document_actors(job.dataset), *branches.values()], n, skip_people, skip_leads,
                      skip_entries)


def discovered_actors(r: dict, known: set[tuple[str, str]], skip_people: set[str]) -> list[dict]:
    """People the documents of a finished lead show ACTING who have no lead yet: free 'Document actor' leads over
    the entries already held (control_breach_only does not block them: the documents outrank the ledger score)."""
    a = r.get("assessment") or {}
    done = {p.get("responsible_person_id") for p in persons(a)} - {None, ""}
    by: dict[str, dict] = {}
    for x in a.get("links") or []:
        if x.get("link_type") not in DISCOVERY_LINKS:
            continue
        ids = _PID.findall(x.get("person_hint") or "")
        if not ids or ids[0] in done or ids[0] in skip_people or ("person", ids[0]) in known:
            continue
        lead = by.setdefault(ids[0], {"lead_type": "person", "lead_id": ids[0],
                                      "lead_name": (x.get("person_hint") or "").split(" (")[0], "score": 0.0,
                                      "branches": ["Document actor"], "entries": [], "reuse_held": True,
                                      "discovered_by": r.get("lead_name", "")})
        if x.get("transaction_id") and x["transaction_id"] not in lead["entries"]:
            lead["entries"].append(x["transaction_id"])
        lead["score"] += 10.0
    return sorted((v for v in by.values() if v["entries"]), key=lambda v: -v["score"])


def pattern_actors(dataset: str, results: list[dict], raised: set[tuple[str, str]]) -> list[dict]:
    """People who are the documented actor of the SAME kind of act on >= PATTERN_MIN_ENTRIES entries across
    >= PATTERN_MIN_COUNTERPARTIES counterparties, over every lead of the run (dismissed ones included). Each becomes
    a free 'Pattern actor' lead over those held entries, assessed on the whole pattern. Processors are not exempt:
    a documented act repeated across cases outweighs volume. `raised` holds (person_id, link_type) already raised."""
    acts: dict[tuple[str, str], dict] = {}
    for r in results:
        for x in (r.get("assessment") or {}).get("links") or []:
            ids = _PID.findall(x.get("person_hint") or "")
            if x.get("link_type") in PATTERN_LINKS and ids and x.get("transaction_id"):
                g = acts.setdefault((ids[0], x["link_type"]), {"name": (x.get("person_hint") or "").split(" (")[0],
                                                                "entries": set(), "leads": set()})
                g["entries"].add(x["transaction_id"])
                g["leads"].add(r.get("lead_name", ""))
    groups = {k: g for k, g in acts.items() if len(g["entries"]) >= PATTERN_MIN_ENTRIES and k not in raised}
    if not groups:
        return []
    txs = sorted({t for g in groups.values() for t in g["entries"]})
    cp = {}
    try:
        for row in query_dicts(dataset, "SELECT entry_number, any(counterparty) AS cp FROM entry_counterparty "
                                        "WHERE entry_number IN {t:Array(String)} GROUP BY entry_number", {"t": txs}):
            cp[row["entry_number"]] = row["cp"]
    except Exception as e:  # noqa: BLE001 - counterparty view missing: count the leads instead
        print(f"[autorun] counterparties for patterns unavailable: {e}")
    out = []
    for (pid, kind), g in groups.items():
        cps = sorted({cp.get(t) or "" for t in g["entries"]} - {""}) or sorted(g["leads"])
        if len(cps) < PATTERN_MIN_COUNTERPARTIES:
            continue
        entries = sorted(g["entries"])
        out.append({"lead_type": "person", "lead_id": pid, "lead_name": g["name"], "score": 10.0 * len(entries),
                    "branches": ["Pattern actor"], "entries": entries, "reuse_held": True,
                    "pattern": {"act": kind, "entries": entries, "counterparties": cps,
                                "seen_in_leads": sorted(g["leads"])}})
    return sorted(out, key=lambda x: -x["score"])


REQUESTER_WARNINGS = {"stores: no delivery booked", "requester: delivered direct to site"}
OWNERSHIP_LINKS = {"OWNER_IS_STAFF", "OWNER_IS_HOUSEHOLD", "HOLDER_IS_HOUSEHOLD", "HOLDER_AT_STAFF_ADDRESS",
                   "HOLDER_IS_OTHER_STAFF", "DIVERTED_TO_OTHER_HOLDER"}
FAST_OR_SPLIT = {"R01", "R01b", "R04"}  # paid unusually fast / orders just under an approval limit


def requester_actors(dataset: str, results: list[dict], raised: set[tuple[str, str]]) -> list[dict]:
    """The organisers' purchasing pattern, as ONE composite person lead on the REQUESTER (never the AP clerk who
    keyed the invoice): the person who requested an order and accepted the goods themselves (REQUESTED_AND_ACCEPTED),
    plus whatever else points the same way on those entries: stores warnings ("delivered direct to site", no stores
    log), the same person onboarding the supplier, fast payment or orders just under an approval limit (ledger), and
    a registry owner / account holder in their household or at their home address (checked automatically by the
    document links: staff_households, personnel files). Raised once per person, over every lead of the run."""
    by_tx: dict[str, list[dict]] = {}
    for r in results:
        for x in (r.get("assessment") or {}).get("links") or []:
            if x.get("transaction_id"):
                by_tx.setdefault(x["transaction_id"], []).append(x)
    req: dict[str, dict] = {}
    for tx, xs in by_tx.items():
        for x in xs:
            ids = _PID.findall(x.get("person_hint") or "")
            if x.get("link_type") == "REQUESTED_AND_ACCEPTED" and ids and (ids[0], "REQUESTER") not in raised:
                g = req.setdefault(ids[0], {"name": (x.get("person_hint") or "").split(" (")[0], "entries": set(),
                                            "warnings": set(), "onboarded": set(), "ownership": []})
                g["entries"].add(tx)
    if not req:
        return []
    cps: dict[str, str] = {}
    rules: dict[str, set[str]] = {}
    txs = sorted({t for g in req.values() for t in g["entries"]})
    try:
        for row in query_dicts(dataset, "SELECT entry_number, any(counterparty) AS cp FROM entry_counterparty "
                                        "WHERE entry_number IN {t:Array(String)} GROUP BY entry_number", {"t": txs}):
            cps[row["entry_number"]] = row["cp"]
        mine = sorted(set(cps.values()) - {""})
        for row in query_dicts(dataset, """SELECT cp, groupUniqArray(rule) AS rules FROM signals_scored
                                           WHERE cp IN {c:Array(String)} AND rule IN {r:Array(String)} GROUP BY cp""",
                               {"c": mine, "r": sorted(FAST_OR_SPLIT)}):
            rules[row["cp"]] = set(row["rules"])
    except Exception as e:  # noqa: BLE001 - pipeline tables missing (tests): the document part still counts
        print(f"[autorun] requester ledger signals unavailable: {e}")
    out = []
    for pid, g in req.items():
        my_cps = {cps.get(t) or "" for t in g["entries"]} - {""}
        for tx, xs in by_tx.items():
            same = tx in g["entries"] or (cps.get(tx) or "") in my_cps
            for x in xs if same else []:
                named = pid in _PID.findall(x.get("person_hint") or "")
                if x.get("link_type") == "STAFF_WARNING" and x.get("detail") in REQUESTER_WARNINGS and tx in g["entries"]:
                    g["warnings"].add(x["detail"])
                elif x.get("link_type") == "SUPPLIER_ONBOARDED_BY" and named:
                    g["onboarded"].add(cps.get(tx) or tx)
                elif x.get("link_type") in OWNERSHIP_LINKS and named:
                    g["ownership"].append(f"{x['link_type']}: {x.get('detail', '')[:160]}")
        ledger = sorted(set().union(*[rules.get(c, set()) for c in my_cps])) if my_cps else []
        points = ["requested the order and accepted the goods themselves"]
        points += sorted(g["warnings"])  # "stores: no delivery booked", "requester: delivered direct to site"
        points += [f"onboarded the supplier {c} themselves" for c in sorted(g["onboarded"])]
        points += [f"ledger: {r} on the supplier" for r in ledger]
        if len(points) < 2 and not g["ownership"]:
            continue  # self-acceptance alone is common in small teams: it needs a second point
        entries = sorted(g["entries"])
        out.append({"lead_type": "person", "lead_id": pid, "lead_name": g["name"], "score": 10.0 * len(points),
                    "branches": ["Requester"], "entries": entries, "reuse_held": True,
                    "pattern": {"act": "REQUESTED_AND_ACCEPTED", "entries": entries, "counterparties": sorted(my_cps),
                                "seen_in_leads": [], "requester": {"points": points, "ownership": g["ownership"]}}})
    return sorted(out, key=lambda x: -x["score"])


def role_normal(dataset: str, pid: str, act: str, count: int) -> dict:
    """How often peers with the same title are the documented actor of the same act (in the documents held so
    far), so "normal for the role" is tested rather than assumed."""
    try:
        me = query_dicts(dataset, "SELECT title FROM people WHERE person_id = {p:String}", {"p": pid})
        title = me[0]["title"] if me else ""
        peers = query_dicts(dataset, "SELECT person_id, name FROM people WHERE title = {t:String} AND person_id != {p:String}",
                            {"t": title, "p": pid}) if title else []
        counts = {r["pid"]: r["n"] for r in query_dicts(dataset, f"""
            SELECT extract(person_hint, 'p-[0-9]+') AS pid, uniqExact(transaction_id) AS n FROM {hard_links.current_sql()} h
            WHERE link_type = {{k:String}} AND extract(person_hint, 'p-[0-9]+') IN {{ps:Array(String)}} GROUP BY pid""",
            {"k": act, "ps": [p["person_id"] for p in peers] or [""]})}
    except Exception as e:  # noqa: BLE001
        return {"act": act, "count": count, "note": f"peer comparison unavailable ({e})"}
    peer = {p["name"]: int(counts.get(p["person_id"], 0)) for p in peers}
    avg = sum(peer.values()) / len(peer) if peer else None
    return {"act": act, "title": title, "count": count, "peers": peer, "peer_average": avg,
            "ratio_to_peers": round(count / avg, 1) if avg else None,
            "basis": "documents held so far in this dataset"}


def followups(results: list[dict], done: set[tuple[str, str]], verdict=None) -> list[dict]:
    """Unfinished leads (the AI still wanted documents when the lead's units ran out) as follow-up leads:
    re-assess with what is held, then up to PER_LEAD more of the entries the AI named (or the lead's remaining
    picks). Tier "a" (deepen first): a named person whose act is documented; tier "d" (after every planned lead):
    nobody named, or no documented act. Best first within a tier."""
    verdict = verdict or _verdict
    out = []
    for r in results:
        key = (r["lead_type"], r["lead_id"])
        if key in done or r.get("followup"):
            continue
        if verdict(r["assessment"])[0] != "unfinished":
            continue
        spent = int(r.get("spent") or 0)
        a = r["assessment"]
        tier = "a" if a.get("responsible_person_id") and _acted(a)[0] else "d"
        out.append({**{k: v for k, v in r.items() if k not in ("assessment", "spent")}, "followup": True, "tier": tier,
                    "prior_spent": spent, "confidence": float(r["assessment"].get("confidence") or 0),
                    "entries": list(dict.fromkeys([*r.get("entries", [])[:spent], *(r["assessment"].get("next_entries") or []),
                                                   *r.get("entries", [])[spent:]]))})
    return sorted(out, key=lambda x: (x["tier"], -x["confidence"]))


def next_lead(planned: list[dict], actors: list[dict], results: list[dict], followed: set[tuple[str, str]],
              verdict=None) -> dict | None:
    """One priority queue, re-ranked after every lead ("deepen before widen"): (a) unfinished leads with a named
    person whose act is documented, (b) new document / pattern actor leads (free), (c) the planned leads in their
    interleaved order, (d) the other unfinished leads. Live candidates (suggested / review) get their settling and
    extra documents inside their own lead, straight after the assessment (see _try and _extras)."""
    ups = followups(results, followed, verdict)
    if ups and ups[0]["tier"] == "a":
        return ups[0]
    if actors:
        return actors.pop(0)
    if planned:
        return planned.pop(0)
    return ups[0] if ups else None


def _named(a: dict) -> str:
    return a.get("responsible_person_id") or a.get("responsible_name") or ""


def _seen(a: dict) -> dict:
    """One assessment, as the lead's history keeps it."""
    return {"person": _named(a), "confidence": float(a.get("confidence") or 0), "recommendation": a.get("recommendation")}


def _says_nobody(h: dict) -> bool:
    return not h.get("person") and float(h.get("confidence") or 0) >= NOBODY_CONFIDENCE


def _stop_if_nobody(a: dict, history: list[dict]) -> bool:
    """An unfinished lead whose last two assessments named nobody at >= NOBODY_CONFIDENCE stops (dismissed with
    that reason) instead of asking for more documents."""
    if (a.get("recommendation") == "request_more" and not _named(a) and len(history) >= 2
            and all(_says_nobody(h) for h in history[-2:])):
        sure = ", ".join(f"{float(h.get('confidence') or 0):.0%}" for h in history[-2:])
        a["stopped_nobody"] = (f"stopped: the last two assessments found nobody responsible ({sure}); "
                               "not asking for more documents")
        return True
    return False


def _request(job: Job, client_: PbcClient, tx: str) -> bool:
    """Request one entry for this run if the budget allows. True if its documents are now held."""
    if tx in runs.requested(job.dataset, job.run_id):
        return True
    if not job.reserve():
        return False
    was_cached = client_.cached(tx) is not None
    try:
        with _step(job, f"requesting {tx}"):
            res = client_.fetch([tx])
    except BudgetExceeded as e:  # the client's hard unit cap: no more new entries in this process
        if not job.cap_reached:
            job.cap_reached = True
            job.event(f"Unit cap reached ({e}); finishing the leads in flight with the documents we hold")
        return False
    runs.record(job.dataset, job.run_id, res)
    ok = bool(res) and res[0].status == "ready"
    job.bump(units_used=1, real_units=0 if was_cached else int(ok), documents=len(res[0].documents) if ok else 0)
    return ok


def _pattern_context(dataset: str, lead: dict) -> dict | None:
    """For a pattern lead: the pattern plus the role normal, handed to the assessment (and so to the trial)."""
    p = lead.get("pattern")
    if not p:
        return None
    return {**p, "role_normal": role_normal(dataset, lead["lead_id"], p["act"], len(p["entries"]))}


def _step(job, label: str):
    """job.step(label) when the job has one (tests pass light stand-ins)."""
    return job.step(label) if hasattr(job, "step") else nullcontext()


def _read(job: Job, name: str, tx: str) -> None:
    """AI reading of a requested entry. A failure (download or Gemini limits) must not lose the lead and its spent
    unit: the assessment falls back to the rule-based links, and the reading is retried next time it is read."""
    try:
        with _step(job, f"{name}: reading the documents of {tx}"):
            evidence.extract(job.dataset, tx)
    except Exception as e:  # noqa: BLE001
        job.event(f"{name}: reading {tx} failed ({str(e)[:120]}); continuing with rule-based links")


def _work_lead(job: Job, client_: PbcClient, lead: dict) -> dict:
    name = lead["lead_name"]
    spent, entries, assessment = 0, list(lead["entries"]), None
    history = list(lead.get("history") or [])  # earlier assessments of this lead (a follow-up continues them)
    if lead.get("followup"):  # a second look at an unfinished lead: first re-assess with what is held now
        with _step(job, f"{name}: re-assessing with the documents held now"):
            assessment = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name, set(entries))
        history.append(_seen(assessment))
        job.event(f"{name}: follow-up -> {assessment.get('summary', '')}")
        if assessment.get("recommendation") == "request_more":
            entries = _next_entries(job.dataset, lead, assessment, entries)
    rounds = PER_LEAD if not lead.get("followup") or (assessment or {}).get("recommendation") == "request_more" else 0
    if assessment is not None and _stop_if_nobody(assessment, history):
        rounds = 0
        job.event(f"{name}: {assessment['stopped_nobody']}")
    for _ in range(rounds):
        tx = next((e for e in entries if e not in runs.requested(job.dataset, job.run_id)), None)
        if tx is None or job.stop_requested():
            break
        job.event(f"{name}: requesting {tx}")
        if not _request(job, client_, tx):
            job.event(f"{name}: budget used up before {tx}")
            break
        spent += 1
        _read(job, name, tx)
        with _step(job, f"{name}: assessing"):
            assessment = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name, set(entries),
                                             pattern=_pattern_context(job.dataset, lead))
        history.append(_seen(assessment))
        job.event(f"{name}: {tx} -> {assessment.get('summary', '')}")
        if assessment.get("recommendation") != "request_more":
            break
        if _stop_if_nobody(assessment, history):
            job.event(f"{name}: {assessment['stopped_nobody']}")
            break
        entries = _next_entries(job.dataset, lead, assessment, entries)
    if assessment is None:  # nothing requested (budget/stop) but maybe documents already held
        with _step(job, f"{name}: assessing"):
            assessment = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name, set(entries),
                                             pattern=_pattern_context(job.dataset, lead))
        history.append(_seen(assessment))
    if not assessment.get("stopped_nobody") and _stop_if_nobody(assessment, history):
        job.event(f"{name}: {assessment['stopped_nobody']}")
    try:
        _annotate(job.dataset, [{"assessment": assessment}])
        assessment, spent = _profile(job, client_, lead, assessment, spent)
    except Exception as e:  # noqa: BLE001 - a bonus: never lose the lead over it
        job.event(f"{name}: personnel file step skipped ({str(e)[:120]})")
    assessment, spent = _try(job, client_, lead, assessment, spent)
    try:
        assessment, spent = _extras(job, client_, lead, assessment, spent)
    except Exception as e:  # noqa: BLE001 - extras are a bonus: never lose the lead over them
        job.event(f"{name}: extra documents skipped ({str(e)[:120]})")
    spent += int(lead.get("prior_spent") or 0)  # a follow-up continues the earlier result of the same lead
    result = {**lead, "assessment": assessment, "spent": spent, "history": history}
    client(job.dataset).insert("run_leads", [[job.run_id, job.job_id, lead["lead_type"], lead["lead_id"], name, spent,
                                              json.dumps(result, default=str), _now()]],
                               column_names=["run_id", "job_id", "lead_type", "lead_id", "lead_name", "spent", "result", "at"])
    return result


def _allowed_next(dataset: str, lead: dict, a: dict, entries: list[str]) -> set[str]:
    """Entries the model may ask for next: the lead's and the named person's entries, entries the held documents
    quote (a first payment, a credit note journal), and the flagged entries of staff the documents name. Never an
    id that is neither in the ledger nor in a document."""
    allowed = set(entries) | investigator._lead_entries(dataset, lead["lead_type"], lead["lead_id"])
    allowed |= set(a.get("mentioned_entries") or [])
    for pid in {a.get("responsible_person_id") or "", *(a.get("named_people") or [])[:10]} - {""}:
        allowed |= investigator._lead_entries(dataset, "person", pid)
    return allowed


def _next_entries(dataset: str, lead: dict, a: dict, entries: list[str]) -> list[str]:
    """The model's next entries first (else the static picks always win), but only allowed ones (see above)."""
    allowed = _allowed_next(dataset, lead, a, entries)
    nxt = [e for e in a.get("next_entries", []) if e in allowed and e not in entries]
    return nxt + entries


def _in_ledger(dataset: str, txs: list[str]) -> set[str]:
    if not txs:
        return set()
    return {r["entry_number"] for r in query_dicts(dataset, "SELECT entry_number FROM entries WHERE entry_number IN {t:Array(String)}",
                                                   {"t": txs})}


def _reserve_reached(client_: PbcClient) -> bool:
    """Automatic paid extras stop once real spend reaches RESERVE_SHARE of the client's unit cap."""
    try:
        return client_.units_spent() >= docrequests.RESERVE_SHARE * client_.budget
    except Exception:  # noqa: BLE001 - unknown spend: be careful
        return True


def _extras(job: Job, client_: PbcClient, lead: dict, a: dict, spent: int) -> tuple[dict, int]:
    """Extra supporting documents by policy (see docrequests): free ones always, up to EXTRA_PER_LEAD paid ones for
    a live candidate (suggested / review) while the run is under the reserve, everything else to the queue. If
    anything new arrived, re-assess (and re-try) the lead once."""
    name = lead["lead_name"]
    if a.get("stopped_nobody"):  # nobody to look for: no extras, nothing for a person to decide
        return a, spent
    _annotate(job.dataset, [{"assessment": a}])
    verdict = _verdict(a, require_trial=False)[0]
    held = runs.requested(job.dataset, job.run_id)
    why = (a.get("reasoning") or "")[:200]
    wanted = [(e, "ai", f"the AI wants it to settle: {why}") for e in a.get("next_entries") or []]
    settle = (a.get("trial") or {}).get("settling_entry") or {}
    if settle.get("transaction_id"):
        wanted.insert(0, (settle["transaction_id"], "judge", settle.get("why") or "the judge named it to settle the case"))
    seen, todo = set(held), []
    for e, by, r in wanted:
        if e and e not in seen:
            seen.add(e)
            todo.append((e, by, r))
    if not todo:
        return a, spent
    real = _in_ledger(job.dataset, [e for e, _, _ in todo])
    allowed = _allowed_next(job.dataset, lead, a, list(lead.get("entries") or []))
    live = verdict in ("suggested", "review")
    unfinished = verdict == "unfinished" and not lead.get("followup")  # the follow-up pass asks for those itself
    got, paid, free = [], 0, 0
    for e, by, r in todo:
        if e not in real:
            docrequests.queue(job.dataset, job.run_id, job.job_id, lead, a, e, r, by, "rejected", verdict, 0,
                              "not in the ledger (an invented id): never requested")
            continue
        cached = client_.cached(e) is not None
        if cached and free < docrequests.FREE_PER_LEAD:
            free += 1
        elif (live and e in allowed and paid < docrequests.EXTRA_PER_LEAD and not job.cap_reached
              and not _reserve_reached(client_)):
            paid += 1
        else:
            if not unfinished:
                docrequests.queue(job.dataset, job.run_id, job.job_id, lead, a, e, r, by, "waiting", verdict, 0 if cached else 1)
            continue
        job.event(f"{name}: extra document {e} ({'free' if cached else 'paid'}; asked by the {by})")
        if _request(job, client_, e):
            spent += 1
            _read(job, name, e)
            got.append(e)
    if not got:
        return a, spent
    with _step(job, f"{name}: assessing with {len(got)} extra documents"):
        b = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name,
                                {*lead.get("entries", []), *a.get("transaction_ids", []), *got},
                                pattern=_pattern_context(job.dataset, lead))
    b["transaction_ids"] = list(dict.fromkeys([*b.get("transaction_ids", []), *got]))
    b["extra_documents"] = got
    _annotate(job.dataset, [{"assessment": b}])
    if settings().trial_enabled and _verdict(b, require_trial=False)[0] == "suggested":
        with _step(job, f"{name}: trial with the extra documents"):
            b["trial"] = trial.run(job.dataset, job.run_id, lead, b, rounds=int((a.get("trial") or {}).get("rounds") or 0) + 1)
        _try_co(job, lead, b)
    job.event(f"{name}: after {len(got)} extra documents -> {b.get('summary', '')}")
    return b, spent


def _profile_entry(dataset: str, pid: str) -> str | None:
    """One payslip of this person (the latest): its documents carry the personnel file (home address, household,
    payroll account), which is what ties a payee's address or account holder to them."""
    try:
        rows = query_dicts(dataset, """SELECT entry_number FROM payroll WHERE employee_id = {p:String}
                                       ORDER BY posting_date DESC LIMIT 1""", {"p": pid})
    except Exception:  # noqa: BLE001 - pipeline not run / test stub
        return None
    return rows[0]["entry_number"] if rows else None


def _profile_known(dataset: str, pid: str) -> bool:
    try:
        return bool(query_dicts(dataset, "SELECT 1 FROM staff_households WHERE person_id = {p:String} LIMIT 1", {"p": pid}))
    except Exception:  # noqa: BLE001 - table not there yet
        return False


def _profile(job: Job, client_: PbcClient, lead: dict, a: dict, spent: int) -> tuple[dict, int]:
    """A document shows the named person acting (onboarded the supplier, requested and accepted the goods, changed
    bank details...) but nothing ties the money to them, and we have never seen their personnel file: request one
    of their payslips (1 unit, once per person). The file's home address and household let the rule-based links
    compare the paid account's holder and address with them, which settles the case either way."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    if not pid or a.get("stopped_nobody") or a.get("scheme_kind") == "books_misstated" or job.stop_requested():
        return a, spent
    if not any(x.get("link_type") in ACTOR_LINKS and _names(x, pid, name) for x in _links(a)):
        return a, spent
    if _hard_money_link(a) is not None or _profile_known(job.dataset, pid):
        return a, spent
    tx = _profile_entry(job.dataset, pid)
    if not tx or job.cap_reached:
        return a, spent
    lname = lead["lead_name"]
    job.event(f"{lname}: requesting {tx}, a payslip of {name}, for their personnel file (home address, household)")
    if not _request(job, client_, tx):
        return a, spent
    spent += 1
    _read(job, lname, tx)
    held = runs.requested(job.dataset, job.run_id)
    cited = [e for e in dict.fromkeys([*(a.get("transaction_ids") or []), *lead.get("entries", [])]) if e in held][:12]
    for e in [tx, *cited]:  # the payslip first (it records the file), then the case's entries computed before it
        try:
            hard_links.extract(job.dataset, e, refresh=True)
        except Exception as e2:  # noqa: BLE001
            job.event(f"{lname}: links of {e} not refreshed ({str(e2)[:80]})")
    with _step(job, f"{lname}: assessing with the personnel file of {name}"):
        b = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], lname,
                                {*lead.get("entries", []), *(a.get("transaction_ids") or [])},
                                pattern=_pattern_context(job.dataset, lead))
    b["profile_entry"] = tx
    job.event(f"{lname}: with the personnel file of {name} -> {b.get('summary', '')}")
    return b, spent


def rework(dataset: str, run_id: str, job_id: str, lead: dict, entry: str) -> dict:
    """Re-assess a lead once a queued entry is held (approved by a person, or requested anyway), re-run the trial,
    and save it over the lead's earlier result (marked reworked_at so a running job picks it up)."""
    from . import evidence as ev
    try:
        ev.extract(dataset, entry)
    except Exception as e:  # noqa: BLE001 - the rule-based links still count
        print(f"[autorun] reading {entry} failed: {e}")
    prev = query_dicts(dataset, """SELECT result, spent FROM run_leads FINAL WHERE run_id = {r:String} AND job_id = {j:String}
                                   AND lead_type = {t:String} AND lead_id = {i:String}""",
                       {"r": run_id, "j": job_id, "t": lead["lead_type"], "i": lead["lead_id"]})
    base = json.loads(prev[0]["result"]) if prev else dict(lead)
    old = base.get("assessment") or {}
    pattern = _pattern_context(dataset, lead)
    a = investigator.assess(dataset, run_id, lead["lead_type"], lead["lead_id"], lead.get("lead_name", ""),
                            {*(lead.get("entries") or []), *old.get("transaction_ids", []), entry}, pattern=pattern)
    a["transaction_ids"] = list(dict.fromkeys([*a.get("transaction_ids", []), entry]))
    _annotate(dataset, [{"assessment": a}])
    if settings().trial_enabled and _verdict(a, require_trial=False)[0] == "suggested":
        a["trial"] = trial.run(dataset, run_id, {**base, **lead}, a, rounds=int((old.get("trial") or {}).get("rounds") or 0) + 1)
    result = {**base, "assessment": a, "spent": int(base.get("spent") or 0) + 1, "reworked_at": time.time()}
    client(dataset).insert("run_leads", [[run_id, job_id, lead["lead_type"], lead["lead_id"], lead.get("lead_name", ""),
                                          result["spent"], json.dumps(result, default=str), _now()]],
                           column_names=["run_id", "job_id", "lead_type", "lead_id", "lead_name", "spent", "result", "at"])
    if status(dataset, run_id).get("status") != "running":
        reconclude(dataset, run_id)  # a running job merges reworked results itself
    return result


def _merge_reworked(job: Job, results: list[dict], seen: dict) -> list[dict]:
    """Results of this job re-assessed outside it (approved document requests) replace the in-memory ones."""
    rows = query_dicts(job.dataset, """SELECT lead_type, lead_id, result FROM run_leads FINAL
                                       WHERE job_id = {j:String} AND position(result, '"reworked_at"') > 0""", {"j": job.job_id})
    for r in rows:
        res = json.loads(r["result"])
        key = (r["lead_type"], r["lead_id"])
        if res.get("reworked_at") and res["reworked_at"] > seen.get(key, 0):
            seen[key] = res["reworked_at"]
            _annotate(job.dataset, [res])
            results = [x for x in results if (x["lead_type"], x["lead_id"]) != key] + [res]
    return results


def _try(job: Job, client_: PbcClient, lead: dict, a: dict, spent: int) -> tuple[dict, int]:
    """Pro/contra trial for a candidate accusation (one that passes _verdict). If an innocent explanation
    survives and the judge names the entry that would settle it, request exactly that entry (if the lead has a
    request left), re-assess and try once more."""
    if not settings().trial_enabled:
        return a, spent
    _annotate(job.dataset, [{"assessment": a}])
    if _verdict(a, require_trial=False)[0] != "suggested":
        _try_co(job, lead, a)  # the main person failing does not clear the others
        return a, spent
    name = lead["lead_name"]
    with _step(job, f"{name}: pro/contra trial"):
        a["trial"] = trial.run(job.dataset, job.run_id, lead, a)
    job.event(f"{name}: trial -> {a['trial']['conclusion']}: {a['trial']['reason'][:160]}")
    _try_co(job, lead, a)
    settle = a["trial"].get("settling_entry")
    if a["trial"]["conclusion"] == "suggested" or not settle or spent >= PER_LEAD or job.stop_requested():
        return a, spent
    tx = settle["transaction_id"]
    job.event(f"{name}: requesting {tx} to settle: {settle.get('why', '')[:120]}")
    if not _request(job, client_, tx):
        return a, spent
    settle["requested"] = True
    spent += 1
    _read(job, name, tx)
    first = a["trial"]
    with _step(job, f"{name}: assessing again after {tx}"):
        b = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name,
                                {*lead.get("entries", []), *a.get("transaction_ids", []), tx})
    b["transaction_ids"] = list(dict.fromkeys([*b.get("transaction_ids", []), tx]))
    _annotate(job.dataset, [{"assessment": b}])
    if _verdict(b, require_trial=False)[0] != "suggested":
        b["trial"] = {**first, "rounds": 2, "reason": f"{first['reason']} (after requesting {tx}, the case no longer holds)"}
        return b, spent
    with _step(job, f"{name}: second trial"):
        b["trial"] = trial.run(job.dataset, job.run_id, lead, b, rounds=2)
    b["trial"]["settling_entry"] = b["trial"].get("settling_entry") or {**settle, "requested": True}
    job.event(f"{name}: trial after {tx} -> {b['trial']['conclusion']}: {b['trial']['reason'][:160]}")
    _try_co(job, lead, b)
    return b, spent


def _try_co(job: Job, lead: dict, a: dict) -> None:
    """Each other person named as also responsible gets their own trial if their own case passes the verdict."""
    for i, p in enumerate(persons(a)[1:]):
        if _verdict(p, require_trial=False)[0] == "suggested":
            with _step(job, f"{lead['lead_name']}: trial of {p['responsible_name']}"):
                a["also_responsible"][i]["trial"] = trial.run(job.dataset, job.run_id, lead, p)
            job.event(f"{lead['lead_name']}: trial of {p['responsible_name']} -> {a['also_responsible'][i]['trial']['conclusion']}")


def persons(a: dict) -> list[dict]:
    """The case's responsible person first, then one assessment per other person named as also responsible.
    They share the evidence (entries, documents, links); each has only their OWN act as knowledge, their own trial,
    and a money link or motive only from a document that names THEM: nothing of the main person's benefit, motive,
    confidence or recommendation carries over."""
    out = [a]
    for c in a.get("also_responsible") or []:
        if not c.get("person_id"):
            continue
        b = {k: v for k, v in a.items() if k not in ("also_responsible", "trial", "hard_links", "headline")}
        b.update({"responsible_name": c["name"], "responsible_person_id": c["person_id"], "title": c.get("title", ""),
                  "knowledge": {"met": bool(c.get("document_ids")), "evidence": c.get("act", ""),
                                "document_ids": c.get("document_ids", [])},
                  "benefit": {"met": False, "evidence": "only a document naming this person counts"},
                  "motive": {"met": False, "evidence": "only a document naming this person counts"},
                  "co_with": [a.get("responsible_name", "")], "trial": c.get("trial")})
        b["hard_links"] = [x for x in _links(a) if x.get("strength") == "hard" and _names(x, c["person_id"], c["name"])]
        own_money = _hard_money_link(b) is not None or any(
            x.get("link_type") in ("TARGET_MET_BY_LATER_CREDITED", "TARGET_MET_BY_PERIOD_END_SALES") for x in b["hard_links"])
        b["recommendation"] = a.get("recommendation") if own_money else "review"  # named, not proven: a person decides
        b["confidence"] = min(float(a.get("confidence") or 0), 0.9) if own_money else 0.0
        out.append(b)
    if len(out) > 1:
        a["co_with"] = [c["name"] for c in a["also_responsible"] if c.get("person_id")]
    return out


# Hard links that tie MONEY to a person: an account in their name or household, a registry owner who is them or
# household, a claim above its receipts, a payee account keyed under a company's name with an address the registry
# does not show. Acts (bank change, record created) are not money links: a clerk does those routinely.
MONEY_LINKS = {"ACCOUNT_FIRST_PAID_FOR_OTHER", "HOLDER_IS_OTHER_STAFF", "HOLDER_IS_HOUSEHOLD", "HOLDER_AT_STAFF_ADDRESS",
               "OWNER_IS_STAFF", "OWNER_IS_HOUSEHOLD", "CLAIM_EXCEEDS_RECEIPT", "PAYEE_IDENTITY_MISMATCH",
               "DIVERTED_TO_OTHER_HOLDER"}

# Document links that show the person themselves DID something (as opposed to something being recorded about them).
ACTOR_LINKS = {"BANK_DETAILS_CHANGED_BY", "RECORD_CREATED_BY", "SUPPLIER_ONBOARDED_BY", "REQUESTED_AND_ACCEPTED",
               "LEAVER_REACTIVATED_BY", "CLAIM_EXCEEDS_RECEIPT", "APPROVAL_SET_BY_OTHER", "PAYEE_IDENTITY_MISMATCH"}
# Weaker document acts: count only together with keying/approving a cited entry themselves.
LEDGER_ACT_LINKS = {"ACCOUNT_KEYED_BY", "SELF_APPROVAL_RECORDED", "CONTROL_OVERRIDDEN_BY", "CLAIM_SUBMITTED_BY",
                    "INSTRUCTION_BY", "HOLD_RELEASED_BY"}
# Acts a processor (accounts payable, payroll, HR, general ledger, treasury) does every day: they count as the
# person's act only when a document also ties the money to them (or they are not a processor at all).
ROUTINE_ACTS = {"BANK_DETAILS_CHANGED_BY", "RECORD_CREATED_BY", "SUPPLIER_ONBOARDED_BY", "LEAVER_REACTIVATED_BY",
                "REQUESTED_AND_ACCEPTED", "ACCOUNT_KEYED_BY", "SELF_APPROVAL_RECORDED", "CONTROL_OVERRIDDEN_BY",
                "HOLD_RELEASED_BY"}
# Acts counted across the whole run for the pattern stream: the same kind of act by the same person on many
# entries of different counterparties (each case alone looks explainable).
PATTERN_LINKS = {"HOLD_RELEASED_BY", "CONTROL_OVERRIDDEN_BY", "SELF_APPROVAL_RECORDED", "APPROVAL_SET_BY_OTHER",
                 "ACCOUNT_KEYED_BY", "RECORD_CREATED_BY", "BANK_DETAILS_CHANGED_BY", "LEAVER_REACTIVATED_BY"}
PATTERN_MIN_ENTRIES = 3
PATTERN_MIN_COUNTERPARTIES = 2

_PID = re.compile(r"p-\d+")
# Discovery: who the documents show acting. Self-approval and keying a payee account count as "acted" here (a
# reason to look at the person), never as money links.
DISCOVERY_LINKS = ACTOR_LINKS | {"SELF_APPROVAL_RECORDED", "ACCOUNT_KEYED_BY", "TARGET_MET_BY_PERIOD_END_SALES",
                                 "TARGET_MET_BY_LATER_CREDITED"}


def _names(link: dict, pid: str, name: str) -> bool:
    """Does the link name this person? By person_id when the link carries one (names collide), else exact name."""
    hint = link.get("person_hint") or ""
    ids = _PID.findall(hint)
    if ids:
        return bool(pid) and pid in ids
    return bool(name) and hint.split(" (")[0].strip() == name.strip()


def _links(a: dict) -> list[dict]:
    """All document links on the case's entries (new assessments), else the person's hard links (older ones)."""
    return a.get("links") or a.get("hard_links") or []


def _annotate(dataset: str, results: list[dict]) -> None:
    """Add who keyed/approved each case's cited entries (one query), so the verdict can check that the
    responsible person acted rather than only being the payee or beneficiary of an entry. Where the change history
    shows an approval recorded by someone under another person's id, the changer is the actor, not the named approver."""
    for r in results:
        r["assessment"].setdefault("entry_actors", [])
    txs = sorted({t for r in results for t in (r["assessment"].get("transaction_ids") or [])})
    if not txs:
        return
    rows = query_dicts(dataset, """SELECT entry_number, preparer_id, approver_id FROM entries
                                   WHERE entry_number IN {t:Array(String)}""", {"t": txs})
    by_tx = {r["entry_number"]: {r["preparer_id"], r["approver_id"]} - {""} for r in rows}
    rules = _target_rules_by_tx(dataset, txs)
    pids = sorted({p for r in results for p in [r["assessment"].get("responsible_person_id") or "",
                                                 *[c.get("person_id") or "" for c in r["assessment"].get("also_responsible") or []]] if p})
    processors = _processors(dataset, pids)
    payee_of = _own_payee_entries(dataset, txs)
    for r in results:
        a = r["assessment"]
        actors = {t: set(by_tx.get(t, set())) for t in a.get("transaction_ids") or []}
        for link in _links(a):
            if link.get("link_type") == "APPROVAL_SET_BY_OTHER" and link.get("transaction_id") in actors:
                changer = _PID.findall(link.get("person_hint") or "")
                used = _PID.findall((link.get("detail") or "").split("under the id of")[-1])
                actors[link["transaction_id"]] -= set(used[:1])
                actors[link["transaction_id"]] |= set(changer[:1])
        a["entry_actors"] = sorted(set().union(*actors.values())) if actors else []
        a["own_payee_entries"] = sorted(t for t in actors if payee_of.get(t) and payee_of[t] == a.get("responsible_person_id"))
        a["processors"] = sorted(processors & {a.get("responsible_person_id") or "",
                                               *[c.get("person_id") or "" for c in a.get("also_responsible") or []]})
        a["target_rules"] = sorted(set(a.get("target_rules") or []).union(*[rules.get(t, set()) for t in actors]))


def _own_payee_entries(dataset: str, txs: list[str]) -> dict[str, str]:
    """Entry -> the employee it pays as a reimbursement or salary (expense claims, payslips)."""
    out: dict[str, str] = {}
    for table in ("expense_claims", "payroll"):
        try:
            for r in query_dicts(dataset, f"SELECT entry_number, employee_id FROM {table} WHERE entry_number IN {{t:Array(String)}}",
                                 {"t": txs}):
                if r.get("employee_id"):
                    out[r["entry_number"]] = r["employee_id"]
        except Exception as e:  # noqa: BLE001 - table missing / test stub
            print(f"[autorun] {table} payees unavailable: {e}")
    return out


# Documents that show an expense was overclaimed (more than the receipt, twice, did not happen, fictitious).
OVERCLAIM_LINKS = {"CLAIM_EXCEEDS_RECEIPT"}
OVERCLAIM_WARNINGS = {"AP: receipt differs from claim"}


def _reimbursement_case(a: dict) -> bool:
    """The case's money is a reimbursement or salary paid to the person themselves (their own registered account:
    the normal flow), and no document ties other money to them."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    if not a.get("own_payee_entries"):
        return False
    other_money = [x for x in _links(a) if x.get("strength") == "hard" and x.get("link_type") in MONEY_LINKS - OVERCLAIM_LINKS
                   and _names(x, pid, name)]
    return not other_money


def _overclaim_documented(a: dict) -> bool:
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    own = set(a.get("own_payee_entries") or [])
    if any(x.get("link_type") in OVERCLAIM_LINKS and _names(x, pid, name) for x in _links(a)):
        return True
    if any(x.get("link_type") == "STAFF_WARNING" and x.get("detail") in OVERCLAIM_WARNINGS
           and (not x.get("transaction_id") or x.get("transaction_id") in own) for x in _links(a)):
        return True
    o = a.get("overclaim") or {}
    return bool(o.get("met") and o.get("document_ids"))


def _processors(dataset: str, pids: list[str]) -> set[str]:
    """People whose job is processing (they collect ledger signals by volume): person_scores.is_processor."""
    if not pids:
        return set()
    try:
        return {r["person_id"] for r in query_dicts(
            dataset, "SELECT person_id FROM person_scores WHERE is_processor AND person_id IN {p:Array(String)}", {"p": pids})}
    except Exception:  # noqa: BLE001 - pipeline not run / test stub
        return set()


def _target_rules_by_tx(dataset: str, txs: list[str]) -> dict[str, set[str]]:
    try:
        rows = query_dicts(dataset, """SELECT DISTINCT entry_number, rule, acfe_branch FROM signals_scored
                                       WHERE entry_number IN {t:Array(String)}""", {"t": txs})
    except Exception:  # noqa: BLE001 - pipeline not run yet / test stub
        return {}
    out: dict[str, set[str]] = {}
    for r in rows:
        if r.get("rule") in investigator.TARGET_RULES or r.get("acfe_branch") == investigator.TARGET_BRANCH:
            out.setdefault(r["entry_number"], set()).add(r["rule"])
    return out


def _acted(a: dict) -> tuple[bool, str]:
    """Documented act BY the person: a document names them as the one who changed bank details, created a record,
    onboarded a supplier, accepted goods, reactivated a leaver, recorded an approval under someone else's id, keyed
    a mismatched payee or claimed more than the receipt; or they keyed/approved a cited entry AND a document shows
    them acting on it (keyed the payee account, recorded their own approval, overrode a control). Keying or approving
    alone is routine; being the payee/claimant/beneficiary is not an act."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    mine = [x for x in _links(a) if _names(x, pid, name)]
    # A processor's everyday acts count only with a document tying the money to them.
    routine_ok = pid not in (a.get("processors") or []) or _hard_money_link(a) is not None
    for link in mine:
        if link.get("link_type") in ACTOR_LINKS and (link["link_type"] not in ROUTINE_ACTS or routine_ok):
            return True, link["link_type"]
    if pid and pid in (a.get("entry_actors") or []):
        if "links" not in a:  # assessed before document links were kept: the older, ledger-based rule
            return True, "keyed or approved a cited entry"
        for link in mine:
            lt = link.get("link_type")
            # their own claim or request is personal; a self-approval / override / keyed account is processing,
            # which counts only with a document tying the money to them
            if lt in LEDGER_ACT_LINKS and (lt not in ROUTINE_ACTS or _hard_money_link(a) is not None):
                return True, f"keyed or approved a cited entry and {lt}"
    return False, ""


def _other_actors(a: dict) -> list[str]:
    """People the documents show acting, other than the responsible person: where to look instead."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    return sorted({(link.get("person_hint") or "").split(" (")[0] for link in _links(a)
                   if link.get("link_type") in ACTOR_LINKS and link.get("person_hint") and not _names(link, pid, name)})


def _hard_money_link(a: dict) -> dict | None:
    """A hard document link tying the money to the responsible person, from a different document than the
    person's act (one document must not prove both)."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    acts = {d for x in _links(a) if x.get("link_type") in ACTOR_LINKS - MONEY_LINKS and _names(x, pid, name)
            for d in x.get("document_ids") or []}
    for link in _links(a):
        if (link.get("strength") == "hard" and link.get("link_type") in MONEY_LINKS and _names(link, pid, name)
                and (not acts or set(link.get("document_ids") or []) - acts)):
            return link
    return None


def _trial_gate(a: dict, require_trial: bool) -> tuple[str, str] | None:
    """With the trial on, nothing is suggested unless its own pro/contra trial cleared it."""
    t = a.get("trial")
    if t and t.get("conclusion") != "suggested":  # an innocent explanation survived the pro/contra trial
        return "review", f"trial: {t.get('reason', '')}"[:600]
    if require_trial and not (t and t.get("conclusion") == "suggested"):
        return "review", "not yet tried: the pro/contra trial has not cleared this person"
    return None


def _verdict(a: dict, require_trial: bool | None = None) -> tuple[str, str]:
    """_verdict_core, with the requester rule: a composite requester case (see requester_actors) is a suggestion
    only with a document tying the money to the requester: a registry owner or account holder in their household
    or at their home address, or their own payee account. Without it a person reviews it (strong lead, not proof)."""
    verdict, reason = _verdict_core(a, require_trial)
    rq = (a.get("pattern") or {}).get("requester")
    if rq is not None and verdict == "suggested":
        pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
        if not rq.get("ownership") and not any(x.get("link_type") in OWNERSHIP_LINKS and _names(x, pid, name)
                                               for x in _links(a)):
            return "review", ("requester pattern (" + "; ".join(rq.get("points") or []) + "), but no registry owner or "
                              "account holder in their household or at their address: not proof the money reached them")
    return verdict, reason


def _verdict_core(a: dict, require_trial: bool | None = None) -> tuple[str, str]:
    """suggested / review / dismissed with the reason. require_trial (default: the trial is enabled) means a
    suggestion needs a trial that cleared it; False is only for deciding whether to run the trial."""
    if require_trial is None:
        require_trial = settings().trial_enabled
    met = [k for k in ("knowledge", "benefit", "concealment") if (a.get(k) or {}).get("met")]
    reimbursed = a.get("scheme_kind") != "books_misstated" and _reimbursement_case(a)
    if reimbursed and not _overclaim_documented(a):
        # paid into their own registered account: the normal flow for a claim or a payslip, not a money link
        met = [k for k in met if k != "benefit"]
        a["money_link_note"] = "reimbursement to the person's own account is the normal flow; no documented overclaim"
    link = _hard_money_link(a)
    if link and "benefit" not in met:
        met.append("benefit")  # the document link counts as the money link even if the AI judged it unproven
        a["money_link_from_document"] = f"{link['link_type']}: {link.get('detail', '')}"
    if a.get("stopped_nobody") and a.get("recommendation") == "request_more":
        return "dismissed", a["stopped_nobody"]
    if a.get("recommendation") == "request_more":
        # the lead ran out of units (or of allowed entries) while the AI still wanted documents: not settled
        wanted = ", ".join((a.get("next_entries") or [])[:3])
        return "unfinished", ("needs more documents" + (f" ({wanted})" if wanted else "") + ": "
                              + (a.get("reasoning") or "")[:240])
    if a.get("pattern") and a.get("recommendation") == "drop" and a.get("responsible_person_id"):
        # the same documented act on many entries of different counterparties: the AI found each explainable, but
        # a person checks that the explanation covers every entry (never a suggestion this way, never silently gone)
        p, rn = a["pattern"], a.get("role_normal") or {}
        peers = ", ".join(f"{k} {v}" for k, v in (rn.get("peers") or {}).items()) or "no peers with the same title"
        return "review", (f"pattern: {p.get('act')} on {len(p.get('entries') or [])} entries of "
                          f"{len(p.get('counterparties') or [])} counterparties (peers: {peers}); the AI found it explainable"
                          f" - check every entry: {(a.get('reasoning') or '')[:200]}")
    if a.get("recommendation") == "drop" or not a.get("responsible_name"):
        return "dismissed", a.get("reasoning", "")[:300] or "no responsible person found"
    if not a.get("responsible_person_id"):
        return "review", "the person named is not in the staff directory"
    acted, _ = _acted(a)
    others = _other_actors(a)
    pointer = f"; the documents show {', '.join(others)} acting: investigate them" if others else ""
    if a.get("scheme_kind") == "books_misstated":
        return _verdict_misstated(a, met, pointer, require_trial)
    if "knowledge" in met and not acted:  # passive payee or beneficiary: never an accusation of this person
        return "dismissed", "the documents only show this person as the payee or beneficiary, not as the one who acted" + pointer
    if (a.get("recommendation") == "accuse" and "knowledge" in met and "benefit" in met
            and a.get("confidence", 0) >= MIN_CONFIDENCE):
        if gate := _trial_gate(a, require_trial):
            return gate
        return "suggested", f"{len(met)} of 3 checks met: they acted and the money is tied to them; confidence {a.get('confidence', 0):.0%}"
    if "knowledge" not in met:
        return "review", "no document shows this person acted (money received alone can be a mis-sent payment)" + pointer
    if "benefit" not in met:
        if reimbursed:
            return "review", ("paid into their own registered account as a reimbursement (the normal flow): no document "
                              "shows an overclaim (more than the receipt, twice, an expense that did not happen)")
        return "review", "no document ties the money to this person (control breach only: decoy risk)"
    if len(met) < 2:
        return "review", f"only {len(met)} of 3 checks met"
    return "review", f"confidence {a.get('confidence', 0):.0%} or the AI asked for more evidence"


def _verdict_misstated(a: dict, met: list[str], pointer: str, require_trial: bool = False) -> tuple[str, str]:
    """Books made to look better (nobody pockets money): a ledger signal of such a scheme on the case's entries,
    the person's own documented act (they booked, approved or instructed it, or a document names them acting),
    a documented motive (target, bonus, covenant) and concealment or a reversal after the period end."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    if not a.get("target_rules"):
        return "review", "called a misstatement, but no ledger signal of one (cut-off, unshipped sale, capitalised cost, stock write-off, period-end journal) on its entries"
    # booking the entry alone is a clerk's job: it takes a document act of theirs (an instruction or request, an
    # override, a self-approval, a record or bank change), or keying it together with such an act
    acted = _acted(a)[0] or any(_names(x, pid, name) for x in _links(a) if x.get("link_type") in ACTOR_LINKS | LEDGER_ACT_LINKS)
    knew = "knowledge" in met and bool((a.get("knowledge") or {}).get("document_ids"))
    mine = [x for x in _links(a) if _names(x, pid, name)]
    motive = (a.get("motive") or {}).get("met") and bool((a.get("motive") or {}).get("document_ids"))
    if any(x.get("link_type") in ("TARGET_MET_BY_LATER_CREDITED", "TARGET_MET_BY_PERIOD_END_SALES") for x in mine):
        motive = True  # the incentive statement itself shows the target depended on the later-credited sales
    elif any(x.get("link_type") == "TARGET_MISSED_ANYWAY" for x in mine):
        return "review", "the incentive statement shows the target was missed even with the later-credited sales: no target depended on them"
    if not (acted and knew):
        return "review", "books made to look better, but no document shows this person booking, instructing or signing it off" + pointer
    if not motive:
        return "review", "books made to look better, but no document shows a target, bonus or covenant it served"
    if "concealment" not in met:
        return "review", "books made to look better, but no concealment or reversal after the period end is documented"
    if a.get("recommendation") != "accuse" or a.get("confidence", 0) < MIN_CONFIDENCE:
        return "review", f"confidence {a.get('confidence', 0):.0%} or the AI asked for more evidence"
    if gate := _trial_gate(a, require_trial):
        return gate
    return "suggested", f"books made to look better ({', '.join(a['target_rules'])}): they acted, a documented motive, and it was hidden or reversed"


def _conclude(dataset: str, run_id: str, job_id: str, results: list[dict]) -> dict[str, int]:
    """Merge lead results per responsible person and write run_cases. Returns counts per verdict.

    Works on copies (pooling evidence must never change the live results: a second pass would see wider entries
    and could flip a case), and over EVERY job of the run (run_cases has one row per person per run, so a later
    job's weaker case must not overwrite an earlier job's stronger one)."""
    rank = {"suggested": 0, "review": 1, "unfinished": 2, "dismissed": 3}
    results = [{**copy.deepcopy(r), "_job": job_id} for r in results] + _other_jobs(dataset, run_id, job_id)
    _annotate(dataset, results)
    # A lead that names several responsible people becomes one case per person, sharing the evidence.
    results = [{**r, "assessment": p} for r in results for p in persons(r["assessment"])]
    best: dict[str, tuple] = {}  # one case per responsible person; leads without a person stay separate
    for r in results:
        a = r["assessment"]
        verdict, reason = _verdict(a)
        key = a.get("responsible_person_id") or f"{r['lead_type']}:{r['lead_id']}"
        cand = (rank[verdict], -float(a.get("confidence") or 0), verdict, reason, r)
        if key in best:  # same person reached through two leads: keep the stronger case, pool the evidence
            keep, other = (cand, best[key]) if cand[:2] < best[key][:2] else (best[key], cand)  # compare verdict+confidence only
            ka, oa = keep[4]["assessment"], other[4]["assessment"]
            ka["transaction_ids"] = list(dict.fromkeys([*ka.get("transaction_ids", []), *oa.get("transaction_ids", [])]))[:100]
            ka["document_ids"] = list(dict.fromkeys([*ka.get("document_ids", []), *oa.get("document_ids", [])]))[:20]
            ka.setdefault("also_via", []).append(other[4]["lead_name"])
            cand = keep
        best[key] = cand
    rows, counts = [], {"suggested": 0, "review": 0, "unfinished": 0, "dismissed": 0}
    for key, (_, _, verdict, reason, r) in best.items():
        a = r["assessment"]
        counts[verdict] += 1
        rows.append([run_id, r.get("_job") or job_id, key, r["lead_type"], r["lead_id"], r["lead_name"], verdict,
                     a.get("responsible_person_id", ""), a.get("responsible_name", ""), float(a.get("confidence") or 0),
                     reason, json.dumps(a, default=str), a.get("transaction_ids", []), _now()])
    if rows:
        client(dataset).insert("run_cases", rows, column_names=[
            "run_id", "job_id", "case_id", "lead_type", "lead_id", "lead_name", "verdict", "person_id", "person_name",
            "confidence", "reason", "assessment", "entries", "updated_at"])
    return counts


def _other_jobs(dataset: str, run_id: str, job_id: str) -> list[dict]:
    """Saved lead results of the run's other jobs (fresh copies, tagged with their job)."""
    rows = query_dicts(dataset, """SELECT job_id, result FROM run_leads FINAL WHERE run_id = {r:String} AND job_id != {j:String}""",
                       {"r": run_id, "j": job_id})
    return [{**json.loads(r["result"]), "_job": r["job_id"]} for r in rows]


def _saved_results(dataset: str, job_id: str) -> list[dict]:
    rows = query_dicts(dataset, "SELECT result FROM run_leads FINAL WHERE job_id = {j:String}", {"j": job_id})
    return [json.loads(r["result"]) for r in rows]


def _run(job: Job) -> None:
    try:
        queue = _plan(job)
        target = int(job.params["target"])
        job.progress["leads_total"] = len(queue)
        skipped = set(accused_people(job.dataset)) if job.params.get("new_only") else set()
        budget_text = f"budget {job.budget_left} units" if job.params.get("budget") else "no unit limit"
        job.event(f"Looking for {target} new people across up to {len(queue)} leads; {budget_text}"
                  + (f"; skipping {len(skipped)} people already accused" if skipped else ""))
        job.save("running", "investigating")
        shared = PbcClient(job.dataset)  # one client: one rate limiter for all workers
        threading.Thread(target=job.heartbeat, daemon=True, name=f"autorun-heartbeat-{job.job_id}").start()
        results, found, active = [], set(), {}
        known = {(x["lead_type"], x["lead_id"]) for x in queue}  # planned, started or discovered
        actors: list[dict] = []  # document / pattern actor leads found on the way (free)
        followed: set[tuple[str, str]] = set()
        failed: set[tuple[str, str, bool]] = set()  # a lead that failed once is tried once more, then given up
        raised: set[tuple[str, str]] = set()  # (person_id, act) patterns already turned into leads
        reworked: dict[tuple[str, str], float] = {}
        with ThreadPoolExecutor(WORKERS) as pool:
            while True:
                # Start new leads only while we still need people (and have units, if a budget was set), best
                # first: the queue is re-ranked after every lead (next_lead). Parallelism shrinks as people are found.
                while (len(active) < workers_for(target - len(found)) and len(found) < target
                       and job.budget_left > 0 and not job.cap_reached and not job.stop_requested()):
                    lead = next_lead(queue, actors, results, followed)
                    if lead is None:
                        break
                    if lead.get("followup"):
                        followed.add((lead["lead_type"], lead["lead_id"]))
                        job.event(f"{lead['lead_name']}: following up ("
                                  + ("a named person's act is documented: deepening first" if lead["tier"] == "a"
                                     else "still wanted documents") + ")")
                    active[pool.submit(_work_lead, job, shared, lead)] = lead
                if not active:
                    break
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for f in done:
                    lead = active.pop(f)
                    try:
                        r = f.result()
                        _annotate(job.dataset, [r])
                        # a follow-up replaces the earlier result of the same lead (run_leads does the same)
                        results = [x for x in results if (x["lead_type"], x["lead_id"]) != (r["lead_type"], r["lead_id"])]
                        results.append(r)
                        new = discovered_actors(r, known, skipped)
                        if new:  # people the new documents show acting: free leads, before the planned ones
                            known |= {(x["lead_type"], x["lead_id"]) for x in new}
                            actors.extend(new)
                            job.progress["leads_total"] = job.progress.get("leads_total", 0) + len(new)
                            job.event(f"{r['lead_name']}: documents show {', '.join(x['lead_name'] for x in new)} acting: "
                                      "looking at them next (entries already held)")
                        for rq in requester_actors(job.dataset, results, raised):
                            raised.add((rq["lead_id"], "REQUESTER"))
                            known.add(("person", rq["lead_id"]))
                            actors.append(rq)
                            job.progress["leads_total"] = job.progress.get("leads_total", 0) + 1
                            job.event(f"Requester: {rq['lead_name']} - " + "; ".join(rq["pattern"]["requester"]["points"]))
                        for pat in pattern_actors(job.dataset, results, raised):
                            raised.add((pat["lead_id"], pat["pattern"]["act"]))
                            known.add(("person", pat["lead_id"]))
                            actors.append(pat)
                            job.progress["leads_total"] = job.progress.get("leads_total", 0) + 1
                            job.event(f"Pattern: {pat['lead_name']} {pat['pattern']['act']} on {len(pat['entries'])} entries "
                                      f"of {len(pat['pattern']['counterparties'])} counterparties: assessing the whole pattern")
                        for p in persons(r["assessment"]):
                            verdict, _ = _verdict(p)
                            pid = p.get("responsible_person_id")
                            if verdict == "suggested" and pid and pid not in found and pid not in skipped:
                                found.add(pid)
                                job.progress["found"] = len(found)
                                job.event(f"Found {len(found)} of {target}: {p.get('responsible_name')}")
                    except Exception as e:  # noqa: BLE001 - one bad lead must not stop the investigation
                        key = (lead["lead_type"], lead["lead_id"], bool(lead.get("followup")))
                        if key in failed:
                            job.event(f"{lead['lead_name']}: failed again ({str(e)[:200]}); giving up on this lead")
                        else:  # e.g. Gemini 504 after all retries: back in its place in the queue, once
                            failed.add(key)
                            if lead.get("followup"):
                                followed.discard(key[:2])  # its earlier result is still there: it comes back
                            elif lead.get("discovered_by") or lead.get("pattern"):
                                actors.insert(0, lead)
                            else:
                                queue.insert(0, lead)
                            job.event(f"{lead['lead_name']}: failed ({str(e)[:200]}); trying it once more")
                    job.bump(leads_done=1)
                    try:  # queued entries requested anyway: re-assess their leads; merge results re-assessed outside
                        docrequests.sweep(job.dataset, job.run_id)
                        results = _merge_reworked(job, results, reworked)
                        job.progress["doc_requests_waiting"] = docrequests.waiting_count(job.dataset, job.run_id)
                    except Exception as e:  # noqa: BLE001
                        print(f"[autorun] document request queue: {e}")
                    # Live report: rewrite the findings after every lead so people can start reviewing.
                    try:
                        job.progress.update(_conclude(job.dataset, job.run_id, job.job_id, results))
                    except Exception as e:  # noqa: BLE001 - the final write-up will try again
                        job.event(f"live report not updated ({e})")
                    job.progress["parallel"] = workers_for(target - len(found))
                    job.save("running", "investigating")
        stopped = job.stop_requested()
        why = ("stopped by a person" if stopped else "target reached" if len(found) >= target
               else "unit cap reached" if job.cap_reached
               else "budget used up" if job.budget_left <= 0 else "no leads left")
        try:
            results = _merge_reworked(job, results, reworked)
        except Exception as e:  # noqa: BLE001
            print(f"[autorun] reworked results not merged: {e}")
        job.event(f"Stopped looking: {why}. Writing up {len(results)} leads.")
        job.save("running", "concluding")
        job.progress.update(_conclude(job.dataset, job.run_id, job.job_id, results))
        job.event("Done. Review the suggested accusations.")
        job.save("stopped" if stopped else "done", "done")
    except Exception as e:  # noqa: BLE001
        job.event(f"Stopped: {e}")
        job.save("failed", "failed", traceback.format_exc()[-2000:])


def start(dataset: str, run_id: str, target: int = 3, budget: int | None = None, max_leads: int = 120,
          new_only: bool = True) -> dict:
    ensure(dataset)
    if status(dataset, run_id).get("status") == "running":
        return status(dataset, run_id)
    job = Job(dataset, run_id, {"target": target, "budget": budget, "max_leads": max_leads, "per_lead": PER_LEAD,
                                "workers": WORKERS, "new_only": new_only})
    threading.Thread(target=_run, args=(job,), daemon=True, name=f"autorun-{job.job_id}").start()
    return status(dataset, run_id)


def status(dataset: str, run_id: str) -> dict:
    ensure(dataset)
    rows = query_dicts(dataset, """SELECT job_id, status, phase, params, progress, started_at, updated_at, error
                                   FROM run_jobs FINAL WHERE run_id = {r:String} ORDER BY started_at DESC LIMIT 1""", {"r": run_id})
    waiting = docrequests.waiting_count(dataset, run_id)  # "N document requests waiting" for the UI
    if not rows:
        return {"status": "none", "doc_requests_waiting": waiting}
    j = rows[0]
    j["params"], j["progress"] = json.loads(j["params"]), json.loads(j["progress"])
    if j["status"] == "running" and (_now() - j["updated_at"].replace(tzinfo=UTC)).total_seconds() > ALIVE_SECONDS:
        j["status"] = "stalled"  # the server running it was restarted (e.g. by a deploy)
    j["doc_requests_waiting"] = waiting
    return j


def stop(dataset: str, run_id: str) -> dict:
    """Ask the running investigation to stop: no new leads or requests; it writes up what it has.
    A job whose server is gone (stalled) is written up here and now from its saved lead results."""
    j = status(dataset, run_id)
    if j.get("status") not in ("running", "stalled"):
        return j
    client(dataset).insert("run_job_stops", [[run_id, j["job_id"], _now()]], column_names=["run_id", "job_id", "at"])
    if j["status"] == "stalled":
        results = _saved_results(dataset, j["job_id"])
        counts = _conclude(dataset, run_id, j["job_id"], results)
        p = j["progress"]
        p.update(counts)
        p["events"] = [*p.get("events", []), {"at": _now().strftime("%H:%M:%S"),
                                               "text": f"Stopped after a server restart; wrote up {len(results)} saved leads."}][-80:]
        client(dataset).insert("run_jobs", [[run_id, j["job_id"], "stopped", "done", json.dumps(j["params"]), json.dumps(p),
                                             j["started_at"], _now(), ""]],
                               column_names=["run_id", "job_id", "status", "phase", "params", "progress", "started_at",
                                             "updated_at", "error"])
    return status(dataset, run_id)


def cases(dataset: str, run_id: str) -> list[dict]:
    ensure(dataset)
    # Every finding of the run, across stops and restarts (a restart is a new job); the newest version of a case wins.
    rows = query_dicts(dataset, """SELECT case_id, lead_type, lead_id, lead_name, verdict, person_id, person_name, confidence,
                                          reason, assessment, entries, job_id
                                   FROM run_cases FINAL WHERE run_id = {r:String}
                                   ORDER BY verdict = 'suggested' DESC, verdict = 'review' DESC, confidence DESC""",
                       {"r": run_id})
    titles = {p["person_id"]: p["title"] for p in query_dicts(dataset, "SELECT person_id, title FROM people")}
    accused = {a["person_id"]: a["correct"] for a in query_dicts(
        dataset, f"SELECT person_id, argMax(correct, at) AS correct FROM run_accusations WHERE {runs.NOT_WITHDRAWN} GROUP BY person_id")}
    for r in rows:
        r["assessment"] = json.loads(r["assessment"])
        r["title"] = titles.get(r["person_id"], "")
        r["accused"] = accused.get(r["person_id"], None) if r["person_id"] in accused else None
    return rows


def reconclude(dataset: str, run_id: str) -> dict:
    """Re-sort every finished job of the run from its saved lead results with the current rules (free: no
    requests, no AI). A job that is still running is left alone; it writes its own findings."""
    j = status(dataset, run_id)
    if j.get("status") == "none":
        return j
    if j.get("status") == "running":
        return j  # the running job writes its own findings (over every job of the run)
    counts = _conclude(dataset, run_id, j["job_id"], _saved_results(dataset, j["job_id"]))
    p = j["progress"]
    p.update(counts)
    client(dataset).insert("run_jobs", [[run_id, j["job_id"], j["status"], j["phase"], json.dumps(j["params"]), json.dumps(p),
                                         j["started_at"], _now(), j.get("error", "")]],
                           column_names=["run_id", "job_id", "status", "phase", "params", "progress", "started_at",
                                         "updated_at", "error"])
    return status(dataset, run_id)
