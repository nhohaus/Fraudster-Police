import pytest

from fraudster import autorun


@pytest.fixture(autouse=True)
def _rules_without_trial(monkeypatch):
    """These tests check the verdict rules; the trial gate has its own tests (trial off here)."""
    monkeypatch.setattr(autorun.settings(), "trial_enabled", False)


def _lead(name, pid, conf, rec="accuse", money=True):
    a = {"responsible_name": name, "responsible_person_id": pid, "confidence": conf, "recommendation": rec,
         "knowledge": {"met": True}, "benefit": {"met": money}, "concealment": {"met": True},
         "transaction_ids": [f"T-{name}-{conf}"], "document_ids": [f"d-{conf}"], "reasoning": "x" * 60,
         "entry_actors": [pid]}
    return {"lead_type": "counterparty", "lead_id": f"L{conf}", "lead_name": f"Lead {conf}", "assessment": a}


def test_same_person_equal_confidence_merges_without_crash(monkeypatch):
    inserted = []
    monkeypatch.setattr(autorun, "client", lambda d: type("C", (), {"insert": lambda self, t, rows, column_names: inserted.extend(rows)})())
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: [] if "run_leads" in sql else [
        {"entry_number": t, "preparer_id": "p-1", "approver_id": ""} for t in (params or {}).get("t", [])])
    counts = autorun._conclude("practice", "r", "j", [_lead("Ann", "p-1", 0.9), _lead("Ann", "p-1", 0.9)])
    assert counts == {"suggested": 1, "review": 0, "unfinished": 0, "dismissed": 0}
    assert len(inserted) == 1
    assert set(inserted[0][12]) == {"T-Ann-0.9"}  # evidence pooled, one case


def test_no_money_link_goes_to_review():
    verdict, reason = autorun._verdict(_lead("Bob", "p-2", 0.95, money=False)["assessment"])
    assert verdict == "review" and "money" in reason


def test_bank_change_is_an_act_not_a_money_link():
    a = _lead("Cal", "p-9", 0.95, money=False)["assessment"]
    a["entry_actors"] = []
    a["links"] = [{"link_type": "BANK_DETAILS_CHANGED_BY", "strength": "hard", "person_hint": "Cal (p-9)",
                   "detail": "supplier bank -> ACCT-1", "document_ids": ["doc-change"]}]
    assert autorun._verdict(a)[0] == "review"  # acted, but nothing ties the money to him
    a["links"].append({"link_type": "HOLDER_IS_HOUSEHOLD", "strength": "hard", "person_hint": "Cal (p-9)",
                       "detail": "ACCT-1 held by his partner", "document_ids": ["doc-holder"]})
    assert autorun._verdict(a)[0] == "suggested"
    a["links"][0]["person_hint"] = "Someone Else (p-1)"
    assert autorun._verdict(a)[0] == "dismissed"  # only the payee's household: someone else acted


def test_act_and_money_must_come_from_different_documents():
    a = _lead("Cal", "p-9", 0.95, money=False)["assessment"]
    a["entry_actors"] = []
    a["links"] = [{"link_type": "PAYEE_IDENTITY_MISMATCH", "strength": "hard", "person_hint": "Cal (p-9)",
                   "detail": "keyed payee address differs from registry", "document_ids": ["doc-setup", "doc-registry"]},
                  {"link_type": "APPROVAL_SET_BY_OTHER", "strength": "hard", "person_hint": "Cal (p-9)",
                   "detail": "approval recorded under the id of p-2", "document_ids": ["doc-setup"]}]
    assert autorun._hard_money_link(a) is not None  # doc-registry is not one of the act's documents
    a["links"][0]["document_ids"] = ["doc-setup"]
    assert autorun._hard_money_link(a) is None


def test_approver_alone_is_not_an_act_but_approval_under_another_id_is():
    a = _lead("Kofi", "p-197", 0.9)["assessment"]
    a["links"] = []  # assessed with document links: keying/approving alone is routine
    assert autorun._verdict(a)[0] == "dismissed"
    a["links"] = [{"link_type": "SELF_APPROVAL_RECORDED", "strength": "soft", "person_hint": "Kofi (p-197)",
                   "detail": "", "document_ids": ["d"]}]
    assert not autorun._acted(a)[0]  # keying + self-approval is processing: it needs the money tied to him
    a["links"].append({"link_type": "HOLDER_IS_HOUSEHOLD", "strength": "hard", "person_hint": "Kofi (p-197)",
                       "detail": "payee account held by his spouse", "document_ids": ["d-holder"]})
    assert autorun._acted(a)[0]
    a["links"] = [{"link_type": "APPROVAL_SET_BY_OTHER", "strength": "hard", "person_hint": "Kofi (p-197)",
                   "detail": "approval recorded under the id of p-2", "document_ids": ["d"]}]
    assert autorun._acted(a)[0]  # impersonating an approver is never routine


