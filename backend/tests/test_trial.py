"""Pro/contra trial with Gemini stubbed: the code, not the model, decides whether an accusation stands."""

from fraudster import autorun, trial

DOCS = {"doc-a", "doc-b"}
DEFENSE = [{"kind": k, "explanation": f"innocent {k}", "plausibility": "medium", "would_rule_out": "x"}
           for k in ("someone_else_acted", "policy_allows")]


def _judge(*statuses, settle="", docs=("doc-a",)):
    return {"rulings": [{"index": i, "status": s, "ruling": "r", "document_ids": list(docs)} for i, s in enumerate(statuses)],
            "reason": "because", "settling_entry": settle, "settling_why": "would show who changed it"}


def test_suggested_only_when_no_explanation_is_supported():
    t = trial.decide([], DEFENSE, _judge("contradicted", "unsupported"), DOCS, set())
    assert t["conclusion"] == "suggested" and t["surviving"] == []
    assert all(d["ruled_out"] for d in t["defense"])


def test_supported_explanation_sends_case_to_review_with_settling_entry():
    t = trial.decide([], DEFENSE, _judge("contradicted", "supported", settle="GJ-9"), DOCS, {"GJ-9"})
    assert t["conclusion"] == "review"
    assert [s["kind"] for s in t["surviving"]] == ["policy_allows"]
    assert t["settling_entry"] == {"transaction_id": "GJ-9", "why": "would show who changed it", "requested": False}


def test_trial_fails_closed_without_documents():
    # "supported" with nothing to cite (an absence such as "no benefit") keeps the case in review
    t = trial.decide([], DEFENSE, _judge("supported", "unsupported", docs=("doc-invented",)), DOCS, set())
    assert t["conclusion"] == "review" and [s["kind"] for s in t["surviving"]] == ["someone_else_acted"]
    # "contradicted" only counts with a real document behind it
    t = trial.decide([], DEFENSE, _judge("contradicted", "contradicted", docs=("doc-invented",)), DOCS, set())
    assert t["conclusion"] == "review" and len(t["surviving"]) == 2


def test_skipped_explanation_survives_and_unknown_settling_entry_is_dropped():
    j = _judge("contradicted", settle="GJ-not-a-candidate")  # no ruling for index 1
    t = trial.decide([], DEFENSE, j, DOCS, {"GJ-9"})
    assert t["conclusion"] == "review" and t["settling_entry"] is None


def test_no_defense_is_not_a_free_pass():
    assert trial.decide([], [], {"rulings": []}, DOCS, set())["conclusion"] == "review"


def _stub_world(monkeypatch, judge, fail=False):
    monkeypatch.setattr(trial, "gather", lambda d, r, lead, a: {"GJ-1": {"documents": [{"document_id": "doc-a"}], "facts": []}})
    monkeypatch.setattr(trial, "candidates", lambda d, r, lead, a: [{"entry_number": "GJ-9"}])
    monkeypatch.setattr(trial.records, "context", lambda *a, **k: {
        "documents": [{"id": "rec:policy/REV.html", "kind": "policy", "text": "revenue on shipment"}],
        "ids": {"rec:policy/REV.html"}})
    calls = []

    def ask(system, prompt, schema, model=None):
        calls.append(schema.__name__)
        if fail:
            raise RuntimeError("quota")
        return {"Prosecution": {"act": {"point": "he changed the bank", "document_ids": ["doc-a", "doc-x"]},
                                "money": {"point": "his partner's account", "document_ids": ["doc-a"]},
                                "intent": {"point": "twice", "document_ids": []}},
                "Defense": {"explanations": DEFENSE},
                "Judgement": judge}[schema.__name__]
    monkeypatch.setattr(trial, "_ask", ask)
    return calls


