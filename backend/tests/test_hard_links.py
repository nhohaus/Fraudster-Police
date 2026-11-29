"""Rule-based hard links on document texts seen on practice (ported from analytics/tests/test_extract_facts.py).

Two text styles occur: browser innerText (labels glued to values) and our own HTML-to-text (spaces, line
breaks). The parsers must read both. No ClickHouse needed: lookups are passed in.
"""

from fraudster.hard_links import doc_text, links, parse

STAFF = {"kenji w. everford": "p-00064", "lucas k. fairmore": "p-00343", "callum e. northwood": "p-00019",
         "victor y. merbrook": "p-00051", "taylor n. cromley": "p-00203", "vera d. cromton": "p-00277"}
PAYSLIPS = {"GJ-2025-0002062": ("p-00343", "Lucas K. Fairmore"), "GJ-2025-0015702": ("p-00064", "Kenji W. Everford")}

KENJI_PAYEE = ("- Payee setup record ACCT-779773792037\nPayee setup recordAccountACCT-779773792037\nPayee name as keyed"
               "name as keyed on the paymentAddress as keyedNone recordedSet up frompayee setup formFirst paid on2025-01-27"
               "First paymentGJ-2025-0002062Account entered on that payment byNone recorded")
KENJI_PF = ("Personnel file\nEmployeeKenji W. EverfordPerson IDp-00064TitleProduction technicianDepartmentProductionRolestaff"
            "SiteFabrication plantManagerCallum E. Northwood (p-00019)Hire date2025-05-12Leave dateNone recordedApproval limit0.00"
            "Home address1548 Bridge Lane; BrightwaterPayroll accountACCT-779773792037Expense reimbursement accountNone recorded"
            "Monthly gross pay7,478.09\nEmergency contacts and household\nContactRelationshipAddress\nAmara R. Merwickspouse"
            "4323 Juniper Road; Dunmore\nHR actions\nHR actionEffective onAmountReference\nNone recorded---")
KENJI_TS = ("Record,Timesheet and attendance summary\r\nEmployee number,145397\r\n"
            "Period,Regular hours,Overtime hours,Days absent,Payslip journal\r\n"
            + "".join(f"2025-{m:02d},160,8,0,GJ-2025-00{m}\r\n" for m in range(5, 13)))
KENJI_CH = ("Record,Change history about a ledger entry\r\nJournal entry,GJ-2025-0015702\r\nFurther changes,no\r\n"
            "Changed at,Changed by,Record,Record type,Field,Old value,New value\r\n"
            "2025-05-07 16:50,Lucas K. Fairmore (p-00343),p-00064,people,record,-,created\r\n")
CALLUM_CH = ("Record,Change history about a ledger entry\r\nChanged at,Changed by,Record,Record type,Field,Old value,New value\r\n"
             "2025-01-22 10:40,Callum E. Northwood (p-00019),supplier-00023,vendors,bank_notice,-,ACCT-785719231206\r\n")
EMIL_MAIL = ("Aisha V. Blackwick (p-00159)2025-10-11 14:26\nTo: Emil K. Merwood (p-00339)\nClaim query employee 414196One receipt "
             "total differs from the amount claimed on your latest claim. Please confirm which is right.\nEmil K. Merwood (p-00339)"
             "2025-10-12 10:37\nRe: Claim query employee 414196The amounts are as submitted.")
CLAIM = ("Expense claim formClaimEC-6180Submitted on2025-07-14\nClaimantDiego C. BlackleyEmployee number541303\n"
         "LineCategoryMerchantExpense dateClaimedNote\n1TravelHarbor View Hotel2025-06-301,457.20-\n"
         "2Office and suppliesBytewise Electronics2025-06-26211.98-\n3TravelHarbor View Hotel2025-06-30145.77-\nTotal claimedUSD 1,814.95")

# Our own HTML-to-text style (spaces and line breaks), from documents received on practice.
VICTOR_PF = ("Employee number 904258 \n Personnel file \n\n Employee Victor Y. Merbrook Person ID p-00051 Title Production "
             "technician Department Production Role staff Site Vacuum test facility Manager Callum E. Northwood (p-00019) Hire "
             "date 2018-09-28 Leave date 2025-04-19 Approval limit 0.00 Home address 5588 Foundry Avenue; Ashby Cross Payroll "
             "account ACCT-641792980022 Expense reimbursement account None recorded Monthly gross pay 5,165.34 \n\n\n "
             "Emergency contacts and household \n \n Contact Relationship Address \n \n Susan M. Greenwell partner 5588 Foundry "
             "Avenue; Ashby Cross \n \n\n\n HR actions \n \n HR action Effective on Amount Reference")