def test_processor_routine_act_counts_only_with_the_money_tied_to_them():
    a = _lead("Pat", "p-8", 0.9)["assessment"]
    a.update(entry_actors=[], processors=["p-8"], links=[
        {"link_type": "RECORD_CREATED_BY", "strength": "hard", "person_hint": "Pat (p-8)", "document_ids": ["d-ch"]}])
    assert not autorun._acted(a)[0]  # HR / payroll create records every day
    a["links"].append({"link_type": "ACCOUNT_FIRST_PAID_FOR_OTHER", "strength": "hard", "person_hint": "Pat (p-8)",
                       "document_ids": ["d-setup"]})
    assert autorun._acted(a)[0]
    a["processors"] = []
    a["links"] = a["links"][:1]
    assert autorun._acted(a)[0]  # not a processor: creating the record is their own act


def test_change_history_actor_replaces_the_impersonated_approver(monkeypatch):
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: [
        {"entry_number": "GJ-1", "preparer_id": "p-326", "approver_id": "p-197"}])
    a = {"transaction_ids": ["GJ-1"], "links": [{"transaction_id": "GJ-1", "link_type": "APPROVAL_SET_BY_OTHER",
         "person_hint": "Cy (p-326)", "detail": "GJ-1: approval recorded by Cy (p-326) under the id of p-197 on x"}]}
    autorun._annotate("practice", [{"assessment": a}])
    assert a["entry_actors"] == ["p-326"]


def test_names_match_on_person_id_not_substring():
    link = {"person_hint": "Ann B. Smith (p-10)"}
    assert autorun._names(link, "p-10", "")
    assert not autorun._names(link, "p-1", "Ann B. Smith")  # same name, different person
    assert not autorun._names({"person_hint": "Ann B. Smithson"}, "", "Ann B. Smith")


def test_money_received_without_acting_goes_to_review():
    a = _lead("Al", "p-3", 0.8)["assessment"]
    a["knowledge"] = {"met": False}
    verdict, reason = autorun._verdict(a)
    assert verdict == "review" and "acted" in reason


def test_parallelism_shrinks_as_people_are_found():
    assert autorun.workers_for(20) == 10
    assert autorun.workers_for(3) == 6
    assert autorun.workers_for(1) == 6  # never fewer than MIN_WORKERS: the shared client throttles requests
    assert autorun.workers_for(0) == 6


def test_payee_who_did_not_act_is_dismissed_and_points_to_the_actor():
    a = _lead("Mei", "p-5", 0.85)["assessment"]
    a["entry_actors"] = []
    a["hard_links"] = [
        {"link_type": "HOLDER_AT_STAFF_ADDRESS", "strength": "hard", "person_hint": "Mei (p-5)", "detail": "household"},
        {"link_type": "LEAVER_REACTIVATED_BY", "strength": "soft", "person_hint": "Pete (p-6)", "detail": "reactivated"},
    ]
    verdict, reason = autorun._verdict(a)
    assert verdict == "dismissed" and "payee" in reason and "Pete" in reason


def test_person_who_keyed_the_entry_counts_as_acting():
    a = _lead("Cla", "p-7", 0.95)["assessment"]
    a["entry_actors"] = ["p-7"]
    assert autorun._verdict(a)[0] == "suggested"


# ---------- planning ----------
def _h(kind, lid, entries, branch, score=10.0):
    return {"lead_type": kind, "lead_id": lid, "lead_name": lid, "score": score, "branches": [branch], "entries": entries}


def test_plan_covers_every_branch_before_going_deep():
    billing = [_h("counterparty", f"S{i}", [f"B-{i}"], "Billing", 50 - i) for i in range(10)]
    stock = [_h("pattern", "R16", ["I-1", "I-2"], "Asset misappropriation", 15)]
    scored = [_h("person", f"p-{i}", [f"P-{i}"], "Score", 100 - i) for i in range(10)]
    plan = autorun.plan_leads([scored, billing, stock], 6, set(), set(), set(), head=2)
    assert [lead["lead_id"] for lead in plan] == ["p-0", "S0", "R16", "p-1", "S1", "p-2"]


