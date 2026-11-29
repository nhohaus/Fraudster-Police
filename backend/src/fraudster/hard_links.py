"""Hard links: rule-based reading of the documents we already hold. Free (no units, no AI), deterministic.

Practice taught us that a person was only ever proven responsible by a document tying the money to them,
never by ledger signals alone. This module looks for exactly those ties in the decisive document types:

  hard  ACCOUNT_FIRST_PAID_FOR_OTHER   a payee account was first used to pay someone else's payslip
  hard  HOLDER_IS_OTHER_STAFF          the account is held by a staff member who is not the payee
  hard  HOLDER_IS_HOUSEHOLD            the account is held by someone in a staff member's household
  hard  HOLDER_AT_STAFF_ADDRESS        the account holder lives at a staff member's home address
  hard  OWNER_IS_STAFF / _HOUSEHOLD    the registry names a staff member (or their household) as owner/officer
  hard  RECORD_CREATED_BY              a people record was created by this person
  hard  BANK_DETAILS_CHANGED_BY        bank details / remittance account changed by this person
  hard  CLAIM_EXCEEDS_RECEIPT          claim lines with no matching receipt total (every line had a receipt)
  hard  APPROVAL_SET_BY_OTHER          change history: someone recorded an approval under ANOTHER person's id
                                       (the ledger then shows the other person as approver; the changer acted)
  hard  PAYEE_IDENTITY_MISMATCH        a payee account keyed under a registered company's name, but the keyed
                                       address differs from the registry / vendor master (person_hint = who keyed it)
  hard  DIVERTED_TO_OTHER_HOLDER       the person changed bank details / created the payee record and the account is
                                       held by someone who is not the payee, the supplier or its owners
  hard  TARGET_MET_BY_LATER_CREDITED   incentive statement: the target was reached only with sales credited after the period
  soft  TARGET_MISSED_ANYWAY           incentive statement: target missed even with those sales (no motive from it)
  soft  CUSTOMER_IS_PAYEE              a payee's account, registry number or holder is a customer's (customer master
                                       documents seen with any entry; pipeline rule R14)
  hard  TARGET_MET_BY_PERIOD_END_SALES incentive statement + ledger: booked - target < the person's period-end sales
                                       at risk (unshipped, shipped after, hold released, credited after; targets.py)
  soft  INSTRUCTION_BY                 the author of a request in the correspondence (date an invoice this month,
                                       amounts as submitted, bank details changed, invoice reissued)
  soft  HOLD_RELEASED_BY               change history: a hold (e.g. billing awaiting shipment) released by this person
  soft  CLAIM_SUBMITTED_BY             the claimant of an expense claim (an act of their own, unlike a payslip)
  soft  SELF_APPROVAL_RECORDED         change history: the person recorded an approval under their own id
  soft  everything else: staff warnings in correspondence, identical timesheets, payee without name,
        control overrides, who onboarded a supplier, requester who also accepted the goods, a leaver set back
        to active payroll (withdrawn resignations look the same) ...

Soft links are context; a hard link plus a second attribution point (knowledge, motive, acting outside the
role) is what an accusation needs. Results are stored per entry in ClickHouse table `hard_links`.

    uv run --project backend python -m fraudster.hard_links              # every entry we hold documents for
    uv run --project backend python -m fraudster.hard_links GJ-2025-0015702 --refresh
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .config import settings
from .db import client, query_dicts

VERSION = 7  # bump when the parsers change: stored links of older versions are recomputed

DDL = """CREATE TABLE IF NOT EXISTS hard_links (
    transaction_id String, link_type LowCardinality(String), strength LowCardinality(String),
    person_hint String, detail String, document_ids Array(String), version UInt16, extracted_at DateTime64(3)
) ENGINE = MergeTree ORDER BY (transaction_id, extracted_at)"""
# Personnel files seen with ANY entry: household members and home addresses, so a household money link holds when
# the personnel file arrived with another entry than the account holder record.
DDL_HOUSEHOLDS = """CREATE TABLE IF NOT EXISTS staff_households (
    person_id String, employee String, home_address String, member String, relation String, member_address String,
    document_id String, transaction_id String, at DateTime64(3)
) ENGINE = ReplacingMergeTree(at) ORDER BY (person_id, member)"""

NAME = r"[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+"
PERSON = NAME + r" \(p-\d+\)"
RELATIONS = (r"partner|spouse|sibling|parent|child|son|daughter|brother|sister|mother|father|relative|friend|"
             r"cousin|flatmate|housemate")

# Phrases staff use when something is off: a strong pointer to a real case (not proof by itself).
WARNINGS = [
    (r"No delivery from .{0,60}? has been booked through stores", "stores: no delivery booked"),
    (r"Delivered direct to site", "requester: delivered direct to site"),
    (r"receipt total differs from the amount claimed", "AP: receipt differs from claim"),
    (r"The amounts are as submitted", "claimant insists on amounts"),
    (r"reissued", "invoice said to be reissued"),
    (r"My bank details have changed", "bank detail change request"),
    (r"asks for .{0,30}? to be dated this month", "sales: invoice date request"),
]

# Warnings that are requests by the message's author (an act of theirs), not observations by staff.
AUTHOR_REQUESTS = {"sales: invoice date request", "claimant insists on amounts", "bank detail change request",
                   "invoice said to be reissued"}

DOC_TYPES = ["payee_setup", "account_holder", "personnel_file", "entry_change_history", "vendor_change_history",
             "bank_change_history", "registry_extract", "vendor_master", "customer_master", "timesheet",
             "entry_correspondence", "purchase_order", "goods_receipt", "approval_record", "claim_form",
             "expense_receipt", "incentive_statement"]
TEXT_SUFFIXES = (".html", ".htm", ".csv", ".txt", ".json")
# What the rule-based reader parses: text files plus PDFs (purchase orders, registry extracts, invoices and wire
# instructions often come as PDF; without them the requester or the registered owner is never seen).
PARSE_SUFFIXES = (*TEXT_SUFFIXES, ".pdf")


# ---------- text helpers ----------
def doc_text(path: Path) -> str:
    """Plain text of an HTML / CSV / text / PDF document (tags removed, line breaks kept)."""
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        raw = "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
        return re.sub(r"[ \t]+", " ", raw).strip()
    raw = path.read_text(errors="replace")
    if path.suffix.lower() in (".html", ".htm"):
        raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
        raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"[ \t]+", " ", raw).strip()


def _flat(t: str | None) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


def _grab(pattern: str, t: str, flags: int = 0) -> str | None:
    m = re.search(pattern, t, flags)
    v = m.group(1).strip() if m else None
    return None if v in (None, "", "-", "None recorded") else v


def _csv_rows(text: str | None, header_startswith: str) -> list[dict]:
    """Rows of the table inside a records-style CSV (metadata lines first, then a header line)."""
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if line.startswith(header_startswith):
            rows = list(csv.reader(io.StringIO("\n".join(lines[i:]))))
            hdr = rows[0]
            return [dict(zip(hdr, r)) for r in rows[1:]
                    if r and len(r) >= 2 and not r[0].startswith("None recorded") and r[0] != hdr[0]]
    return []


def _norm(v: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (v or "").lower()).strip()


def _amount(v: str | None) -> float | None:
    try:
        return float(v.replace(",", "")) if v else None
    except ValueError:
        return None


def doc_type(filename: str) -> str:
    return next((t for t in DOC_TYPES if filename.startswith(t)), filename.split("-")[0])


# ---------- per document type ----------
def parse(filename: str, text: str | None) -> dict:
    """Facts of one document. Unknown types give {}."""
    t = _flat(text)
    kind = doc_type(filename)
    if kind == "payee_setup":
        return {"account": _grab(r"Account\s*(ACCT-\d+)", t),
                "payee_name": _grab(r"Payee name as keyed\s*(.+?)\s*Address as keyed", t),
                "address": _grab(r"Address as keyed\s*(.+?)\s*Set up from", t),
                "set_up_from": _grab(r"Set up from\s*(.+?)\s*First paid on", t),
                "first_paid_on": _grab(r"First paid on\s*(\S+)", t),
                "first_payment": _grab(r"First payment\s*([A-Z]{2,4}-\d{4}-\d+)", t),
                "keyed_by": _grab(r"Account entered on that payment by\s*(" + PERSON + ")", t)}
    if kind == "account_holder":
        return {"account": _grab(r"Account\s*(ACCT-\d+)", t),
                "holder": _grab(r"Account holder\s*(.+?)\s*Holder address", t),
                "address": _grab(r"Holder address\s*(.+?)\s*Bank\b", t)}
    if kind == "personnel_file":
        hh_part = _grab(r"Emergency contacts and household(.*?)HR actions", t) or ""
        household = [{"name": m[0], "relation": m[1], "address": m[2]} for m in re.findall(
            r"(" + NAME + r")\s*(" + RELATIONS + r")\s*(\d+ [A-Z][a-z]+ [A-Za-z]+; [A-Za-z ]+?)"
            r"(?=\s*[A-Z][a-z]+ [A-Z]\.|\s*$)", hh_part)]
        return {"employee": _grab(r"Employee\s*(" + NAME + r")\s*Person ID", t),
                "person_id": _grab(r"Person ID\s*(p-\d+)", t),
                "title": _grab(r"Title\s*(.+?)\s*Department", t),
                "manager": _grab(r"Manager\s*(" + PERSON + ")", t),
                "hire_date": _grab(r"Hire date\s*(\S+)", t),
                "leave_date": _grab(r"Leave date\s*(.+?)\s*Approval limit", t),
                "home_address": _grab(r"Home address\s*(.+?)\s*Payroll account", t),
                "payroll_account": _grab(r"Payroll account\s*(ACCT-\d+)", t),
                "expense_account": _grab(r"Expense reimbursement account\s*(ACCT-\d+)", t),
                "gross": _grab(r"Monthly gross pay\s*([\d,.]+)", t),
                "household": household}
    if kind in ("entry_change_history", "vendor_change_history", "bank_change_history"):
        raw = text or ""
        return {"onboarded_by": _grab(r"Supplier onboarded by,\s*(" + PERSON + ")", raw),
                "changes": (_csv_rows(raw, "Changed at") or _csv_rows(raw, "Effective on")
                            or _csv_rows(raw, "Changed on")),
                "hr_actions": (_csv_rows(raw.split("HR actions on the employee record")[-1], "HR action")
                               if "HR actions on the employee record" in raw else [])}
    if kind == "registry_extract":
        # PDFs print the labels in capitals: match them case-insensitively
        return {"entity": _grab(r"Entity\s*(.+?)\s*Legal form", t, re.IGNORECASE),
                "address": _grab(r"Registered address\s*(.+?)\s*(?:Shareholders|Members|Partners|Owners?|Managers|Directors|$)", t, re.IGNORECASE),
                "people": sorted(set(re.findall(NAME, t)))}
    if kind in ("vendor_master", "customer_master"):
        rows = _csv_rows(text, "Supplier ID") or _csv_rows(text, "Customer ID")
        return rows[0] if rows else {}
    if kind == "timesheet":
        rows = _csv_rows(text, "Period")
        pattern = {(r.get("Regular hours"), r.get("Overtime hours")) for r in rows}
        return {"months": len(rows), "identical_hours": len(rows) >= 4 and len(pattern) == 1}
    if kind == "entry_correspondence":
        # messages start with "<Name (p-id)> <date time>": who wrote each request
        parts = re.split(r"(" + PERSON + r")\s*(?=\d{4}-\d{2}-\d{2} \d{2}:\d{2})", t)
        authored = sorted({(parts[i], label) for i in range(1, len(parts) - 1, 2) for pat, label in WARNINGS
                           if label in AUTHOR_REQUESTS and re.search(pat, parts[i + 1].split("To:")[-1], re.IGNORECASE)})
        return {"warnings": sorted({label for pat, label in WARNINGS if re.search(pat, t, re.IGNORECASE)}),
                "people": sorted(set(re.findall(PERSON, t))), "authored": [list(x) for x in authored]}
    if kind == "purchase_order":
        return {"requested_by": _grab(r"Requested by\s*(" + PERSON + ")", t),
                "terms_days": _grab(r"Payment terms\s*(\d+) days", t)}
    if kind == "goods_receipt":
        return {"accepted_by": _grab(r"Accepted by\s*\.*\s*:?\s*(" + PERSON + ")", t),
                "logged_by": _grab(r"Logged by\s*Bay\s*Carrier\s*Site\s*\S+\s*(" + PERSON + ")", t)}
    if kind == "approval_record":
        return {"approved_by": _grab(r"Approved by\s*(" + PERSON + ")", t),
                "receipt_signed_by": _grab(r"receipt confirmation signed by\s*(p-\d+)", t)}
    if kind == "claim_form":
        return {"claimant": _grab(r"Claimant\s*(" + NAME + ")", t),
                "total_claimed": _grab(r"Total claimed\s*USD\s*([\d,.]+)", t),
                "lines": [float(x.replace(",", "")) for x in re.findall(r"\d{4}-\d{2}-\d{2}\s*([\d,]+\.\d{2})", t)]}
    if kind == "expense_receipt":
        return {"total": _grab(r"Total\s*USD\s*([\d,.]+)", t)}
    if kind == "incentive_statement":
        raw = text or ""
        rows = _csv_rows(raw, "Period,Prior year booked")
        return {**(rows[0] if rows else {}), "employee": _grab(r"Employee,\s*(" + NAME + ")", raw),
                "person_id": _grab(r"Person ID,\s*(p-\d+)", raw)}
    return {}


# ---------- hard-link checks ----------
def links(tx: str, docs: list[tuple[str, str, dict]], staff: dict[str, str],
          payslip_owner: Callable[[str], tuple[str, str] | None] = lambda _e: None,
          entry_payee: tuple[str, str] | None = None, known_files: list[dict] | None = None) -> list[dict]:
    """Links for one entry.

    docs: (document_id, filename, parsed facts) of the entry's documents.
    staff: lower-case name -> person_id (staff directory).
    payslip_owner: entry number -> (person_id, name) of the employee a payslip entry paid, if any.
    entry_payee: (person_id, name) this entry pays (payslip / expense claim), if known.
    known_files: personnel facts (employee, person_id, home_address, household) seen with OTHER entries.
    """
    by: dict[str, list[tuple[str, str, dict]]] = {}
    for did, fn, fc in docs:
        by.setdefault(doc_type(fn), []).append((did, fn, fc))
    out: list[dict] = []
    seen: set[tuple] = set()

    def add(kind: str, strength: str, person: str | None, detail: str, ids: list[str]) -> None:
        key = (kind, person, detail)
        if key not in seen:
            seen.add(key)
            out.append({"transaction_id": tx, "link_type": kind, "strength": strength,
                        "person_hint": person or "", "detail": detail, "document_ids": ids})

    def who(name: str | None) -> str | None:
        if not name:
            return None
        pid = staff.get(name.lower())
        return f"{name} ({pid})" if pid else name

    files = [f for _, _, f in by.get("personnel_file", []) if f.get("employee")]
    here = {f.get("person_id") for f in files}
    other_files = [f for f in known_files or [] if f.get("person_id") not in here]
    # household member (lower-case name) -> (relation, staff member whose file lists them), from any held file
    household = {h["name"].lower(): (h["relation"], f) for f in [*other_files, *files] for h in f.get("household", [])}

    def file_owner(f: dict) -> str:
        return f"{f['employee']} ({f['person_id']})" if f.get("person_id") else f["employee"]

    # 1. a payee account first used to pay someone else's payslip
    for did, _, f in by.get("payee_setup", []):
        fp = f.get("first_payment")
        owner = payslip_owner(fp) if fp and fp != tx else None
        if owner and (entry_payee is None or owner[0] != entry_payee[0]):
            add("ACCOUNT_FIRST_PAID_FOR_OTHER", "hard", f"{owner[1]} ({owner[0]})",
                f"account {f.get('account')} first paid on {f.get('first_paid_on')} for {owner[1]}'s payslip {fp}",
                [did])
        if f.get("payee_name") in (None, "name as keyed on the payment") and not f.get("address"):
            add("PAYEE_WITHOUT_NAME", "soft", None, f"account {f.get('account')} has no keyed name or address", [did])
        if f.get("keyed_by"):
            add("ACCOUNT_KEYED_BY", "soft", f["keyed_by"], f"payee account {f.get('account')} keyed by {f['keyed_by']}",
                [did])

    # 2. who holds the account the money went to
    for did, _, f in by.get("account_holder", []):
        holder = f.get("holder") or ""
        h = holder.lower()
        acct = f.get("account")
        payees = {(x.get("employee") or "").lower() for x in files
                  if acct and acct in (x.get("payroll_account"), x.get("expense_account"))}
        payees |= {(p.get("payee_name") or "").lower() for _, _, p in by.get("payee_setup", []) if p.get("account") == acct}
        if entry_payee:
            payees.add(entry_payee[1].lower())
        if h in staff and h not in payees:
            add("HOLDER_IS_OTHER_STAFF", "hard", who(holder), f"account {acct} is held by staff member {holder}", [did])
        if h in household:
            rel, owner = household[h]
            add("HOLDER_IS_HOUSEHOLD", "hard", file_owner(owner),
                f"account {acct} is held by {holder}, {rel} of {owner['employee']}", [did])
        for x in [*files, *other_files]:
            if f.get("address") and f.get("address") == x.get("home_address") and h != (x.get("employee") or "").lower():
                add("HOLDER_AT_STAFF_ADDRESS", "hard", file_owner(x),
                    f"account {acct} holder {holder} lives at {x['employee']}'s home address {f['address']}", [did])

    # 3. who created records, changed bank details, reactivated leavers or overrode controls
    for did, _, f in by.get("entry_change_history", []) + by.get("vendor_change_history", []) + by.get("bank_change_history", []):
        if f.get("onboarded_by"):
            add("SUPPLIER_ONBOARDED_BY", "soft", f["onboarded_by"], f"supplier onboarded by {f['onboarded_by']}", [did])
        for ch in f.get("changes", []):
            field, new, old = ch.get("Field") or "", ch.get("New value") or "", ch.get("Old value") or ""
            by_whom = ch.get("Changed by")
            if "New remittance account" in ch and not by_whom:  # supplier bank-change notice (no author column)
                add("SUPPLIER_BANK_CHANGED", "soft", None,
                    f"remittance account changed to {ch.get('New remittance account')} on {ch.get('Effective on')}: "
                    f"{ch.get('Reason given', '')}", [did])
                continue
            if not by_whom:
                continue
            if new == "created":
                add("RECORD_CREATED_BY", "hard" if "people" in (ch.get("Record type") or "") else "soft", by_whom,
                    f"{ch.get('Record')} ({ch.get('Record type')}) created by {by_whom} on {ch.get('Changed at')}", [did])
            if re.search(r"bank_notice|payroll_bank_ref|remittance|bank_account", field):
                add("BANK_DETAILS_CHANGED_BY", "hard", by_whom,
                    f"{ch.get('Record')} {field} {old} -> {new} by {by_whom} on {ch.get('Changed at')}", [did])
            if field == "payroll_status" and old == "leaver" and new == "active":
                add("LEAVER_REACTIVATED_BY", "soft", by_whom,
                    f"{ch.get('Record')} set from leaver back to active payroll by {by_whom} on {ch.get('Changed at')} "
                    "(a withdrawn resignation looks the same: check the correspondence)", [did])
            if field == "approval" and (m := re.match(r"approved as (p-\d+)", new)):
                changer = re.search(r"p-\d+", by_whom)
                if changer and changer.group(0) != m.group(1):
                    add("APPROVAL_SET_BY_OTHER", "hard", by_whom,
                        f"{ch.get('Record')}: approval recorded by {by_whom} under the id of {m.group(1)} on "
                        f"{ch.get('Changed at')} (the ledger approver did not act)", [did])
                elif changer:
                    add("SELF_APPROVAL_RECORDED", "soft", by_whom,
                        f"{ch.get('Record')}: {by_whom} recorded the approval themselves on {ch.get('Changed at')}", [did])
            if re.search(r"hold", field, re.IGNORECASE) and re.search(r"releas", new, re.IGNORECASE):
                add("HOLD_RELEASED_BY", "soft", by_whom,
                    f"{ch.get('Record')} {field}: {old} -> {new} by {by_whom} on {ch.get('Changed at')}", [did])
            if "overridden" in field + " " + new:
                add("CONTROL_OVERRIDDEN_BY", "soft", by_whom,
                    f"{field} overridden by {by_whom} (often the processor: check who instructed)", [did])

    # 3b. payee account keyed under a company's name with an address the registry / vendor master does not show
    registered = {_norm(f.get("entity")): (did, f.get("address")) for did, _, f in by.get("registry_extract", []) if f.get("entity")}
    for did, _, f in by.get("vendor_master", []):
        if f.get("Name") and f.get("Registered address"):
            registered.setdefault(_norm(f["Name"]), (did, f["Registered address"]))
    for did, _, f in by.get("payee_setup", []):
        reg = registered.get(_norm(f.get("payee_name")))
        if reg and f.get("keyed_by") and f.get("address") and reg[1] and _norm(f["address"]) != _norm(reg[1]):
            add("PAYEE_IDENTITY_MISMATCH", "hard", f["keyed_by"],
                f"account {f.get('account')} keyed by {f['keyed_by']} as {f['payee_name']} at {f['address']}, "
                f"but the registered address is {reg[1]}", [did, reg[0]])

    # 3c. the person set up where the money goes (changed bank details / created the payee's record) and the
    #     account is held by someone who is neither the payee, the supplier nor its registered owners
    intended = {_norm(n) for n in [entry_payee[1] if entry_payee else None]
                + [f.get("Name") for _, _, f in by.get("vendor_master", [])]
                + [f.get("entity") for _, _, f in by.get("registry_extract", [])]
                + [n for _, _, f in by.get("registry_extract", []) for n in f.get("people", [])]
                + [f.get("employee") for f in files]
                + [h["name"] for f in files for h in f.get("household", [])] if n}  # a joint/household account is not a diversion
    setups = [x for x in out if x["link_type"] in ("BANK_DETAILS_CHANGED_BY", "RECORD_CREATED_BY") and x["strength"] == "hard"]
    for did, _, f in by.get("account_holder", []):
        holder = f.get("holder") or ""
        if not setups or not holder or holder.startswith("name as keyed") or not intended or _norm(holder) in intended:
            continue
        for x in setups:
            acct = f.get("account") or ""
            if x["link_type"] == "BANK_DETAILS_CHANGED_BY" and acct and acct not in x["detail"]:
                continue  # a change to some other account
            add("DIVERTED_TO_OTHER_HOLDER", "hard", x["person_hint"],
                f"{x['person_hint']} set up the payment ({x['link_type']}) and account {acct} is held by {holder}, "
                f"who is not the payee, the supplier or its registered owners", [*x["document_ids"], did])

    # 4. registry owners / officers who are staff or household
    for did, _, f in by.get("registry_extract", []):
        for n in f.get("people", []):
            if n.lower() in staff:
                add("OWNER_IS_STAFF", "hard", who(n), f"{f.get('entity')}: {n} named in the company registry", [did])
            if n.lower() in household:
                rel, owner = household[n.lower()]
                add("OWNER_IS_HOUSEHOLD", "hard", file_owner(owner),
                    f"{f.get('entity')}: {n} ({rel} of {owner['employee']}) named in the company registry", [did])

    # 5. goods requested and accepted by the same person
    req = {f.get("requested_by") for _, _, f in by.get("purchase_order", []) if f.get("requested_by")}
    for did, _, f in by.get("goods_receipt", []):
        if f.get("accepted_by") and f["accepted_by"] in req:
            add("REQUESTED_AND_ACCEPTED", "soft", f["accepted_by"],
                f"{f['accepted_by']} requested the order and accepted the goods", [did])

    # 6. fabricated timesheets, staff warnings, claims vs receipts
    for did, _, f in by.get("timesheet", []):
        if f.get("identical_hours"):
            add("IDENTICAL_TIMESHEET", "soft", None, f"same hours in all {f.get('months')} months", [did])
    for did, _, f in by.get("entry_correspondence", []):
        for w in f.get("warnings", []):
            add("STAFF_WARNING", "soft", None, w, [did])
        for author, label in f.get("authored", []):
            add("INSTRUCTION_BY", "soft", author, f"{author} wrote: {label}", [did])
    # incentive statements: did the target depend on sales credited after the period?
    for did, _, f in by.get("incentive_statement", []):
        target, booked = _amount(f.get("Target")), _amount(f.get("Booked"))
        credited = _amount(f.get("Credited after the period")) or 0.0
        person = f"{f['employee']} ({f['person_id']})" if f.get("employee") and f.get("person_id") else f.get("employee")
        if not person or target is None or booked is None or credited <= 0:
            continue
        if booked >= target > booked - credited:
            add("TARGET_MET_BY_LATER_CREDITED", "hard", person,
                f"{f.get('Period')}: booked {booked:,.2f} reached the target {target:,.2f} only with {credited:,.2f} "
                f"credited after the period (payout {f.get('Payout')}, clawback {f.get('Clawback due')})", [did])
        elif booked < target:
            add("TARGET_MISSED_ANYWAY", "soft", person,
                f"{f.get('Period')}: booked {booked:,.2f} stayed below the target {target:,.2f} even with the "
                f"{credited:,.2f} credited after the period: no target depended on them", [did])
    claims = by.get("claim_form", [])
    for did, _, f in claims:
        if f.get("claimant"):
            add("CLAIM_SUBMITTED_BY", "soft", who(f["claimant"]), f"claim {f.get('total_claimed')} submitted by {f['claimant']}", [did])
    receipts = [(did, _amount(f.get("total"))) for did, _, f in by.get("expense_receipt", []) if _amount(f.get("total"))]
    if claims and receipts:
        lines = claims[0][2].get("lines", [])
        totals = [x for _, x in receipts]
        unmatched = [line for line in lines if not any(abs(line - x) < 0.01 for x in totals)]
        if unmatched:
            add("CLAIM_EXCEEDS_RECEIPT", "hard" if len(receipts) == len(lines) else "soft",
                who(claims[0][2].get("claimant")),
                f"claimed lines without a matching receipt total: {unmatched}; receipts {totals}",
                [claims[0][0]] + [d for d, _ in receipts])
    return out


# ---------- storage + entry points ----------
_ready: set[str] = set()


DDL_ACCOUNTS = """CREATE TABLE IF NOT EXISTS party_accounts (
    role LowCardinality(String), party String, account String, registry String, document_id String,
    transaction_id String, at DateTime64(3)
) ENGINE = ReplacingMergeTree(at) ORDER BY (role, party, account, registry)"""


def ensure(dataset: str) -> None:
    if dataset in _ready:  # once per process
        return
    client(dataset).command(DDL)
    client(dataset).command(DDL_HOUSEHOLDS)
    client(dataset).command(DDL_ACCOUNTS)
    _ready.add(dataset)


def _company_key(name: str | None) -> str:
    """A company name without case, punctuation and legal form, for matching a holder to a customer."""
    n = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    n = re.sub(r"\b(inc|ltd|llc|co|corp|corporation|company|plc|gmbh|limited|the)\b", " ", n)
    return " ".join(n.split())


def _party_accounts(docs: list[tuple[str, str, dict]]) -> list[dict]:
    """Bank accounts / registry numbers of the parties in these documents: customers (customer master) and the
    paid side (vendor master remittance account, payee setup, account holder)."""
    out = []
    for did, fn, f in docs:
        kind = doc_type(fn)
        if kind == "customer_master" and f.get("Name"):
            out.append({"role": "customer", "party": f["Name"], "account": f.get("Bank account") or "",
                        "registry": f.get("Registry no") or "", "document_id": did})
        elif kind == "vendor_master" and f.get("Name"):
            out.append({"role": "payee", "party": f["Name"], "account": f.get("Remittance account") or "",
                        "registry": f.get("Registry no") or "", "document_id": did})
        elif kind == "payee_setup" and f.get("account"):
            out.append({"role": "payee", "party": f.get("payee_name") or "", "account": f["account"], "registry": "",
                        "document_id": did})
        elif kind == "account_holder" and f.get("account"):
            out.append({"role": "holder", "party": f.get("holder") or "", "account": f["account"], "registry": "",
                        "document_id": did})
    return [x for x in out if x["account"] not in ("", "-") or x["registry"] not in ("", "-")]


def _customer_payee_links(dataset: str, tx: str, docs: list[tuple[str, str, dict]]) -> list[dict]:
    """CUSTOMER_IS_PAYEE: a party paid on this entry shares a bank account, registry number or (holder) name with a
    customer, or this entry's customer shares them with a party the company pays. Remembers the accounts seen."""
    mine = _party_accounts(docs)
    if not mine:
        return []
    now = datetime.fromtimestamp(time.time(), UTC)
    try:
        client(dataset).insert("party_accounts", [[x["role"], x["party"], x["account"], x["registry"], x["document_id"], tx, now]
                                                  for x in mine],
                               column_names=["role", "party", "account", "registry", "document_id", "transaction_id", "at"])
        accts = sorted({x["account"] for x in mine if x["account"] not in ("", "-")})
        regs = sorted({x["registry"] for x in mine if x["registry"] not in ("", "-")})
        others = query_dicts(dataset, """SELECT role, party, account, registry, document_id FROM party_accounts FINAL
                                         WHERE account IN {a:Array(String)} OR registry IN {r:Array(String)}
                                            OR role IN ('customer', 'holder')""", {"a": accts, "r": regs})
    except Exception as e:  # noqa: BLE001
        print(f"[hard_links] party accounts for {tx} unavailable: {e}")
        return []
    out, seen = [], set()
    for x in mine:
        for o in others:
            if (x["role"] == "customer") == (o["role"] == "customer") or _company_key(x["party"]) == _company_key(o["party"]) == "":
                continue
            cust, paid = (x, o) if x["role"] == "customer" else (o, x)
            if _company_key(cust["party"]) == _company_key(paid["party"]) and cust["party"] == paid["party"]:
                continue  # the same company as customer and supplier under its own name: R14's name match covers it
            how = ("bank account " + x["account"] if x["account"] not in ("", "-") and x["account"] == o["account"]
                   else "registry no " + x["registry"] if x["registry"] not in ("", "-") and x["registry"] == o["registry"]
                   else "holder name" if paid["role"] == "holder" and _company_key(paid["party"]) == _company_key(cust["party"]) != "" else "")
            if not how or (cust["party"], paid["party"], how) in seen:
                continue
            seen.add((cust["party"], paid["party"], how))
            out.append({"link_type": "CUSTOMER_IS_PAYEE", "strength": "soft", "person_hint": None,
                        "detail": f"customer {cust['party']} and paid party {paid['party']} ({paid['role']}) share the {how}",
                        "document_ids": sorted({x["document_id"], o["document_id"]})})
    return out


