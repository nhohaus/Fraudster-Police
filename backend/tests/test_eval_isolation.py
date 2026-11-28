"""Known practice answers (eval/) must never leak into runtime code: only evaluate.py may read them."""

from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "fraudster"


def test_only_evaluate_reads_eval_folder():
    offenders = []
    for f in list(SRC.rglob("*.py")) + list(SRC.rglob("*.sql")):
        if f.name == "evaluate.py":
            continue
        text = f.read_text()
        if "_known.json" in text or '"eval"' in text or "'eval'" in text or "eval/" in text:
            offenders.append(f.name)
    assert not offenders, f"runtime code must not read eval/: {offenders}"
