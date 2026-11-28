"""Scorecard: where do people we KNOW about (from practice feedback) land in the current scores?

Evaluation only. Reads eval/<dataset>_known.json, which runtime code must never read (see tests).
Run after changing rules or weights:   mise run eval
"""

import json
import sys

from .config import REPO_ROOT, settings
from .db import query_dicts


def scorecard(dataset: str) -> dict:
    known = json.loads((REPO_ROOT / "eval" / f"{dataset}_known.json").read_text())
    people = query_dicts(dataset, "SELECT person_id, name, score, rules, row_number() OVER (ORDER BY score DESC) AS rank FROM person_scores")
    cps = query_dicts(dataset, "SELECT counterparty, score, rules, row_number() OVER (ORDER BY score DESC) AS rank FROM counterparty_scores")
    by_id = {p["person_id"]: p for p in people}
    by_cp = {c["counterparty"]: c for c in cps}

    def person_row(k: dict, kind: str) -> dict:
        p = by_id.get(k["person_id"])
        row = {"kind": kind, "name": k["name"], "person_rank": p["rank"] if p else None,
               "score": round(p["score"], 1) if p else 0, "rules": p["rules"] if p else []}
        if k.get("counterparty"):
            c = by_cp.get(k["counterparty"])
            row["via_counterparty"] = k["counterparty"]
            row["counterparty_rank"] = c["rank"] if c else None
        return row

    culprits = [person_row(k, "culprit") for k in known["culprits"]]
    innocents = [person_row(k, "not culprit") for k in known["not_culprits"]]

    def reachable(r: dict, n: int) -> bool:  # found by a person lead or by its counterparty lead
        return any(x is not None and x <= n for x in (r["person_rank"], r.get("counterparty_rank")))

    return {
        "people_scored": len(people), "counterparties_scored": len(cps),
        "culprits_reachable_top10": sum(reachable(r, 10) for r in culprits),
        "culprits_reachable_top25": sum(reachable(r, 25) for r in culprits),
        "innocents_in_top10": sum(1 for r in innocents if r["person_rank"] and r["person_rank"] <= 10),
        "rows": culprits + innocents,
    }


def run_scorecard(dataset: str, run_id: str) -> dict:
    """Score a finished automated run's suggestions against what we know (after the fact, never during a run)."""
    known = json.loads((REPO_ROOT / "eval" / f"{dataset}_known.json").read_text())
    culprits = {k["person_id"]: k["name"] for k in known["culprits"]}
    innocents = {k["person_id"]: k["name"] for k in known["not_culprits"]}
    cases = query_dicts(dataset, """SELECT verdict, person_id, person_name, confidence FROM run_cases FINAL
        WHERE run_id = {r:String} AND job_id = (SELECT argMax(job_id, started_at) FROM run_jobs FINAL WHERE run_id = {r:String})""",
                        {"r": run_id})
    units = query_dicts(dataset, "SELECT uniqExact(transaction_id) AS n FROM run_requests WHERE run_id = {r:String}", {"r": run_id})[0]["n"]
    by = {"suggested": [], "review": [], "dismissed": []}
    for c in cases:
        tag = "CULPRIT" if c["person_id"] in culprits else "decoy" if c["person_id"] in innocents else "unknown"
        by[c["verdict"]].append(f"{c['person_name'] or '-'} [{tag}] {c['confidence']:.0%}")
    found = {c["person_id"] for c in cases if c["verdict"] == "suggested"} & set(culprits)
    flagged = {c["person_id"] for c in cases if c["verdict"] != "dismissed"} & set(culprits)
    return {"units": units, "known_culprits_suggested": len(found), "known_culprits_flagged": len(flagged),
            "decoys_suggested": len({c["person_id"] for c in cases if c["verdict"] == "suggested"} & set(innocents)),
            "missed": [n for p, n in culprits.items() if p not in flagged], **by}


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    d = args[0] if args else settings().dataset
    if "--run" in sys.argv:
        rid = sys.argv[sys.argv.index("--run") + 1]
        r = run_scorecard(d, rid)
        print(f"run {rid}: {r['units']} units | known culprits suggested {r['known_culprits_suggested']}, "
              f"flagged {r['known_culprits_flagged']} | decoys suggested {r['decoys_suggested']} | missed {r['missed']}")
        for k in ("suggested", "review", "dismissed"):
            print(f"  {k}: {r[k]}")
        return
    s = scorecard(d)
    print(f"known culprits reachable in top 10: {s['culprits_reachable_top10']}, top 25: {s['culprits_reachable_top25']}"
          f" | known innocents in top 10: {s['innocents_in_top10']}")
    for r in s["rows"]:
        via = f" | via {r['via_counterparty']} (counterparty #{r['counterparty_rank']})" if r.get("via_counterparty") else ""
        print(f"  {r['kind']:12} {r['name']:24} person #{r['person_rank']} score {r['score']}{via}")


if __name__ == "__main__":
    main()