VICTOR_HOLDER = ("Bank details on file Account ACCT-641792980022 \n Account holder Victor Y. Merbrook Holder address 5588 "
                 "Foundry Avenue; Ashby Cross Bank Dunmore Credit Bank")
VICTOR_CH = ("Record,Change history about a ledger entry\nJournal entry,GJ-2025-0015983\n\n"
             "Changed at,Changed by,Record,Record type,Field,Old value,New value\n"
             "2025-04-16 15:37,Lucas K. Fairmore (p-00343),p-00051,people,leave_date,-,2025-04-19\n"
             "2025-04-20 11:55,Taylor N. Cromley (p-00203),p-00051,people,payroll_status,leaver,active\n")
ZIMGATE_CH = ("Record,Change history about a ledger entry\nSupplier onboarded on,2023-03-10\n"
              "Supplier onboarded by,Vera D. Cromton (p-00277)\n\n"
              "Changed at,Changed by,Record,Record type,Field,Old value,New value\nNone recorded,-,-,-,-,-,-\n")


def _docs(*items):
    return [(f"d{i}", fn, parse(fn, text)) for i, (fn, text) in enumerate(items)]


def test_parsers_browser_style():
    p = parse("payee_setup-ACCT-779773792037.html", KENJI_PAYEE)
    assert p["first_payment"] == "GJ-2025-0002062" and p["address"] is None
    pf = parse("personnel_file-p-00064.html", KENJI_PF)
    assert pf["person_id"] == "p-00064" and pf["payroll_account"] == "ACCT-779773792037"
    assert pf["household"][0]["name"] == "Amara R. Merwick" and pf["household"][0]["relation"] == "spouse"
    assert parse("timesheet-p-00064.csv", KENJI_TS)["identical_hours"] is True


def test_parsers_spaced_style():
    soup = KENJI_PAYEE.replace("Payee name as keyed", "\nPayee name as keyed\n").replace("First payment", "\nFirst payment\n")
    assert parse("payee_setup-x.html", soup)["first_payment"] == "GJ-2025-0002062"
    pf = parse("personnel_file-p-00051.html", VICTOR_PF)
    assert pf["employee"] == "Victor Y. Merbrook" and pf["home_address"] == "5588 Foundry Avenue; Ashby Cross"
    assert pf["household"] == [{"name": "Susan M. Greenwell", "relation": "partner", "address": "5588 Foundry Avenue; Ashby Cross"}]
    assert parse("account_holder-ACCT-641792980022.html", VICTOR_HOLDER)["holder"] == "Victor Y. Merbrook"


def test_ghost_employee_links():
    docs = _docs(("payee_setup-ACCT-779773792037.html", KENJI_PAYEE), ("personnel_file-p-00064.html", KENJI_PF),
                 ("timesheet-p-00064.csv", KENJI_TS), ("entry_change_history-15702.csv", KENJI_CH))
    found = links("GJ-2025-0015702", docs, STAFF, PAYSLIPS.get, PAYSLIPS["GJ-2025-0015702"])
    kinds = {(x["link_type"], x["strength"], x["person_hint"]) for x in found}
    assert ("ACCOUNT_FIRST_PAID_FOR_OTHER", "hard", "Lucas K. Fairmore (p-00343)") in kinds
    assert ("RECORD_CREATED_BY", "hard", "Lucas K. Fairmore (p-00343)") in kinds
    assert ("IDENTICAL_TIMESHEET", "soft", "") in kinds
    assert ("PAYEE_WITHOUT_NAME", "soft", "") in kinds


def test_bank_change_warnings_and_claims():
    docs = _docs(("entry_change_history-33450.csv", CALLUM_CH), ("entry_correspondence-32510.html", EMIL_MAIL),
                 ("claim_form-21790.html", CLAIM))
    docs += [("r2", "expense_receipt-21790.2.html", {"total": "211.98"}),
             ("r3", "expense_receipt-21790.3.html", {"total": "145.77"})]
    found = links("GJ-X", docs, STAFF)
    kinds = {x["link_type"] for x in found}
    assert {"BANK_DETAILS_CHANGED_BY", "STAFF_WARNING", "CLAIM_EXCEEDS_RECEIPT"} <= kinds
    bank = next(x for x in found if x["link_type"] == "BANK_DETAILS_CHANGED_BY")
    assert bank["strength"] == "hard" and bank["person_hint"] == "Callum E. Northwood (p-00019)"
    claim = next(x for x in found if x["link_type"] == "CLAIM_EXCEEDS_RECEIPT")
    assert "1457.2" in claim["detail"] and claim["document_ids"][0] == "d2"
    warnings = {x["detail"] for x in found if x["link_type"] == "STAFF_WARNING"}
    assert warnings == {"AP: receipt differs from claim", "claimant insists on amounts"}