def test_plan_merges_one_target_across_branches_and_tests_the_other_scheme_second():
    expense = [_h("person", "p-1", ["E-1", "E-2"], "Expense reimbursement")]
    corruption = [_h("person", "p-1", ["C-1"], "Corruption")]
    plan = autorun.plan_leads([[], expense, corruption], 10, set(), set(), set())
    assert len(plan) == 1
    assert plan[0]["entries"] == ["E-1", "C-1", "E-2"]
    assert plan[0]["branches"] == ["Expense reimbursement", "Corruption"]


def test_plan_never_starts_two_leads_with_the_same_entry():
    a = [_h("person", "p-1", ["X", "Y"], "Payroll")]
    b = [_h("counterparty", "Acme", ["X", "Z"], "Billing")]
    plan = autorun.plan_leads([[], a, b], 10, set(), set(), set())
    assert [lead["entries"][0] for lead in plan] == ["X", "Z"]


def test_plan_new_only_skips_accused_and_examined_entries_and_puts_examined_targets_last():
    scored = [_h("person", "p-accused", ["A-1"], "Score", 99), _h("person", "p-old", ["O-1", "O-2"], "Score", 90),
              _h("counterparty", "Done", ["D-1"], "Score", 80), _h("counterparty", "New", ["N-1"], "Score", 10)]
    plan = autorun.plan_leads([scored], 10, skip_people={"p-accused"},
                              skip_leads={("person", "p-old"), ("counterparty", "Done")}, skip_entries={"O-1", "D-1"})
    # Accused: gone. "Done": examined and nothing new to test: gone. "p-old": examined with O-1, comes back last
    # with the entry nobody tested yet.
    assert [(lead["lead_id"], lead["entries"]) for lead in plan] == [("New", ["N-1"]), ("p-old", ["O-2"])]


def test_plan_respects_max_leads():
    scored = [_h("person", f"p-{i}", [f"P-{i}"], "Score") for i in range(5)]
    assert len(autorun.plan_leads([scored], 3, set(), set(), set())) == 3


def test_plan_document_actor_reuses_held_entries_and_stays_in_first_tier():
    actor = {**_h("person", "p-9", ["H-1", "H-2"], "Document actor", 20), "reuse_held": True}
    fresh = [_h("counterparty", "New", ["N-1"], "Billing")]
    plan = autorun.plan_leads([[], [actor], fresh], 10, set(), skip_leads={("person", "p-9")}, skip_entries={"H-1"})
    assert [(lead["lead_id"], lead["entries"]) for lead in plan] == [("p-9", ["H-1", "H-2"]), ("New", ["N-1"])]


INSTRUCTED = {"link_type": "INSTRUCTION_BY", "strength": "soft", "person_hint": "Omar (p-53)", "document_ids": ["doc-mail"]}


def _misstated(**over):
    a = {"responsible_name": "Omar", "responsible_person_id": "p-53", "confidence": 0.85, "recommendation": "accuse",
         "scheme_kind": "books_misstated", "target_rules": ["R12c"], "entry_actors": [], "links": [INSTRUCTED],
         "knowledge": {"met": True, "document_ids": ["doc-mail"]}, "benefit": {"met": False},
         "motive": {"met": True, "document_ids": ["doc-incentive"]}, "concealment": {"met": True},
         "transaction_ids": ["GJ-1"], "reasoning": "x" * 80}
    a.update(over)
    return a


def test_books_misstated_needs_no_money_tie_but_act_motive_and_reversal():
    a = _misstated(entry_actors=["p-53"])
    assert autorun._verdict(a)[0] == "suggested"
    assert autorun._verdict(_misstated(links=[]))[0] == "review"  # no document act: not shown acting
    assert autorun._verdict(_misstated(links=[], entry_actors=["p-53"]))[0] == "review"  # booking alone is routine
    verdict, reason = autorun._verdict(_misstated(entry_actors=["p-53"], motive={"met": True, "document_ids": []}))
    assert verdict == "review" and "target" in reason
    verdict, reason = autorun._verdict(_misstated(entry_actors=["p-53"], concealment={"met": False}))
    assert verdict == "review" and "reversal" in reason
    verdict, reason = autorun._verdict(_misstated(entry_actors=["p-53"], target_rules=[]))
    assert verdict == "review" and "ledger signal" in reason
    a = _misstated(entry_actors=["p-53"], trial={"conclusion": "review", "reason": "a genuine return"})
    assert autorun._verdict(a) == ("review", "trial: a genuine return")


