"""EVALUATION ONLY: re-assess saved leads whose held entries carry target-driven signals (cut-off, unshipped sales,
capitalised costs, stock write-offs, period-end journals) with the current standard, and try the candidates.

    DATA_DIR_OVERRIDE=<checkout>/data uv run --project backend python eval/reassess_target.py [--out results.json]

No document requests and no writes to run tables: it reads the documents each saved run already holds.
Costs Gemini calls (one assessment per lead, three more per candidate). Nothing here is an accusation.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor

from fraudster import autorun, hard_links, investigator, runs, trial
from fraudster.db import query_dicts

D = "practice"
hard_links.extract = lambda dataset, tx, refresh=False: hard_links.compute(dataset, tx) or []


def leads() -> list[dict]:
    out, seen = [], set()
    for r in query_dicts(D, "SELECT run_id, lead_type, lead_id, lead_name, result FROM run_leads FINAL"):
        res = json.loads(r["result"])
        held = runs.requested(D, r["run_id"])
        ents = (set(res.get("entries") or []) | set(res["assessment"].get("transaction_ids") or [])) & held
        if not investigator.target_rules(D, ents) or (r["lead_type"], r["lead_id"]) in seen:
            continue
        seen.add((r["lead_type"], r["lead_id"]))
        out.append({"run_id": r["run_id"], "lead_type": r["lead_type"], "lead_id": r["lead_id"],
                    "lead_name": r["lead_name"], "entries": sorted(ents)})
    return out


def one(lead: dict) -> dict:
    a = investigator.assess(D, lead["run_id"], lead["lead_type"], lead["lead_id"], lead["lead_name"], set(lead["entries"]))
    autorun._annotate(D, [{"assessment": a}])
    rows = []
    for p in autorun.persons(a):
        verdict, why = autorun._verdict({**p, "needs_trial": False})
        t = trial.run(D, lead["run_id"], lead, p) if verdict == "suggested" else None
        rows.append({"lead": lead["lead_name"], "person": p.get("responsible_name"), "scheme": p.get("scheme_kind"),
                     "rules": p.get("target_rules"), "recommendation": p.get("recommendation"), "verdict": verdict,
                     "why": why, "trial": t, "motive": p.get("motive"), "reasoning": p.get("reasoning")})
    return {"lead": lead, "rows": rows}


def main() -> None:
    ls = leads()
    print(f"{len(ls)} target-driven leads with held documents")
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(one, ls))
    for r in results:
        for x in r["rows"]:
            t = x["trial"]
            print(f"{x['lead'][:28]:28} {str(x['person'])[:22]:22} {str(x['scheme']):16} {x['verdict']:10} "
                  f"{(t or {}).get('conclusion', '-'):10} {((t or {}).get('reason') or x['why'])[:150]}")
    if "--out" in sys.argv:
        with open(sys.argv[sys.argv.index("--out") + 1], "w") as f:
            json.dump(results, f, indent=1, default=str)


if __name__ == "__main__":
    main()