def test_household_holder_is_hard_link_to_the_staff_member():
    holder = VICTOR_HOLDER.replace("Account holder Victor Y. Merbrook", "Account holder Susan M. Greenwell")
    docs = _docs(("personnel_file-p-00051.html", VICTOR_PF), ("account_holder-ACCT-999.html", holder))
    found = links("GJ-2025-0099999", docs, STAFF)
    hh = [x for x in found if x["link_type"] == "HOLDER_IS_HOUSEHOLD"]
    assert hh and hh[0]["strength"] == "hard" and hh[0]["person_hint"] == "Victor Y. Merbrook (p-00051)"
    assert any(x["link_type"] == "HOLDER_AT_STAFF_ADDRESS" for x in found)


def test_own_salary_account_is_not_a_link():
    """The employee holding their own payroll account is normal: no hard link."""
    docs = _docs(("personnel_file-p-00051.html", VICTOR_PF), ("account_holder-ACCT-641792980022.html", VICTOR_HOLDER),
                 ("entry_change_history-15983.csv", VICTOR_CH))
    found = links("GJ-2025-0015983", docs, STAFF, entry_payee=("p-00051", "Victor Y. Merbrook"))
    assert not [x for x in found if x["strength"] == "hard"]
    react = [x for x in found if x["link_type"] == "LEAVER_REACTIVATED_BY"]
    assert react and react[0]["person_hint"] == "Taylor N. Cromley (p-00203)" and react[0]["strength"] == "soft"


def test_supplier_onboarded_by_and_requester_accepting_goods():
    po = "Purchase order No. PO-1 Supplier ID supplier-00002 Requested by Vera D. Cromton (p-00277) Payment terms 5 days"
    gr = "Purchase order .... : PO-1 Accepted by ....... : Vera D. Cromton (p-00277) \n Stores log entry"
    docs = _docs(("entry_change_history-35695.csv", ZIMGATE_CH), ("purchase_order-35695.html", po),
                 ("goods_receipt-35695.html", gr))
    kinds = {(x["link_type"], x["person_hint"]) for x in links("GJ-2025-0035695", docs, STAFF)}
    assert ("SUPPLIER_ONBOARDED_BY", "Vera D. Cromton (p-00277)") in kinds
    assert ("REQUESTED_AND_ACCEPTED", "Vera D. Cromton (p-00277)") in kinds


def test_assessment_without_hard_link_is_held_back_for_control_breach_only(monkeypatch):
    from fraudster import investigator
    monkeypatch.setattr(investigator, "query_dicts", lambda *_a, **_k: [{"control_breach_only": 1}])
    a = {"responsible_name": "Approver A. Person", "responsible_person_id": "p-00001", "recommendation": "accuse"}
    investigator._hard_link_check("practice", a, {"GJ-1": {"hard_links": []}})
    assert a["recommendation"] == "request_more" and "Held back" in a["hard_link_warning"]

    linked = {"GJ-1": {"hard_links": [{"strength": "hard", "person_hint": "Approver A. Person (p-00001)",
                                       "link_type": "BANK_DETAILS_CHANGED_BY", "detail": "x"}]}}
    b = {"responsible_name": "Approver A. Person", "responsible_person_id": "p-00001", "recommendation": "accuse"}
    investigator._hard_link_check("practice", b, linked)
    assert b["recommendation"] == "accuse" and len(b["hard_links"]) == 1 and "hard_link_warning" not in b


def test_doc_text_strips_html(tmp_path):
    p = tmp_path / "x.html"
    p.write_text("<html><style>b{}</style><body><td>Account holder</td><td>A &amp; B</td></body></html>")
    assert doc_text(p) == "Account holder A & B"


# ---------- links added for the pro/contra review (text from practice documents) ----------
CYRUS_CH = ("Record,Change history about a ledger entry\r\nChanged at,Changed by,Record,Record type,Field,Old value,New value\r\n"
            "2025-01-14 14:08,Cyrus C. Halworth (p-00326),GJ-2025-0000884,manual_journals,approval,pending,approved as p-00197\r\n")