def _remember_households(dataset: str, tx: str, docs: list[tuple[str, str, dict]]) -> None:
    now = datetime.fromtimestamp(time.time(), UTC)
    rows = []
    for did, fn, f in docs:
        if doc_type(fn) == "personnel_file" and f.get("person_id"):
            base = [f["person_id"], f.get("employee") or "", f.get("home_address") or ""]
            rows.append([*base, "", "", "", did, tx, now])  # the home address alone
            rows += [[*base, h["name"], h["relation"], h.get("address") or "", did, tx, now] for h in f.get("household", [])]
    if not rows:
        return
    try:  # only facts not known yet: re-reading a file must not make every stored link look stale
        known = {(r["person_id"], r["member"], r["relation"], r["member_address"], r["home_address"]) for r in query_dicts(
            dataset, """SELECT person_id, member, relation, member_address, home_address FROM staff_households FINAL
                        WHERE person_id IN {p:Array(String)}""", {"p": sorted({r[0] for r in rows})})}
    except Exception:  # noqa: BLE001
        known = set()
    rows = [r for r in rows if (r[0], r[3], r[4], r[5], r[2]) not in known]
    if rows:
        client(dataset).insert("staff_households", rows, column_names=[
            "person_id", "employee", "home_address", "member", "relation", "member_address", "document_id",
            "transaction_id", "at"])