def test_run_calls_prosecution_defense_then_judge(monkeypatch):
    calls = _stub_world(monkeypatch, _judge("contradicted", "contradicted"))
    t = trial.run("practice", "r", {"lead_type": "person", "lead_id": "p-1"}, {"responsible_name": "Ann"})
    assert sorted(calls[:2]) == ["Defense", "Prosecution"] and calls[2] == "Judgement"
    assert t["conclusion"] == "suggested" and t["rounds"] == 1
    assert t["prosecution"][0]["document_ids"] == ["doc-a"]  # invented id dropped


def test_no_document_for_the_money_means_review(monkeypatch):
    _stub_world(monkeypatch, _judge("contradicted", "contradicted"))
    real = trial._ask
    monkeypatch.setattr(trial, "_ask", lambda system, prompt, schema, model=None: (
        {"act": {"point": "p", "document_ids": ["doc-a"]}, "money": {"point": "none shown", "document_ids": []},
         "intent": {"point": "", "document_ids": []}} if schema.__name__ == "Prosecution" else real(system, prompt, schema, model)))
    t = trial.run("practice", "r", {"lead_type": "person", "lead_id": "p-1"}, {"responsible_name": "Ann"})
    assert t["conclusion"] == "review" and "money" in t["reason"]


def test_failed_trial_is_review(monkeypatch):
    _stub_world(monkeypatch, {}, fail=True)
    t = trial.run("practice", "r", {"lead_type": "person", "lead_id": "p-1"}, {"responsible_name": "Ann"})
    assert t["conclusion"] == "review" and t["failed"]


def _candidate():
    return {"responsible_name": "Cal", "responsible_person_id": "p-9", "confidence": 0.9, "recommendation": "accuse",
            "knowledge": {"met": True}, "benefit": {"met": True}, "concealment": {"met": True},
            "transaction_ids": ["GJ-1"], "entry_actors": ["p-9"], "reasoning": "x" * 80}


def test_verdict_follows_the_trial(monkeypatch):
    monkeypatch.setattr(autorun.settings(), "trial_enabled", True)
    a = _candidate()
    assert autorun._verdict(a, require_trial=False)[0] == "suggested"
    verdict, reason = autorun._verdict(a)  # with the trial on, an untried case is never suggested
    assert verdict == "review" and "not yet tried" in reason
    a["trial"] = {"conclusion": "review", "reason": "the policy allows it"}
    verdict, reason = autorun._verdict(a)
    assert verdict == "review" and reason == "trial: the policy allows it"
    a["trial"]["conclusion"] = "suggested"
    assert autorun._verdict(a)[0] == "suggested"


class _Job:
    dataset, run_id = "practice", "r"

    def __init__(self):
        self.events, self.requested = [], []

    def event(self, text):
        self.events.append(text)

    def stop_requested(self):
        return False


def test_settling_entry_is_requested_and_the_trial_rerun_once(monkeypatch):
    job = _Job()
    monkeypatch.setattr(autorun, "_annotate", lambda d, results: None)
    monkeypatch.setattr(autorun, "_request", lambda j, c, tx: j.requested.append(tx) or True)
    monkeypatch.setattr(autorun.evidence, "extract", lambda d, tx: {})
    monkeypatch.setattr(autorun.investigator, "assess", lambda *args: _candidate())
    outcomes = iter([
        {"conclusion": "review", "reason": "someone else changed it", "rounds": 1,
         "settling_entry": {"transaction_id": "GJ-9", "why": "who changed it", "requested": False}},
        {"conclusion": "suggested", "reason": "he did", "rounds": 2, "settling_entry": None},
    ])
    monkeypatch.setattr(autorun.trial, "run", lambda d, r, lead, a, rounds=1: next(outcomes))
    a, spent = autorun._try(job, None, {"lead_name": "L", "lead_type": "person", "lead_id": "p-9"}, _candidate(), 1)
    assert job.requested == ["GJ-9"] and spent == 2
    assert a["trial"]["conclusion"] == "suggested" and a["trial"]["settling_entry"]["requested"]
    assert "GJ-9" in a["transaction_ids"]


