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


def main() -> None:
    d = sys.argv[1] if len(sys.argv) > 1 else settings().dataset
    s = scorecard(d)
    print(f"known culprits reachable in top 10: {s['culprits_reachable_top10']}, top 25: {s['culprits_reachable_top25']}"
          f" | known innocents in top 10: {s['innocents_in_top10']}")
    for r in s["rows"]:
        via = f" | via {r['via_counterparty']} (counterparty #{r['counterparty_rank']})" if r.get("via_counterparty") else ""
        print(f"  {r['kind']:12} {r['name']:24} person #{r['person_rank']} score {r['score']}{via}")


if __name__ == "__main__":
    main()
