from datetime import date

from fraudster import autorun, hard_links, targets


def test_period_end_parses_quarters_months_and_years():
    assert targets.period_end("2025-Q4") == date(2025, 12, 31)
    assert targets.period_end("Q1 2026") == date(2026, 3, 31)
    assert targets.period_end("2025-06") == date(2025, 6, 30)
    assert targets.period_end("FY 2025") == date(2025, 12, 31)
    assert targets.period_end("whenever") is None


def _sar(monkeypatch, booked=4_000_000.0, risk=20_000.0):
    def q(d, sql, p=None):
        if "sales_at_risk" in sql:
            return [{"booked": booked, "unshipped": risk / 2, "shipped_after": 0.0, "credited_after": risk / 2,
                     "at_risk": risk, "best_entry": "GJ-1", "lag_days": 9}]
        return [{"amt": 0}]
    monkeypatch.setattr(targets, "query_dicts", q)


def test_target_met_only_thanks_to_period_end_sales(monkeypatch):
    _sar(monkeypatch)
    # statement booked is net (0.9 of the ledger): 20,000 at risk -> 18,000; the target was beaten by 5,600 only
    r = targets.test("practice", "p-1", "2025-Q4", "3,594,400.00", "3600000.00")
    assert r["verdict"] == "met_by_period_end" and round(r["at_risk"]) == 18000
    assert targets.test("practice", "p-1", "2025-Q4", "3,500,000", "3,600,000")["verdict"] == "met"
    assert targets.test("practice", "p-1", "2025-Q4", "3,700,000", "3,600,000")["verdict"] == "missed"


def test_statement_link_names_the_person(monkeypatch):
    _sar(monkeypatch)
    docs = [("doc-1", "incentive_statement-p-1.csv", {"person_id": "p-1", "employee": "Ann B. Cee", "Period": "2025-Q4",
                                                       "Target": "3594400", "Booked": "3600000"})]
    out = targets.statement_links("practice", docs)
    assert out and out[0]["link_type"] == targets.LINK and out[0]["person_hint"] == "Ann B. Cee (p-1)"


def test_period_end_sales_link_is_the_motive_of_a_misstated_case():
    a = {"scheme_kind": "books_misstated", "target_rules": ["R19"], "responsible_person_id": "p-1",
         "responsible_name": "Ann B. Cee", "recommendation": "accuse", "confidence": 0.9,
         "knowledge": {"met": True, "document_ids": ["d1"]}, "concealment": {"met": True}, "benefit": {"met": False},
         "links": [{"link_type": "INSTRUCTION_BY", "person_hint": "Ann B. Cee (p-1)", "detail": "date it this month",
                    "document_ids": ["d1"]},
                   {"link_type": targets.LINK, "strength": "hard", "person_hint": "Ann B. Cee (p-1)", "detail": "x",
                    "document_ids": ["d2"]}]}
    assert autorun._verdict(a, require_trial=False)[0] == "suggested"  # no personal money link needed
    a["links"] = a["links"][:1]
    assert "target" in autorun._verdict(a, require_trial=False)[1]


def _link(kind, pid, tx, detail=""):
    return {"link_type": kind, "person_hint": f"Vera D. Cromton ({pid})" if pid else None, "transaction_id": tx,
            "detail": detail, "strength": "soft", "document_ids": ["d"]}


def test_requester_lead_is_on_the_requester_and_capped_at_review(monkeypatch):
    monkeypatch.setattr(autorun, "query_dicts", lambda d, sql, p=None: [{"entry_number": "T1", "cp": "Zimgate"}]
                        if "entry_counterparty" in sql else [])
    links = [_link("REQUESTED_AND_ACCEPTED", "p-277", "T1"), _link("SUPPLIER_ONBOARDED_BY", "p-277", "T1"),
             _link("STAFF_WARNING", None, "T1", "stores: no delivery booked"),
             {"link_type": "ACCOUNT_KEYED_BY", "person_hint": "Aisha V. Blackwick (p-159)", "transaction_id": "T1"}]
    leads = autorun.requester_actors("practice", [{"assessment": {"links": links}}], set())
    assert [x["lead_id"] for x in leads] == ["p-277"]  # the requester, never the AP clerk
    assert len(leads[0]["pattern"]["requester"]["points"]) == 3
    a = {"responsible_name": "Vera D. Cromton", "responsible_person_id": "p-277", "recommendation": "accuse",
         "confidence": 0.9, "knowledge": {"met": True}, "benefit": {"met": True}, "concealment": {"met": True},
         "links": links, "pattern": leads[0]["pattern"], "entry_actors": [], "transaction_ids": ["T1"]}
    monkeypatch.setattr(autorun, "_verdict_core", lambda a, require_trial=None: ("suggested", "ok"))
    assert autorun._verdict(a)[0] == "review"
    a["links"] = links + [_link("OWNER_IS_HOUSEHOLD", "p-277", "T1", "partner owns Zimgate")]
    assert autorun._verdict(a)[0] == "suggested"
    assert autorun.requester_actors("practice", [{"assessment": {"links": links[:1]}}], set()) == []  # one point only


def test_customer_payee_link_on_shared_account(monkeypatch):
    monkeypatch.setattr(hard_links, "client", lambda d: type("C", (), {"insert": lambda *a, **k: None})())
    monkeypatch.setattr(hard_links, "query_dicts", lambda d, sql, p=None: [
        {"role": "customer", "party": "Torland Ore Processing Inc", "account": "ACCT-1", "registry": "REG-9",
         "document_id": "doc-c"}])
    docs = [("doc-v", "vendor_master-supplier-1.csv", {"Name": "Tor Services LLC", "Remittance account": "ACCT-1",
                                                       "Registry no": "REG-5"})]
    out = hard_links._customer_payee_links("practice", "GJ-1", docs)
    assert out and out[0]["link_type"] == "CUSTOMER_IS_PAYEE" and "ACCT-1" in out[0]["detail"]
    docs = [("doc-v", "vendor_master-supplier-1.csv", {"Name": "Tor Services LLC", "Remittance account": "ACCT-2"})]
    assert hard_links._customer_payee_links("practice", "GJ-1", docs) == []