KOFI_CH = CYRUS_CH.replace("Cyrus C. Halworth (p-00326)", "Kofi D. Mercombe (p-00197)")
CYRUS_PAYEE = ("Payee setup record Account ACCT-314404213645 Payee name as keyed Jorbrook Architects Address as keyed "
               "9681 Rowan Avenue; Wexcombe Set up from payee setup form First paid on 2025-01-14 First payment "
               "GJ-2025-0000884 Account entered on that payment by Cyrus C. Halworth (p-00326)")
JORBROOK_REG = ("Company registry extract Entity Jorbrook Architects Legal form Limited liability company Registered address "
                "214 Larch Street; Harlow Bay Members Name Holding Since Tara V. Hartwell 100 percent")
CALLUM_HOLDER = ("Bank details on file Account ACCT-785719231206 Account holder Maria A. Weswell Holder address "
                 "7454 Quarry Lane; Eastmere Bank Dunmore Credit Bank")
VEXFORD_VM = ("Record,Supplier master data\r\n\r\nSupplier ID,Name,Remittance account,Category,Registry no,Registered address\r\n"
              "supplier-00023,Vexford Security LLC,ACCT-812073782727,services,REG-1,1 Main Street; Harlow Bay\r\n")


def _kinds(tx, docs, staff=None):
    return {(x["link_type"], x["person_hint"]) for x in links(tx, [(d, fn, parse(fn, t)) for d, fn, t in docs], staff or {})}


def test_approval_recorded_under_another_id_names_the_changer():
    got = _kinds("GJ-2025-0000884", [("d1", "entry_change_history-884.csv", CYRUS_CH)])
    assert ("APPROVAL_SET_BY_OTHER", "Cyrus C. Halworth (p-00326)") in got
    got = _kinds("GJ-2025-0000884", [("d1", "entry_change_history-884.csv", KOFI_CH)])
    assert ("SELF_APPROVAL_RECORDED", "Kofi D. Mercombe (p-00197)") in got
    assert not any(k == "APPROVAL_SET_BY_OTHER" for k, _ in got)


def test_payee_keyed_with_an_address_the_registry_does_not_show():
    docs = [("d1", "payee_setup-ACCT-314404213645.html", CYRUS_PAYEE), ("d2", "registry_extract-REG-16268160.html", JORBROOK_REG)]
    assert ("PAYEE_IDENTITY_MISMATCH", "Cyrus C. Halworth (p-00326)") in _kinds("GJ-2025-0000884", docs)
    same = JORBROOK_REG.replace("214 Larch Street; Harlow Bay", "9681 Rowan Avenue; Wexcombe")
    assert not any(k == "PAYEE_IDENTITY_MISMATCH" for k, _ in _kinds("GJ-2025-0000884", [docs[0], ("d2", docs[1][1], same)]))


def test_bank_change_to_an_unrelated_holder_is_a_diversion():
    docs = [("d1", "vendor_change_history-supplier-00023.csv", CALLUM_CH), ("d2", "account_holder-ACCT-785719231206.html", CALLUM_HOLDER),
            ("d3", "vendor_master-supplier-00023.csv", VEXFORD_VM)]
    assert ("DIVERTED_TO_OTHER_HOLDER", "Callum E. Northwood (p-00019)") in _kinds("GJ-2025-0033888", docs, STAFF)
    own = CALLUM_HOLDER.replace("Maria A. Weswell", "Vexford Security LLC")  # changed to the supplier's own account
    docs[1] = ("d2", docs[1][1], own)
    assert not any(k == "DIVERTED_TO_OTHER_HOLDER" for k, _ in _kinds("GJ-2025-0033888", docs, STAFF))


def test_household_from_a_personnel_file_held_with_another_entry():
    holder = CALLUM_HOLDER
    callum_file = {"employee": "Callum E. Northwood", "person_id": "p-00019", "home_address": "7454 Quarry Lane; Eastmere",
                   "household": [{"name": "Maria A. Weswell", "relation": "partner", "address": "7454 Quarry Lane; Eastmere"}]}
    docs = [("d2", "account_holder-ACCT-785719231206.html", parse("account_holder-x.html", holder))]
    assert not links("GJ-1", docs, STAFF)
    got = {(x["link_type"], x["person_hint"]) for x in links("GJ-1", docs, STAFF, known_files=[callum_file])}
    assert ("HOLDER_IS_HOUSEHOLD", "Callum E. Northwood (p-00019)") in got


OMAR_MAIL = ("Correspondence about a ledger entry GJ-2025-0039424 Messages found 2 Omar F. Carrman (p-00053) 2025-01-06 10:18 "
             "To: Laura E. Winwood (p-00167) Invoice date INV-33845 The customer asks for INV-33845 to be dated this month. "
             "Please release it when you can. Laura E. Winwood (p-00167) 2025-01-07 09:00 To: Omar F. Carrman (p-00053) Done.")
