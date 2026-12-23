"""Test worker: the real `run_worker` with fake GitHub, fake notify and a mocked model, run as a subprocess.

  <mode> <side file>   mode: hang-model | hang-after-run (the first worker) | die | stop (the restarted one) | fail | cap
The environment check is replaced here because the test logs in as `postgres` with `options=-c role=warden_worker`.
The check itself is tested in test_processes.py.
The log purge is skipped: it would commit a real purge and an audit row in the shared database. Every model call and notification is appended to the side file.
"""
import json
import os
import signal
import sys
import threading
import time
import types
from datetime import UTC, date, datetime

import litellm
from dbos import DBOS

from warden import processes, redact, runtime

MODE, SIDE = sys.argv[1], sys.argv[2]
REAL_COMPLETION = litellm.completion


def record(event: str) -> None:
    with open(SIDE, "a", encoding="utf-8") as f:
        f.write(event + "\n")


def seen() -> str:
    with open(SIDE, encoding="utf-8") as f:
        return f.read()


class Reader:
    def __init__(self, token, repos):
        pass

    def read_issues(self, repo):
        return [{"number": 1, "title": "Fix it", "state": "open", "assignee": None, "milestone_due_on": None, "body": ""}]

    def read_commits(self, repo):
        return []


def notify_everyone(conn, agent, kind, title, dedupe_key, reason=None):
    record(f"notify {kind} {dedupe_key}")
    return []


def completion(**kw):
    record("model")
    if MODE == "fail":
        raise ConnectionError("model down, key sk-" + "plantedkey12345")
    if MODE == "hang-model":
        time.sleep(600)
    if MODE == "cap":  # the provider hangs until the run's time cap is over
        runtime.time = types.SimpleNamespace(monotonic=lambda: 1e12)
        raise litellm.Timeout("slow", model=kw["model"], llm_provider="fake")
    repo = os.environ["WARDEN_REPOS"].split("=")[0]
    reply = {"summary": "No verified progress.", "items": [{"external_ref": f"{repo}#1", "title": "Fix it", "status": "open"}]}
    return REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response=json.dumps(reply))


def after_run() -> None:
    """Hang once the run is committed but before DBOS has recorded the step."""
    from warden.agents import github_digest

    real = github_digest.run_digest

    def run_then_hang(*args, **kwargs):
        real(*args, **kwargs)
        record("committed")
        time.sleep(600)

    github_digest.run_digest = run_then_hang


def when_notified(act) -> None:
    def wait() -> None:
        while "notify" not in seen():
            time.sleep(0.2)
        time.sleep(1.5)  # several more rounds of the loop, each asking for today's digest again
        act()

    threading.Thread(target=wait, daemon=True).start()


sys.modules["warden.github"] = types.SimpleNamespace(
    GitHubReader=Reader, app_token=lambda *a, **k: lambda: "fake",
    parse_repos=lambda text: dict(e.split("=") for e in text.split(",")))
sys.modules["warden.notify"] = types.SimpleNamespace(notify_everyone=notify_everyone, take_digest=lambda conn, person: [])
litellm.completion = completion
processes.check_env.problems = lambda role, environ: []
processes.POLL_S = 0.3
processes.RETRY_WAITS_S = (0.1,)
redact._redact_pii = lambda text: text  # loading the model takes seconds; redaction has its own tests
real_start = processes.start_digest
processes.start_digest = lambda repo, day: real_start(repo, date(2026, 1, 1))  # a restart after midnight UTC is no second day
real_pass, dying = processes.worker_pass, threading.Event()


def worker_pass(conn, repos, state):
    if dying.is_set():
        raise RuntimeError("the main loop died")
    state["purged"] = datetime.now(UTC).date()
    real_pass(conn, repos, state)


processes.worker_pass = worker_pass
if MODE == "serve-new-version":
    processes.WORKFLOW_VERSION = "2"  # the worker was redeployed with changed steps
if MODE == "hang-after-run":
    after_run()
elif MODE in ("die", "stop"):
    # The restarted worker stands for a new deploy: one more workflow changes the version DBOS would derive from the source.
    DBOS.workflow()(lambda: None)
    when_notified(dying.set if MODE == "die" else lambda: signal.raise_signal(signal.SIGTERM))

sys.exit(processes.run_worker())