def test_two_responsible_people_become_two_cases_each_needing_their_own_act(monkeypatch):
    inserted = []
    monkeypatch.setattr(autorun, "client", lambda d: type("C", (), {"insert": lambda self, t, rows, column_names: inserted.extend(rows)})())
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: [
        {"entry_number": t, "preparer_id": "p-1", "approver_id": ""} for t in (params or {}).get("t", [])]
        if "FROM entries" in sql else [])
    monkeypatch.setattr(autorun.settings(), "trial_enabled", False)
    lead = _lead("Ann", "p-1", 0.9)
    lead["assessment"]["also_responsible"] = [
        {"name": "Ben", "person_id": "p-2", "act": "changed the bank details", "document_ids": ["doc-b"]},
        {"name": "Cy", "person_id": "p-3", "act": "was told about it", "document_ids": []}]
    lead["assessment"]["links"] = [{"link_type": "BANK_DETAILS_CHANGED_BY", "strength": "hard", "person_hint": "Ben (p-2)",
                                    "document_ids": ["doc-b"]},
                                   {"link_type": "SELF_APPROVAL_RECORDED", "strength": "soft", "person_hint": "Ann (p-1)",
                                    "document_ids": ["doc-a"]},
                                   {"link_type": "ACCOUNT_FIRST_PAID_FOR_OTHER", "strength": "hard", "person_hint": "Ann (p-1)",
                                    "document_ids": ["doc-setup"]},
                                   {"link_type": "HOLDER_IS_HOUSEHOLD", "strength": "hard", "person_hint": "Ben (p-2)",
                                    "document_ids": ["doc-holder"]}]
    counts = autorun._conclude("practice", "r", "j", [lead])
    by = {row[7]: row[6] for row in inserted}
    assert by == {"p-1": "suggested", "p-2": "suggested", "p-3": "review"} and counts["suggested"] == 2


def test_untried_co_person_is_not_suggested_while_the_trial_is_on():
    a = _lead("Ann", "p-1", 0.9)["assessment"]
    a["also_responsible"] = [{"name": "Ben", "person_id": "p-2", "act": "x", "document_ids": ["doc-b"]}]
    a["links"] = [{"link_type": "BANK_DETAILS_CHANGED_BY", "strength": "hard", "person_hint": "Ben (p-2)", "document_ids": ["doc-b"]}]
    ben = autorun.persons(a)[1]
    assert autorun._verdict(ben, require_trial=True)[0] == "review"


def test_misstatement_motive_from_the_incentive_statement():
    link = {"strength": "hard", "person_hint": "Omar (p-53)", "document_ids": ["doc-inc"]}
    a = _misstated(entry_actors=["p-53"], motive={"met": False}, links=[INSTRUCTED, {**link, "link_type": "TARGET_MET_BY_LATER_CREDITED"}])
    assert autorun._verdict(a)[0] == "suggested"
    a = _misstated(entry_actors=["p-53"], links=[{**link, "link_type": "TARGET_MISSED_ANYWAY", "strength": "soft"}])
    verdict, reason = autorun._verdict(a)
    assert verdict == "review" and "missed" in reason


def test_co_person_inherits_no_benefit_confidence_or_recommendation():
    a = _lead("Ann", "p-1", 0.95)["assessment"]
    a["also_responsible"] = [{"name": "Ben", "person_id": "p-2", "act": "changed the bank details", "document_ids": ["doc-b"]}]
    a["links"] = [{"link_type": "BANK_DETAILS_CHANGED_BY", "strength": "hard", "person_hint": "Ben (p-2)", "document_ids": ["doc-b"]}]
    ben = autorun.persons(a)[1]
    assert ben["benefit"]["met"] is False and ben["confidence"] == 0 and ben["recommendation"] == "review"
    assert autorun._verdict(ben)[0] == "review"


