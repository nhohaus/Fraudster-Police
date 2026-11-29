"""Target test: were the books made to look better so a target was met ("nobody takes money")?

A target (incentive / bonus statement, budget, covenant) counts as met only thanks to period-end sales when
    booked - target  <  sales at risk at that period end
where sales at risk = the person's product invoices of the period's last month never shipped, invoiced before the
period end but shipped after it, invoices whose billing hold was released (held documents), and credit notes in the
month after the period end for customers they invoiced (pipeline table `sales_at_risk`, every quarter end and the
year end; ledger amounts are scaled to the statement's own booked figure, which may be net of tax).

  * a target met only that way -> hard link TARGET_MET_BY_PERIOD_END_SALES on the person (the documented motive of a
    books-misstated case; it also raises a person lead mid-run) and pipeline rule R19t;
  * a target missed anyway -> TARGET_MISSED_ANYWAY (hard_links): no motive from it, and the rep's R19 for that period
    is dropped.
Free: ledger, records and documents already held. Never requests anything.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from .db import client, query_dicts

LINK = "TARGET_MET_BY_PERIOD_END_SALES"


def _num(x) -> float | None:
    try:
        return float(str(x).replace(",", "").replace("USD", "").strip())
    except (TypeError, ValueError):
        return None


def period_end(period: str) -> date | None:
    """'2025-Q4' / 'Q4 2025' / '2025' (year) / '2025-12' -> the period's last day."""
    p = str(period or "")
    if m := re.search(r"(\d{4})\D*Q([1-4])|Q([1-4])\D*(\d{4})", p):
        y, q = (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(4)), int(m.group(3)))
        return (date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1)) - timedelta(days=1)
    if m := re.fullmatch(r"\s*(\d{4})-(\d{2})\s*", p):
        y, mo = int(m.group(1)), int(m.group(2))
        return date(y + (mo == 12), 1 if mo == 12 else mo + 1, 1) - timedelta(days=1)
    if m := re.fullmatch(r"\s*(?:FY\s*)?(\d{4})\s*", p):
        return date(int(m.group(1)), 12, 31)
    return None


def at_risk(dataset: str, person_id: str, end: date) -> dict | None:
    """The person's sales at risk at a period end (sales_at_risk + released billing holds on held documents)."""
    rows = query_dicts(dataset, """SELECT booked, unshipped, shipped_after, credited_after, at_risk, best_entry, lag_days
                                   FROM sales_at_risk WHERE person_id = {p:String} AND period_end = {d:Date}""",
                       {"p": person_id, "d": end})
    if not rows:
        return None
    r = dict(rows[0])
    r["hold_released"] = 0.0
    try:
        from .hard_links import current_sql
        held = query_dicts(dataset, f"""
            SELECT sum(s.amount) AS amt FROM sales_docs s JOIN people p ON p.employee_no = s.rep_employee_no
            WHERE p.person_id = {{p:String}} AND s.kind = 'invoice' AND s.posting_date <= {{d:Date}}
              AND s.posting_date > {{d:Date}} - 31
              AND s.entry_number IN (SELECT transaction_id FROM {current_sql()} WHERE link_type = 'HOLD_RELEASED_BY')""",
                           {"p": person_id, "d": end})
        r["hold_released"] = float(held[0]["amt"] or 0) if held else 0.0
    except Exception as e:  # noqa: BLE001 - no documents read yet: the ledger part still counts
        print(f"[targets] released holds unavailable: {e}")
    r["at_risk"] = float(r["at_risk"] or 0) + r["hold_released"]
    return r