def _known_files(dataset: str, docs: list[tuple[str, str, dict]]) -> list[dict]:
    """Personnel facts from other entries for the account holders, addresses and registry people of these docs."""
    names, addrs = set(), set()
    for _, fn, f in docs:
        k = doc_type(fn)
        if k == "account_holder":
            names.add(f.get("holder") or "")
            addrs.add(f.get("address") or "")
        elif k == "registry_extract":
            names |= set(f.get("people") or [])
        elif k == "payee_setup":
            addrs.add(f.get("address") or "")
    names.discard("")
    addrs.discard("")
    if not names and not addrs:
        return []
    try:
        rows = query_dicts(dataset, """
            SELECT person_id, any(employee) AS employee, any(home_address) AS home_address,
                   groupArrayIf((member, relation, member_address), member != '') AS hh
            FROM staff_households FINAL
            WHERE person_id IN (SELECT person_id FROM staff_households FINAL
                                WHERE member IN {n:Array(String)} OR home_address IN {a:Array(String)})
            GROUP BY person_id""", {"n": sorted(names), "a": sorted(addrs)})
    except Exception as e:  # noqa: BLE001 - table not there yet
        print(f"[hard_links] households unavailable: {e}")
        return []
    return [{"employee": r["employee"], "person_id": r["person_id"], "home_address": r["home_address"],
             "household": [{"name": m, "relation": rel, "address": ad} for m, rel, ad in r["hh"]]} for r in rows]


