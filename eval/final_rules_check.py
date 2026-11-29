"""EVALUATION ONLY: checks of the final-rules round on practice (free: ledger, records and documents held).

    uv run --project backend python eval/final_rules_check.py

1. target test on every incentive statement held (booked - target vs period-end sales at risk)
2. requester lead: Vera D. Cromton / Zimgate must come out as a strong requester lead, capped at review
3. Yarview duplicates: duplicate + bank change -> the person who changed the bank details acted, not the AP clerk
4. customer/payee matches found in held documents (R14 from documents)
No shared table is rebuilt: sales_at_risk is read as a subquery; hard links are computed, not stored.
"""

from __future__ import annotations

import json
import re

from fraudster import autorun, hard_links, targets
from fraudster.db import query_dicts
from fraudster.pbc_client import PbcClient
from fraudster.pipeline import SQL_DIR, statements

D = "practice"
hard_links.extract = lambda dataset, tx, refresh=False: hard_links.compute(dataset, tx) or []

# sales_at_risk as a subquery of the current tables (the pipeline builds it at deploy)
_sar = next(s for s in statements((SQL_DIR / "10_rules.sql").read_text()) if "TABLE sales_at_risk" in s)
_SAR = "(" + _sar[_sar.index(" AS\nWITH") + 4:] + ")"
_q = targets.query_dicts
targets.query_dicts = lambda d, sql, p=None: _q(d, sql.replace("FROM sales_at_risk", f"FROM {_SAR}"), p)


def statements_held() -> None:
    print("1. target test on held incentive statements")
    c = PbcClient(D)
    for f in sorted(c.doc_dir.glob("*/incentive_statement*")):
        facts = hard_links.parse(f.name, hard_links.doc_text(f))
        r = targets.test(D, facts.get("person_id"), facts.get("Period"), facts.get("Target"), facts.get("Booked"))
        if r:
            print(f"   {facts.get('employee'):22} {r['period']}  margin {r['margin']:>12,.2f}  at risk {r['at_risk']:>11,.2f}"
                  f"  -> {r['verdict']:18} {r['parts']}")


def requester() -> None:
    print("2. requester lead (Vera D. Cromton / Zimgate)")
    txs = [r["entry_number"] for r in query_dicts(D, "SELECT entry_number FROM entry_counterparty WHERE counterparty = 'Zimgate Bearings LLC'")]
    links = []
    for tx in txs:
        for x in hard_links.compute(D, tx) or []:
            links.append({**x, "transaction_id": tx})
    results = [{"lead_type": "counterparty", "lead_id": "Zimgate Bearings LLC", "lead_name": "Zimgate Bearings LLC",
                "assessment": {"links": links}}]
    leads = autorun.requester_actors(D, results, set())
    for lead in leads:
        print(f"   lead on {lead['lead_name']} ({lead['lead_id']}), entries {lead['entries']}")
        for p in lead["pattern"]["requester"]["points"]:
            print(f"     - {p}")
        print(f"     ownership/household links: {lead['pattern']['requester']['ownership'] or 'none'}")
        a = {"responsible_name": lead["lead_name"], "responsible_person_id": lead["lead_id"], "recommendation": "accuse",
             "confidence": 0.9, "knowledge": {"met": True}, "benefit": {"met": True}, "concealment": {"met": True},
             "transaction_ids": lead["entries"], "links": links, "pattern": lead["pattern"],
             "trial": {"conclusion": "suggested"}}
        autorun._annotate(D, [{"assessment": a}])
        print(f"     verdict if the AI accused: {autorun._verdict(a)}")
    if not leads:
        print("   no requester lead")


def yarview() -> None:
    print("3. Yarview duplicates: who acted")
    txs = ["GJ-2025-0021071", "GJ-2025-0007012", "GJ-2025-0008269", "GJ-2025-0010570", "GJ-2025-0011046", "GJ-2025-0012030"]
    rules = {r["entry_number"]: r["rules"] for r in query_dicts(
        D, "SELECT entry_number, groupUniqArray(rule) AS rules FROM signals_rules WHERE entry_number IN {t:Array(String)} GROUP BY entry_number",
        {"t": txs})}
    ents = {r["entry_number"]: r for r in query_dicts(D, "SELECT entry_number, preparer_id, approver_id FROM entries WHERE entry_number IN {t:Array(String)}", {"t": txs})}
    for tx in txs:
        links = [{**x, "transaction_id": tx} for x in hard_links.compute(D, tx) or []]
        changer = sorted({p for x in links if x["link_type"] == "BANK_DETAILS_CHANGED_BY" for p in re.findall(r"p-\d+", x["person_hint"] or "")})
        out = []
        for pid, who in ((ents[tx]["preparer_id"], "AP clerk"), *((p, "bank changer") for p in changer)):
            a = {"responsible_person_id": pid, "responsible_name": "", "transaction_ids": [tx], "links": links}
            autorun._annotate(D, [{"assessment": a}])
            out.append(f"{who} {pid} acted={autorun._acted(a)[0]}")
        print(f"   {tx} rules {sorted(rules.get(tx, []))} documents {'held' if links else 'not held'}: {'; '.join(out)}")


def customer_payee() -> None:
    print("4. customer/payee matches in held documents (R14 from documents)")
    n = 0
    for tx in hard_links.held_entries(D):
        for x in hard_links.compute(D, tx) or []:
            if x["link_type"] == "CUSTOMER_IS_PAYEE":
                n += 1
                print(f"   {tx}: {x['detail']}")
    print(f"   {n} matches")


if __name__ == "__main__":
    statements_held()
    requester()
    yarview()
    customer_payee()
    print(json.dumps({"done": True}))
