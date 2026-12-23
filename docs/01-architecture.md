# 01. Architecture

Status: the design the code was built from. What exists and what is tested is in the status column of `docs/05-build-plan.md`; where the two differ, the code and `docs/06-decisions.md` win.

## Principles

1. One Postgres (Supabase) holds everything durable: work data, registry, run state, logs, queue, consent.
2. Safety is enforced by the database and by credential scope, never by prompt text.
3. Lowest control class that works: single call, then workflow, then agent.
4. Thin loop, no framework lock-in. Durability comes from DBOS, not from the agent loop.
5. Verify once at the end of a run. Hard boundaries stay. No per-step reviewer rituals.

## Processes (three separate OS processes, three separate logins)

| Process | Login | Can do | Cannot do |
|---|---|---|---|
| **agent worker** | `warden_worker` | Run DBOS workflows. Inside a step, `SET LOCAL ROLE agent_<name>` and act as that agent. Write run logs and DBOS tables. | Become `warden_applier`, `warden_approver` or `warden_owner`. Touch `work.*` or `warden.consents`. Hold the GitHub writer key. |
| **apply service** | `warden_applier` | Execute `warden.apply_proposal(...)`. Run the outbox dispatcher using the GitHub writer App. | Run agents. Call models. |
| **approver surface** (CLI first, small web later) | `warden_approver` | Call `warden.grant_consent(proposal_id)`. Read proposals and diffs. | Write anything else. |

A fourth, read-only login `warden_reader` serves the MCP server (views only).

Why separate processes: if agent tool code shares a process or login with the applier, a code bug can cross the wall. See `docs/09-review-findings.md` finding 1.

## Data model (schemas and tables)

Schemas: `warden` (platform), `staging` (agent proposals), `work` (canonical shared work data, the stand-in for a shared work system), `dbos` (managed by DBOS).

`warden.agents` (the registry, compiled from `skills/*/SKILL.md`)
- `agent_id`, `name`, `version`, `owner`, `tier` (T0..T3), `control_class` (`single_call|workflow|agent`), `tool_grant` (json list), `gate` (`none|auto_undo|human|human_preview`), `cost_cap_usd`, `time_cap_s`, `model_policy`, `manifest_sha256`, `status`, `skill_path`.
- Pipeline refuses to start any run for an agent not in this table with status `active`.

