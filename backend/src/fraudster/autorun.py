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

import json
import re
import threading
import time
import traceback
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime

from . import evidence, investigator, runs, trial
from .config import settings
from .db import client, query_dicts
from .pbc_client import PbcClient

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
ALIVE_SECONDS = 300  # a running job writes an event at least every few minutes; silence longer than this = gone

PER_LEAD = 2
WORKERS = 10          # most leads worked on at once (early on, when many people are still missing)
MIN_WORKERS = 2       # at the end: few leads in flight, so little work starts after the target is reached


def workers_for(missing: int) -> int:
    """Parallelism follows how many people are still missing: ~2 leads per missing person, 2..10.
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
        self._stop_checked, self._stopped = 0.0, False
        self.save("running", "plan")

    def stop_requested(self) -> bool:
        """True once a person pressed Stop (checked at most every 5 s)."""
        if not self._stopped and time.time() - self._stop_checked > 5:
            self._stop_checked = time.time()
            self._stopped = bool(query_dicts(self.dataset, "SELECT 1 FROM run_job_stops WHERE job_id = {j:String} LIMIT 1",
                                             {"j": self.job_id}))
        return self._stopped

    def event(self, text: str) -> None:
        with self.lock:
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
    """People the team already accused (any run) -> latest result (1 correct, 0 wrong, None pending)."""
    return {r["person_id"]: r["correct"] for r in query_dicts(
        dataset, "SELECT person_id, argMax(correct, at) AS correct FROM run_accusations WHERE person_id != '' GROUP BY person_id")}


def _examined_leads(dataset: str, job_id: str) -> set[tuple[str, str]]:
    """Leads already worked on in earlier investigations, including earlier ones in the same run, so a stopped or
    interrupted run that is started again continues where it left off."""
    return {(r["lead_type"], r["lead_id"]) for r in query_dicts(
        dataset, "SELECT DISTINCT lead_type, lead_id FROM run_leads WHERE job_id != {j:String}", {"j": job_id})}


def _plan(job: Job) -> list[dict]:
    """Hypotheses: interleave the strongest counterparty and person leads (billing schemes hide behind suppliers;
    processors are skipped as leads because they collect signals by volume, and so are people whose only ledger
    signals are control breaches with no money link: never accused on that alone, so not worth units).
    With new_only, people already accused and leads examined in earlier investigations are skipped."""
    n = int(job.params["max_leads"])
    skip_people = set(accused_people(job.dataset)) if job.params.get("new_only") else set()
    skip_leads = _examined_leads(job.dataset, job.job_id) if job.params.get("new_only") else set()
    people = query_dicts(job.dataset, """
        SELECT 'person' AS lead_type, person_id AS lead_id, name AS lead_name, score FROM person_scores
        WHERE NOT is_processor AND NOT control_breach_only ORDER BY score DESC LIMIT {n:UInt32}""", {"n": n})
    cps = query_dicts(job.dataset, """
        SELECT 'counterparty' AS lead_type, counterparty AS lead_id, counterparty AS lead_name, score FROM counterparty_scores
        ORDER BY score DESC LIMIT {n:UInt32}""", {"n": n})
    picks = query_dicts(job.dataset, "SELECT lead_type, lead_id, entry_number FROM pbc_candidates ORDER BY lead_type, lead_id, pick")
    by_lead: dict[tuple, list[str]] = {}
    for p in picks:
        by_lead.setdefault((p["lead_type"], p["lead_id"]), []).append(p["entry_number"])
    people = [p for p in people if p["lead_id"] not in skip_people]
    cps = [c for c in cps if ("counterparty", c["lead_id"]) not in skip_leads]
    people = [p for p in people if ("person", p["lead_id"]) not in skip_leads]
    leads, seen_entries = [], set()
    for pair in zip(cps, people, strict=False):
        for lead in pair:
            entries = [e for e in by_lead.get((lead["lead_type"], lead["lead_id"]), []) if e not in seen_entries]
            if entries:
                lead["entries"] = entries
                seen_entries.add(entries[0])  # don't test the same entry twice under two leads
                leads.append(lead)
    return leads[:n]


def _request(job: Job, client_: PbcClient, tx: str) -> bool:
    """Request one entry for this run if the budget allows. True if its documents are now held."""
    if tx in runs.requested(job.dataset, job.run_id):
        return True
    if not job.reserve():
        return False
    was_cached = client_.cached(tx) is not None
    res = client_.fetch([tx])
    runs.record(job.dataset, job.run_id, res)
    ok = bool(res) and res[0].status == "ready"
    job.bump(units_used=1, real_units=0 if was_cached else int(ok), documents=len(res[0].documents) if ok else 0)
    return ok


def _work_lead(job: Job, client_: PbcClient, lead: dict) -> dict:
    name = lead["lead_name"]
    spent, entries, assessment = 0, list(lead["entries"]), None
    for _ in range(PER_LEAD):
        tx = next((e for e in entries if e not in runs.requested(job.dataset, job.run_id)), None)
        if tx is None or job.stop_requested():
            break
        job.event(f"{name}: requesting {tx}")
        if not _request(job, client_, tx):
            job.event(f"{name}: budget used up before {tx}")
            break
        spent += 1
        evidence.extract(job.dataset, tx)
        assessment = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name, set(entries))
        job.event(f"{name}: {tx} -> {assessment.get('summary', '')}")
        if assessment.get("recommendation") != "request_more":
            break
        # The model's next entries go first (else the static picks always win), but only real entries of this
        # lead or of the person named: an invented or unrelated id must never spend a unit.
        allowed = _allowed_next(job.dataset, lead, assessment, entries)
        nxt = [e for e in assessment.get("next_entries", []) if e in allowed and e not in entries]
        entries = nxt + entries
    if assessment is None:  # nothing requested (budget/stop) but maybe documents already held
        assessment = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name, set(entries))
    assessment, spent = _try(job, client_, lead, assessment, spent)
    result = {**lead, "assessment": assessment, "spent": spent}
    client(job.dataset).insert("run_leads", [[job.run_id, job.job_id, lead["lead_type"], lead["lead_id"], name, spent,
                                              json.dumps(result, default=str), _now()]],
                               column_names=["run_id", "job_id", "lead_type", "lead_id", "lead_name", "spent", "result", "at"])
    return result


def _allowed_next(dataset: str, lead: dict, a: dict, entries: list[str]) -> set[str]:
    allowed = set(entries) | investigator._lead_entries(dataset, lead["lead_type"], lead["lead_id"])
    if a.get("responsible_person_id"):
        allowed |= investigator._lead_entries(dataset, "person", a["responsible_person_id"])
    return allowed


def _try(job: Job, client_: PbcClient, lead: dict, a: dict, spent: int) -> tuple[dict, int]:
    """Pro/contra trial for a candidate accusation (one that passes _verdict). If an innocent explanation
    survives and the judge names the entry that would settle it, request exactly that entry (if the lead has a
    request left), re-assess and try once more."""
    if not settings().trial_enabled:
        return a, spent
    _annotate(job.dataset, [{"assessment": a}])
    if _verdict(a)[0] != "suggested":
        return a, spent
    name = lead["lead_name"]
    a["trial"] = trial.run(job.dataset, job.run_id, lead, a)
    job.event(f"{name}: trial -> {a['trial']['conclusion']}: {a['trial']['reason'][:160]}")
    settle = a["trial"].get("settling_entry")
    if a["trial"]["conclusion"] == "suggested" or not settle or spent >= PER_LEAD or job.stop_requested():
        return a, spent
    tx = settle["transaction_id"]
    job.event(f"{name}: requesting {tx} to settle: {settle.get('why', '')[:120]}")
    if not _request(job, client_, tx):
        return a, spent
    settle["requested"] = True
    spent += 1
    evidence.extract(job.dataset, tx)
    first = a["trial"]
    b = investigator.assess(job.dataset, job.run_id, lead["lead_type"], lead["lead_id"], name,
                            {*lead.get("entries", []), *a.get("transaction_ids", []), tx})
    b["transaction_ids"] = list(dict.fromkeys([*b.get("transaction_ids", []), tx]))
    _annotate(job.dataset, [{"assessment": b}])
    if _verdict(b)[0] != "suggested":
        b["trial"] = {**first, "rounds": 2, "reason": f"{first['reason']} (after requesting {tx}, the case no longer holds)"}
        return b, spent
    b["trial"] = trial.run(job.dataset, job.run_id, lead, b, rounds=2)
    b["trial"]["settling_entry"] = b["trial"].get("settling_entry") or {**settle, "requested": True}
    job.event(f"{name}: trial after {tx} -> {b['trial']['conclusion']}: {b['trial']['reason'][:160]}")
    return b, spent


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
LEDGER_ACT_LINKS = {"ACCOUNT_KEYED_BY", "SELF_APPROVAL_RECORDED", "CONTROL_OVERRIDDEN_BY", "CLAIM_SUBMITTED_BY"}

_PID = re.compile(r"p-\d+")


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


def _acted(a: dict) -> tuple[bool, str]:
    """Documented act BY the person: a document names them as the one who changed bank details, created a record,
    onboarded a supplier, accepted goods, reactivated a leaver, recorded an approval under someone else's id, keyed
    a mismatched payee or claimed more than the receipt; or they keyed/approved a cited entry AND a document shows
    them acting on it (keyed the payee account, recorded their own approval, overrode a control). Keying or approving
    alone is routine; being the payee/claimant/beneficiary is not an act."""
    pid, name = a.get("responsible_person_id") or "", a.get("responsible_name") or ""
    mine = [x for x in _links(a) if _names(x, pid, name)]
    for link in mine:
        if link.get("link_type") in ACTOR_LINKS:
            return True, link["link_type"]
    if pid and pid in (a.get("entry_actors") or []):
        if "links" not in a:  # assessed before document links were kept: the older, ledger-based rule
            return True, "keyed or approved a cited entry"
        for link in mine:
            if link.get("link_type") in LEDGER_ACT_LINKS:
                return True, f"keyed or approved a cited entry and {link['link_type']}"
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


def _verdict(a: dict) -> tuple[str, str]:
    met = [k for k in ("knowledge", "benefit", "concealment") if (a.get(k) or {}).get("met")]
    link = _hard_money_link(a)
    if link and "benefit" not in met:
        met.append("benefit")  # the document link counts as the money link even if the AI judged it unproven
        a["money_link_from_document"] = f"{link['link_type']}: {link['detail']}"
    if a.get("recommendation") == "drop" or not a.get("responsible_name"):
        return "dismissed", a.get("reasoning", "")[:300] or "no responsible person found"
    if not a.get("responsible_person_id"):
        return "review", "the person named is not in the staff directory"
    acted, _ = _acted(a)
    others = _other_actors(a)
    pointer = f"; the documents show {', '.join(others)} acting: investigate them" if others else ""
    if "knowledge" in met and not acted:  # passive payee or beneficiary: never an accusation of this person
        return "dismissed", "the documents only show this person as the payee or beneficiary, not as the one who acted" + pointer
    if (a.get("recommendation") == "accuse" and "knowledge" in met and "benefit" in met
            and a.get("confidence", 0) >= MIN_CONFIDENCE):
        t = a.get("trial")
        if t and t.get("conclusion") != "suggested":  # an innocent explanation survived the pro/contra trial
            return "review", f"trial: {t.get('reason', '')}"[:600]
        return "suggested", f"{len(met)} of 3 checks met: they acted and the money is tied to them; confidence {a.get('confidence', 0):.0%}"
    if "knowledge" not in met:
        return "review", "no document shows this person acted (money received alone can be a mis-sent payment)" + pointer
    if "benefit" not in met:
        return "review", "no document ties the money to this person (control breach only: decoy risk)"
    if len(met) < 2:
        return "review", f"only {len(met)} of 3 checks met"
    return "review", f"confidence {a.get('confidence', 0):.0%} or the AI asked for more evidence"


def _conclude(dataset: str, run_id: str, job_id: str, results: list[dict]) -> dict[str, int]:
    """Merge lead results per responsible person and write run_cases. Returns counts per verdict."""
    rank = {"suggested": 0, "review": 1, "dismissed": 2}
    _annotate(dataset, results)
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
    rows, counts = [], {"suggested": 0, "review": 0, "dismissed": 0}
    for key, (_, _, verdict, reason, r) in best.items():
        a = r["assessment"]
        counts[verdict] += 1
        rows.append([run_id, job_id, key, r["lead_type"], r["lead_id"], r["lead_name"], verdict,
                     a.get("responsible_person_id", ""), a.get("responsible_name", ""), float(a.get("confidence") or 0),
                     reason, json.dumps(a, default=str), a.get("transaction_ids", []), _now()])
    if rows:
        client(dataset).insert("run_cases", rows, column_names=[
            "run_id", "job_id", "case_id", "lead_type", "lead_id", "lead_name", "verdict", "person_id", "person_name",
            "confidence", "reason", "assessment", "entries", "updated_at"])
    return counts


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
        results, found, active = [], set(), {}
        with ThreadPoolExecutor(WORKERS) as pool:
            while queue or active:
                # Start new leads only while we still need people (and have units, if a budget was set).
                # Parallelism shrinks as the last people are found.
                while (queue and len(active) < workers_for(target - len(found)) and len(found) < target
                       and job.budget_left > 0 and not job.stop_requested()):
                    lead = queue.pop(0)
                    active[pool.submit(_work_lead, job, shared, lead)] = lead
                if not active:
                    break
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for f in done:
                    lead = active.pop(f)
                    try:
                        r = f.result()
                        _annotate(job.dataset, [r])
                        results.append(r)
                        verdict, _ = _verdict(r["assessment"])
                        pid = r["assessment"].get("responsible_person_id")
                        if verdict == "suggested" and pid and pid not in found and pid not in skipped:
                            found.add(pid)
                            job.progress["found"] = len(found)
                            job.event(f"Found {len(found)} of {target}: {r['assessment'].get('responsible_name')}")
                    except Exception as e:  # noqa: BLE001 - one bad lead must not stop the investigation
                        job.event(f"{lead['lead_name']}: failed ({e})")
                    job.bump(leads_done=1)
                    # Live report: rewrite the findings after every lead so people can start reviewing.
                    try:
                        job.progress.update(_conclude(job.dataset, job.run_id, job.job_id, results))
                    except Exception as e:  # noqa: BLE001 - the final write-up will try again
                        job.event(f"live report not updated ({e})")
                    job.progress["parallel"] = workers_for(target - len(found))
                    job.save("running", "investigating")
        stopped = job.stop_requested()
        why = ("stopped by a person" if stopped else "target reached" if len(found) >= target
               else "budget used up" if job.budget_left <= 0 else "no leads left")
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
    if not rows:
        return {"status": "none"}
    j = rows[0]
    j["params"], j["progress"] = json.loads(j["params"]), json.loads(j["progress"])
    if j["status"] == "running" and (_now() - j["updated_at"].replace(tzinfo=UTC)).total_seconds() > ALIVE_SECONDS:
        j["status"] = "stalled"  # the server running it was restarted (e.g. by a deploy)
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
        dataset, "SELECT person_id, argMax(correct, at) AS correct FROM run_accusations GROUP BY person_id")}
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
    for row in query_dicts(dataset, """SELECT job_id FROM run_jobs FINAL WHERE run_id = {r:String} AND status != 'running'""",
                           {"r": run_id}):
        _conclude(dataset, run_id, row["job_id"], _saved_results(dataset, row["job_id"]))
    if j.get("status") == "running":
        return j
    counts = _conclude(dataset, run_id, j["job_id"], _saved_results(dataset, j["job_id"]))
    p = j["progress"]
    p.update(counts)
    client(dataset).insert("run_jobs", [[run_id, j["job_id"], j["status"], j["phase"], json.dumps(j["params"]), json.dumps(p),
                                         j["started_at"], _now(), j.get("error", "")]],
                           column_names=["run_id", "job_id", "status", "phase", "params", "progress", "started_at",
                                         "updated_at", "error"])
    return status(dataset, run_id)
