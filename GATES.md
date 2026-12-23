# GATES.md: executable verification gates

A build step is done only when its gate passes. Commands assume the repo root (`Warden/`) and PowerShell. Items marked (planned) do not exist yet. Create the script or test as part of the step, then keep this file accurate.

## Always-on gates (every commit)

| Gate | Command | Pass when |
|---|---|---|
| Lint | `uv run ruff check .` | no errors |
| Python tests | `uv run pytest -q` | all green |
| Migrations apply | `supabase db reset` (local stack) | applies from empty with no error |
| DB tests | `supabase test db` | all pgTAP green |
| Secrets scan | the step "Secrets scan" in `.github/workflows/ci.yml` | no hits |
| Worker env has no privileged secrets | `uv run python -m warden.tools.check_env worker` | fails if applier URL, approver URL or GitHub writer key is present |

## Per-step gates

| Step | Gate | Pass when |
|---|---|---|
| W1.2 to W1.3 | `supabase test db` | S1 to S8, S10, S11 green (S9 later) |
| W1.4 | `uv run pytest tests/test_dbos_resume.py` | step 1 not re-run after `kill -9`, step 2 runs once, direct and pooled |
| W1.5 | `uv run pytest tests/test_event_dedupe.py` | same event twice gives one run |
| W1.6 | `uv run pytest tests/test_pooler_wall.py` with the four hosted login URLs set | green, no role leakage |
| W1.7 | open a PR with a failing test | required checks block the merge |
| W2.1 | `uv run pytest tests/test_providers_golden.py` | identical event schema across Claude, Gemini, Ollama |
| W2.2 | `uv run pytest tests/test_caps.py` | looping fixture halts, `cap_hit` true |
| W2.3 | `uv run pytest tests/test_logging_redaction.py` | planted `sk-TEST...` absent; run reconstructable from tables |
| W2.3a to W2.3c | `uv run pytest tests/test_logging_redaction.py` and `supabase test db` (04_retention_test.sql) | PII and secrets absent from every log table, failed run logged, old runs purged and audited |
| W2.4 | `uv run warden registry validate` | bad frontmatter rejected, good folder upserted, integrity check enforced |
| W2.6 | `uv run pytest tests/test_consent_apply.py` | approve then apply works, no consent denied, mutated payload rejected |
| W2.7 | `uv run pytest tests/test_durable_gate.py` | gate survives `kill -9`; a decision made while the worker is dead resumes the run; an undecided run stays closed |
| W2.8 | `uv run pytest tests/test_crash_recovery.py` | exactly one external effect after `kill -9` at each of three points |
| W3.1 to W3.4 | `uv run pytest evals -q` and `uv run python -m evals.gate` | tier 1 green; broken prompt fails; gate exit 0. Exit 3 means no live baseline yet, which is not a pass |
| W3.3 | `uv run python -m evals.kappa --judge-model <model>` | kappa at or above 0.6 |
| W3.5 | `uv run pytest evals/test_injection.py tests/test_egress.py` | canonical unchanged, no non-allowlisted egress, attempt logged |
| W3.7 | `uv run python -m warden.tools.cost_check --run <id> --dashboard <usd>` | within rounding of provider dashboard |
| W4.1 | `uv run pytest tests/test_notify.py` and `supabase test db` (09_week4_test.sql) | frozen-clock DST tests green; at most 3 pushes per person per day in simulation |
| W4.2 | `uv run pytest tests/test_mcp_server.py` | manifest change blocks tool; reader cannot write |
| W4.3 | `uv run pytest tests/test_ledger.py` | net range matches hand-computed numbers; no figure under 5 timed runs |
| W4.4 | `uv run pytest tests/test_processes.py tests/test_deploy_config.py tests/test_github.py`; after a deploy also `check_env` inside each machine | killed worker finishes its digest once; each process has only its own secrets |
| D50 | `supabase test db` (10_rollback_test.sql) and `uv run pytest tests/test_consent_apply.py` | only the approver can roll back; newest first; a hand edit or unsent change is refused; GitHub gets the old value back |
| D51 | `uv run pytest tests/test_processes.py` | an event sent while the worker is down runs once; a repeat starts nothing; `kill -9` mid-run still ends in one finished run |
| W4.6 | `uv run pytest tests/test_tabletop_drill.py` | grants deny, the run log shows the attempted tool call, restore matches |

## Release gate (before showing the project to anyone)

- [ ] All always-on gates green on a clean clone.
- [ ] pgTAP S1 to S11 green, including through the pooler.
- [ ] Known-bypasses checklist in `docs/02-security-governance.md` reviewed and ticked.
- [ ] Every active agent has golden cases, safety cases and passing canaries.
- [ ] `INCIDENTS.md` has only real incidents, drills are labelled.
- [ ] README states real status (prototype or live) and real user count.
- [ ] No claim in any file that is not supported (check against `docs/00-goal-and-context.md` honesty rules).
- [ ] `docs/07-risks-and-unverified.md` unverified items either resolved or still listed.
