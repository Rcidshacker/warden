"""P9 and P12: warden.processes. Single passes run as the real roles and are rolled back.

The kill -9, hard-exit and clean-stop tests run tests/process_worker.py, which launches DBOS in schema warden_dbos as
warden_worker. What those commit is deleted afterwards; the tables DBOS creates stay.
"""
import base64
import os
import subprocess
import sys
import threading
import time
import types
import uuid
from pathlib import Path

import psycopg
import pytest
from conftest import DB_URL
from psycopg.types.json import Jsonb

from warden import processes
from warden.registry import sync

ROOT = Path(__file__).resolve().parent.parent
WORKER = str(Path(__file__).with_name("process_worker.py"))


def connect(**kw):
    try:
        return psycopg.connect(DB_URL, connect_timeout=3, **kw)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")


@pytest.fixture
def db():
    conn = connect()
    conn.execute("grant warden_worker, warden_applier, warden_approver to current_user with set true, inherit false")  # rolled back
    yield conn
    conn.rollback()
    conn.close()


def as_role(conn, role):
    conn.execute(f"set local role {role}")


@pytest.mark.parametrize(("start", "role"), [(processes.run_worker, "worker"), (processes.run_apply_service, "applier")])
def test_a_process_refuses_a_foreign_credential_and_prints_names_only(capsys, start, role):
    secret = "not-to-be-" + "printed"
    environ = {f"WARDEN_{role.upper()}_DATABASE_URL": f"postgresql://warden_{role}:{secret}@127.0.0.1:1/postgres",
               "WARDEN_APPROVER_DATABASE_URL": f"postgresql://warden_approver:{secret}@127.0.0.1:1/postgres"}
    assert start(environ) == 1
    out = capsys.readouterr().out
    assert "FAIL WARDEN_APPROVER_DATABASE_URL" in out and "WARDEN_REPOS" in out
    assert secret not in out


def test_one_failing_repo_or_person_does_not_stop_the_others(db, monkeypatch):
    as_role(db, "warden_owner")
    people = [db.execute("insert into warden.people (name, iana_timezone) values (%s, 'UTC') returning person_id",
                         (f"proc-{uuid.uuid4()}",)).fetchone()[0] for _ in range(2)]
    as_role(db, "warden_worker")
    asked, started = [], []

    def take_digest(conn, person_id):
        asked.append(person_id)
        if person_id in people and len([p for p in asked if p in people]) == 1:
            conn.execute("select 1 / 0")  # the first of our two fails inside the database
        return []

    def start_digest(repo, day):
        if repo == "bad":
            raise RuntimeError("boom")
        started.append(repo)

    monkeypatch.setitem(sys.modules, "warden.notify", types.SimpleNamespace(take_digest=take_digest))
    monkeypatch.setattr(processes, "start_digest", start_digest)
    monkeypatch.setattr(processes, "relay_once", lambda conn: conn.execute("select 1 / 0"))
    state: dict = {}
    processes.worker_pass(db, ["bad", "good"], state)
    assert started == ["good"]
    assert set(people) <= set(asked)
    assert "purged" in state  # the real warden.purge_old_logs ran as warden_worker, after all those failures


def test_apply_pass_applies_good_proposals_and_leaves_a_bad_one_alone(db, monkeypatch):
    good_ref, bad_ref = f"proc-{uuid.uuid4()}#1", f"proc-{uuid.uuid4()}#2"
    ids = {}
    for ref, status in ((bad_ref, "open"), (good_ref, "open")):
        as_role(db, "warden_owner")
        ids[ref] = db.execute("insert into staging.proposals (run_id, agent_role, payload) values (gen_random_uuid(),"
                              " 'agent_github_digest', %s) returning proposal_id",
                              (Jsonb({"external_ref": ref, "title": "t", "status": status}),)).fetchone()[0]
        as_role(db, "warden_approver")
        db.execute("select warden.grant_consent(%s)", (ids[ref],))
    tried, sent, real_apply = [], [], processes.apply

    def apply(conn, proposal_id):
        tried.append(proposal_id)
        if proposal_id == ids[bad_ref]:
            conn.execute("select 1 / 0")  # a failure inside the database, which aborts the transaction it is in
        real_apply(conn, proposal_id)

    monkeypatch.setattr(processes, "apply", apply)
    as_role(db, "warden_applier")
    retry_at: dict = {}
    for _ in range(2):
        processes.apply_pass(db, lambda key, target, payload: sent.append(payload["external_ref"]) or {}, retry_at)
    assert tried.count(ids[bad_ref]) == 1  # not retried in a tight loop
    assert tried.count(ids[good_ref]) == 1
    assert sent.count(good_ref) == 1 and bad_ref not in sent
    as_role(db, "warden_owner")
    assert db.execute("select status from staging.proposals where proposal_id = %s", (ids[good_ref],)).fetchone()[0] == "applied"


