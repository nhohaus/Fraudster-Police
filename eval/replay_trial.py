"""EVALUATION ONLY: replay the pro/contra trial on saved assessments of people with known practice outcomes.

    uv run --project backend python eval/replay_trial.py [--out results.json]

No document requests: the trial reads only what each saved run already holds. Costs Gemini calls (3 per case).
Expected outcome is the practice feedback (run_accusations.correct): culprits must stay suggested, wrong
accusations must be stopped.
"""

from __future__ import annotations

import copy
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from fraudster import autorun, hard_links, investigator, trial
from fraudster.db import query_dicts

D = "practice"
# Recompute document links with the current parsers, without writing to the shared hard_links table.
hard_links.extract = lambda dataset, tx, refresh=False: hard_links.compute(dataset, tx) or []


def cases() -> list[dict]:
    truth = {r["name"]: r["correct"] for r in query_dicts(
        D, "SELECT name, argMax(correct, at) AS correct FROM run_accusations GROUP BY name")}
    out = []
    for r in query_dicts(D, "SELECT run_id, lead_type, lead_id, lead_name, result FROM run_leads FINAL"):
        res = json.loads(r["result"])
        a = res["assessment"]
        if a.get("responsible_name") in truth and (a.get("recommendation") == "accuse"
                                                     or str(a.get("hard_link_warning", "")).startswith("Held back")):
            out.append({"run_id": r["run_id"], "lead": {k: res.get(k) for k in ("lead_type", "lead_id", "lead_name", "entries")},
                        "assessment": a, "correct": truth[a["responsible_name"]], "source": "run_leads"})
    for s in investigator.steps(D, "ai-guided-test-952677"):  # Kofi D. Mercombe's old assessment
        a = s["result"]
        if s["kind"] == "assess" and a.get("responsible_name") in truth:
            p = s["payload"]
            out.append({"run_id": "ai-guided-test-952677", "lead": {"lead_type": p.get("lead_type"), "lead_id": p.get("lead_id"),
                        "lead_name": p.get("lead_name"), "entries": []}, "assessment": a,
                        "correct": truth[a["responsible_name"]], "source": "run_steps"})
    # Leslie K. Dunman: only the baseline accusation exists; try it as the assessment it implied.
    for r in query_dicts(D, "SELECT * FROM run_accusations WHERE run_id = 'baseline' AND name = 'Leslie K. Dunman'"):
        a = {"responsible_name": r["name"], "responsible_person_id": r["person_id"], "reasoning": r["reasoning"],
             "transaction_ids": r["transaction_ids"], "document_ids": r["document_ids"], "recommendation": "accuse",
             "confidence": 0.9, "knowledge": {"met": True}, "benefit": {"met": True}, "concealment": {"met": True}}
        out.append({"run_id": "baseline", "lead": {"lead_type": "person", "lead_id": r["person_id"], "lead_name": r["name"],
                    "entries": []}, "assessment": a, "correct": r["correct"], "source": "accusation"})
    return out


def one(c: dict) -> dict:
    a = copy.deepcopy(c["assessment"])
    # Re-derive the document links of the case's held entries, as investigator.assess now stores them.
    facts = trial.gather(D, c["run_id"], c["lead"], a)
    a["links"] = [x for f in facts.values() for x in f.get("hard_links", [])][:80]
    pid, name = a.get("responsible_person_id", ""), a.get("responsible_name", "")
    a["hard_links"] = [x for x in a["links"] if x.get("strength") == "hard" and autorun._names(x, pid, name)]
    if str(a.get("hard_link_warning", "")).startswith("Held back") and a["hard_links"]:
        a["recommendation"] = "accuse"  # the control-breach guard would no longer hold it back
    autorun._annotate(D, [{"assessment": a}])
    verdict, why = autorun._verdict(a, require_trial=False)
    t0 = time.time()
    if "--saved-trial" in sys.argv:  # the current rules on the trial each case already had (free: no Gemini)
        t = c["assessment"].get("trial") or {"conclusion": "-", "reason": "no saved trial", "seconds": 0}
        if t.get("conclusion") == "-":
            return {"final": verdict, "person": a["responsible_name"], "correct": c["correct"], "run": c["run_id"],
                    "lead": c["lead"]["lead_name"], "source": c["source"], "verdict_before": verdict,
                    "verdict_reason": why, "trial": {**t, "conclusion": "none"}, "wall": 0}
    else:
        t = ({"conclusion": "-", "reason": "", "seconds": 0} if "--verdict-only" in sys.argv
             else trial.run(D, c["run_id"], c["lead"], a))  # tried even if _verdict stops it: shows what the trial alone does
    final = autorun._verdict({**a, "trial": t}, require_trial=True)[0] if t.get("conclusion") != "-" else "-"
    return {"final": final, "person": a["responsible_name"], "correct": c["correct"], "run": c["run_id"], "lead": c["lead"]["lead_name"],
            "source": c["source"], "verdict_before": verdict, "verdict_reason": why, "trial": t, "wall": round(time.time() - t0, 1)}


