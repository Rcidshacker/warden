# 00. Goal and context

## The goal

Build and operate a small version of the platform that Supabase's "AI Platform Engineer" posting describes, and end up with evidence a hiring manager can check in minutes: tests, logs, a real incident record and a clear design story.

Posting: https://jobs.ashbyhq.com/supabase/3b5d54ca-741b-45ac-bd3f-31605a0d3541 (Remote, Global, full-time, published 2026-07-31). Compensation: not listed. A snapshot of the requirements is in `docs/research/supabase-posting-snapshot.md`.

Secondary goals: a reusable build, a case study for other AI-platform or agentic-backend roles, and real use at Mitihar.

Not a goal: a startup, a product, a framework other people must adopt, or beating the Supabase bar on seniority. The honest read, from the fit review, was that the role is a stretch for a May 2026 fresher. This project narrows the gap but does not remove it.

## Who is building it

Ruchit Das, Thane, India. Fresher (B.Tech Computer Engineering, AIML, May 2026). Co-founder and Backend Lead at Mitihar (FastAPI + PostgreSQL, about 160 endpoints, JWT-claims access middleware, fail-open Redis rate limiting, Gemini 2.5 Flash). Built three MCP servers (Obsidian-MCP-server with 17 tools, creel, and the failed mcp-signature-firewall proxy). Builds by directing AI coding agents (Claude Code). Does not hand-type code. Full profile: `C:\Users\ruchi\Desktop\Work folder\AI job search\CLAUDE.md` and `documents\projects\my_projects.md`. Do not claim anything that file does not support.

## Requirement to feature map

| Posting requirement | Where Warden meets it | Doc |
|---|---|---|
| Event-triggered queue, durable state | DBOS workflows on Postgres: a killed run finishes once, and approvals wait across restarts. One checkpoint per digest, not per call, a daily digest (D45), and a queue that an operator command feeds, with no outside event source yet (D51) | 01 |
| Headless model-agnostic runtime | Thin loop plus LiteLLM SDK over Claude, Gemini, Ollama | 01 |
| Human review gate, atomic rollback | Staging table, consent row, one-transaction apply, outbox. `warden rollback` restores the saved state in one transaction (D50); GitHub follows through the outbox | 01, 02 |
| Complete run logging in the warehouse | `runs`, `steps`, `llm_calls`, `tool_calls` tables (Postgres is the warehouse here) | 01 |
| Evaluation layer plus CI gate | Golden suites, safety cases, GitHub Actions gate. The judge is advisory and not calibrated: no human labels yet (D40) | 03 |
| Agent portfolio plus a meta layer | One agent as a skill folder. The other agents and the meta agent are not built (L3 to L5) | 04 |
| Governance enforced in code | Registry, tiers, per-agent roles, consent-gated apply | 02 |
| Contact design, interruption budget | Per-person token bucket, 3x/day digest, quiet hours | 01 |
| Platform tooling: compiler, validator, inventory | Skill folders compiled into registry rows by a validator | 04 |
| Operating measures from production data | Run-log queries, computed per-agent and per-team grades (later) | 01 |
| The platform's own return | Value ledger with timed baselines. Holdouts not built (L6) | 01 |
| MCP authoring | Read-only Warden MCP server with pinned tool manifests | 01 |
| Python on GCP, warehouse, IaC | Python yes. **GCP: deliberately not used.** Postgres replaces the warehouse. IaC: not built, OpenTofu was cut (D41) | 01, 06 |

Known gaps this project cannot close: GCP experience, owning a platform as the only engineer for months, a public track record, years of experience. Say so plainly if asked.

## Honesty rules (apply to every file, commit, CV line and interview answer)

1. No invented users, runs, incidents, metrics or results. If it did not happen, it is not written down as having happened.
2. Third-party numbers (for example the Anthropic unhobbling cost figures, METR's 19%) are cited as theirs, with source. They are never presented as Warden measurements.
3. Real use: at least two people besides Ruchit (the Mitihar co-founders) must use at least one agent for several weeks before any "production" language is used. Until then the honest word is "prototype".
4. Red-team tests, staged failures and demos are labelled as such. They never go in `INCIDENTS.md` as incidents.
5. Never name the two hospitals with a signed Mitihar agreement.
6. Do not use or mention `Sale_Agent_assignment` (private take-home).
7. `mcp-signature-firewall` did not work for the user. Do not cite it as working.

## How this project came about (context for a new session)

1. The user shared the Supabase posting and asked for a fit review. Verdict: weak fit. Gaps: production agent history, evals with a CI gate, infrastructure, seniority.
2. The user asked for one project that would fulfil the requirements, excluding GCP. Warden was proposed.
3. A research prompt produced `docs/research/warden-research-report.md` (technology choices with sources).
4. A review of that report (see `docs/09-review-findings.md`) found four must-fix design holes and recommended cutting scope.
5. Two videos and a PDF were added: Barry Zhang's "How We Build Effective Agents", the RoboNuggets skills video, and the Stride AI unhobbling guide. They changed the design: agents as skill folders, control classes, loose caps, one verification at the end, and an anti-hobbling ablation check. See `docs/04-agents-and-skills.md` and `docs/research/video-and-guide-notes.md`.
6. Rust was considered and rejected. See `docs/06-decisions.md`.

## Definition of done for the whole project

- [ ] The pgTAP deny-suite proves no agent role can write commitments, through direct and pooled connections, and the worker login cannot become the applier.
- [ ] One workflow-class agent runs end to end: event in, durable run, staging output, human approval, apply, log, notification.
- [ ] Killing the worker mid-run resumes without repeating a completed step or double-sending an effect.
- [ ] The eval suite (golden, safety, canaries) gates merges in CI, and a deliberately broken prompt fails it.
- [ ] A read-only MCP server exposes registry and runs, with pinned tool manifests.
- [ ] At least two real users have used an agent for several weeks and `INCIDENTS.md` is honest.
- [ ] A ledger reports net hours as a range with a stated baseline method.
- [ ] A short written case study exists (architecture, trade-offs, what broke, what was cut).