_hh_seen: dict[str, tuple[float, datetime | None]] = {}


def _households_changed_at(dataset: str) -> datetime | None:
    """When a personnel file was last remembered (checked at most every 30 s)."""
    hit = _hh_seen.get(dataset)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    try:
        rows = query_dicts(dataset, "SELECT max(at) AS at FROM staff_households")
        at = rows[0]["at"] if rows and rows[0]["at"] and rows[0]["at"].year > 1970 else None
    except Exception:  # noqa: BLE001
        at = None
    _hh_seen[dataset] = (time.time(), at)
    return at


def current_sql() -> str:
    """The hard_links rows other queries may read: only each entry's latest extraction, and only if it was made by
    the current parser version (older rows are stale and get recomputed when the entry is next read)."""
    return f"""(SELECT * FROM hard_links WHERE version >= {VERSION} AND link_type != ''
              AND (transaction_id, extracted_at) IN (SELECT transaction_id, max(extracted_at) FROM hard_links
                                                     GROUP BY transaction_id))"""


def _stored(dataset: str, txs: list[str]) -> dict[str, list[dict]]:
    rows = query_dicts(dataset, """
        SELECT transaction_id, link_type, strength, person_hint, detail, document_ids, version, extracted_at FROM hard_links
        WHERE transaction_id IN {t:Array(String)}
          AND (transaction_id, extracted_at) IN (SELECT transaction_id, max(extracted_at) FROM hard_links
                                                 WHERE transaction_id IN {t:Array(String)} GROUP BY transaction_id)
    """, {"t": txs})
    out: dict[str, list[dict]] = {}
    hh_at = _households_changed_at(dataset)
    for r in rows:
        at = r.pop("extracted_at")
        if r.pop("version") < VERSION:
            continue  # parsed by an older version: recompute
        if hh_at and at and at.replace(tzinfo=None) < hh_at.replace(tzinfo=None):
            continue  # a personnel file arrived since (maybe with another entry): households may tie this one now
        lst = out.setdefault(r["transaction_id"], [])
        if r["link_type"]:  # empty link_type = "read, nothing found" marker
            r["document_ids"] = list(r["document_ids"])
            lst.append(r)
    return out