def test_a_lost_database_connection_is_replaced(monkeypatch):
    connect().close()
    monkeypatch.setattr(processes, "RECONNECT_S", 0.1)
    stop, seen = threading.Event(), []

    def one_pass(conn):
        seen.append(conn)
        if len(seen) == 1:
            with processes._isolated(conn, "an item"):  # a dead connection is not that item's fault
                conn.execute("select pg_terminate_backend(pg_backend_pid())")
        else:
            conn.execute("select 1")
        if len(seen) > 1:
            stop.set()

    processes._serve(DB_URL, one_pass, stop)
    assert len(seen) == 2 and seen[0] is not seen[1]


# One round of the real service in a fresh interpreter, inside a transaction that is rolled back.
APPLY_ONCE = """
import sys, psycopg
from warden import egress, processes

def one_round(url, one_pass, stop):
    with psycopg.connect(url) as conn:
        conn.execute("grant warden_applier to current_user with set true, inherit false")
        conn.execute("set local role warden_applier")
        one_pass(conn)
        conn.rollback()

processes.check_env.problems = lambda role, environ: []
processes._serve = one_round
assert processes.run_apply_service() == 0
print("ALLOWED", sorted(egress._allowed))
print("LITELLM", "litellm" in sys.modules)
"""


def test_the_apply_service_never_loads_litellm_and_may_reach_only_github_and_its_database():
    connect().close()
    env = {**os.environ, "WARDEN_APPLIER_DATABASE_URL": DB_URL, "WARDEN_REPOS": "sandbox=example-org/sandbox",
           "GITHUB_WRITE_APP_ID": "1", "GITHUB_WRITE_APP_PRIVATE_KEY_PATH": "no-such-file"}
    r = subprocess.run([sys.executable, "-c", APPLY_ONCE], env=env, capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "ALLOWED ['127.0.0.1', 'api.github.com']" in r.stdout
    assert "LITELLM False" in r.stdout


def dbos_versions(conn) -> set[str]:
    """The application versions DBOS has registered. Empty before the first launch creates its tables."""
    with conn.transaction():
        as_role(conn, "warden_worker")
        if not conn.execute("select to_regclass('warden_dbos.application_versions')").fetchone()[0]:
            return set()
        return {r[0] for r in conn.execute("select version_name from warden_dbos.application_versions")}


@pytest.fixture
def worker(tmp_path):
    """Start workers for one made-up repo. Everything they commit is deleted afterwards."""
    conn = connect(autocommit=True)
    conn.execute("grant warden_worker to current_user with set true, inherit false")
    with conn.transaction():
        as_role(conn, "warden_owner")
        empty = not conn.execute("select 1 from warden.agents limit 1").fetchone()
        added = sync(conn, ROOT / "skills").added if empty else []
    versions = dbos_versions(conn)
    repo, side, started = f"proc-{uuid.uuid4().hex[:12]}", tmp_path / "side.txt", []
    side.touch()
    env = {**os.environ, "LITELLM_LOCAL_MODEL_COST_MAP": "true", "WARDEN_REPOS": f"{repo}=example-org/{repo}", "WARDEN_MODEL": "claude-sonnet-4-5",
           "WARDEN_WORKER_DATABASE_URL": DB_URL + "?options=-c%20role%3Dwarden_worker",
           "GITHUB_READ_APP_ID": "1", "GITHUB_READ_APP_PRIVATE_KEY_PATH": "no-such-file"}

    def start(mode):
        out = (tmp_path / f"{mode}.log").open("w+", encoding="utf-8")
        process = subprocess.Popen([sys.executable, WORKER, mode, str(side)], env=env, stdout=out, stderr=subprocess.STDOUT)
        started.append((process, out))
        return process, out

    def wait_for(event, process, out, timeout=45):
        deadline = time.time() + timeout
        while event not in side.read_text(encoding="utf-8"):
            if process.poll() is not None or time.time() > deadline:
                out.seek(0)
                pytest.fail(f"no {event!r} from the worker:\n{out.read()[-3000:]}")
            time.sleep(0.2)

    def owned(query):
        with conn.transaction():
            as_role(conn, "warden_owner")
            return conn.execute(query, (f"digest:{repo}:%",)).fetchall()

    def event_runs(event_id):
        with conn.transaction():
            as_role(conn, "warden_owner")
            return conn.execute("select run_id, status from warden.runs where trigger_event_id = %s", (f"event:{event_id}",)).fetchall()

    def workflow_status(workflow_id):
        with conn.transaction():
            as_role(conn, "warden_worker")
            row = conn.execute("select status from warden_dbos.workflow_status where workflow_uuid = %s", (workflow_id,)).fetchone()
        return row and row[0]

    def owned_by_worker(query):
        with conn.transaction():
            as_role(conn, "warden_worker")
            return conn.execute(query, (f"digest:{repo}:%",)).fetchall()

    yield types.SimpleNamespace(start=start, wait_for=wait_for, owned=owned, owned_by_worker=owned_by_worker, side=side,
                                env=env, repo=repo,
                                # only what emit reads: pytest prints the arguments of a failed assert
                                emit_env={k: env[k] for k in ("WARDEN_WORKER_DATABASE_URL", "WARDEN_REPOS")}, event_runs=event_runs, workflow_status=workflow_status)

    for process, out in started:
        process.kill()
        process.wait(timeout=15)
        out.close()
    events = f"event:{repo}%"
    with conn.transaction():
        as_role(conn, "warden_owner")
        runs = [r[0] for r in conn.execute("select run_id from warden.runs where trigger_event_id like %s or trigger_event_id like %s",
                                           (f"digest:{repo}:%", events))]
    with conn.transaction():
        as_role(conn, "warden_worker")
        if conn.execute("select to_regclass('warden_dbos.workflow_status')").fetchone()[0]:
            conn.execute("delete from warden_dbos.workflow_status where workflow_uuid like %s or workflow_uuid like %s"
                         " or workflow_uuid = any(%s)", (f"digest:{repo}:%", events, [f"gate-{r}" for r in runs]))
        as_role(conn, "warden_owner")
        for table in ("staging.proposals", "warden.tool_calls", "warden.llm_calls", "warden.steps", "warden.runs"):
            conn.execute(f"delete from {table} where run_id = any(%s)", (runs,))
        conn.execute("delete from warden.agents where name = any(%s)", (list(added),))
        as_role(conn, "warden_worker")
        if conn.execute("select to_regclass('warden_dbos.queues')").fetchone()[0]:
            conn.execute("delete from warden_dbos.queues where name = 'events'")  # so a worker that does not register it fails
        new = list(dbos_versions(conn) - versions)
        if new:
            conn.execute("delete from warden_dbos.application_versions where version_name = any(%s)", (new,))
    conn.execute("revoke warden_worker from current_user")
    conn.close()


@pytest.mark.parametrize(("crash", "reached", "model_calls", "restart", "code"),
                         [("hang-model", "model", 2, "stop", 0), ("hang-after-run", "committed", 1, "die", 1)])
def test_a_killed_digest_finishes_exactly_once_and_the_restarted_worker_can_end(worker, crash, reached, model_calls, restart, code):
    """The restarted worker has different source (see process_worker.py), then is told to stop or has its loop die.
    By then a gate workflow is waiting on a DBOS thread, which must not keep the process alive."""
    first, out = worker.start(crash)
    worker.wait_for(reached, first, out)
    first.kill()  # kill -9: no cleanup
    first.wait(timeout=15)

    second, out = worker.start(restart)
    worker.wait_for("notify", second, out)
    try:
        assert second.wait(timeout=20) == code
    except subprocess.TimeoutExpired:
        pytest.fail("the worker process stayed alive")

    events = worker.side.read_text(encoding="utf-8").split("\n")
    ((run_id, status),) = worker.owned("select run_id, status from warden.runs where trigger_event_id like %s")
    assert status == "succeeded"
    assert worker.owned("select count(*) from staging.proposals p join warden.runs r using (run_id)"
                        " where r.trigger_event_id like %s") == [(1,)]
    assert events.count("model") == model_calls
    assert [e for e in events if e.startswith("notify")] == [f"notify action_needed run:{run_id}"]


def test_a_failing_digest_is_retried_then_reported_and_dbos_stores_no_secret(worker):
    process, out = worker.start("fail")
    worker.wait_for("notify", process, out)
    events = worker.side.read_text(encoding="utf-8").split("\n")
    assert events.count("model") == 2  # one try and one retry (process_worker.py sets one short wait)
    assert next(e for e in events if e.startswith("notify")).startswith("notify action_needed failed:digest:")
    # DBOS pickles what a step raised, base64 encoded, so decode before looking
    stored = worker.owned_by_worker("select error from warden_dbos.operation_outputs where workflow_uuid like %s and error is not null")
    assert len(stored) == 2
    for (error,) in stored:
        raw = error.encode() + base64.b64decode(error)
        assert b"model down" in raw and b"plantedkey" not in raw


def test_a_digest_stopped_by_a_cap_is_reported(worker):
    process, out = worker.start("cap")
    worker.wait_for("notify", process, out)
    events = worker.side.read_text(encoding="utf-8").split("\n")
    assert events.count("model") == 1
    assert next(e for e in events if e.startswith("notify")).startswith("notify action_needed capped:digest:")
    assert worker.owned("select status from warden.runs where trigger_event_id like %s") == [("cap_hit",)]


def wait_for_run(worker, event_id, process, out, timeout=45):
    """Wait until the event's run is committed and its approval notification is out."""
    deadline = time.time() + timeout
    while not (rows := worker.event_runs(event_id)):
        if process.poll() is not None or time.time() > deadline:
            out.seek(0)
            pytest.fail(f"no run for event {event_id}:\n{out.read()[-3000:]}")
        time.sleep(0.2)
    worker.wait_for(f"run:{rows[0][0]}", process, out)


def first_start_then_stop(worker):
    """A first worker creates the DBOS tables and does today's digest, then is killed. So the event is sent while it is down."""
    first, out = worker.start("serve")
    worker.wait_for("notify", first, out)
    first.kill()
    first.wait(timeout=15)


def wait_for_status(worker, event_id, status, process, out, timeout=45):
    deadline = time.time() + timeout
    while worker.workflow_status(f"event:{event_id}") != status:
        if process.poll() is not None or time.time() > deadline:
            out.seek(0)
            pytest.fail(f"event {event_id} did not reach {status}:\n{out.read()[-3000:]}")
        time.sleep(0.2)


def models(worker):
    return worker.side.read_text(encoding="utf-8").split("\n").count("model")


def test_an_event_sent_while_the_worker_is_down_runs_once_and_a_repeat_starts_nothing(worker, capsys):
    first_start_then_stop(worker)
    event_id = f"{worker.repo}-down"
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 0
    assert capsys.readouterr().out == f"queued event:{event_id}\n"
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 0  # a repeat while it still waits
    assert "nothing queued" in capsys.readouterr().out

    second, out = worker.start("serve")
    wait_for_run(worker, event_id, second, out)  # the daily digest of this repo already ran, and the event still gets its own
    wait_for_status(worker, event_id, "SUCCESS", second, out)
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 0  # a repeat after the run finished
    assert "nothing queued" in capsys.readouterr().out
    time.sleep(3)  # several queue polls
    assert [status for _, status in worker.event_runs(event_id)] == ["succeeded"]
    assert models(worker) == 2  # the daily digest and the one event


def test_an_event_survives_kill_9_in_the_middle_of_its_run(worker):
    first_start_then_stop(worker)
    event_id = f"{worker.repo}-killed"
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 0

    hanging, out = worker.start("hang-model")
    deadline = time.time() + 45
    while models(worker) < 2:
        assert hanging.poll() is None and time.time() < deadline, "the event did not reach the model"
        time.sleep(0.2)
    hanging.kill()  # kill -9: no cleanup
    hanging.wait(timeout=15)

    second, out = worker.start("serve")
    wait_for_run(worker, event_id, second, out)
    assert [status for _, status in worker.event_runs(event_id)] == ["succeeded"]
    assert models(worker) == 3  # the killed call is made again (D29)


def test_a_repeat_of_an_event_that_failed_for_good_says_so(worker, capsys):
    first_start_then_stop(worker)
    event_id = f"{worker.repo}-failed"
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 0
    failing, out = worker.start("fail")
    wait_for_status(worker, event_id, "ERROR", failing, out)
    capsys.readouterr()
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 1
    assert "failed" in capsys.readouterr().out


def test_an_event_still_waiting_survives_a_new_workflow_version(worker):
    first_start_then_stop(worker)
    event_id = f"{worker.repo}-deploy"
    assert processes.run_emit(event_id, worker.repo, worker.emit_env) == 0
    redeployed, out = worker.start("serve-new-version")
    wait_for_run(worker, event_id, redeployed, out)


@pytest.mark.parametrize(("event_id", "repo", "message"), [
    ("delivery-1", "other", "not in WARDEN_REPOS"),
    ("two words", "sandbox", "event id"),
    ("x" * 201, "sandbox", "event id"),
])
def test_emit_refuses_bad_input_before_it_touches_the_database(capsys, event_id, repo, message):
    environ = {"WARDEN_WORKER_DATABASE_URL": "postgresql://nobody@127.0.0.1:1/postgres", "WARDEN_REPOS": "sandbox=example-org/sandbox"}
    assert processes.run_emit(event_id, repo, environ) == 1
    assert message in capsys.readouterr().out
