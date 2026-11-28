"""Lead board + case endpoints over the pipeline's tables (all free; no metered calls here)."""

from fastapi import APIRouter, HTTPException, Query

from .config import settings
from .db import query_dicts

router = APIRouter(prefix="/api")


def _ds(dataset: str | None) -> str:
    d = dataset or settings().dataset
    if d not in ("practice", "final"):
        raise HTTPException(400, "dataset must be practice or final")
    return d


@router.get("/leads")
def leads(kind: str = "person", dataset: str | None = None, limit: int = Query(50, ge=1, le=500)):
    d = _ds(dataset)
    if kind == "person":
        return query_dicts(d, """
            SELECT person_id AS id, name, title, department, round(score, 1) AS score, round(raw_score, 1) AS raw_score,
                   is_processor, rules, roles, flagged_entries, toBool(control_breach_only) AS control_breach_only
            FROM person_scores ORDER BY score DESC, name LIMIT {limit:UInt32}
        """, {"limit": limit})
    if kind == "counterparty":
        return query_dicts(d, """
            SELECT counterparty AS id, counterparty AS name, kind, round(score, 1) AS score, rules, flagged_entries
            FROM counterparty_scores ORDER BY score DESC, name LIMIT {limit:UInt32}
        """, {"limit": limit})
    raise HTTPException(400, "kind must be person or counterparty")


@router.get("/hypotheses")
def hypotheses(dataset: str | None = None, include_control: bool = False, limit: int = Query(50, ge=1, le=500)):
    """Scheme x target with the single best entry to request (at most 2 units per hypothesis).
    Control-breach-only hypotheses (no money link) are left out unless asked for."""
    return query_dicts(_ds(dataset), """
        SELECT acfe_branch, target_type, target_id, target_name, round(score, 1) AS score, rules, n_entries,
               best_entry, control_breach_only, rank_in_branch
        FROM hypotheses WHERE {inc:Bool} OR NOT control_breach_only
        ORDER BY control_breach_only, score DESC, target_id LIMIT {limit:UInt32}
    """, {"inc": include_control, "limit": limit})


@router.get("/rules")
def rules(dataset: str | None = None):
    return query_dicts(_ds(dataset), """
        SELECT c.rule AS rule, c.title AS title, c.weight AS weight, c.level AS level, c.acfe_branch AS acfe_branch,
               c.innocent AS innocent, countIf(s.rule != '') AS hits
        FROM rule_catalog c LEFT JOIN signals s ON s.rule = c.rule
        GROUP BY ALL ORDER BY c.rule
    """)


def _signals_for(d: str, where: str, params: dict) -> list[dict]:
    return query_dicts(d, f"""
        SELECT s.entry_number AS entry_number, s.rule AS rule, c.title AS title, c.weight AS weight,
               c.innocent AS innocent, s.detail AS detail, s.role AS role,
               es.score AS entry_score, es.posting_date AS date, es.source AS source, es.amount AS amount,
               es.memo AS memo, es.harmless_hint AS harmless_hint,
               uniqExact(s.entry_number) OVER (PARTITION BY s.rule) AS rule_hits
        FROM ({where}) s
        JOIN rule_catalog c ON c.rule = s.rule
        LEFT JOIN entry_scores es ON es.entry_number = s.entry_number
        ORDER BY c.weight DESC, s.rule, es.score DESC, s.entry_number
        LIMIT 25 BY s.rule
    """, params)  # every rule, up to 25 example entries each; rule_hits = true count


@router.get("/case/person/{person_id}")
def person_case(person_id: str, dataset: str | None = None):
    d = _ds(dataset)
    rows = query_dicts(d, "SELECT * FROM person_scores WHERE person_id = {p:String}", {"p": person_id})
    person = rows[0] if rows else None
    info = query_dicts(d, "SELECT * FROM people WHERE person_id = {p:String}", {"p": person_id})
    if not person and not info:
        raise HTTPException(404, "unknown person")
    signals = _signals_for(d, "SELECT entry_number, rule, detail, role FROM person_signals WHERE person_id = {p:String}",
                           {"p": person_id})
    picks = query_dicts(d, """
        SELECT pick, entry_number, round(entry_score, 1) AS entry_score, rules, source, harmless_hint
        FROM pbc_candidates WHERE lead_type = 'person' AND lead_id = {p:String} ORDER BY pick
    """, {"p": person_id})
    # People around the case: manager, and who else prepared/approved the same flagged entries.
    around = query_dicts(d, """
        SELECT r.person_id AS person_id, p.name AS name, p.title AS title, p.is_processor AS is_processor,
               groupUniqArray(r.role) AS roles, uniqExact(r.entry_number) AS shared_entries
        FROM people_roles r JOIN people p ON p.person_id = r.person_id
        WHERE r.entry_number IN (SELECT entry_number FROM person_signals WHERE person_id = {p:String})
          AND r.person_id != {p:String}
        GROUP BY ALL ORDER BY shared_entries DESC LIMIT 12
    """, {"p": person_id})
    return {"lead": person, "person": info[0] if info else None, "signals": signals, "picks": picks, "around": around}


@router.get("/case/counterparty/{name}")
def counterparty_case(name: str, dataset: str | None = None):
    d = _ds(dataset)
    rows = query_dicts(d, "SELECT * FROM counterparty_scores WHERE counterparty = {n:String}", {"n": name})
    if not rows:
        raise HTTPException(404, "unknown counterparty")
    signals = _signals_for(d, "SELECT entry_number, rule, detail, '' AS role FROM signals_scored WHERE cp = {n:String}",
                           {"n": name})
    picks = query_dicts(d, """
        SELECT pick, entry_number, round(entry_score, 1) AS entry_score, rules, source, harmless_hint
        FROM pbc_candidates WHERE lead_type = 'counterparty' AND lead_id = {n:String} ORDER BY pick
    """, {"n": name})
    around = query_dicts(d, """
        SELECT r.person_id AS person_id, p.name AS name, p.title AS title, p.is_processor AS is_processor,
               groupUniqArray(r.role) AS roles, uniqExact(r.entry_number) AS shared_entries
        FROM people_roles r JOIN people p ON p.person_id = r.person_id
        WHERE r.entry_number IN (SELECT entry_number FROM entry_counterparty WHERE counterparty = {n:String})
        GROUP BY ALL ORDER BY shared_entries DESC LIMIT 12
    """, {"n": name})
    return {"lead": rows[0], "signals": signals, "picks": picks, "around": around}


@router.post("/pipeline/run")
def run_pipeline(dataset: str | None = None):
    from .pipeline import run
    return run(_ds(dataset), quiet=True)
