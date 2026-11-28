"""Tests for extract_facts on document texts observed on Practice (browser innerText style and BeautifulSoup style)."""
import sys, pathlib, duckdb
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from extract_facts import parse, hard_links

KENJI_PAYEE = ("- Payee setup record ACCT-779773792037\nPayee setup recordAccountACCT-779773792037\nPayee name as keyed"
               "name as keyed on the paymentAddress as keyedNone recordedSet up frompayee setup formFirst paid on2025-01-27"
               "First paymentGJ-2025-0002062Account entered on that payment byNone recorded")
KENJI_PF = ("Personnel file\nEmployeeKenji W. EverfordPerson IDp-00064TitleProduction technicianDepartmentProductionRolestaff"
            "SiteFabrication plantManagerCallum E. Northwood (p-00019)Hire date2025-05-12Leave dateNone recordedApproval limit0.00"
            "Home address1548 Bridge Lane; BrightwaterPayroll accountACCT-779773792037Expense reimbursement accountNone recorded"
            "Monthly gross pay7,478.09\nEmergency contacts and household\nContactRelationshipAddress\nAmara R. Merwickspouse"
            "4323 Juniper Road; Dunmore\nHR actions\nHR actionEffective onAmountReference\nNone recorded---")
KENJI_TS = ("Record,Timesheet and attendance summary\r\nEmployee number,145397\r\nPeriod,Regular hours,Overtime hours,Days absent,Payslip journal\r\n"
            + ''.join(f"2025-{m:02d},160,8,0,GJ-2025-00{m}\r\n" for m in range(5, 13)))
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


def db():
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT * FROM (VALUES ('p-00064','Kenji W. Everford','145397'),"
                "('p-00343','Lucas K. Fairmore','170658'),('p-00019','Callum E. Northwood','685615')) t(person_id,name,employee_no)")
    con.execute("CREATE TABLE payroll AS SELECT * FROM (VALUES ('GJ-2025-0002062','170658')) t(entry_id, employee_no)")
    return con


def test_parsers_browser_style():
    p = parse('payee_setup-ACCT-779773792037.html', KENJI_PAYEE)
    assert p['first_payment'] == 'GJ-2025-0002062' and p['address'] is None
    pf = parse('personnel_file-p-00064.html', KENJI_PF)
    assert pf['person_id'] == 'p-00064' and pf['payroll_account'] == 'ACCT-779773792037'
    assert pf['household'][0]['name'] == 'Amara R. Merwick' and pf['household'][0]['relation'] == 'spouse'
    assert parse('timesheet-p-00064.csv', KENJI_TS)['identical_hours'] is True


def test_parsers_soup_style():
    soup = KENJI_PAYEE.replace('Payee name as keyed', '\nPayee name as keyed\n').replace('First payment', '\nFirst payment\n')
    assert parse('payee_setup-x.html', soup)['first_payment'] == 'GJ-2025-0002062'


def test_ghost_employee_links():
    docs = [('d1', 'payee_setup-ACCT-779773792037.html', parse('payee_setup-ACCT-779773792037.html', KENJI_PAYEE)),
            ('d2', 'personnel_file-p-00064.html', parse('personnel_file-p-00064.html', KENJI_PF)),
            ('d3', 'timesheet-p-00064.csv', parse('timesheet-p-00064.csv', KENJI_TS)),
            ('d4', 'entry_change_history-15702.csv', parse('entry_change_history-15702.csv', KENJI_CH))]
    kinds = {(l['link_type'], l['person_hint']) for l in hard_links(db(), 'GJ-2025-0015702', docs)}
    assert ('ACCOUNT_FIRST_PAID_FOR_OTHER', 'Lucas K. Fairmore (p-00343)') in kinds
    assert ('RECORD_CREATED_BY', 'Lucas K. Fairmore (p-00343)') in kinds
    assert ('IDENTICAL_TIMESHEET', None) in kinds
    assert ('PAYEE_WITHOUT_NAME', None) in kinds


def test_bank_change_and_warnings_and_claims():
    docs = [('d5', 'entry_change_history-33450.csv', parse('entry_change_history-33450.csv', CALLUM_CH)),
            ('d6', 'entry_correspondence-32510.html', parse('entry_correspondence-32510.html', EMIL_MAIL)),
            ('d7', 'claim_form-21790.html', parse('claim_form-21790.html', CLAIM)),
            ('d8', 'expense_receipt-21790.2.html', {'total': '211.98'}),
            ('d9', 'expense_receipt-21790.3.html', {'total': '145.77'})]
    links = hard_links(db(), 'GJ-X', docs)
    kinds = {l['link_type'] for l in links}
    assert {'BANK_DETAILS_CHANGED_BY', 'STAFF_WARNING', 'CLAIM_EXCEEDS_RECEIPT'} <= kinds
    claim = [l for l in links if l['link_type'] == 'CLAIM_EXCEEDS_RECEIPT'][0]
    assert '1457.2' in claim['detail']