def _lookups(dataset: str, tx: str, docs: list[tuple[str, str, dict]]):
    staff = {r["name"].lower(): r["person_id"] for r in query_dicts(dataset, "SELECT name, person_id FROM people")}
    firsts = sorted({f["first_payment"] for _, fn, f in docs if doc_type(fn) == "payee_setup" and f.get("first_payment")})
    owners: dict[str, tuple[str, str]] = {}
    for r in query_dicts(dataset, """
            SELECT y.entry_number AS e, p.person_id AS pid, p.name AS name FROM payroll y
            JOIN people p ON p.person_id = y.employee_id
            WHERE y.entry_number IN {e:Array(String)}""", {"e": firsts + [tx]}):
        owners[r["e"]] = (r["pid"], r["name"])
    if tx not in owners:
        for r in query_dicts(dataset, """
                SELECT c.employee_id AS pid, p.name AS name FROM expense_claims c JOIN people p ON p.person_id = c.employee_id
                WHERE c.entry_number = {t:String}""", {"t": tx}):
            owners[tx] = (r["pid"], r["name"])
    return staff, owners.get, owners.get(tx)


def compute(dataset: str, tx: str) -> list[dict] | None:
    """Parse the documents we hold for one entry. None if we hold none. Never requests anything metered."""
    from .pbc_client import PbcClient
    c = PbcClient(dataset)
    payload = c.cached(tx)
    if not payload or not payload.get("documents"):
        return None
    docs = []
    for d in payload["documents"]:
        name = str(d.get("filename", ""))
        if not name.lower().endswith(PARSE_SUFFIXES):
            continue  # images: the AI evidence reader covers them
        try:
            docs.append((d["document_id"], name, parse(name, doc_text(c.download(d)))))  # download is not metered
        except Exception as e:  # noqa: BLE001 - one unreadable document must not hide the others
            print(f"[hard_links] {tx} {name}: {e}")
    staff, owner_of, payee = _lookups(dataset, tx, docs)
    try:  # remembering households must never cost us this entry's links
        ensure(dataset)
        _remember_households(dataset, tx, docs)
    except Exception as e:  # noqa: BLE001
        print(f"[hard_links] households for {tx} not stored: {e}")
    out = links(tx, docs, staff, owner_of, payee, _known_files(dataset, docs))
    try:
        out += _customer_payee_links(dataset, tx, docs)
    except Exception as e:  # noqa: BLE001
        print(f"[hard_links] customer/payee check for {tx} skipped: {e}")
    try:  # the target test needs the ledger: booked - target against the period-end sales at risk
        from .targets import statement_links
        out += statement_links(dataset, docs)
    except Exception as e:  # noqa: BLE001
        print(f"[hard_links] target test for {tx} skipped: {e}")
    return out


