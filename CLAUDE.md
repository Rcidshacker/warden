# Warden

A governed AI-agent execution platform, built solo by Ruchit Das as a portfolio proof for the Supabase "AI Platform Engineer" role (https://jobs.ashbyhq.com/supabase/3b5d54ca-741b-45ac-bd3f-31605a0d3541). It runs agents safely: durable runs, a human approval gate, structural (database-enforced) governance, evals that gate CI, full run logs, a notification budget and a value ledger.

Stack: Python 3.11+ (uv), Supabase Postgres, DBOS Transact, LiteLLM SDK, Pydantic, pytest, pgTAP, GitHub Actions, GitHub App, MCP Python SDK, Fly.io (config only, not deployed). Full detail: `docs/01-architecture.md`.

## Read first, in this order

1. `docs/00-goal-and-context.md`: why this exists, the posting requirements, honesty rules.
2. `docs/05-build-plan.md`: what to build now, week by week, with the test that proves each step.
3. `docs/02-security-governance.md`: the safety wall. Read before touching any SQL, role or credential.
4. `GATES.md`: executable checks. A step is done only when its gate passes.
5. Others as needed: `docs/01-architecture.md`, `docs/03-evals.md`, `docs/04-agents-and-skills.md`, `docs/06-decisions.md`, `docs/07-risks-and-unverified.md`, `docs/08-references.md`, `docs/09-review-findings.md`.

## Non-negotiable rules

1. **The wall comes before the brain.** Roles, grants, consent and the pgTAP deny-suite exist and pass before any agent code is written.
2. **An agent must never write a commitment (owner, due date, status).** Enforce it with database grants and credential scope, never with prompt text. Any design that depends on "the model will obey" is wrong.
3. **Agent code never holds `service_role`, the applier login, or the GitHub writer key.** Two processes, two logins: an agent worker and a separate apply service. See `docs/02-security-governance.md`.
4. **Consent rows are written only by `warden_approver`.** The apply function recomputes the payload hash from the staging row itself. It never trusts a hash passed in.
5. **No fabricated history.** Real users, real runs and real incidents only. Never invent an incident, a metric, a user or a result. `INCIDENTS.md` records what actually broke. Numbers from third-party sources are theirs, not ours. Never present them as our measurements.
6. **Source claims are unverified until opened.** Many facts in `docs/research/warden-research-report.md` came from sources not opened by the assistant. Open the link before relying on or quoting a claim. Library APIs: check current docs (Context7 or the library's docs) before writing code.
7. **Keep scope small.** The reviewed plan deliberately cut: pgmq, pg_cron, table partitioning, Phoenix, Inspect (start with pytest), prompt caching in v1, OpenTofu until last. Do not re-add them without a written reason in `docs/06-decisions.md`.
8. **Free-roaming agents are the exception.** Register each agent at the lowest control class that works (single call, workflow, agent). Most agents here are workflows.
9. **Verify once at the end, not after every tool call.** Do not add per-step reviewer loops, "double-check your work" rituals or forced sub-agents. Hard boundaries stay. See `docs/04-agents-and-skills.md`.
10. **Do not reuse `mcp-signature-firewall`.** It did not work for the user. Do not build on it or cite it as working.
11. **Do not use `../Sale_Agent_assignment/`.** It is a private take-home. It must not appear in any file, demo or log here.
12. **Never name the two hospitals** that have a signed agreement with Mitihar, in any file here.
13. **Review every finished phase before the next one starts.** When a phase (a week in `docs/05-build-plan.md`) is done, run the review skills available in the session over all code written in it, then report the findings before fixing them. At minimum: `ponytail:ponytail-audit`, `ponytail:ponytail-review`, `/security-review` and `/code-review`. Add any other relevant skill that is installed. Record what was run and what it found in `docs/09-review-findings.md`, then fix and re-run the affected gates. Do not start the next phase until this is done. This is a per-phase review, so it does not conflict with rule 9 (no per-step loops).

## ECC (workflow skills and hooks)

ECC 2.2.3 is installed in `.claude/` (local only, not committed). The rules above win over any ECC skill, command or hook message.
- Rule 9 stays in charge: do not run `verification-loop`, `council` or review agents after each step. Use them at most once, in the phase review of rule 13.
- `GATES.md` decides when a step is done, and `docs/05-build-plan.md` stays the plan. ECC skills do not replace either.
- When the file gate asks for facts before an edit, answer it briefly and retry. Do not disable it or work around it.

## How the user works

Ruchit directs AI coding agents (Claude Code) and does not hand-type code. Prefer small, reviewable diffs, explicit file paths, and one clear next step. Windows 11, PowerShell for commands shown to the user. Python tooling is `uv`. Keep explanations plain and short.

## Working method

- Work one step of `docs/05-build-plan.md` at a time. Write the test or gate first, watch it fail, then implement.
- After each step: run its gate from `GATES.md`, record the result in `docs/05-build-plan.md` (status column), commit.
- Decisions that change the plan go in `docs/06-decisions.md` (date, decision, why, rejected alternatives).
- Anything that breaks in real use goes in `INCIDENTS.md` the same day, honestly.
- Secrets: `.env` is git-ignored. `.env.example` lists names only. Never print or log a key.

## Repo layout

| Path | Purpose |
|---|---|
| `docs/` | Plan, architecture, security, evals, decisions, references |
| `docs/research/` | Source material: research report, Anthropic unhobbling guide (PDF), video notes, posting snapshot |
| `supabase/migrations/` | Versioned SQL, applied by Supabase CLI (`supabase db push`). Replaces the empty `db/migrations/` (decision D27) |
| `supabase/tests/` | pgTAP tests (`supabase test db`). Replaces the empty `db/tests/` (D27) |
| `src/warden/` | Python package: runtime, registry compiler, worker, apply service, MCP server |
| `skills/` | One folder per registered agent (`SKILL.md` + fixtures) |
| `evals/` | Eval runner, gate, judge and judge-calibration canaries. The cases of an agent live in `skills/<agent>/evals/` (D37) |
| `infra/` | Fly config. OpenTofu was cut (D41) |
| `tests/` | Python unit and integration tests |
| `.scratch/` | Local issue tracking and notes |
| `GATES.md` | Executable verification gates per build step |
| `INCIDENTS.md` | Honest log of real failures |

## Repo hygiene

- Run git against this folder's own repository: `git -C "<this folder>"`. The remote is GitHub, branch `main`.
- Never mix files from other `Commercial projects` folders into a commit here.
- Do not commit `.env`, tfstate, keys, or `.scratch/` notes the user marks private.
