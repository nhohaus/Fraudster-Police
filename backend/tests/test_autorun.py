from fraudster import autorun


def _lead(name, pid, conf, rec="accuse", money=True):
    a = {"responsible_name": name, "responsible_person_id": pid, "confidence": conf, "recommendation": rec,
         "knowledge": {"met": True}, "benefit": {"met": money}, "concealment": {"met": True},
         "transaction_ids": [f"T-{name}-{conf}"], "document_ids": [f"d-{conf}"], "reasoning": "x" * 60}
    return {"lead_type": "counterparty", "lead_id": f"L{conf}", "lead_name": f"Lead {conf}", "assessment": a}


def test_same_person_equal_confidence_merges_without_crash(monkeypatch):
    inserted = []
    monkeypatch.setattr(autorun, "client", lambda d: type("C", (), {"insert": lambda self, t, rows, column_names: inserted.extend(rows)})())
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, params=None: [
        {"entry_number": t, "preparer_id": "p-1", "approver_id": ""} for t in (params or {}).get("t", [])])
    counts = autorun._conclude("practice", "r", "j", [_lead("Ann", "p-1", 0.9), _lead("Ann", "p-1", 0.9)])
    assert counts == {"suggested": 1, "review": 0, "dismissed": 0}
    assert len(inserted) == 1
    assert set(inserted[0][12]) == {"T-Ann-0.9"}  # evidence pooled, one case


def test_no_money_link_goes_to_review():
    verdict, reason = autorun._verdict(_lead("Bob", "p-2", 0.95, money=False)["assessment"])
    assert verdict == "review" and "money" in reason


def test_hard_bank_change_by_the_person_counts_as_money_link():
    a = _lead("Cal", "p-9", 0.95, money=False)["assessment"]
    a["hard_links"] = [{"link_type": "BANK_DETAILS_CHANGED_BY", "strength": "hard",
                        "person_hint": "Cal (p-9)", "detail": "supplier bank -> ACCT-1"}]
    assert autorun._verdict(a)[0] == "suggested"
    a["hard_links"][0]["person_hint"] = "Someone Else (p-1)"
    assert autorun._verdict(a)[0] == "review"


def test_money_received_without_acting_goes_to_review():
    a = _lead("Al", "p-3", 0.8)["assessment"]
    a["knowledge"] = {"met": False}
    verdict, reason = autorun._verdict(a)
    assert verdict == "review" and "acted" in reason


def test_parallelism_shrinks_as_people_are_found():
    assert autorun.workers_for(20) == 10
    assert autorun.workers_for(3) == 6
    assert autorun.workers_for(1) == 2
    assert autorun.workers_for(0) == 2


def test_payee_who_did_not_act_goes_to_review_and_points_to_the_actor():
    a = _lead("Mei", "p-5", 0.85)["assessment"]
    a["entry_actors"] = []
    a["hard_links"] = [
        {"link_type": "HOLDER_AT_STAFF_ADDRESS", "strength": "hard", "person_hint": "Mei (p-5)", "detail": "household"},
        {"link_type": "LEAVER_REACTIVATED_BY", "strength": "soft", "person_hint": "Pete (p-6)", "detail": "reactivated"},
    ]
    verdict, reason = autorun._verdict(a)
    assert verdict == "review" and "payee" in reason and "Pete" in reason


def test_person_who_keyed_the_entry_counts_as_acting():
    a = _lead("Cla", "p-7", 0.95)["assessment"]
    a["entry_actors"] = ["p-7"]
    assert autorun._verdict(a)[0] == "suggested"
