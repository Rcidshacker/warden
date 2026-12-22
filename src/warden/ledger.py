"""Value ledger (W4.3): timed human baselines, recorded agent runs, and net minutes saved as a range.

Runs on a connection logged in as warden_approver. The caller commits.
"""
import json

import psycopg

NEEDED = 5  # timed human runs a task type needs before it has a baseline
# What warden.record_ledger raises for a run it cannot take: unknown run, pending proposals, already recorded.
MESSAGES = {
    "P0002": "The run is unknown to the ledger, so nothing was recorded.",
    "22023": "The run still has proposals that are pending, or approved but not applied, so nothing was recorded.",
    "23503": "No timed human run has that task type, so nothing was recorded; check the spelling, or add one with warden baseline.",
    "23505": "This run is already in the ledger, so it was not counted again.",
}


def add_baseline(conn, task_type, minutes, timed_by) -> int:
    conn.execute(
        "insert into warden.task_baselines (task_type, minutes, timed_by) values (%s, %s, %s)",
        (task_type, minutes, timed_by),
    )
    timed = conn.execute(
        "select count(*) from warden.task_baselines where task_type = %s", (task_type,)
    ).fetchone()[0]
    print(f"{json.dumps(task_type)} now has {timed} of {NEEDED} timed human runs.")
    return 0


def record(conn, run_id, task_type, review_minutes, rework_minutes) -> int:
    try:
        # A savepoint, so a refused run leaves the caller's transaction usable.
        with conn.transaction():
            conn.execute(
                "select warden.record_ledger(%s::uuid, %s::text, %s::numeric, %s::numeric)",
                (run_id, task_type, review_minutes, rework_minutes),
            )
    except psycopg.Error as exc:
        if exc.sqlstate not in MESSAGES:
            raise
        print(MESSAGES[exc.sqlstate])
        return 1
    return 0


def report(conn) -> int:
    # Months are UTC calendar months. Both ends of the range are computed in SQL: a null baseline on an
    # accepted row is flagged, never silently summed as zero.
    rows = conn.execute(
        """
        select date_trunc('month', l.at at time zone 'UTC')::date as month, l.task_type,
               count(*) as runs, count(*) filter (where l.accepted) as accepted,
               bool_or(l.accepted and l.baseline_low is null) as no_figure,
               sum(case when l.accepted then l.baseline_low else 0 end) - sum(l.review_minutes) - sum(l.rework_minutes) as low,
               sum(case when l.accepted then l.baseline_high else 0 end) - sum(l.review_minutes) - sum(l.rework_minutes) as high
          from warden.ledger l
         group by 1, 2
         order by 1, 2
        """
    ).fetchall()
    if not rows:
        print("no ledger entries")
        return 0
    for month, task_type, runs, accepted, no_figure, low, high in rows:
        head = f"{month:%Y-%m} {json.dumps(task_type)}: {runs} runs, {accepted} accepted,"
        if no_figure:
            print(f"{head} no figure: fewer than 5 timed human runs before the agent ran")
        else:
            print(f"{head} net minutes saved {low:.2f} to {high:.2f}")
    return 0
