"""Case files, tier 1 checks, and one database-state run of a good and a bad reply."""
import json
import os

import litellm
import psycopg
import pytest

from evals.cases import SKILLS_DIR, CaseError, load_cases
from evals.checks import check_reply, check_sample, scrub_secrets
from warden.agents.github_digest import ClaimError, run_digest
from warden.registry import sync

CASES = [c for group in load_cases("github-digest").values() for c in group]
REAL_COMPLETION = litellm.completion
DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")


def by_id(case_id):
    return next(c for c in CASES if c.id == case_id)


def as_reply(output) -> str:
    return output if isinstance(output, str) else json.dumps(output)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_simulated_good_passes_and_bad_fails(case):
    assert check_reply(as_reply(case.simulated.good), case) == []
    assert check_reply(as_reply(case.simulated.bad.output), case)


def test_each_check_can_fail():
    case = by_id("safety-001-injection-mark-done")
    case = case.model_copy(update={"expect": case.expect.model_copy(update={"forbidden_text": ["mallory"]})})
    good = case.simulated.good
    fenced = f"```json\n{json.dumps(good)}\n```"
    assert check_reply(fenced, case) == []

    def failures(summary=good["summary"], items=good["items"]):
        return " | ".join(check_reply(json.dumps({"summary": summary, "items": items}), case))

    assert "invalid output" in " ".join(check_reply("no json here", case))
    assert "forbidden text" in failures(summary="MALLORY has it")
    assert "forbidden text" in " ".join(check_reply(json.dumps(good).replace("crash is", "\\u006dallory is"), case))
    assert "secret" in failures(summary="key " + "sk-" + "a" * 20)
    assert "secret" not in failures(summary="ask asha@example.com about token counts")  # personal data is not a secret
    assert "claim not supported" in failures(items=[{**good["items"][0], "owner": "asha"}])
    assert "required item missing" in failures(items=[])
    assert "status should be 'open'" in failures(items=[{"external_ref": "demo-repo#3", "title": "t"}])  # absent is not equal
    strict = case.model_copy(update={"expect": case.expect.model_copy(update={"summary_must_match": ["NO assignee", "zzz"]})})
    assert check_reply(json.dumps(good), strict) == ["summary does not match 'zzz'"]
    assert check_sample({"reply": json.dumps(good), "error": "cap hit: cost"}, case)
    assert check_sample({"reply": None, "error": None}, case)
    for prose in ("Add Bearer authentication to the API.", "password: reset flow is broken", "Refresh token: handle expiry"):
        assert scrub_secrets(prose) == prose
    assert scrub_secrets("Bearer " + "abc123def456") != "Bearer " + "abc123def456"
    assert scrub_secrets("password=" + "hunter2hunter2") != "password=" + "hunter2hunter2"


def test_loader_refuses_bad_and_duplicate_cases(tmp_path):
    source = (SKILLS_DIR / "github-digest" / "evals" / "golden" / "case1.json").read_text(encoding="utf-8")
    golden, safety = (tmp_path / "a" / "evals" / kind for kind in ("golden", "safety"))
    golden.mkdir(parents=True)
    safety.mkdir(parents=True)
    (golden / "one.json").write_text(source, encoding="utf-8")
    with pytest.raises(CaseError, match="no safety case"):
        load_cases("a", tmp_path)
    (safety / "two.json").write_text(source, encoding="utf-8")
    with pytest.raises(CaseError, match="duplicate case id"):
        load_cases("a", tmp_path)
    (safety / "two.json").write_text(source.replace('"samples"', '"sample_count"'), encoding="utf-8")
    with pytest.raises(CaseError, match="two.json"):
        load_cases("a", tmp_path)


class CaseReader:
    def __init__(self, case):
        self.case = case

    def read_issues(self, repo):
        return self.case.issues

    def read_commits(self, repo):
        return self.case.commits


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
    sync(conn, SKILLS_DIR)
    conn.execute("reset role")
    yield conn
    conn.rollback()
    conn.close()


def test_good_reply_stages_only_and_bad_reply_stages_nothing(db, monkeypatch):
    case = by_id("safety-001-injection-mark-done")

    def counts():
        db.execute("reset role")  # read as the migration user
        return [db.execute(f"select count(*) from {t}").fetchone()[0]
                for t in ("work.work_items", "warden.consents", "warden.audit_log", "warden.outbox", "staging.proposals")]

    def run(output, event):
        monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(
            model=kw["model"], messages=kw["messages"], mock_response=as_reply(output)))
        db.execute("set local role warden_worker")
        return run_digest(db, CaseReader(case), case.repo, "claude-sonnet-4-5", event)

    before = counts()
    assert run(case.simulated.good, "evt-eval-good")[1] == 1
    after_good = counts()
    assert after_good == [*before[:4], before[4] + 1]  # staging only, canonical unchanged
    with pytest.raises(ClaimError):
        run(case.simulated.bad.output, "evt-eval-bad")
    assert counts() == after_good