def extract(dataset: str, tx: str, refresh: bool = False) -> list[dict]:
    """Hard links for one entry (stored ones unless refresh). [] if we hold no documents for it."""
    ensure(dataset)
    if not refresh and (hit := _stored(dataset, [tx]).get(tx)) is not None:
        return hit
    found = compute(dataset, tx)
    if found is None:
        return []
    now = datetime.fromtimestamp(time.time(), UTC)
    rows = [[tx, x["link_type"], x["strength"], x["person_hint"], x["detail"], x["document_ids"], VERSION, now]
            for x in found] or [[tx, "", "", "", "", [], VERSION, now]]
    client(dataset).insert("hard_links", rows, column_names=["transaction_id", "link_type", "strength", "person_hint",
                                                             "detail", "document_ids", "version", "extracted_at"])
    return found


def refresh_stale(dataset: str, seconds: float = 90) -> int:
    """Recompute links for held entries whose latest extraction is from an older parser version (or missing).
    The planner reads only current links, so without this a parser change hides every entry read before it
    (Practice: the entries that showed Cyrus keying the payee and approving as someone else). Rule-based and
    free (downloads are not metered); bounded in time, the rest are recomputed when read. Returns entries done."""
    ensure(dataset)
    held = held_entries(dataset)
    if not held:
        return 0
    fresh = {r["transaction_id"] for r in query_dicts(dataset, f"SELECT DISTINCT transaction_id FROM hard_links WHERE version >= {VERSION}")}
    done, until = 0, time.time() + seconds
    for tx in [t for t in held if t not in fresh]:
        if time.time() > until:
            break
        try:
            extract(dataset, tx, refresh=True)
            done += 1
        except Exception as e:  # noqa: BLE001 - one entry must not stop the planner
            print(f"[hard_links] refresh {tx}: {e}")
    return done


