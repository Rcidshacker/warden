"""Label recorded replies by hand (D40). python -m evals.label --agent github-digest --labeller NAME

Only a person may label. The judge's verdict and the expected answer are never shown.
"""
import argparse
import csv
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from evals.judge import recorded_outputs
from evals.kappa import COLUMNS, LABELS, read_labels
from evals.record import AGENTS

_ANSWERS = {"p": "pass", "f": "fail", "s": "skip"}


def _shown(value) -> str:
    """Readable non-English text, with control characters escaped so a reply cannot send codes to the terminal."""
    text = json.dumps(value, indent=2, ensure_ascii=False)  # escapes below \x20 but not DEL or C1
    return re.sub("[\x7f-\x9f]", lambda m: f"\\u{ord(m[0]):04x}", text)


def label(outputs, path: Path, labeller: str, ask=input) -> int:
    """Show each output that has no pass or fail yet and append the answer. q stops. Returns the rows written."""
    done = {k for k, v in read_labels(path).items() if v in ("pass", "fail")}
    written = 0
    for oid, case, reply in outputs:
        if oid in done:
            continue
        source = {"repo": case.repo, "issues": case.issues, "commits": case.commits}
        print(f"\n=== {oid}\nINPUT:\n{_shown(source)}\nREPLY:\n{_shown(reply)}")
        answer = ""
        while answer not in (*_ANSWERS, "q"):
            try:
                answer = ask("[p]ass, [f]ail, [s]kip, [q]uit: ").strip().lower()
            except EOFError:
                answer = "q"
        if answer == "q":
            break
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.is_file() or path.stat().st_size == 0
        with open(path, "a", encoding="utf-8", newline="") as f:  # one row at a time, so quitting loses nothing
            w = csv.writer(f)
            if new:
                w.writerow(COLUMNS)
            w.writerow([oid, _ANSWERS[answer], labeller, datetime.now(UTC).isoformat(timespec="seconds")])
        written += 1
    return written


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.label")
    p.add_argument("--agent", default=AGENTS[0], choices=AGENTS)
    p.add_argument("--labeller", required=True)
    a = p.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")  # a cp1252 console must not crash on a title
    if not sys.stdin.isatty():
        print("labels must be typed by a person at a terminal", file=sys.stderr)
        return 2
    print(f"{label(recorded_outputs(a.agent), LABELS, a.labeller)} rows written to {LABELS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