def test_conclude_never_mutates_live_results_and_keeps_the_strongest_case_across_jobs(monkeypatch):
    inserted = []
    monkeypatch.setattr(autorun, "client", lambda d: type("C", (), {"insert": lambda self, t, rows, column_names: inserted.extend(rows)})())
    strong = _lead("Ann", "p-1", 0.95)
    strong["assessment"]["links"] = [
        {"link_type": "SELF_APPROVAL_RECORDED", "strength": "soft", "person_hint": "Ann (p-1)", "document_ids": ["d"]},
        {"link_type": "ACCOUNT_FIRST_PAID_FOR_OTHER", "strength": "hard", "person_hint": "Ann (p-1)", "document_ids": ["d2"]}]
    import json
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: (
        [{"job_id": "job-1", "result": json.dumps(strong)}] if "run_leads" in sql else
        [{"entry_number": t, "preparer_id": "p-1", "approver_id": ""} for t in (params or {}).get("t", [])]))
    weak = _lead("Ann", "p-1", 0.4, rec="request_more")  # a later job finds less about the same person
    before = json.dumps(weak, sort_keys=True)
    autorun._conclude("practice", "r", "job-2", [weak])
    autorun._conclude("practice", "r", "job-2", [weak])
    assert json.dumps(weak, sort_keys=True) == before  # pooling never touches the live result
    last = inserted[-1]
    assert last[1] == "job-1" and last[6] == "suggested"  # the earlier job's stronger case is kept
    assert json.loads(last[11]).get("also_via") == ["Lead 0.4"]  # pooled once per pass, not growing


class _CapJob:
    dataset, run_id = "practice", "r"

    def __init__(self):
        self.events, self.cap_reached = [], False

    def event(self, text):
        self.events.append(text)

    def reserve(self, n=1):
        return True


def test_unit_cap_stops_requests_without_failing_the_lead(monkeypatch):
    from fraudster.pbc_client import BudgetExceeded

    class Capped:
        def cached(self, tx):
            return None

        def fetch(self, ids):
            raise BudgetExceeded("would exceed the cap")
    monkeypatch.setattr(autorun.runs, "requested", lambda d, r: set())
    job = _CapJob()
    assert autorun._request(job, Capped(), "GJ-1") is False
    assert autorun._request(job, Capped(), "GJ-2") is False
    assert job.cap_reached and len([e for e in job.events if "Unit cap" in e]) == 1


def test_failed_reading_does_not_lose_the_lead(monkeypatch):
    monkeypatch.setattr(autorun.evidence, "extract", lambda d, tx: (_ for _ in ()).throw(RuntimeError("429 quota")))
    job = _CapJob()
    autorun._read(job, "Lead", "GJ-1")  # no exception
    assert "reading GJ-1 failed" in job.events[0]


def _claim(**over):
    a = {"responsible_name": "Lee", "responsible_person_id": "p-15", "confidence": 0.9, "recommendation": "accuse",
         "knowledge": {"met": True, "document_ids": ["doc-claim"]}, "benefit": {"met": True, "document_ids": ["doc-bank"]},
         "concealment": {"met": True}, "transaction_ids": ["GJ-7"], "entry_actors": ["p-15"],
         "own_payee_entries": ["GJ-7"], "reasoning": "x" * 80,
         "links": [{"link_type": "CLAIM_SUBMITTED_BY", "strength": "soft", "person_hint": "Lee (p-15)", "document_ids": ["doc-claim"]}]}
    a.update(over)
    return a


def test_reimbursement_into_own_account_is_not_a_money_link():
    verdict, reason = autorun._verdict(_claim())
    assert verdict == "review" and "own registered account" in reason


def test_documented_overclaim_is_the_money_link_for_a_reimbursement():
    warn = {"link_type": "STAFF_WARNING", "strength": "soft", "person_hint": "", "transaction_id": "GJ-7",
            "detail": "AP: receipt differs from claim", "document_ids": ["doc-mail"]}
    assert autorun._verdict(_claim(links=_claim()["links"] + [warn]))[0] == "suggested"
    assert autorun._verdict(_claim(overclaim={"met": True, "document_ids": ["doc-receipt"]}))[0] == "suggested"
    assert autorun._verdict(_claim(overclaim={"met": True, "document_ids": []}))[0] == "review"  # needs a document


def test_heartbeat_reports_long_steps(monkeypatch):
    job = autorun.Job.__new__(autorun.Job)
    import threading
    import time
    job.lock, job.status, job._steps, job._last_event = threading.Lock(), "running", {}, time.time() - 120
    events = []
    job.event = lambda text: (events.append(text), setattr(job, "status", "done"))
    with job.step("Lead: assessing"):
        monkeypatch.setattr(autorun.time, "sleep", lambda s: None)
        job.heartbeat(every=60)
    assert events and "Still working: Lead: assessing" in events[0]
    assert job._steps == {}


