# Warden

A small, governed platform for running AI agents safely. One engineer, one Postgres.

**Status:** prototype under construction. No real users. One live drill on a sandbox repository (2026-12-23); nothing is deployed. What is done, what is blocked and why: the status column in `docs/05-build-plan.md`.

## In one paragraph

Agents can write status reports, sort tasks and answer questions, but they can also make things up, leak private data or change things they should not. Warden is the supervision layer: every agent is registered with an owner, a risk tier, a tool grant and a human gate. Runs are durable (they survive a crash), outputs wait for human approval, every prompt, tool call and decision is logged, and an eval gate in CI checks each agent (it has no recorded live run to score yet). The key rule, an agent may never assign an owner, a due date or a status by itself, is enforced by database permissions, so no prompt trick can break it.

## Why it exists

It is a portfolio proof for the Supabase AI Platform Engineer role. See `docs/00-goal-and-context.md`. It only counts if it is used by real people and its real failures are logged in `INCIDENTS.md`.

## Map

| Want to know | Read |
|---|---|
| Goal, constraints, honesty rules | `docs/00-goal-and-context.md` |
| System design, data model, processes | `docs/01-architecture.md` |
| The safety wall (roles, consent, credentials) | `docs/02-security-governance.md` |
| Eval design and CI gate | `docs/03-evals.md` |
| Agents as skill folders, control classes, anti-hobbling | `docs/04-agents-and-skills.md` |
| What to build, in what order, how to prove it | `docs/05-build-plan.md` |
| Decisions and rejected options | `docs/06-decisions.md` |
| Risks and unverified claims | `docs/07-risks-and-unverified.md` |
| All links and sources | `docs/08-references.md` |
| Review of the plan (4 must-fix items) | `docs/09-review-findings.md` |
| Executable checks per step | `GATES.md` |
| Real failures | `INCIDENTS.md` |
| Raw research | `docs/research/` |

## Start a build session

Open Claude Code at `C:\Users\ruchi\Desktop\Work folder\Commercial projects` and say: "Work on Warden, start the next step in docs/05-build-plan.md". The root `CLAUDE.md` routes to `Warden/CLAUDE.md`.