INCENTIVE = ("Record,Incentive statement with credited invoices\r\nEmployee,Omar F. Carrman\r\nPerson ID,p-00053\r\n\r\n"
             "Period,Prior year booked,Target,Booked,Payout,Paid in,Credited after the period,Clawback due,Clawback period\r\n"
             "2025-Q4,6345825.24,{target},6446356.33,{payout},None recorded,40164.68,0.00,None recorded\r\n")


def test_the_author_of_a_request_is_the_one_who_acted():
    got = _kinds("GJ-2025-0039424", [("d1", "entry_correspondence-39424.html", OMAR_MAIL)])
    assert ("INSTRUCTION_BY", "Omar F. Carrman (p-00053)") in got
    assert not any(k == "INSTRUCTION_BY" and "Laura" in p for k, p in got)  # she only replied


def test_incentive_statement_shows_whether_the_target_depended_on_later_credits():
    met = INCENTIVE.format(target="6420000.00", payout="12000.00")  # 6,446,356 - 40,165 < 6,420,000 <= 6,446,356
    assert ("TARGET_MET_BY_LATER_CREDITED", "Omar F. Carrman (p-00053)") in _kinds("T", [("d", "incentive_statement-p-00053.csv", met)])
    missed = INCENTIVE.format(target="6536200.00", payout="0.00")
    assert ("TARGET_MISSED_ANYWAY", "Omar F. Carrman (p-00053)") in _kinds("T", [("d", "incentive_statement-p-00053.csv", missed)])
    beaten = INCENTIVE.format(target="5000000.00", payout="90000.00")  # met by far, credits or not
    assert not _kinds("T", [("d", "incentive_statement-p-00053.csv", beaten)])


def test_format_report_flags_documents_that_do_not_parse(monkeypatch, tmp_path):
    import fraudster.hard_links as hl
    good = tmp_path / "entry_change_history-1.csv"
    good.write_text(CYRUS_CH)
    bad = tmp_path / "payee_setup-ACCT-1.html"
    bad.write_text("Totally different layout without the expected labels")

    class C:
        def __init__(self, dataset):
            pass

        def cached(self, tx):
            docs = [{"document_id": "d-good", "filename": good.name}] + [
                {"document_id": f"d-bad-{i}", "filename": bad.name} for i in range(3)]
            return {"documents": docs}

        def download(self, d):
            return good if d["document_id"] == "d-good" else bad
    monkeypatch.setattr("fraudster.pbc_client.PbcClient", C)
    monkeypatch.setattr(hl, "_lookups", lambda d, tx, docs: (STAFF, lambda e: None, None))
    r = hl.format_report("practice", ["GJ-1"])
    assert r["types"]["payee_setup"] == {"documents": 3, "parsed": 0}
    assert any("payee_setup" in p for p in r["problems"]) and not r["ok"]
    assert r["link_types"].get("APPROVAL_SET_BY_OTHER") == 1 and r["person_ids"] >= 1


def test_format_report_counts_empty_but_recognised_documents_as_parsed(monkeypatch, tmp_path):
    import fraudster.hard_links as hl
    empty = tmp_path / "vendor_change_history-supplier-1.csv"
    empty.write_text("Record,Supplier bank detail change notices\nEffective on,New remittance account,Reason given\n"
                     "None recorded,-,-\n")

    class C:
        def __init__(self, dataset):
            pass

        def cached(self, tx):
            return {"documents": [{"document_id": f"d{i}", "filename": empty.name} for i in range(3)]}

        def download(self, d):
            return empty
    monkeypatch.setattr("fraudster.pbc_client.PbcClient", C)
    monkeypatch.setattr(hl, "_lookups", lambda d, tx, docs: ({}, lambda e: None, None))
    r = hl.format_report("practice", ["GJ-1"])
    assert r["types"]["vendor_change_history"] == {"documents": 3, "parsed": 3}
    assert not any("vendor_change_history" in p for p in r["problems"])


def test_hold_released_by_the_changer():
    ch = ("Record,Change history about a ledger entry\r\nChanged at,Changed by,Record,Record type,Field,Old value,New value\r\n"
          "2026-01-12 15:06,Laura E. Winwood (p-00167),GJ-2026-0042875,sales,release_hold,awaiting shipment,released\r\n")
    assert ("HOLD_RELEASED_BY", "Laura E. Winwood (p-00167)") in _kinds("GJ-2026-0042875", [("d", "entry_change_history-1.csv", ch)])
