from fraudster import autorun


def _lead(name, pid, conf, rec="accuse", money=True):
    a = {"responsible_name": name, "responsible_person_id": pid, "confidence": conf, "recommendation": rec,
         "knowledge": {"met": True}, "benefit": {"met": money}, "concealment": {"met": True},
         "transaction_ids": [f"T-{name}-{conf}"], "document_ids": [f"d-{conf}"], "reasoning": "x" * 60}
    return {"lead_type": "counterparty", "lead_id": f"L{conf}", "lead_name": f"Lead {conf}", "assessment": a}


def test_same_person_equal_confidence_merges_without_crash(monkeypatch):
    inserted = []
    monkeypatch.setattr(autorun, "client", lambda d: type("C", (), {"insert": lambda self, t, rows, column_names: inserted.extend(rows)})())
    counts = autorun._conclude("practice", "r", "j", [_lead("Ann", "p-1", 0.9), _lead("Ann", "p-1", 0.9)])
    assert counts == {"suggested": 1, "review": 0, "dismissed": 0}
    assert len(inserted) == 1
    assert set(inserted[0][12]) == {"T-Ann-0.9"}  # evidence pooled, one case


def test_no_money_link_goes_to_review():
    verdict, reason = autorun._verdict(_lead("Bob", "p-2", 0.95, money=False)["assessment"])
    assert verdict == "review" and "money" in reason