def held_entries(dataset: str) -> list[str]:
    from .pbc_client import PbcClient
    c = PbcClient(dataset)
    txs = {p.stem for p in c.pbc_dir.glob("*.json")}
    try:
        txs |= {r["transaction_id"] for r in query_dicts(dataset, "SELECT DISTINCT transaction_id FROM pbc_responses")}
    except Exception as e:  # noqa: BLE001 - no shared cache table yet: files only
        print(f"[hard_links] shared cache unavailable ({e}); using cached files only")
    return sorted(txs)


# ---------- format guard: do this dataset's documents parse the way practice did? ----------
PARSED_TYPES = {"payee_setup", "account_holder", "personnel_file", "entry_change_history", "vendor_change_history",
                "bank_change_history", "registry_extract", "vendor_master", "customer_master", "timesheet",
                "entry_correspondence", "purchase_order", "goods_receipt", "approval_record", "claim_form",
                "expense_receipt", "incentive_statement"}
MIN_PARSE_RATE = 0.5
# Types that are often legitimately empty (no messages, no changes): recognising their structure counts as parsed.
STRUCTURE = {"entry_correspondence": r"Messages found|" + PERSON,
             "entry_change_history": r"Changed at|Effective on|Changed on",
             "vendor_change_history": r"Changed at|Effective on|Changed on",
             "bank_change_history": r"Changed at|Effective on|Changed on",
             "timesheet": r"Period,"}


