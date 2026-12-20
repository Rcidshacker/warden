# Supabase posting snapshot (condensed)

Source: https://jobs.ashbyhq.com/supabase/3b5d54ca-741b-45ac-bd3f-31605a0d3541
Fetched 2026-12-20 from the public Ashby job-board API (https://api.ashbyhq.com/posting-api/job-board/supabase). Published 2026-07-31. Title: AI Platform Engineer. Location: Remote, Global. Type: full-time. Compensation: not listed. This is a paraphrased summary, not the original text. Re-read the live posting before applying, it may change or close.

## The role

Build the execution layer for Supabase's internal AI systems: a central new team building an AI-native internal operating system where AI carries a meaningful share of operational work. The hire is the only engineer on the platform, closes open architecture decisions and owns the infrastructure end to end.

## Responsibilities

1. Ship the agent platform to production: event-triggered queue, headless model-agnostic runtime (the runtime choice is an open decision to close), durable state that survives a failed run, human review gate, atomic rollback, full run logging in the warehouse.
2. Own the evaluation layer and the CI gate that depends on it: golden suites with behavioural assertions, judge criteria with a written rubric, safety cases that pass on every run, a gate that blocks regressions.
3. Build and register an agent portfolio: reporting, drafting, linting, triage and Q&A agents across executive, team-lead and individual-contributor layers, plus a meta layer that observes and improves the platform.
4. Enforce governance in code: risk tiers the pipeline enforces, least-privilege credentials per agent, tool-permission gates, a decision audit log, autonomy classes where the dangerous class has no code path. Nothing runs without a registered owner, tier, tool grant and human gate.
5. Design how the system contacts people: a hard interruption budget per person, message bundling, something useful before asking for anything.
6. Own platform tooling: compiler and validator, inventory integrity, and distribution of context and capabilities into repositories and chat surfaces.
7. Compute operating measures from production data: a pipeline from raw activity to a computed maturity grade per team, defensible with a query.
8. Instrument the platform's own return: a ledger of work each agent absorbs and a computed monthly figure.

Hard rule in the posting: an agent may read and report, may carry a human-authored update into a system of record once a human consents, and may initiate contact within a strict budget, but may never autonomously write a commitment (an owner, a due date, a status) into a shared work system. Make that structurally impossible, not merely forbidden.

## Ways of thinking they ask for

- Recursive thinking: build the generator (inventory, compiler, distribution path, meta layer), not thirty hand-built agents. The eval layer is the same move applied to trust: the grader must be graded.
- Inversion thinking: start from the failure and design backwards. Enumerate how an agent can be wrong, such as invented progress, quoting a private channel in a public digest, accurate but accusatory, crediting the wrong person. The suite is that list.
- AI-native execution: you use agentic tools on real work with rigor and can describe your setup mechanically: trigger, what it may touch, where a human approves, what it logs, how you found out the one time it went wrong.

## Must have

- Shipped production LLM agent systems that other people depended on, with operational history, real users and at least one incident to talk through. Prompt engineering alone does not count.
- Designs evaluations, not spot checks: golden sets, behavioural assertions, judge rubrics, pass thresholds, CI gating.
- Deep API work against the systems work lives in, and has authored MCP servers.
- Owns infrastructure end to end in Python on GCP with a cloud warehouse and infrastructure as code.
- Taste about how software contacts humans.

## Strong signal

- Public work: an open-source agent framework, an MCP server, an evaluation harness, or writing on agent reliability.
- LLM observability and cost instrumentation.
- An internal platform that non-engineers adopted voluntarily.

## What success looks like

A boring platform (runs on schedule and events, state survives restarts, failed runs roll back, every run reconstructable); nothing ships unevaluated; the dangerous action is impossible and auditable; teams pull the platform; the platform reports its own value.

## Offer (as listed)

Fully remote with a co-working allowance, ESOP, tech allowance, health benefits, annual off-sites, async flexible work, education allowance. Team of about 400 across 60+ countries, born-remote and open-source-first.

## Fit verdict recorded earlier

Weak fit for a May 2026 fresher. Gaps: production agent history, eval-with-CI-gate evidence, infrastructure (GCP, warehouse, IaC), sole-owner seniority, competition. Warden is the attempt to narrow these. GCP is deliberately not used.
