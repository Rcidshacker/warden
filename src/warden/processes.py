"""The two long-running processes (docs/01): the agent worker (P12) and the apply service (P9).

Each is one function doing a single pass (`worker_pass`, `apply_pass`) and a loop around it. LiteLLM, the agents and
the GitHub clients are imported inside functions: the apply service must never load LiteLLM, and the worker must never
load the GitHub sender.
"""
import logging
import os
import re
import signal
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import NamedTuple

import psycopg
from dbos import DBOS, DBOSClient, DBOSConfig, SetWorkflowID
from dbos._error import DBOSWorkflowIDInUseError

from warden import egress
from warden.gate import apply, dispatch_outbox
from warden.redact import describe_error
from warden.tools import check_env
from warden.worker import relay_once, start_gate

log = logging.getLogger(__name__)

AGENT = "github-digest"
DBOS_SCHEMA = "warden_dbos"  # the only schema the worker login may create tables in
# shortcut: one fixed id means exactly one worker process may run; give each its own stable id before running two.
EXECUTOR_ID = "warden-worker"
# DBOS recovers only runs of its own application version, which would otherwise follow the source code, so a deploy would
# strand waiting approvals. Raise this only when the steps of `daily_digest`, `event_digest` or `gate` change, and first
# deal with the runs still waiting under the old version. A queued event that has not started yet carries no version.
WORKFLOW_VERSION = "1"  # nothing is deployed yet, so no waiting run has an older shape
EVENT_QUEUE = "events"
# An event id ends up in workflow ids, logs and notification titles.
EVENT_ID = re.compile(r"[A-Za-z0-9._:-]{1,200}")
POLL_S = 5.0
RECONNECT_S = 10.0
RETRY_WAITS_S = (60.0, 3600.0, 4 * 3600.0)  # between tries of a failed digest
APPLY_RETRY_S = 300.0  # a proposal that failed to apply is left alone this long


class _Worker(NamedTuple):
    url: str
    model: str
    readers: dict  # repo name -> reader
    allow_unpriced: bool


# Set once by run_worker before DBOS.launch(), because recovered workflows start during the launch.
_worker: _Worker | None = None


@DBOS.step()
def _digest_step(repo: str, event_id: str) -> tuple[str, int, bool]:
    from warden.agents.github_digest import run_digest

    try:
        with psycopg.connect(_worker.url, autocommit=True) as conn:
            run_id, staged = run_digest(conn, _worker.readers[repo], repo, _worker.model, event_id,
                                        allow_unpriced=_worker.allow_unpriced)
            (capped,) = conn.execute("select cap_hit from warden.runs where run_id = %s", (run_id,)).fetchone()
    except Exception as exc:  # noqa: BLE001  DBOS stores the exception as it is, and this one can carry the raw prompt and reply
        raise RuntimeError(describe_error(exc)) from None
    return str(run_id), staged, capped


@DBOS.step(retries_allowed=True, max_attempts=6, interval_seconds=30.0, backoff_rate=4.0)
def _notify_step(title: str, dedupe_key: str) -> None:
    from warden.notify import notify_everyone

    with psycopg.connect(_worker.url, autocommit=True) as conn:
        decisions = notify_everyone(conn, AGENT, "action_needed", title, dedupe_key)
    for decision in decisions:
        if decision.pushed:
            log.info("push: notification %s for %s", decision.notification_id, dedupe_key)


def digest_workflow_id(repo: str, day: date) -> str:
    return f"digest:{repo}:{day.isoformat()}"


@DBOS.workflow()
def daily_digest(repo: str, day: str) -> str:
    return _run_digest(repo, digest_workflow_id(repo, date.fromisoformat(day)), f"digest of {day}", "that day")


def event_workflow_id(event_id: str) -> str:
    """The prefix keeps a sender from taking a daily digest's id and so suppressing it."""
    return f"event:{event_id}"


@DBOS.workflow()
def event_digest(repo: str, event_id: str) -> str:
    """One digest asked for by an event, taken from the queue."""
    return _run_digest(repo, event_workflow_id(event_id), f"digest for event {event_id}", "this event")


def _run_digest(repo: str, event_id: str, what: str, missing_for: str) -> str:
    """The steps both workflows share, called from inside them."""
    for wait_s in (*RETRY_WAITS_S, None):  # a failed event may run again (D36); every try can cost one model call
        try:
            run_id, staged, capped = _digest_step(repo, event_id)
            break
        except Exception:
            if wait_s is None:
                _notify_step(f"The {repo} {what} failed {len(RETRY_WAITS_S) + 1} times. There is no digest for {missing_for}.",
                             f"failed:{event_id}")
                raise
            DBOS.sleep(wait_s)  # durable: a restart waits only for the rest
    if capped:  # a finished run, so it is not tried again
        _notify_step(f"The {repo} {what} stopped at its cost or time cap. There is no digest for {missing_for}.", f"capped:{event_id}")
    elif start_gate(run_id, staged) is not None:
        _notify_step(f"The {repo} digest has {staged} proposal(s) waiting for a decision.", f"run:{run_id}")
    return run_id