def test_lead_that_still_wants_documents_is_unfinished_not_dismissed():
    a = _lead("", "", 0.9, rec="request_more")["assessment"]
    a["responsible_name"], a["next_entries"] = "", ["GJ-9"]
    verdict, reason = autorun._verdict(a)
    assert verdict == "unfinished" and "needs more documents (GJ-9)" in reason


def test_documents_reveal_new_actors_as_free_leads():
    r = {"lead_name": "Arbview Leasing", "assessment": {"responsible_name": "", "links": [
        {"link_type": "SELF_APPROVAL_RECORDED", "person_hint": "Cy H. Hal (p-326)", "transaction_id": "GJ-1"},
        {"link_type": "APPROVAL_SET_BY_OTHER", "person_hint": "Cy H. Hal (p-326)", "transaction_id": "GJ-2"},
        {"link_type": "STAFF_WARNING", "person_hint": "", "transaction_id": "GJ-1"},
        {"link_type": "ACCOUNT_KEYED_BY", "person_hint": "Known P. Erson (p-1)", "transaction_id": "GJ-1"},
        {"link_type": "HOLDER_IS_HOUSEHOLD", "person_hint": "Pay E. Ee (p-7)", "transaction_id": "GJ-1"}]}}
    new = autorun.discovered_actors(r, known={("person", "p-1")}, skip_people=set())
    assert [(x["lead_id"], x["entries"], x["reuse_held"]) for x in new] == [("p-326", ["GJ-1", "GJ-2"], True)]
    assert new[0]["branches"] == ["Document actor"] and new[0]["discovered_by"] == "Arbview Leasing"
    assert autorun.discovered_actors(r, known=set(), skip_people={"p-326", "p-1"}) == []


def test_followups_take_unfinished_leads_best_first_with_the_named_entries():
    def res(name, conf, rec, nxt, spent=2):
        r = _lead(name, "", conf, rec=rec)
        r.update(lead_id=name, entries=["E1", "E2", "E3"], spent=spent)
        r["assessment"].update(responsible_name="", next_entries=nxt)
        return r
    out = autorun.followups([res("A", 0.3, "request_more", []), res("B", 0.9, "request_more", ["X9"]),
                             res("C", 0.9, "drop", [])], done=set())
    assert [x["lead_id"] for x in out] == ["B", "A"]
    assert out[0]["entries"] == ["E1", "E2", "X9", "E3"] and out[0]["prior_spent"] == 2 and out[0]["followup"]
    assert autorun.followups([res("B", 0.9, "request_more", [])], done={("counterparty", "B")}) == []


def test_allowed_next_includes_entries_the_documents_quote_and_staff_they_name(monkeypatch):
    monkeypatch.setattr(autorun.investigator, "_lead_entries", lambda d, t, i: {"P-" + i} if t == "person" else {"L1"})
    a = {"responsible_person_id": "", "mentioned_entries": ["GJ-2025-0002066"], "named_people": ["p-5"]}
    allowed = autorun._allowed_next("practice", {"lead_type": "person", "lead_id": "p-9"}, a, ["E1"])
    assert allowed == {"E1", "P-p-9", "GJ-2025-0002066", "P-p-5"}  # the lead's own, quoted, named staff's


def test_same_act_across_counterparties_becomes_a_pattern_lead(monkeypatch):
    def res(cp, txs, who="Laura E. Win (p-167)"):
        return {"lead_name": cp, "lead_type": "counterparty", "lead_id": cp,
                "assessment": {"recommendation": "drop", "links": [
                    {"link_type": "HOLD_RELEASED_BY", "person_hint": who, "transaction_id": t} for t in txs]}}
    results = [res("Corvard", ["GJ-1"]), res("Selburn", ["GJ-2"]), res("Pellway", ["GJ-3", "GJ-4"]),
               res("Other", ["GJ-9"], who="Dev K. Mer (p-278)")]
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: [
        {"entry_number": t, "cp": {"GJ-1": "Corvard", "GJ-2": "Selburn"}.get(t, "Pellway")} for t in params["t"]])
    pats = autorun.pattern_actors("practice", results, raised=set())
    assert [(p["lead_id"], p["entries"]) for p in pats] == [("p-167", ["GJ-1", "GJ-2", "GJ-3", "GJ-4"])]
    assert pats[0]["pattern"]["counterparties"] == ["Corvard", "Pellway", "Selburn"] and pats[0]["reuse_held"]
    assert autorun.pattern_actors("practice", results, raised={("p-167", "HOLD_RELEASED_BY")}) == []
    # one counterparty only: not a cross-case pattern
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: [{"entry_number": t, "cp": "Pellway"} for t in params["t"]])
    assert autorun.pattern_actors("practice", results, raised=set()) == []