def test_no_request_when_the_lead_budget_is_spent(monkeypatch):
    job = _Job()
    monkeypatch.setattr(autorun, "_annotate", lambda d, results: None)
    monkeypatch.setattr(autorun, "_request", lambda j, c, tx: j.requested.append(tx) or True)
    monkeypatch.setattr(autorun.trial, "run", lambda d, r, lead, a, rounds=1: {
        "conclusion": "review", "reason": "r", "settling_entry": {"transaction_id": "GJ-9", "why": "", "requested": False}})
    a, _ = autorun._try(job, None, {"lead_name": "L"}, _candidate(), autorun.PER_LEAD)
    assert job.requested == [] and autorun._verdict(a)[0] == "review"


def test_cases_that_fail_the_verdict_are_not_tried(monkeypatch):
    monkeypatch.setattr(autorun, "_annotate", lambda d, results: None)
    monkeypatch.setattr(autorun.trial, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("tried")))
    a = _candidate()
    a["benefit"] = {"met": False}
    out, _ = autorun._try(_Job(), None, {"lead_name": "L"}, a, 0)
    assert "trial" not in out


def test_misstated_case_needs_a_motive_document_not_a_money_tie(monkeypatch):
    calls = _stub_world(monkeypatch, _judge("contradicted", "contradicted"))
    real = trial._ask
    seen = {}

    def ask(system, prompt, schema, model=None):
        seen.setdefault(schema.__name__, prompt)
        if schema.__name__ == "Prosecution":
            return {"act": {"point": "booked the sale", "document_ids": ["doc-a"]},
                    "money": {"point": "nobody pockets money", "document_ids": []},
                    "motive": {"point": "bonus at target", "document_ids": ["rec:policy/REV.html"]},
                    "intent": {"point": "credited in January", "document_ids": ["doc-a"]}}
        return real(system, prompt, schema, model)
    monkeypatch.setattr(trial, "_ask", ask)
    a = {"responsible_name": "Omar", "scheme_kind": "books_misstated", "target_rules": ["R12c"]}
    t = trial.run("practice", "r", {"lead_type": "person", "lead_id": "p-1"}, a)
    assert [p["aspect"] for p in t["prosecution"][:3]] == ["act", "motive", "intent"]
    assert t["conclusion"] == "suggested" and t["scheme_kind"] == "books_misstated"
    assert "BOOKS MISSTATED" in seen["Defense"] and "rec:policy/REV.html" in seen["Judgement"]
    assert calls is not None


def test_misstated_case_without_motive_document_is_review(monkeypatch):
    _stub_world(monkeypatch, _judge("contradicted", "contradicted"))
    real = trial._ask
    monkeypatch.setattr(trial, "_ask", lambda system, prompt, schema, model=None: (
        {"act": {"point": "booked", "document_ids": ["doc-a"]}, "motive": {"point": "none shown", "document_ids": []},
         "intent": {"point": "", "document_ids": []}} if schema.__name__ == "Prosecution" else real(system, prompt, schema, model)))
    t = trial.run("practice", "r", {"lead_type": "person", "lead_id": "p-1"},
                  {"responsible_name": "Omar", "scheme_kind": "books_misstated"})
    assert t["conclusion"] == "review" and "motive" in t["reason"]


def test_a_company_record_permitting_the_pattern_keeps_the_case_in_review():
    defense = [{"kind": "policy_allows", "explanation": "Under the policy (rec:policy/REV.html) this needs no receipt",
                "plausibility": "high", "would_rule_out": "the limit", "defense_document_ids": []}]
    docs = DOCS | {"rec:policy/REV.html"}
    t = trial.decide([], defense, _judge("unsupported"), docs, set())
    assert t["conclusion"] == "review" and t["defense"][0]["status"] == "supported"
    # a real document showing the rule was breached in this case rules it out
    t = trial.decide([], defense, _judge("contradicted", docs=("doc-a",)), docs, set())
    assert t["conclusion"] == "suggested"
    # citing only the record itself as the "contradiction" is not a breach
    t = trial.decide([], defense, _judge("contradicted", docs=("rec:policy/REV.html",)), docs, set())
    assert t["conclusion"] == "review"