`warden.runs`: `run_id`, `agent_id`, `trigger_event_id` (unique among finished runs, D36), `status`, `started_at`, `ended_at`, `cost_usd`, `cap_hit` (bool), `error`.
`warden.steps`: `run_id`, `step_no`, `kind` (`llm|tool|gate|apply`), `input_sha256`, `output`, `started_at`, `ended_at`, `error`.
`warden.llm_calls`: `run_id`, `step_no`, `gen_ai.request.model` style names (`model`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`), `cost_usd`, `prompt_redacted`, `response_redacted`, `raw_sha256`.
`warden.tool_calls`: `run_id`, `step_no`, `tool_name`, `args_redacted`, `result_redacted`, `latency_ms`, `error`, `manifest_sha256`.
`warden.price_table`: `model`, `effective_date`, `input`, `output`, `cache_write_5m`, `cache_write_1h`, `cache_read` (versioned; cost = usage x price at call time).
`staging.proposals`: `proposal_id`, `run_id`, `agent_id`, `kind`, `payload` (jsonb), `payload_sha256` (generated column), `status` (`pending|approved|applied|rejected`), `created_at`.
`warden.consents`: `consent_id`, `proposal_id`, `payload_sha256`, `approver` (identity), `granted_at`, `expires_at`, `used_at`. Written only by `warden.grant_consent`.
`warden.audit_log`: `audit_id`, `at`, `actor_role`, `action`, `proposal_id`, `before`, `after`.
`warden.outbox`: `outbox_id` (used as idempotency key), `proposal_id`, `target`, `payload`, `status`, `attempts`, `seq` (send order), `next_attempt_at`, `sent_at`, `response`.
`warden.people`: `person_id`, `iana_timezone`, `quiet_hours`, `daily_budget` (default 3).
`warden.notifications`: `notification_id`, `person_id`, `agent_id`, `kind` (`digest|action_needed|blocking_gate|incident`), `cost_tokens`, `sent_at`, `deferred_to`, `reason`.
`warden.ledger`: `ledger_id`, `agent_id`, `task_type`, `accepted_at`, `baseline_minutes`, `review_minutes`, `rework_minutes`, `net_minutes`, `holdout` (bool).
`work.work_items`: stand-in canonical table with commitment columns `owner`, `due_date`, `status`. Agents have no grants here.

Indexes: queue and run lookups on `(status, created_at)` and `trigger_event_id` unique. Log tables get a 30-day retention delete job (no partitioning in v1).

## Run lifecycle

```
event (webhook / schedule / CLI)
  -> dispatcher starts DBOS workflow with workflow_id = trigger_event_id   (dedupe: same event, one run)
  -> registry check (agent active? caps?)
  -> loop: each LLM call and each side-effecting tool call is its own DBOS step (checkpointed)
       tool step runs inside a transaction: SET LOCAL ROLE agent_<name>
       cost/time caps checked each iteration; hitting a cap halts and logs cap_hit
  -> final verification, once: Pydantic schema check + DB-state assertion
  -> proposal written to staging.proposals
  -> gate: DBOS.recv("approval:<run_id>", timeout) for T2/T3 (durable wait, survives restart)
  -> human approves via approver surface -> warden.grant_consent (hash computed from staging row)
  -> apply service: warden.apply_proposal -> canonical write + audit_log + outbox in ONE transaction
  -> outbox dispatcher sends external effect with idempotency key = outbox_id
  -> notification decision (budget bucket) -> digest or push
  -> ledger entry on acceptance
```

As built (D45, D49, D50, D51): a run is triggered by the worker's daily loop or by `warden emit` through the DBOS queue, and one DBOS step covers a digest's reads, model call and staging, so a crash before the commit repeats the model call. The other lines are the design for later agents.

Rollback (`warden rollback <proposal_id>`, approver login, D50): one transaction restores the state that `audit_log` saved, marks the proposal `rolled_back`, and queues the reverse GitHub change. It refuses if a newer proposal or a hand edit changed the item since, or if the change is still waiting to be sent. External effects are tiered by reversibility (below).

## Tiers

| Tier | Meaning | Gate |
|---|---|---|
| T0 | Read-only | auto |
| T1 | Reversible internal writes (staging, notes) | auto, with undo |
| T2 | Writes to a shared work system, **all commitment writes** | human approval, diff preview |
| T3 | Irreversible external effects (send message, publish, delete) | human approval, preview, rate limit, "cannot be undone" label |

Tier is assigned in the registry, never by the model.

## Runtime (thin loop)

- About 300 to 500 lines. Provider calls through the LiteLLM SDK (in process, no proxy). Normalise messages and tool calls, validate structured output with Pydantic (validation failure is a retryable step error), execute tools as DBOS steps, log everything.
- Pin the LiteLLM version. Set `drop_params` deliberately.
- No prompt caching in v1. Add later if cost data shows a need (and check TTL math first).
- Caps: `cost_cap_usd` and `time_cap_s` per run. Set generously as a runaway backstop. Track cap-hit rate: a high rate means the cap is steering behaviour (see `docs/04-agents-and-skills.md`).

## Notification budget

- Per person per local day: capacity 3 tokens, refill 09:00 local with jitter of up to 30 minutes.
- Cost: digest/FYI 0, action_needed 1, blocking_gate 1, incident 2.
- Tier of a message is assigned in code. If tokens are short or inside quiet hours, defer to the next digest. An incident may override quiet hours but costs 2 and needs a reason string. Audit incidents weekly.
- Digests at 09:00, 13:00, 17:00 local (IANA zone per person, UTC in storage). Test DST fold and gap days.

## MCP server (read-only)

- Tools: list agents, get run, list runs, get proposal diff, get cost summary. SELECT-only login (`warden_reader`), views only.
- Pin `sha256` of every tool manifest at approval, re-approve on change. Project-scoped. No write tool exists, so nothing to gate.

## Value ledger

Credit only tasks a human accepted, for task types with a pre-registered baseline (median of at least 5 timed human runs measured before automation). Net out review and rework minutes, including failed runs. Report net hours as a range. Quarterly, send about 20% of eligible tasks to humans as a holdout and recalibrate (not built, L6). Self-reported time saved is not used. Details and the reason: research report Q9.

## Observability

Own tables, OTel GenAI attribute names (the spec is still in Development, so adopt names only). Redact at write time (key-pattern regex, Presidio for PII), keep `raw_sha256`. Never log credentials or `Authorization` headers. 30-day retention delete job.

## Deploy

- Worker and apply service as two separate Fly.io apps (D42): Fly secrets are visible to every Machine of an app, so process groups of one app cannot keep the writer key from the worker. The approver surface is the CLI on the approver's own computer. Files and commands: `infra/fly/`. Not deployed yet.
- Supabase project settings are changed by hand: OpenTofu was cut (D41). SQL objects live in `supabase/migrations/` (D27) applied by Supabase CLI in CI.
- Secrets: Fly secrets for process env. Supabase Vault for DB-side secrets. The GitHub writer key exists only in the apply service environment.

## Explicitly not in v1

pgmq, pg_cron, table partitioning, Phoenix or Langfuse, Inspect (start with pytest), prompt caching, LangGraph, GCP, Rust, Temporal, Hatchet, a skills marketplace, screen or voice skill recording.