def start_digest(repo: str, day: date) -> None:
    """Ask for this repo's digest. The workflow id allows one per repo per day, however often this is called."""
    with SetWorkflowID(digest_workflow_id(repo, day)):
        DBOS.start_workflow(daily_digest, repo, day.isoformat())


@contextmanager
def _isolated(conn: psycopg.Connection, what: str):
    """One item of a pass, in its own transaction: its failure is logged and the others still run."""
    try:
        with conn.transaction():
            yield
    except Exception as exc:
        if conn.closed:  # not this item's fault: the loop reconnects
            raise psycopg.OperationalError("database connection lost") from exc
        log.error("%s failed: %s", what, describe_error(exc))


def worker_pass(conn: psycopg.Connection, repos, state: dict) -> None:
    """One round of the worker's main loop. `state` carries the day of the last log purge between rounds."""
    from warden.notify import take_digest

    today = datetime.now(UTC).date()
    for repo in repos:
        with _isolated(conn, f"digest of {repo}"):
            start_digest(repo, today)
    with _isolated(conn, "approval relay"):
        relay_once(conn)
    for (person_id,) in conn.execute("select person_id from warden.people").fetchall():
        with _isolated(conn, f"digest for person {person_id}"):
            if lines := take_digest(conn, person_id):
                log.info("digest: %s item(s) for person %s", len(lines), person_id)
    if state.get("purged") != today:
        with _isolated(conn, "log purge"):
            conn.execute("select warden.purge_old_logs()")
            state["purged"] = today


def apply_pass(conn: psycopg.Connection, sender: Callable, retry_at: dict) -> None:
    """Apply every approved proposal, then send what is due. `retry_at` keeps failed proposals out of a tight loop."""
    now = time.monotonic()
    for (proposal_id,) in conn.execute("select proposal_id from warden.approved_proposals()").fetchall():
        if retry_at.get(proposal_id, 0) > now:
            continue
        with _isolated(conn, f"apply of proposal {proposal_id}"):
            retry_at[proposal_id] = now + APPLY_RETRY_S
            apply(conn, proposal_id)
            del retry_at[proposal_id]
    dispatch_outbox(conn, sender)


def _serve(url: str, one_pass: Callable[[psycopg.Connection], None], stop: threading.Event) -> None:
    conn = None
    try:
        while not stop.is_set():
            try:
                if conn is None:
                    conn = psycopg.connect(url, autocommit=True, connect_timeout=10)
                one_pass(conn)
                stop.wait(POLL_S)
            except psycopg.OperationalError as exc:
                log.error("database connection problem, reconnecting in %s s: %s", RECONNECT_S, describe_error(exc))
                if conn is not None:
                    conn.close()
                conn = None
                stop.wait(RECONNECT_S)
    finally:
        if conn is not None:
            conn.close()


def _stop_on_signals() -> threading.Event:
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    return stop


def _refused(role: str, environ: Mapping[str, str], required: tuple[str, ...]) -> bool:
    """Print what is wrong with the environment, by variable name only."""
    found = check_env.problems(role, environ)
    found += [f"{name}: required but not set" for name in required if not environ.get(name, "").strip()]
    for problem in found:
        print(f"FAIL {problem}")
    return bool(found)


def run_worker(environ: Mapping[str, str] = os.environ) -> int:
    global _worker
    if _refused("worker", environ, ("WARDEN_REPOS", "WARDEN_MODEL", "GITHUB_READ_APP_ID", "GITHUB_READ_APP_PRIVATE_KEY_PATH")):
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from warden.github import GitHubReader, app_token, parse_repos

    try:
        repos = parse_repos(environ["WARDEN_REPOS"])
    except ValueError as exc:
        print(f"FAIL WARDEN_REPOS: {exc}")
        return 1
    url = environ["WARDEN_WORKER_DATABASE_URL"]
    readers = {name: GitHubReader(app_token(environ["GITHUB_READ_APP_ID"], environ["GITHUB_READ_APP_PRIVATE_KEY_PATH"], full),
                                  {name: full}) for name, full in repos.items()}

    # This order matters: see the docstring of warden.egress.
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")
    import litellm

    _ = litellm.encoding
    egress.install(egress.default_hosts(environ))

    from warden.agents.github_digest import SKILL_DIR
    from warden.registry import load_skill

    policy = load_skill(SKILL_DIR).model_policy
    if not any(family in environ["WARDEN_MODEL"] for family in policy.values()):
        log.warning("WARDEN_MODEL is outside the agent's model_policy %s", policy)

    stop = _stop_on_signals()
    try:
        _worker = _Worker(url, environ["WARDEN_MODEL"].strip(), readers, environ.get("WARDEN_ALLOW_UNPRICED") == "1")
        config: DBOSConfig = {"name": "warden-worker", "system_database_url": url, "dbos_system_schema": DBOS_SCHEMA,
                              "executor_id": EXECUTOR_ID, "application_version": WORKFLOW_VERSION}
        DBOS(config=config)
        DBOS.launch()  # recovers this executor's pending runs of this workflow version
        DBOS.register_queue(EVENT_QUEUE)  # no limit: a run that waits hours to retry would hold a slot
        state: dict = {}
        _serve(url, lambda conn: worker_pass(conn, repos, state), stop)
        DBOS.destroy()
        logging.shutdown()
        os._exit(0)  # a waiting gate keeps its DBOS thread, which a normal exit would join for days; it resumes next start
    except BaseException:
        # With only the main thread dead, DBOS's threads keep the process alive: it takes recovered runs and never runs them.
        log.critical("the worker failed and is exiting", exc_info=True)
        logging.shutdown()
        os._exit(1)


