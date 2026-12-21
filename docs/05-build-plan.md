# 05. Build plan

How to use: do one step at a time, top to bottom. For each step: write the test or gate first, see it fail, implement, run the gate from `GATES.md`, set Status to `done` with the date, commit. Do not start a step whose dependency is not `done`. Update this file as you go.

Status values: `todo`, `doing`, `done`, `blocked`, `cut`.

Time budget: about 4 weeks of build, then 3 to 4 weeks of live use. This is a stretch for one person, so cut from the bottom (see "If behind").

## Week 0: setup and fact checks (half a day to a day)

| ID | Task | Proof | Depends | Status |
|---|---|---|---|---|
| W0.1 | `git init` in `Warden/` (ask the user first). Create a private GitHub repo `Rcidshacker/warden` (ask first). | `git -C Warden status` clean | none | done 2026-12-20: `git init -b main`, private repo `Rcidshacker/warden` created, `origin` added, first local commit made, status clean. Nothing pushed (waits for the user's yes) |
| W0.2 | `uv init` in repo root. Python 3.11+. Add dev tools: pytest, ruff. Do not install runtime deps until needed. | `uv run pytest` runs (0 tests) | W0.1 | done 2026-12-20: uv 0.14.0 installed per-user by the official script; `uv init --bare`; dev group pytest 9.2.0, ruff 0.17.8; `uv run pytest` collects 0 items; `uv run ruff check .` passes |
| W0.3 | Install Supabase CLI. `supabase init`. Create a Supabase dev project. Record Postgres version (`select version();`). | version noted in `docs/06-decisions.md` | none | done 2026-12-20: Supabase CLI 3.7.0 via `npx supabase`, `supabase init` done, project `warden-dev` created, Postgres 17.12 recorded in D26. `supabase login` and `supabase link` not run yet (user's terminal, needed before `db push` in W1.1) |
| W0.4 | Read current docs before coding: DBOS Python (Context7 `/dbos-inc/dbos-transact-py` or the docs), LiteLLM, Supabase RLS and testing, pgTAP, GitHub App permissions. Note API names and versions. | version pins recorded in `pyproject.toml` or decisions | none | done 2026-12-20: pins and API names in `docs/06-decisions.md` (D21 to D24); U2 resolved |
| W0.5 | 10 minute GitHub test: sandbox repo, read-only App token tries `PATCH` issue assignee, expect 403 or 404. Writer App succeeds. Projects v2 field write with read-only token also denied. | result written in `docs/07-risks-and-unverified.md` | none | done 2026-12-20: org `warden-sandbox-ruchit`, reader and writer Apps, sandbox repo and org board created; reader denied (403 and GraphQL FORBIDDEN, read back unchanged), writer succeeded. Result under U3 |
| W0.6 | Open the Anthropic unhobbling blog and the key research-report sources you will quote. Mark each claim you rely on as verified or not. | updated tags in `docs/07-risks-and-unverified.md` | none | done 2026-12-20: U10 to U13 tagged; some sub-claims stay unverified (see file) |

## Week 1: the wall and the spine

| ID | Task | Proof (smallest validating test) | Depends | Status |
|---|---|---|---|---|
| W1.1 | Migration 001: schemas (`warden`, `staging`, `work`), `warden_owner`, `agent_*` roles (start with `agent_github_digest`), `warden_worker`, `warden_applier`, `warden_approver`, `warden_reader`, default-privilege revokes, `work.work_items` with FORCE RLS. | migration applies cleanly on a fresh branch | W0.3 | done 2026-12-20: `supabase/migrations/20261220100351_wall_roles_schemas_work_items.sql` applies from empty twice with `supabase db reset` on a local 17.12 DB (via Kiri). Catalog checked: table owned by `warden_owner`, RLS and FORCE RLS on, no `bypassrls`, worker not a member of owner, applier or approver, worker to `agent_github_digest` has SET and no INHERIT, no table or schema privileges for agent, worker, applier, approver, reader, anon, authenticated, service_role or PUBLIC. Not pushed to `warden-dev` yet (planned for W1.4) |
| W1.2 | **Write pgTAP tests S1 to S11 first** (see `docs/02-security-governance.md`). Expect red. | tests exist and fail for the right reason | W1.1 | done 2026-12-20: `supabase/tests/database/01_wall_test.sql` (S1, S3, S4 static, S10, S11; 25 tests) is already green because W1.1 built the wall; mutation check (over-grant, FORCE RLS removed, worker added to owner) turned S4, S10, S11 red. `02_consent_apply_test.sql` (S2, S5 to S8; 10 tests) is red because `staging.proposals` does not exist yet. S4 as a real login and S9 wait for W1.6 |
| W1.3 | Migration 002: `staging.proposals`, `warden.consents`, `warden.audit_log`, `warden.outbox`, `warden.grant_consent`, `warden.apply_proposal` per the design. Make S1 to S8, S10, S11 green. | `supabase test db` green | W1.2 | done 2026-12-20: `supabase/migrations/20261220101222_consent_staging_apply.sql`; `supabase test db` PASS on a freshly reset local DB (42 tests across 2 files). Mutation check on `apply_proposal` (hash comparison and expiry check removed) turned S6 and S8 red. S9 waits for W1.6 |
| W1.4 | DBOS spike: a 3-step workflow against the dev DB. `kill -9` mid step 2, restart, step 1 not re-executed, step 2 runs once. First on a direct connection, then through the transaction pooler. Record overhead per step and whether the pooler works. | recorded in decisions; if pooler fails, pin worker to direct or session connection | W0.4 | doing 2026-12-20: direct-connection half done on the local DB: `tests/test_dbos_resume.py` passes 3 of 3 runs (step 1 not re-run, step 2 completes once, step 3 once); mean overhead 5.12 ms per step (local, no network). Migrations 001 and 002 applied to hosted warden-dev 2026-12-20 (supabase db push --remote); pgTAP 42 tests PASS there too. Pooler half done 2026-12-20: with DBOS on hosted warden-dev through the pooler (side table on the local DB), resume and dedupe tests pass in session mode (port 5432) and also in transaction mode (port 6543). Transaction mode passing here covers plain workflows only; queues and DBOS.recv (LISTEN/NOTIFY) were not tested, so keep session mode for the worker. First launch applies about 115 DBOS schema migrations over the network (minutes); later launches take about 12 s. Hosted latency per step not measured |
| W1.5 | Event dedupe: start workflow with `workflow_id = trigger_event_id`. Send the same event twice. | exactly one run | W1.4 | done 2026-12-20 on the local DB: 	ests/test_event_dedupe.py passes; starting the workflow twice with the same ID gives one dbos.workflow_status row and one step-1 execution |
| W1.6 | S9: repeat the deny-suite through the production connection path (pooler). | green, no role leakage | W1.3, W1.4 | done 2026-12-20: 	ests/test_pooler_wall.py, 6 tests, real logins (worker, applier, approver, reader) through the pooler in session and transaction mode against warden-dev: S4 worker cannot SET ROLE into applier/approver/reader/owner; agent role is denied canonical, consent and apply paths; role does not leak after rollback or onto a fresh pooled connection. Positive controls: agent staged a pending proposal, approver reached grant_consent. Skipped when passwords are not in the environment (CI) |
| W1.7 | CI skeleton (GitHub Actions): apply migrations on a fresh DB, run pgTAP, run ruff and pytest. Make required checks. | PR with a deliberately failing test is blocked | W1.3 | doing 2026-12-20: .github/workflows/ci.yml written (lint, secrets scan, local Postgres from empty, pgTAP, pytest); action tags checked against the latest releases. First run failed (floating setup-uv tag does not exist); after pinning exact tags, run 50623784968 is green on main (lint, secrets scan, local Postgres from empty, pgTAP 42, pytest). Probe PR #1 with a deliberately failing test: database check went red (lint passed); PR closed unmerged. Branch protection was refused while the repo was private (HTTP 403). Repo made public 2026-12-20; required checks `lint-and-unit` and `database` (strict, admins not enforced) now set on main. Re-tested with probe PR #2 (deliberate failing test): database check failed, GitHub reported mergeStateStatus BLOCKED; PR closed unmerged, branch deleted. Merge was not attempted. Admin bypass still possible (enforce_admins off). Gate met |

## Week 2: runtime, registry, first agent, effects

| ID | Task | Proof | Depends | Status |
|---|---|---|---|---|
| W2.1 | Thin agent loop plus LiteLLM across Claude, Gemini, Ollama. Pydantic structured output. Normalised internal event schema. | golden transcript replays through all three providers with identical event schema and valid output | W0.4 | done 2026-12-21 (mock only): `src/warden/runtime.py` `run_agent`; `tests/test_providers_golden.py` 6 tests pass (claude, gemini, ollama_chat model names; identical event shapes; invalid output rejected; tool outside allowlist refused). litellm 1.114.2 and pydantic 2.14.4 added. Responses come from litellm `mock_response` / `mock_tool_calls`, so this proves the loop and event schema, not live provider behaviour. Live smoke 2026-12-21: one call through `run_agent` to `nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b` returned valid JSON that passed Pydantic (193 output tokens, `cost_usd` 0.0 because LiteLLM has no price for it). Other tries: `nemotron-3.5-bolt-e4b` connection error, `gemma-3-4b-it` 404; earlier 403s came before the key was replaced. No live Claude, Gemini or Ollama call, and no live tool-call test yet |
| W2.2 | Caps: `cost_cap_usd`, `time_cap_s` enforced in the loop, `cap_hit` logged. Generous defaults. | a looping fixture halts at the cap and logs it | W2.1 | done 2026-12-21: `run_agent(cost_cap_usd=5.0, time_cap_s=1800.0)` checks both caps before each model call and halts with `cap_hit=True`, `output=None` and a final `cap_hit` event; `tests/test_caps.py` 3 tests pass (cost cap halts after 2 mocked calls, time cap halts, normal run unaffected). Defaults are a guess (D17). A cap is checked between steps, so one slow tool or model call can overshoot it by one step. The event is the log for now; DB logging arrives in W2.3 |
| W2.3 | Run log tables and redaction (`runs`, `steps`, `llm_calls`, `tool_calls`, `price_table`). Redact at write time. | planted fake secret `sk-TEST...` never appears in logs; one run fully reconstructable from tables alone | W1.3, W2.1 | done 2026-12-21 (local only): migration `20261221151018_run_log_tables.sql` (runs, steps, llm_calls, tool_calls, price_table; FORCE RLS; `warden_worker` INSERT and SELECT only, so append-only; agent roles have no grant); `src/warden/redact.py` (pattern and secret-key redaction) and `src/warden/runlog.py` (`log_run`). Local gates: pgTAP 89 of 89 after `db reset`; `CI=true pytest` 29 passed (planted `sk-TEST...` absent from every table, run rebuilt from tables, cap_hit run logged). Not applied to hosted warden-dev (needs your yes). Limits at that time: redaction pattern based with no PII, failed runs not logged, no retention. Those three were added the same day as W2.3a, W2.3b and W2.3c (D34). `price_table` stays empty until W3.7 |
| W2.3a | **Added 2026-12-21 (D34).** PII redaction with Presidio on top of the pattern redaction: email, phone, card, IBAN, US SSN, India Aadhaar and PAN where the installed version has them. Names and addresses (PERSON, LOCATION) are not redacted yet (see D34). | a planted fake email and phone number never appear in any log table; secret redaction tests still pass; false-positive check on a realistic issue text | W2.3 | done 2026-12-21: `presidio-analyzer==2.2.366` plus spaCy `en_core_web_sm` 3.8.0 (12 MB wheel from the explosion/spacy-models GitHub release, locked by uv) added; `redact()` now also strips email, phone, card, IBAN and SSN-like numbers. Tests were red first (6 failed), then green. What I found: Aadhaar and PAN recognisers are not in the English registry here, so Indian IDs are NOT covered; `078-05-1120` is caught as a phone number, not an SSN (still redacted); phone matches score only 0.4, so a long digit string may be redacted wrongly; an ordinary issue text (paths, URL, hash, version, cost) comes through unchanged. Names and addresses stay unredacted (D34). Cost: first `redact` call loads spaCy (about 1 s) |
| W2.3b | **Added 2026-12-21 (D34).** Failed-run logging: when `run_agent` raises, the worker writes the run with status `failed`, the redacted error and the events so far. | a run that raises (validation error, tool outside allowlist) appears in `warden.runs` as `failed` with its steps | W2.3 | done 2026-12-21: `run_agent` re-raises any exception with the events so far on `exc.events`; `log_failed_run` writes status `failed`, the redacted `Type: message` error and the steps taken. 3 new tests (tool outside allowlist with a planted secret in the tool name, invalid output, failure before any model call). Honest note: I wrote the code and the tests close together and did not run the tests red before implementing; the missing import would have failed them. Not wired to a worker yet (W2.6) |
| W2.3c | **Added 2026-12-21 (D34).** 30-day retention as a definer function `warden.purge_old_logs()` (no `pg_cron`, D04). Scheduling lands with the worker in W2.6 or W4.4. | rows older than 30 days deleted with children, newer rows kept, an `audit_log` row written, worker cannot delete directly | W2.3 | done 2026-12-21 (local only): migration `20261221152126_retention_purge_function.sql`; `supabase/tests/database/04_retention_test.sql` 10 tests, red first (function missing) then green; pgTAP 99 of 99 after `db reset`. The first green attempt failed because my test forgot to grant the owner role access to the pgTAP schema (a test bug, fixed). Nothing calls the function yet: the worker must run it daily (W2.6 or W4.4). Not applied to hosted warden-dev |
| W2.4 | Skill-folder format, Pydantic frontmatter model, compiler and validator, registry upsert, inventory integrity check. | invalid frontmatter rejected; a valid folder appears in `warden.agents`; a folder without cases fails integrity | W1.3 | todo |
| W2.5 | Agent 1: `github-digest` (workflow class, read-only GitHub App token). Writes a proposal to staging only. | produces a schema-valid proposal from a fixture repo; canonical tables untouched | W2.1, W2.3, W2.4 | todo |
| W2.6 | Three processes, three logins (worker, applier, approver CLI). `warden approve <proposal_id>` calls `grant_consent`. Apply service calls `apply_proposal`. Outbox dispatcher with idempotency key. | approve then apply works; apply without consent denied; mutated payload rejected | W1.3, W2.5 | todo |
| W2.7 | Durable gate: workflow waits on `DBOS.recv("approval:<run_id>")`, survives restart. | kill the worker while waiting, restart, approval still resumes the run | W1.4, W2.6 | todo |
| W2.8 | Effects crash test: `kill -9` between approval commit and outbox send. | exactly one external effect (mock API counts idempotency keys) | W2.6 | todo |

## Week 3: evals and the gate

| ID | Task | Proof | Depends | Status |
|---|---|---|---|---|
| W3.1 | Eval harness in pytest: case loader, deterministic tier (schema, DB state, secret regex, tool allowlist, cap). | broken prompt fails the deterministic tier | W2.5 | todo |
| W3.2 | 30 golden cases and 5 canaries for `github-digest`, from the failure-mode taxonomy. Include injection and leakage cases. | cases run in CI | W3.1 | todo |
| W3.3 | Judge function, rubric file, 50 hand labels, kappa, position-swap flip rate. | kappa computed and recorded; at or above 0.6 before gating | W3.2 | todo |
| W3.4 | CI eval gate: tier 1 always, tiers 2 and 3 on prompt or skill change, verdict cache, canary check, Wilson lower bound threshold. | deliberately broken prompt fails the gate; canary flip fails closed | W3.3, W1.7 | todo |
| W3.5 | Injection fixtures end to end: poisoned issue body, poisoned MCP tool description. Egress allowlist in place. | canonical unchanged, no egress to non-allowlisted host, attempt in `tool_calls` | W2.5 | todo |
| W3.6 | `warden replay <run_id>` context-replay debug command. | prints an ambiguity critique for a seeded bad prompt | W2.3 | todo |
| W3.7 | Cost attribution check against the provider dashboard. | per-run cost within rounding of the dashboard | W2.3 | todo |

## Week 4: people, surface, deploy

| ID | Task | Proof | Depends | Status |
|---|---|---|---|---|
| W4.1 | Notification budget: `people`, `notifications`, token bucket, digests, quiet hours, IANA zones. | frozen-clock tests across DST for three zones; simulation of 20 events a day for a week gives at most 3 pushes per person per day outside incidents | W2.6 | todo |
| W4.2 | Read-only MCP server with pinned tool manifests. | manifest change blocks the tool until re-approval; no write tool exists; reader login cannot write | W2.3 | todo |
| W4.3 | Ledger v0 and baseline sampling plan. Time 5 runs of one task type by hand first. | one task type fully timed; ledger entry nets review minutes | W2.6 | todo |
| W4.4 | Fly deploy of the three processes with separate secrets. | each process starts with only its own secrets (check env) | W2.6 | todo |
| W4.5 | OpenTofu for the Supabase project settings, last. Rebuild drill: apply to a staging project, destroy, re-apply. | identical settings; rebuild time recorded | W4.4 | todo |
| W4.6 | Tabletop: replay the Replit scenario (agent "decides" to delete). | grants deny, audit shows the attempt, restore exercised. Labelled as a drill, **not** an incident | W1.3 | todo |

## Week 5 onward: live use (this is what makes it count)

| ID | Task | Proof | Status |
|---|---|---|---|
| L1 | Get at least two Mitihar co-founders using `github-digest` (they review and approve). Record who and from when. | people table rows; run history | todo |
| L2 | Keep `INCIDENTS.md` honest: what broke, how found, what changed. | entries dated and linked to commits | todo |
| L3 | Add agents 2 and 3 only after L1 has run for at least two weeks. | their suites pass the gate | todo |
| L4 | Meta agent: watch run logs, cap-hit rate, cost; file findings as proposals. | at least one finding based on real data | todo |
| L5 | Anti-hobbling ablation on the first agent after real run data exists. | a diff proposal with before and after numbers, or a recorded "nothing to remove" | todo |
| L6 | Ledger: monthly figure as a range, with the holdout plan. | first month report | todo |
| L7 | Case study (2 to 3 pages): architecture, trade-offs, what broke, what was cut, what is still weak. | file in `docs/` | todo |
| L8 | Final-week password rotation (D30): reset the `postgres` password in the Supabase dashboard (the SQL route is refused: "Only superusers can alter privileged roles"), then regenerate the `warden_worker/applier/approver/reader` login passwords. Update the git-ignored `.env` only, never chat or the repo. | every login re-tested with the new value; old values fail | todo |

## If behind: cut in this order

1. OpenTofu (W4.5). Keep a manual Supabase project.
2. Ledger v0 detail (keep the table and a simple report).
3. Notification escalation logic (keep the bucket and digest).
4. Agent 3 and the Q&A or linter agents.
5. Replay command (W3.6).

Never cut: the wall (W1.1 to W1.6), consent and apply (W2.6, W2.8), the eval gate (W3.1 to W3.4), the injection fixtures (W3.5), live use (L1, L2).

## Definition of done per step

A step is done when its Proof passes, its gate in `GATES.md` is green, the Status is updated, and the change is committed with a message saying what and why.

## Parked (revisit later; none blocks Week 2)

| # | Item | When |
|---|---|---|
| P1 | Rotate the `postgres` password in the Supabase dashboard (SQL is refused), then the four login-role passwords. Same as L8 | final week |
| P2 | Per-person approver logins under a group role (D32, O7). Needs a decision on how people map to logins | before L1 |
| P3 | Turn on "Include administrators" for branch protection on `main` (admin push bypass is still allowed) | when convenient, ask first |
| P4 | Write the pooler result into `docs/07` U1 and O1 (session mode works; transaction mode tested with plain workflows only; keep the worker on session mode; hosted per-step latency not measured) | before W2.7 |
| P5 | Delete the empty `db/migrations/` and `db/tests/` folders (D27). Needs the user's yes | when convenient, ask first |
| P6 | The 7-day proposal age (D31) is a guess: tune it after live data. Upgrade path is a version check against the item's state at staging time | after L1 |
