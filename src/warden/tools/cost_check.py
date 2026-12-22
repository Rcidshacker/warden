"""`python -m warden.tools.cost_check --run <id> [--dashboard <usd>]` (W3.7): recompute a run's cost from token counts.

Each LLM call is priced from warden.price_table (USD per million tokens, latest effective_date on or before the
call's UTC date) and printed beside the cost LiteLLM logged. A model with no price row is "no price", never 0.
Exit 0: every call priced (and the dashboard figure matches, if given). Exit 1: mismatch. Exit 2: cannot compare.
"""
import argparse
import json
import os
import sys
from decimal import Decimal, InvalidOperation
from uuid import UUID

import psycopg

_QUERY = """
select c.step_no, c.model, c.input_tokens, c.output_tokens, c.cache_read_tokens + c.cache_write_tokens, c.cost_usd,
       p.input, p.output
from warden.llm_calls c
join warden.steps s using (run_id, step_no)
left join lateral (
  select input, output from warden.price_table
  where model = c.model and effective_date <= (s.at at time zone 'utc')::date
  order by effective_date desc limit 1
) p on true
where c.run_id = %s order by c.step_no
"""


def _usd(text: str) -> Decimal:
    try:
        value = Decimal(text.strip().lstrip("$"))
    except InvalidOperation:
        raise argparse.ArgumentTypeError("not a number") from None
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return value


def _tolerance(typed: Decimal) -> Decimal:
    """Half a unit of the last decimal typed, but never looser than half a cent."""
    return min(Decimal(5).scaleb(typed.as_tuple().exponent - 1), Decimal("0.005"))


def check(conn: psycopg.Connection, run_id: UUID, dashboard: Decimal | None = None) -> int:
    """Print the per-call and total comparison for one run. Runs on a warden_worker connection; reads only."""
    rows = conn.execute(_QUERY, (run_id,)).fetchall()
    if not rows:
        print("no LLM calls found: wrong id, a run without a model call, or purged after 30 days")
        return 2
    total, logged, unpriced = Decimal(0), Decimal(0), 0
    for step_no, model, tokens_in, tokens_out, cached, cost, price_in, price_out in rows:
        logged += cost
        # shortcut: cache tokens are never written (no prompt caching); price them if that changes.
        if price_in is None or cached:
            unpriced += 1
            computed = "no price" if price_in is None else "not computed (cache tokens)"
        else:
            value = (tokens_in * price_in + tokens_out * price_out) / Decimal(1_000_000)
            total += value
            computed = f"{value:.8f}"
        print(f"step {step_no} {json.dumps(model)}: {tokens_in} in, {tokens_out} out, computed {computed}, logged {cost:.6f}")
    if unpriced:
        print(f"total incomplete: {unpriced} of {len(rows)} calls cannot be computed; logged total {logged:.6f}")
        return 2
    print(f"total computed {total:.8f}, logged {logged:.6f} (USD)")
    if dashboard is None:
        return 0
    tolerance = _tolerance(dashboard)
    difference = abs(total - dashboard)
    matches = difference <= tolerance
    print(f"dashboard {dashboard:f}: difference {difference:.8f}, tolerance {tolerance:f}: {'match' if matches else 'MISMATCH'}")
    return 0 if matches else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m warden.tools.cost_check")
    parser.add_argument("--run", type=UUID, required=True)
    parser.add_argument("--dashboard", type=_usd, help="cost of this run in USD, as read from the provider dashboard")
    args = parser.parse_args(argv)
    url = os.environ.get("WARDEN_WORKER_DATABASE_URL")
    if not url:
        print("WARDEN_WORKER_DATABASE_URL is not set")
        return 2
    try:
        with psycopg.connect(url) as conn:
            return check(conn, args.run, args.dashboard)
    except psycopg.Error as e:
        print(f"database error: {type(e).__name__}")  # the message can echo the URL
        return 2


if __name__ == "__main__":
    sys.exit(main())