def run_emit(event_id: str, repo: str, environ: Mapping[str, str] = os.environ) -> int:
    """Put one event on the queue. The same event id again, also after its run has finished, adds nothing.

    A repeat of an event whose run failed for good says so and exits 1: it takes a new event id to try again.
    """
    from warden.github import parse_repos

    url = environ.get("WARDEN_WORKER_DATABASE_URL")
    if not url:
        print("WARDEN_WORKER_DATABASE_URL is not set")
        return 2
    try:
        repos = parse_repos(environ.get("WARDEN_REPOS", ""))
    except ValueError as exc:
        print(f"FAIL WARDEN_REPOS: {exc}")
        return 1
    if repo not in repos:
        print(f"nothing queued: repo {repo!r} is not in WARDEN_REPOS")
        return 1
    if not EVENT_ID.fullmatch(event_id):
        print("nothing queued: an event id is 1 to 200 of the characters A-Z a-z 0-9 . _ : -")
        return 1
    workflow_id = event_workflow_id(event_id)
    try:
        client = DBOSClient(system_database_url=url, dbos_system_schema=DBOS_SCHEMA, application_name="warden-worker",
                            retry_connection_errors=False)
        try:
            # no app_version: whichever worker version is current when the event is taken runs it
            client.enqueue({"queue_name": EVENT_QUEUE, "workflow_name": event_digest.__name__, "workflow_id": workflow_id,
                            "workflow_id_reuse_policy": "reject"}, repo, event_id)
        except DBOSWorkflowIDInUseError:
            (known,) = client.list_workflows(workflow_ids=[workflow_id], load_input=False, load_output=False)
            if known.status in ("ERROR", "CANCELLED", "MAX_RECOVERY_ATTEMPTS_EXCEEDED"):
                print(f"nothing queued: {workflow_id} already ran and failed. To try again, send a new event id.")
                return 1
            print(f"already known: {workflow_id}, nothing queued")
            return 0
        finally:
            client.destroy()
    except Exception as exc:  # noqa: BLE001  a database error can quote the login URL
        print("FAIL could not confirm the event was queued (has the worker ever started?). Sending it again is safe."
              f" {describe_error(exc)}")
        return 1
    print(f"queued {workflow_id}")
    return 0


def run_apply_service(environ: Mapping[str, str] = os.environ) -> int:
    if _refused("applier", environ, ("WARDEN_REPOS", "GITHUB_WRITE_APP_ID", "GITHUB_WRITE_APP_PRIVATE_KEY_PATH")):
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from warden.github import GitHubSender, app_token, parse_repos

    try:
        repos = parse_repos(environ["WARDEN_REPOS"])
    except ValueError as exc:
        print(f"FAIL WARDEN_REPOS: {exc}")
        return 1
    url = environ["WARDEN_APPLIER_DATABASE_URL"]
    # A token covers one repository, so there is one sender per repo, picked by the name in external_ref.
    senders = {name: GitHubSender(app_token(environ["GITHUB_WRITE_APP_ID"], environ["GITHUB_WRITE_APP_PRIVATE_KEY_PATH"],
                                            full, write=True), {name: full}) for name, full in repos.items()}

    def sender(key: str, target: str, payload: dict) -> dict:
        name = str(payload.get("external_ref", "")).split("#")[0]
        return senders.get(name, next(iter(senders.values())))(key, target, payload)  # an unknown name is refused there

    database_hosts = egress.default_hosts({"WARDEN_WORKER_DATABASE_URL": url}) - set(egress.API_HOSTS)
    egress.install(database_hosts | {"api.github.com"})

    retry_at: dict = {}
    _serve(url, lambda conn: apply_pass(conn, sender, retry_at), _stop_on_signals())
    return 0