def test_role_normal_compares_with_peers_of_the_same_title(monkeypatch):
    def q(d, sql, params=None):
        if "SELECT title" in sql:
            return [{"title": "AR specialist"}]
        if "FROM people WHERE title" in sql:
            return [{"person_id": "p-278", "name": "Dev"}, {"person_id": "p-300", "name": "Ann"}]
        return [{"pid": "p-278", "n": 1}]
    monkeypatch.setattr(autorun, "query_dicts", q)
    r = autorun.role_normal("practice", "p-167", "HOLD_RELEASED_BY", 6)
    assert r["peers"] == {"Dev": 1, "Ann": 0} and r["peer_average"] == 0.5 and r["ratio_to_peers"] == 12.0


def test_a_pattern_the_ai_would_drop_goes_to_review_not_away():
    a = _lead("Laura", "p-167", 0.3, rec="drop")["assessment"]
    a["pattern"] = {"act": "HOLD_RELEASED_BY", "entries": ["E1", "E2", "E3", "E4"], "counterparties": ["A", "B", "C", "D"]}
    a["role_normal"] = {"peers": {"Dev": 0}}
    verdict, reason = autorun._verdict(a)
    assert verdict == "review" and "4 entries of 4 counterparties" in reason and "Dev 0" in reason
    del a["pattern"]
    assert autorun._verdict(a)[0] == "dismissed"


def _unfinished(lid, conf, pid="", acted=False):
    r = _lead("", pid, conf, rec="request_more")
    r.update(lead_id=lid, lead_name=lid, entries=["E1", "E2", "E3"], spent=2)
    r["assessment"].update(responsible_name=pid and f"N {pid}", responsible_person_id=pid, next_entries=[],
                           entry_actors=[], knowledge={"met": False})
    if acted:
        r["assessment"]["links"] = [{"link_type": "BANK_DETAILS_CHANGED_BY", "strength": "hard",
                                     "person_hint": f"N {pid} ({pid})", "detail": "changed", "document_ids": ["d1"]}]
    return r


def test_priority_queue_deepens_documented_acts_first_then_actors_then_planned_then_the_rest():
    results = [_unfinished("Sales", 0.95), _unfinished("Named", 0.4, "p-7", acted=True), _unfinished("Weak", 0.9, "p-8")]
    planned, actors, followed = [{"lead_type": "counterparty", "lead_id": "P1", "lead_name": "P1"}], \
        [{"lead_type": "person", "lead_id": "p-3", "lead_name": "Actor", "discovered_by": "X"}], set()
    order = []
    while (x := autorun.next_lead(planned, actors, results, followed)) is not None:
        order.append((x.get("tier") or "", x["lead_id"]))
        if x.get("followup"):
            followed.add((x["lead_type"], x["lead_id"]))
    # the named person's documented act first, then the free actor, the planned lead, the rest best first
    assert order == [("a", "Named"), ("", "p-3"), ("", "P1"), ("d", "Sales"), ("d", "Weak")]


def test_a_new_documented_act_jumps_ahead_of_the_planned_leads():
    planned = [{"lead_type": "counterparty", "lead_id": f"P{i}", "lead_name": f"P{i}"} for i in range(3)]
    results = [_unfinished("Sales", 0.95)]
    assert autorun.next_lead(planned, [], results, set())["lead_id"] == "P0"
    results.append(_unfinished("Named", 0.5, "p-7", acted=True))  # re-ranked after the next lead
    assert autorun.next_lead(planned, [], results, set())["lead_id"] == "Named"


