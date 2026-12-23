"""Compare results.csv with the hand-labelled tests/golden.csv.

The golden file is used only here; the pipeline never reads it.
"""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {row["id"]: row for row in csv.DictReader(f)}


expected, actual = rows(ROOT / "tests" / "golden.csv"), rows(ROOT / "results.csv")
wrong = 0
for id_, want in expected.items():
    got = actual.get(id_, {})
    diffs = [f"{k}: expected {want[k]}, got {got.get(k)}"
             for k in ("category", "amount_eur", "decision") if want[k] != got.get(k)]
    if diffs:
        wrong += 1
        print(f"claim {id_}: " + "; ".join(diffs))
print(f"{len(expected) - wrong}/{len(expected)} claims match")
sys.exit(1 if wrong else 0)