def _filled(facts: dict) -> bool:
    return any(v not in (None, "", [], {}, False) for k, v in facts.items() if k not in ("identical_hours",))


def format_report(dataset: str, txs: list[str] | None = None, limit: int = 40) -> dict:
    """For held entries (default: the latest `limit` we hold): per document type how many were read and how many
    gave parsed fields, whether staff names `First M. Last (p-N)` and ids appear, and which link types came out.
    `problems` lists what looks broken (a type we parse that mostly yields nothing, no person ids at all, no
    links at all). Free: no units, no AI. Run it on the first 20-lead canary of a new dataset."""
    from .pbc_client import PbcClient
    c = PbcClient(dataset)
    txs = (txs or held_entries(dataset))[-limit:]
    types: dict[str, dict] = {}
    names = ids = docs_read = 0
    unknown: dict[str, int] = {}
    link_types: dict[str, int] = {}
    for tx in txs:
        payload = c.cached(tx)
        if not payload:
            continue
        parsed = []
        for d in payload.get("documents", []):
            fn = str(d.get("filename", ""))
            kind = doc_type(fn)
            if not fn.lower().endswith(PARSE_SUFFIXES):
                continue
            try:
                text = doc_text(c.download(d))
            except Exception as e:  # noqa: BLE001 - counted as unread
                unknown["unreadable"] = unknown.get("unreadable", 0) + 1
                print(f"[hard_links] check: {fn} unreadable ({e})")
                continue
            docs_read += 1
            facts = parse(fn, text)
            parsed.append((d["document_id"], fn, facts))
            names += len(re.findall(PERSON, text))
            ids += len(re.findall(r"\bp-\d+\b", text))
            if kind in PARSED_TYPES:
                t = types.setdefault(kind, {"documents": 0, "parsed": 0})
                t["documents"] += 1
                t["parsed"] += int(_filled(facts) or bool(kind in STRUCTURE and re.search(STRUCTURE[kind], text)))
            else:
                unknown[kind] = unknown.get(kind, 0) + 1
        staff, owner_of, payee = _lookups(dataset, tx, parsed)
        for x in links(tx, parsed, staff, owner_of, payee):
            link_types[x["link_type"]] = link_types.get(x["link_type"], 0) + 1
    problems = [f"{k}: only {v['parsed']} of {v['documents']} documents gave fields (filename prefix or labels changed?)"
                for k, v in sorted(types.items()) if v["documents"] >= 3 and v["parsed"] / v["documents"] < MIN_PARSE_RATE]
    if docs_read and not ids:
        problems.append("no person ids (p-N) in any document: the name pattern 'First M. Last (p-N)' does not match")
    if docs_read and not names:
        problems.append("no staff names in the 'First M. Last (p-N)' form: hard-link person hints will be empty")
    if docs_read >= 20 and not link_types:
        problems.append(f"no hard or soft links at all from {docs_read} documents: the parsers do not fit these documents")
    if docs_read and not any(k in types for k in PARSED_TYPES):
        problems.append("none of the known document types by filename prefix: check doc_type() / DOC_TYPES")
    return {"entries": len(txs), "documents_read": docs_read, "types": types, "unknown_types": unknown,
            "person_names": names, "person_ids": ids, "link_types": dict(sorted(link_types.items())),
            "problems": problems, "ok": not problems}


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Rule-based hard links from documents we hold (free)")
    ap.add_argument("ids", nargs="*", help="entry numbers (default: every entry we hold documents for)")
    ap.add_argument("--dataset", default=settings().dataset)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--check", action="store_true", help="format guard: do the held documents parse? (exit 1 if not)")
    a = ap.parse_args()
    if a.check:
        report = format_report(a.dataset, a.ids or None)
        print(json.dumps(report, indent=1))
        raise SystemExit(0 if report["ok"] else 1)
    total = 0
    for tx in a.ids or held_entries(a.dataset):
        found = extract(a.dataset, tx, refresh=a.refresh)
        total += len(found)
        print(f"{tx}: {len(found)} links")
        for x in found:
            print(f"   {x['strength']:4} {x['link_type']:28} {x['person_hint'] or '-':32} {x['detail']}")
    print(json.dumps({"links": total}))


if __name__ == "__main__":
    main()
