"""One digest from GitHub and back, through every real module and role: read, model, stage, notify, approve, apply, send, ledger.

Only the model and the GitHub API are simulated. One transaction, rolled back.
"""
import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import litellm
import psycopg
import pytest
from conftest import DB_URL

from warden import ledger, processes
from warden.agents.github_digest import run_digest
from warden.gate import approve, reject
from warden.github import GitHubReader, GitHubSender
from warden.notify import notify_everyone
from warden.registry import sync

REAL_COMPLETION = litellm.completion
SKILLS = Path(__file__).resolve().parent.parent / "skills"
REPOS = {"chain": "example-org/chain"}


class FakeGitHub:
    def __init__(self):
        self.writes = []
        self.issues = {n: {"number": n, "title": title, "state": state, "state_reason": None, "body": "",
                           "assignees": [{"login": "asha"}], "milestone": None}
                       for n, title, state in ((1, "Login times out", "open"), (2, "Old export", "closed"))}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.url.host == "api.github.com" and path.startswith("/repos/example-org/chain/")
        if path.endswith("/commits"):
            return httpx.Response(200, json=[])
        if path.endswith("/issues"):
            return httpx.Response(200, json=list(self.issues.values()))
        issue = self.issues[int(re.fullmatch(r".*/issues/(\d+)", path)[1])]
        if request.method == "PATCH":
            change = json.loads(request.content)
            self.writes.append(issue["number"])
            if "assignees" in change:
                change["assignees"] = [{"login": a} for a in change["assignees"]]
            issue.update(change)
        return httpx.Response(200, json=issue)


@pytest.fixture
def db():
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.execute("grant warden_worker, warden_applier, warden_approver, warden_reader to current_user with set true, inherit false")
    yield conn
    conn.rollback()
    conn.close()


def test_digest_to_github_and_back(db, monkeypatch, capsys):
    def role(name):
        db.execute("reset role")
        db.execute(f"set local role {name}")

    api = FakeGitHub()
    client = httpx.Client(transport=httpx.MockTransport(api))
    reply = {"summary": "One issue is open and one is closed.", "items": [
        {"external_ref": "chain#1", "title": "Login times out after 30 s", "status": "open", "owner": "asha"},
        {"external_ref": "chain#2", "title": "Old export", "status": "done", "owner": "asha"}]}
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(
        model=kw["model"], messages=kw["messages"], mock_response=json.dumps(reply)))

    role("warden_owner")
    db.execute("delete from warden.agents")
    sync(db, SKILLS)
    db.execute("insert into warden.people (name, iana_timezone) values (%s, 'Asia/Kolkata')", (f"chain-{uuid.uuid4()}",))
    # five timed human runs from before the agent ran (made-up numbers)
    for minutes in (20, 25, 30, 35, 40):
        db.execute("insert into warden.task_baselines (task_type, minutes, timed_by, at) values ('chain-digest', %s, 'test', %s)",
                   (minutes, datetime.now(UTC) - timedelta(days=1)))

    role("warden_worker")
    run_id, staged = run_digest(db, GitHubReader(lambda: "t", REPOS, client), "chain", "claude-sonnet-4-5", f"chain-{uuid.uuid4()}")
    assert staged == 2
    role("warden_worker")  # run_digest leaves the role of its last step; real steps each open their own connection
    assert notify_everyone(db, "github-digest", "action_needed", "2 proposals wait", f"run:{run_id}")
    assert db.execute("select count(*) from warden.decided_runs() where run_id = %s", (run_id,)).fetchone()[0] == 0

    db.execute("reset role")
    ids = dict(db.execute("select payload ->> 'external_ref', proposal_id from staging.proposals where run_id = %s", (run_id,)).fetchall())
    sender, retry_at = GitHubSender(lambda: "t", REPOS, client), {}
    role("warden_applier")
    processes.apply_pass(db, sender, retry_at)
    assert api.writes == []  # nothing leaves before a person approves

    role("warden_approver")
    approve(db, ids["chain#1"])
    reject(db, ids["chain#2"])
    role("warden_applier")
    for _ in range(2):
        processes.apply_pass(db, sender, retry_at)
    assert api.writes == [1]  # the approved issue once, the rejected one never
    assert api.issues[1]["title"] == "Login times out after 30 s"

    role("warden_worker")
    assert db.execute("select decision from warden.decided_runs() where run_id = %s", (run_id,)).fetchone()[0] == "approved"
    role("warden_reader")
    assert db.execute("select status, current_item ->> 'owner' from warden.mcp_proposal_diffs where proposal_id = %s",
                      (ids["chain#1"],)).fetchone() == ("applied", "asha")
    role("warden_approver")
    assert ledger.record(db, run_id, "chain-digest", 4, 1) == 0
    ledger.report(db)
    assert '"chain-digest": 1 runs, 1 accepted, net minutes saved 20.00 to 30.00' in capsys.readouterr().out