def test(dataset: str, person_id: str, period: str, target, booked) -> dict | None:
    """The target test for one statement line. None if it cannot be run (no period, no ledger figures)."""
    t, b, end = _num(target), _num(booked), period_end(period)
    if t is None or b is None or end is None or not person_id:
        return None
    r = at_risk(dataset, person_id, end)
    if not r or not r.get("booked"):
        return None
    scale = b / float(r["booked"])  # the statement's booked figure vs the ledger's (e.g. net of tax)
    risk = r["at_risk"] * scale
    out = {"period": period, "period_end": str(end), "target": t, "booked": b, "margin": b - t, "at_risk": risk,
           "parts": {k: round(float(r.get(k) or 0) * scale, 2) for k in ("unshipped", "shipped_after", "credited_after",
                                                                       "hold_released")},
           "entry": r.get("best_entry") or ""}
    out["verdict"] = "missed" if b < t else "met_by_period_end" if b - t < risk else "met"
    return out


def statement_links(dataset: str, docs: list[tuple[str, str, dict]]) -> list[dict]:
    """Hard links from the incentive statements among one entry's documents (see the module docstring)."""
    out = []
    for did, fn, f in docs:
        if "incentive_statement" not in fn.lower() or not f.get("person_id"):
            continue
        try:
            res = test(dataset, f["person_id"], f.get("Period"), f.get("Target"), f.get("Booked"))
        except Exception as e:  # noqa: BLE001 - pipeline table missing: the statement's own links still count
            print(f"[targets] {fn}: {e}")
            continue
        if not res or res["verdict"] != "met_by_period_end":
            continue
        person = f"{f.get('employee') or ''} ({f['person_id']})".strip()
        parts = ", ".join(f"{k} {v:,.2f}" for k, v in res["parts"].items() if v)
        out.append({"link_type": LINK, "strength": "hard", "person_hint": person,
                    "detail": (f"{res['period']}: booked {res['booked']:,.2f} beat the target {res['target']:,.2f} by "
                               f"{res['margin']:,.2f}, less than the {res['at_risk']:,.2f} of period-end sales at risk "
                               f"({parts}): the target was met only thanks to them"),
                    "document_ids": [did]})
    return out


def apply_rules(dataset: str) -> dict[str, int]:
    """Pipeline step after the rules, from documents already held: R19t (a statement's target met only thanks to
    period-end sales), R19 dropped for a rep and period whose statement shows the target missed anyway, and R14 for
    entries whose paid party shares a bank account / registry number / holder with a customer (CUSTOMER_IS_PAYEE)."""
    from .hard_links import current_sql
    ch = client(dataset)
    met = query_dicts(dataset, f"""SELECT transaction_id, person_hint, detail FROM {current_sql()}
                                   WHERE link_type = '{LINK}'""")
    rows = [[m["transaction_id"], "R19t", "", (re.findall(r"p-\d+", m["person_hint"]) or [""])[0], m["detail"]]
            for m in met]
    if rows:
        ch.insert("signals_rules", rows, column_names=["entry_number", "rule", "counterparty", "person_id", "detail"])
    missed = query_dicts(dataset, f"""SELECT person_hint, detail FROM {current_sql()} WHERE link_type = 'TARGET_MISSED_ANYWAY'""")
    dropped = 0
    for m in missed:
        pid = (re.findall(r"p-\d+", m["person_hint"]) or [""])[0]
        end = period_end((m["detail"] or "").split(":")[0])
        if pid and end:
            ch.command("DELETE FROM signals_rules WHERE rule = 'R19' AND person_id = {p:String} AND startsWith(detail, {d:String})",
                       parameters={"p": pid, "d": str(end)})
            dropped += 1
    cust = query_dicts(dataset, f"""SELECT transaction_id, any(detail) AS detail FROM {current_sql()}
                                    WHERE link_type = 'CUSTOMER_IS_PAYEE' GROUP BY transaction_id""")
    if cust:
        ch.insert("signals_rules", [[c["transaction_id"], "R14", "", "", c["detail"]] for c in cust],
                  column_names=["entry_number", "rule", "counterparty", "person_id", "detail"])
    return {"R19t": len(rows), "R19 dropped": dropped, "R14 (documents)": len(cust)}
