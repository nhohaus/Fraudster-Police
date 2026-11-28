"""Free company records as citable evidence (ClickHouse and files stubbed)."""

from fraudster import records


def test_context_picks_policies_disclosures_and_motive_records(monkeypatch):
    monkeypatch.setattr(records, "_index", lambda d: [
        {"path": "policy/POL-REV.html", "kind": "policy", "title": "Company policy"},
        {"path": "company/policy-rev.pdf", "kind": "company", "title": "Revenue recognition policy"},
        {"path": "insurance_policy/P1.html", "kind": "insurance_policy", "title": "Insurance policy schedule"},
        {"path": "meeting_minutes/BM-1.html", "kind": "meeting_minutes", "title": "Meeting minutes"},
        {"path": "covenant_certificate/C1.html", "kind": "covenant_certificate", "title": "Covenant compliance certificate"},
        {"path": "rent_schedule/R1.csv", "kind": "rent_schedule", "title": "Rent schedule"}])
    monkeypatch.setattr(records, "text", lambda d, p: f"text of {p}")
    monkeypatch.setattr(records, "disclosures", lambda d, names, cps: [
        {"path": "disclosures/all.csv", "line": "Employee: Ann (p-1) · Nature: interest in supplier"}] if "Ann" in names else [])
    ids = records.context("practice", ["Ann"], [])["ids"]
    assert ids == {"rec:policy/POL-REV.html", "rec:disclosures/all.csv", "rec:meeting_minutes/BM-1.html",
                   "rec:covenant_certificate/C1.html"}  # PDF duplicate of a text policy, insurance and rent left out
    assert records.context("practice", ["Bob"], [], motive=False)["ids"] == {"rec:policy/POL-REV.html"}


def test_disclosures_match_people_and_counterparties(monkeypatch):
    rows = [{"_path": "disclosures/all.csv", "Employee": "Pavel N. Blackbrook (p-00056)", "Supplier": "Falvard Inc",
             "Nature": "ownership interest in supplier"}]
    monkeypatch.setattr(records, "query_dicts", lambda d, sql, params=None: (
        [{"name": c} for c in rows[0]] if sql.startswith("DESCRIBE") else rows))
    assert records.disclosures("practice", [], ["Falvard Inc"])
    assert records.disclosures("practice", ["p-00056"], [])
    assert not records.disclosures("practice", ["Someone Else"], [])
