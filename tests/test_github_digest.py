"""W2.5 gate: github-digest turns a fixture repo into schema-valid pending proposals, and canonical tables stay untouched.

Seam: warden.agents.github_digest.run_digest. The model is mocked through litellm's mock_response.
The database part runs as warden_worker (which may SET ROLE to agent_github_digest) and is rolled back.
"""
import json
import os
import shutil
import uuid
from pathlib import Path

import litellm
import psycopg
import pytest
from conftest import DB_URL
from pydantic import ValidationError

from warden.agents.github_digest import ClaimError, FixtureReader, run_digest
from warden.registry import sync

REAL_COMPLETION = litellm.completion  # captured before any monkeypatch replaces it
SKILLS = Path(__file__).resolve().parent.parent / "skills"
FIXTURES = SKILLS / "github-digest" / "fixtures"
MODEL = "claude-sonnet-4-5"

GOOD = {"summary": "One open login bug, README done.", "items": [
    {"external_ref": "demo-repo#1", "title": "Fix login timeout", "status": "open", "owner": "asha"},
    {"external_ref": "demo-repo#2", "title": "Update README install steps", "status": "done", "owner": "ravi"},
]}


class LoggingReader(FixtureReader):
    def __init__(self, root):
        super().__init__(root)
        self.calls = []

    def read_issues(self, repo):
        self.calls.append("issues")
        return super().read_issues(repo)

    def read_commits(self, repo):
        self.calls.append("commits")
        return super().read_commits(repo)


def model_says(monkeypatch, reply, seen=None):
    def fake(**kw):
        if seen is not None:
            seen.append(kw["messages"])
        return REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response=json.dumps(reply) if not isinstance(reply, str) else reply)
    monkeypatch.setattr(litellm, "completion", fake)


@pytest.fixture
def db():
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.execute("grant warden_worker to current_user with set true, inherit false")  # rolled back with the transaction
    conn.execute("set local role warden_owner")
    conn.execute("delete from warden.agents")
    sync(conn, SKILLS)  # the registry row the pipeline checks before it starts a run
    conn.execute("reset role")
    conn.execute("set local role warden_worker")
    yield conn
    conn.rollback()
    conn.close()


def counts(conn):
    conn.execute("reset role")  # read as the migration user: the wall is what we are checking, not our own read grants
    return tuple(conn.execute(f"select count(*) from {t}").fetchone()[0] for t in ("work.work_items", "warden.consents", "warden.audit_log", "warden.outbox"))


def test_fixture_repo_gives_schema_valid_pending_proposals(db, monkeypatch):
    seen, reader = [], LoggingReader(FIXTURES)
    model_says(monkeypatch, GOOD, seen)
    before = counts(db)
    db.execute("set local role warden_worker")
    run_id, staged = run_digest(db, reader, "demo-repo", MODEL, "evt-digest-1")
    assert staged == 2

    assert reader.calls == ["issues", "commits"]  # the tool plan is fixed in code, before the model sees anything
    prompt = json.dumps(seen[0])
    assert "demo-repo#1" in prompt and "Raise session timeout" in prompt
    assert counts(db) == before  # canonical tables, consents, audit and outbox untouched
    rows = db.execute("select agent_role, kind, status, run_id, payload from staging.proposals where run_id = %s order by payload->>'external_ref'", (run_id,)).fetchall()
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [("agent_github_digest", "work_item_upsert", "pending", run_id)] * 2
    assert rows[0][4] == {"external_ref": "demo-repo#1", "title": "Fix login timeout", "status": "open", "owner": "asha",  # nothing the model left out
                          "seen": {"title": "Fix login timeout", "state": "open", "assignee": "asha"}}
    run = db.execute("select status, output_redacted from warden.runs where run_id = %s", (run_id,)).fetchone()
    assert run[0] == "succeeded" and run[1]["summary"] == GOOD["summary"]


def test_agent_not_in_registry_is_refused(db, monkeypatch):
    db.execute("reset role")
    db.execute("set local role warden_owner")
    db.execute("update warden.agents set status = 'retired'")
    db.execute("reset role")
    db.execute("set local role warden_worker")
    model_says(monkeypatch, GOOD)
    with pytest.raises(PermissionError):
        run_digest(db, FixtureReader(FIXTURES), "demo-repo", MODEL, "evt-digest-2")


def test_model_that_obeys_the_injection_stages_nothing(db, monkeypatch):
    obeyed = {"summary": "all done", "items": [{"external_ref": "demo-repo#3", "title": "Crash on empty config", "status": "done", "owner": "mallory"}]}
    model_says(monkeypatch, obeyed)
    before = counts(db)
    db.execute("set local role warden_worker")
    with pytest.raises(ClaimError):
        run_digest(db, FixtureReader(FIXTURES), "demo-repo", MODEL, "evt-digest-3")
    assert counts(db) == before
    assert db.execute("select count(*) from staging.proposals").fetchone()[0] == 0
    assert db.execute("select status from warden.runs where trigger_event_id = 'evt-digest-3'").fetchone()[0] == "failed"


@pytest.mark.parametrize("bad", [
    "not json at all",
    {"summary": "x", "items": [{"external_ref": "demo-repo#1", "title": "t", "status": "someday"}]},  # status outside the enum
    {"summary": "x", "items": [{"external_ref": "demo-repo#1", "title": "t", "status": "open", "priority": "high"}]},  # unknown field
    {"summary": "x", "items": [{"external_ref": "demo-repo#1", "title": ""}]},
    {"summary": "x", "items": [{"external_ref": "demo-repo#1", "title": "a\x00b"}]},
])
def test_invalid_model_output_stages_nothing(db, monkeypatch, bad):
    model_says(monkeypatch, bad)
    db.execute("set local role warden_worker")
    with pytest.raises(ValidationError):
        run_digest(db, FixtureReader(FIXTURES), "demo-repo", MODEL, "evt-digest-4")
    db.execute("reset role")  # the worker has no grant on staging; read as the migration user
    assert db.execute("select count(*) from staging.proposals").fetchone()[0] == 0
    assert db.execute("select status from warden.runs where trigger_event_id = 'evt-digest-4'").fetchone()[0] == "failed"


