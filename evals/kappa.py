"""Judge against human labels (D40). python -m evals.kappa --judge-model M [--agent github-digest]

Exit 0 when kappa was printed, 3 when there is nothing to compare.
"""
import argparse
import csv
import json
import sys
from pathlib import Path

from evals.judge import CACHE_DIR, EVALS, RUBRICS_DIR, rubric_hash
from evals.record import AGENTS

LABELS = EVALS / "labels" / "human_labels.csv"
COLUMNS = ["output_id", "label", "labeller", "labelled_at"]
MIN_N, MIN_KAPPA = 100, 0.6


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """None when undefined: no items, or chance agreement is 1 (both raters used one and the same label)."""
    n = len(a)
    if n != len(b):
        raise ValueError("the two label lists differ in length")
    if n == 0:
        return None
    observed = sum(x == y for x, y in zip(a, b)) / n
    expected = sum((a.count(c) / n) * (b.count(c) / n) for c in set(a) | set(b))
    return None if expected >= 1 - 1e-12 else (observed - expected) / (1 - expected)


def position_flip_rate(compare, pairs: list[tuple]) -> float:
    """compare(x, y) returns "first" or "second". A flip is a pair whose winner changes when the two swap places."""
    if not pairs:
        raise ValueError("no pairs to compare")
    return sum(compare(x, y) == compare(y, x) for x, y in pairs) / len(pairs)


def may_gate(kappa: float | None, n: int) -> bool:
    return n >= MIN_N and kappa is not None and kappa >= MIN_KAPPA


def read_labels(path: Path = LABELS) -> dict[str, str]:
    """output_id to label. The last row wins, so a relabel replaces and a repeat does not inflate n."""
    if not Path(path).is_file():
        return {}
    with open(path, encoding="utf-8", newline="") as f:
        return {r["output_id"]: r["label"] for r in csv.DictReader(f)}


def read_verdicts(model: str, rubric: str, cache_dir: Path = CACHE_DIR) -> dict[str, str]:
    out = {}
    for path in Path(cache_dir).glob("*.json"):
        v = json.loads(path.read_text(encoding="utf-8"))
        if v["judge_model"] == model and v["rubric_hash"] == rubric_hash(rubric) and v["output_id"]:
            out[v["output_id"]] = v["verdict"]["verdict"]
    return out


def main(argv=None, labels_path: Path = LABELS, cache_dir: Path = CACHE_DIR, rubrics_dir: Path = RUBRICS_DIR) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.kappa")
    p.add_argument("--agent", default=AGENTS[0], choices=AGENTS)
    p.add_argument("--judge-model")
    a = p.parse_args(argv)
    labels = {k: v for k, v in read_labels(labels_path).items() if k.startswith(f"{a.agent}/") and v in ("pass", "fail")}
    if not labels:
        print("no human labels yet: run python -m evals.label. The judge stays advisory (D40).")
        return 3
    if not a.judge_model:
        p.error("--judge-model is required")
    verdicts = read_verdicts(a.judge_model, (Path(rubrics_dir) / f"{a.agent}.md").read_text(encoding="utf-8"), cache_dir)
    ids = sorted(labels.keys() & verdicts.keys())
    if not ids:
        print(f"no verdicts for the {len(labels)} labelled outputs: run python -m evals.judge")
        return 3
    k = cohen_kappa([labels[i] for i in ids], [verdicts[i] for i in ids])
    shown = "undefined" if k is None else f"{k:.3f}"
    print(f"kappa={shown} n={len(ids)} ({len(labels) - len(ids)} labelled outputs have no verdict)")
    print("judge may gate a merge" if may_gate(k, len(ids))
          else f"judge is advisory: it needs n >= {MIN_N} and kappa >= {MIN_KAPPA} (D40)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