def test_unfinished_lead_that_twice_names_nobody_stops_and_is_dismissed():
    a = _unfinished("Sales", 0.9)["assessment"]
    assert not autorun._stop_if_nobody(a, [autorun._seen(a)])  # once is not enough
    assert autorun._verdict(a)[0] == "unfinished"
    assert autorun._stop_if_nobody(a, [autorun._seen(a), autorun._seen(a)])
    verdict, reason = autorun._verdict(a)
    assert verdict == "dismissed" and "nobody responsible" in reason
    assert autorun.followups([{**_unfinished("Sales", 0.9), "assessment": a}], set()) == []
    unsure = _unfinished("Sales", 0.6)["assessment"]
    assert not autorun._stop_if_nobody(unsure, [autorun._seen(unsure)] * 2)  # not sure enough: follow it up
    named = _unfinished("N", 0.9, "p-7")["assessment"]
    assert not autorun._stop_if_nobody(named, [autorun._seen(named)] * 2)


def test_work_lead_stops_asking_once_two_assessments_name_nobody(monkeypatch):
    asked = []
    monkeypatch.setattr(autorun.runs, "requested", lambda d, r: set(asked))
    monkeypatch.setattr(autorun, "_request", lambda job, c, tx: asked.append(tx) or True)
    monkeypatch.setattr(autorun, "_read", lambda *a: None)
    monkeypatch.setattr(autorun, "_next_entries", lambda d, lead, a, e: e)
    monkeypatch.setattr(autorun, "_pattern_context", lambda d, lead: None)
    monkeypatch.setattr(autorun, "_try", lambda job, c, lead, a, s: (a, s))
    monkeypatch.setattr(autorun, "_extras", lambda job, c, lead, a, s: (a, s))
    monkeypatch.setattr(autorun, "client", lambda d: type("C", (), {"insert": lambda *a, **k: None})())
    monkeypatch.setattr(autorun.investigator, "assess", lambda *a, **k: {
        "recommendation": "request_more", "responsible_name": "", "responsible_person_id": "", "confidence": 0.92,
        "summary": "nobody", "next_entries": ["E9"]})
    job = type("J", (), {"dataset": "practice", "run_id": "r", "job_id": "j", "event": lambda self, t: None,
                         "stop_requested": lambda self: False})()
    lead = {"lead_type": "counterparty", "lead_id": "Sales", "lead_name": "Sales", "entries": ["E1", "E2", "E3"],
            "followup": True, "history": [{"person": "", "confidence": 0.95}]}
    r = autorun._work_lead(job, None, lead)
    assert asked == []  # the re-assessment is the second 'nobody': no new requests
    assert autorun._verdict(r["assessment"])[0] == "dismissed" and len(r["history"]) == 2


def test_failed_lead_is_tried_once_more_then_given_up(monkeypatch):
    calls = []

    def work(job, client_, lead):
        calls.append(lead["lead_id"])
        if lead["lead_id"] == "Mei":
            raise RuntimeError("504 DEADLINE_EXCEEDED")
        return {**lead, "assessment": {"recommendation": "drop", "responsible_name": ""}, "spent": 1}
    plan = [{"lead_type": "person", "lead_id": i, "lead_name": i, "entries": ["E"]} for i in ("Mei", "Ann")]
    monkeypatch.setattr(autorun, "_plan", lambda job: [dict(x) for x in plan])
    monkeypatch.setattr(autorun, "_work_lead", work)
    for f in ("_annotate", "pattern_actors"):
        monkeypatch.setattr(autorun, f, lambda *a, **k: [])
    monkeypatch.setattr(autorun, "discovered_actors", lambda *a, **k: [])
    monkeypatch.setattr(autorun, "_merge_reworked", lambda job, results, seen: results)
    monkeypatch.setattr(autorun, "_conclude", lambda *a, **k: {})
    monkeypatch.setattr(autorun, "accused_people", lambda d: [])
    monkeypatch.setattr(autorun, "PbcClient", lambda d: None)
    monkeypatch.setattr(autorun.docrequests, "sweep", lambda *a: 0)
    monkeypatch.setattr(autorun.docrequests, "waiting_count", lambda *a: 0)
    events = []
    job = type("J", (), {"dataset": "practice", "run_id": "r", "job_id": "j", "params": {"target": 3},
                         "progress": {}, "budget_left": 10, "cap_reached": False, "status": "running",
                         "event": lambda self, t: events.append(t), "save": lambda self, s, p, e="": None,
                         "heartbeat": lambda self: None, "stop_requested": lambda self: False,
                         "bump": lambda self, **k: None})()
    autorun._run(job)
    assert sorted(calls) == ["Ann", "Mei", "Mei"]  # retried once, not lost, not retried for ever
    assert any("trying it once more" in e for e in events) and any("giving up" in e for e in events)