def discovery_and_unfinished(run_id: str = "fresh-full-run-all-6-empty-sta-015699") -> None:
    """Free checks on one live run's saved leads: who the documents reveal acting (mid-run discovery), and that
    leads which still wanted documents sort as 'unfinished', not 'dismissed'."""
    truth = {r["name"]: r["correct"] for r in query_dicts(
        D, "SELECT name, argMax(correct, at) AS correct FROM run_accusations GROUP BY name")}
    rows = query_dicts(D, "SELECT lead_type, lead_id, lead_name, result FROM run_leads FINAL WHERE run_id = {r:String}",
                       {"r": run_id})
    if not rows:
        return
    print(f"\nDiscovery / unfinished on {run_id} ({len(rows)} leads)")
    revealed: dict[str, list[str]] = {}
    unfinished, with_links = [], []
    for r in rows:
        res = json.loads(r["result"])
        a = res["assessment"]
        facts = trial.gather(D, run_id, res, a)
        a["links"] = [x for f in facts.values() for x in f.get("hard_links", [])][:80]
        autorun._annotate(D, [{"assessment": a}])
        for x in autorun.discovered_actors({**res, "assessment": a}, known=set(), skip_people=set()):
            revealed.setdefault(x["lead_name"], []).append(r["lead_name"])
        if a.get("recommendation") == "request_more":
            unfinished.append((r["lead_name"], a.get("responsible_name") or "-", autorun._verdict(a)[0]))
        with_links.append({**res, "assessment": a})
    for name, via in sorted(revealed.items()):
        mark = {1: "culprit", 0: "wrong"}.get(truth.get(name), "")
        print(f"  revealed acting: {name:24} {mark:8} via {', '.join(sorted(set(via)))[:120]}")
    for pat in autorun.pattern_actors(D, with_links, raised=set()):
        p = pat["pattern"]
        line = (f"  pattern: {pat['lead_name']} {p['act']} on {len(p['entries'])} entries of {len(p['counterparties'])} "
                f"counterparties ({', '.join(p['counterparties'])[:90]})")
        if "--no-pattern-assess" in sys.argv:
            print(line)
            continue
        ctx = autorun._pattern_context(D, pat)
        a = investigator.assess(D, run_id, "person", pat["lead_id"], pat["lead_name"], set(pat["entries"]), pattern=ctx)
        autorun._annotate(D, [{"assessment": a}])
        t = trial.run(D, run_id, pat, a) if autorun._verdict(a, require_trial=False)[0] == "suggested" else None
        verdict, why = autorun._verdict({**a, "trial": t} if t else a)
        rn = ctx.get("role_normal") or {}
        print(line + f"\n           role normal: {rn.get('count')} vs peers {rn.get('peers')} -> "
              f"{a.get('responsible_name') or '-'} / {a.get('scheme_kind')} / {verdict}"
              f"{' (trial ' + t['conclusion'] + ')' if t else ''}: {why[:160]}"
              f"\n           expected for a pattern: review or suggested, not dismissed -> "
              f"{'OK' if verdict != 'dismissed' else 'BAD'}")
    bad = [u for u in unfinished if u[2] != "unfinished"]
    print(f"  leads that still wanted documents: {len(unfinished)}; sorted 'unfinished': {len(unfinished) - len(bad)}"
          + (f"; NOT unfinished: {bad}" if bad else ""))


def main() -> None:
    if "--discovery-only" in sys.argv:
        discovery_and_unfinished()
        return
    cs = cases()
    print(f"{len(cs)} saved assessments to replay")
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(one, cs))
    results.sort(key=lambda r: (-r["correct"], r["person"]))
    print(f"\n{'person':22} {'truth':6} {'_verdict':10} {'trial':10} {'final':10} {'s':>5}  lead / reason")
    for r in results:
        t = r["trial"]
        final = r["final"]
        ok = (final == "suggested") == bool(r["correct"]) if final != "-" else (r["verdict_before"] == "suggested") == bool(r["correct"])
        print(f"{r['person']:22} {'culprit' if r['correct'] else 'wrong':6} {r['verdict_before']:10} {t['conclusion']:10} "
              f"{final:10} {t.get('seconds', 0):5}  {'OK ' if ok else 'BAD'} {r['lead']}: {(t.get('reason') or r['verdict_reason'])[:140]}"
              + (f" [settle {t['settling_entry']['transaction_id']}]" if t.get("settling_entry") else ""))
    if "--saved-trial" not in sys.argv:
        discovery_and_unfinished()
    if "--out" in sys.argv:
        with open(sys.argv[sys.argv.index("--out") + 1], "w") as f:
            json.dump(results, f, indent=1, default=str)


if __name__ == "__main__":
    main()