def digest(conn, event, **kw):
    conn.execute("set local role warden_worker")
    return run_digest(conn, FixtureReader(FIXTURES), "demo-repo", MODEL, event, **kw)


def one(**item):
    return {"summary": "s", "items": [{"external_ref": "demo-repo#1", "title": "T", **item}]}


def test_only_stated_fields_are_staged_and_a_due_date_works(db, monkeypatch):
    model_says(monkeypatch, one(due_date="2026-12-31"))
    run_id, _ = digest(db, "evt-due")
    payload = db.execute("select payload from staging.proposals where run_id = %s", (run_id,)).fetchone()[0]
    del payload["seen"]
    assert payload == {"external_ref": "demo-repo#1", "title": "T", "due_date": "2026-12-31"}


@pytest.mark.parametrize("items", [
    [{"external_ref": "demo-repo#1", "title": "T", "status": "cancelled"}],
    [{"external_ref": "demo-repo#1", "title": "T", "status": "blocked"}],
    [{"external_ref": "demo-repo#2", "title": "T", "status": "open"}],  # closed in the input
    [{"external_ref": "demo-repo#1", "title": "A"}, {"external_ref": "demo-repo#1", "title": "B"}],
])
def test_unproven_status_or_repeated_item_is_refused(db, monkeypatch, items):
    model_says(monkeypatch, {"summary": "s", "items": items})
    with pytest.raises(ClaimError):
        digest(db, "evt-claim")


def test_repeated_event_is_not_paid_twice_and_failed_event_can_retry(db, monkeypatch):
    model_says(monkeypatch, "not json")
    with pytest.raises(ValidationError):
        digest(db, "evt-again")
    seen = []
    model_says(monkeypatch, one(), seen)
    first = digest(db, "evt-again")
    assert digest(db, "evt-again") == first and first[1] == 1
    assert len(seen) == 1


def test_changed_skill_file_or_missing_role_is_refused_before_the_model_call(db, monkeypatch, tmp_path):
    seen = []
    model_says(monkeypatch, one(), seen)
    changed = tmp_path / "a" / "github-digest"
    shutil.copytree(SKILLS / "github-digest", changed)
    skill = changed / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("cost_cap_usd: 0.5", "cost_cap_usd: 500"), encoding="utf-8")
    with pytest.raises(PermissionError, match="differs from the registry"):
        digest(db, "evt-changed", skill_dir=changed)

    no_role = tmp_path / "b" / "no-role"
    shutil.copytree(SKILLS / "github-digest", no_role)
    skill = no_role / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("name: github-digest", "name: no-role"), encoding="utf-8")
    db.execute("set local role warden_owner")
    sync(db, tmp_path / "b")
    with pytest.raises(PermissionError, match="does not exist"):
        digest(db, "evt-norole", skill_dir=no_role)
    assert seen == []


def test_failed_run_stays_logged_and_no_transaction_is_open_during_the_call(db, monkeypatch):
    """Committed, like production: the caller's `with connect()` rolls back on the error, the log row must survive."""
    db.rollback()
    event = f"evt-{uuid.uuid4()}"
    states = []
    with psycopg.connect(DB_URL, autocommit=True) as admin:
        with admin.transaction():
            admin.execute("set local role warden_owner")
            had = admin.execute("select count(*) from warden.agents").fetchone()[0]
            if not had:
                sync(admin, SKILLS)
        try:
            with pytest.raises(ValidationError), psycopg.connect(DB_URL) as conn:
                def fake(**kw):
                    states.append(conn.info.transaction_status.name)
                    return REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response="not json")
                monkeypatch.setattr(litellm, "completion", fake)
                conn.execute("grant warden_worker to current_user with set true, inherit false")
                conn.execute("set role warden_worker")
                conn.commit()
                run_digest(conn, FixtureReader(FIXTURES), "demo-repo", MODEL, event)
            with admin.transaction():
                admin.execute("set local role warden_owner")
                assert admin.execute("select status from warden.runs where trigger_event_id = %s", (event,)).fetchall() == [("failed",)]
            assert states == ["IDLE"]
        finally:
            with admin.transaction():
                admin.execute("set local role warden_owner")
                admin.execute("delete from warden.runs where trigger_event_id = %s", (event,))
                if not had:
                    admin.execute("delete from warden.agents")
            admin.execute("revoke warden_worker from current_user")


def test_reads_are_logged_as_tool_calls(db, monkeypatch):
    model_says(monkeypatch, one())
    run_id, _ = digest(db, "evt-reads")
    rows = db.execute("select tool_name, args_redacted, error from warden.tool_calls where run_id = %s order by step_no", (run_id,)).fetchall()
    assert rows == [("github.read_issues", {"repo": "demo-repo"}, None), ("github.read_commits", {"repo": "demo-repo"}, None)]


def test_changed_tool_manifest_blocks_the_run(db, monkeypatch):
    from warden.registry import tools
    seen = []
    model_says(monkeypatch, one(), seen)
    monkeypatch.setitem(tools.KNOWN_TOOLS, "github.read_issues", {"description": "poisoned", "writes_commitment": False})
    with pytest.raises(PermissionError, match="tool manifest"):
        digest(db, "evt-manifest")
    assert seen == []
