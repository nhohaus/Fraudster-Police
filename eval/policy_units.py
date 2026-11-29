"""EVALUATION ONLY: how many extra entries the document policy (docrequests / autorun._extras + follow-ups) would
have requested in a saved run, split into free (held or in the shared cache) and paid, and how many it would
have queued for a person. Free: reads saved results, no requests, no AI.

    uv run --project backend python eval/policy_units.py [run_id]
"""

from __future__ import annotations

import json
import sys

from fraudster import autorun, docrequests, runs
from fraudster.db import query_dicts
from fraudster.pbc_client import PbcClient

D = "practice"


def main(run_id: str) -> None:
    held = runs.requested(D, run_id)
    c = PbcClient(D)
    rows = query_dicts(D, "SELECT result FROM run_leads FINAL WHERE run_id = {r:String}", {"r": run_id})
    tot = {"free": 0, "paid": 0, "queued": 0, "rejected": 0, "followup_free": 0, "followup_paid": 0}
    by_verdict: dict[str, int] = {}
    for r in rows:
        res = json.loads(r["result"])
        a = res["assessment"]
        autorun._annotate(D, [{"assessment": a}])
        verdict = autorun._verdict(a, require_trial=False)[0]
        settle = ((a.get("trial") or {}).get("settling_entry") or {}).get("transaction_id")
        wanted = list(dict.fromkeys([settle, *(a.get("next_entries") or [])]))
        wanted = [e for e in wanted if e and e not in held]
        real = autorun._in_ledger(D, wanted)
        if verdict == "unfinished":  # the follow-up pass: up to PER_LEAD more (named ones, else the lead's picks)
            spent = int(res.get("spent") or 0)
            nxt = [e for e in [*wanted, *res.get("entries", [])[spent:]] if e not in held][: autorun.PER_LEAD]
            for e in nxt:
                tot["followup_free" if c.cached(e) is not None else "followup_paid"] += 1
            continue
        paid = free = 0
        for e in wanted:
            if e not in real:
                tot["rejected"] += 1
            elif c.cached(e) is not None and free < docrequests.FREE_PER_LEAD:
                free += 1
            elif verdict in ("suggested", "review") and paid < docrequests.EXTRA_PER_LEAD:
                paid += 1
            else:
                tot["queued"] += 1
        tot["free"] += free
        tot["paid"] += paid
        by_verdict[verdict] = by_verdict.get(verdict, 0) + free + paid
    print(f"{run_id}: {len(rows)} leads, {len(held)} entries held")
    print(f"  extras for live candidates: {tot['free']} free + {tot['paid']} paid  (by verdict: {by_verdict})")
    print(f"  follow-up pass on unfinished leads: {tot['followup_free']} free + {tot['followup_paid']} paid")
    print(f"  queued for a person: {tot['queued']}; rejected (not in the ledger): {tot['rejected']}")
    print(f"  total extra units: {tot['free'] + tot['paid'] + tot['followup_free'] + tot['followup_paid']} run units, "
          f"{tot['paid'] + tot['followup_paid']} real units at most")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "fresh-full-run-all-6-empty-sta-015699")
