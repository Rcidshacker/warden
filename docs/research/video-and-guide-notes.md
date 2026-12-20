# Notes on the two videos and the unhobbling guide

Provenance: the video notes are a summary **pasted by the user** (origin unknown). The assistant has not watched either video. The guide notes come from the PDF in this folder, a third-party document by Stride AI Academy that summarises an Anthropic blog the assistant has not opened. Treat every number here as secondhand until checked (see `docs/07-risks-and-unverified.md` U10, U11, U16).

## 1. How We Build Effective Agents: Barry Zhang (Anthropic, AI Engineer Summit 2025)

Link: https://www.youtube.com/watch?v=D7_ipDqhtwk

- Control-flow spectrum: single calls, then workflows (fixed multi-call orchestration), then agents (dynamic trajectory from environment feedback). More agency means more cost, latency and error blast radius.
- Pre-agent checklist: complexity (use explicit decision trees when paths are mappable), economics (does the value justify exploration tokens; tight per-task budgets favour workflows), bottlenecks (de-risk core write, debug and recover loops or narrow scope), error cost and observability (read-only and human-in-the-loop reduce risk but cap scale).
- Why coding works: ambiguous spec-to-PR scope, high return, verifiable feedback through tests and CI.
- Minimal backbone: environment, tools and system prompt in a loop. Defer trajectory caching, tool parallelisation and progress UX until behaviour is stable.
- Context-window empathy: simulate the task inside a 10k to 20k token slice, give explicit affordances, and ask the model to critique ambiguous prompts, schemas and trajectories.
- Open problems: budget enforcement (time, cost, tokens), self-evolving tool ergonomics, asynchronous multi-agent collaboration.

How Warden uses it: control classes and the registry checklist (`docs/04`), first-class budget caps (loose), bare loop first and no caching in v1, build where output is verifiable, the `warden replay` context-critique command.

## 2. Anthropic's Engineers Stopped Building AI Agents: Jay E (RoboNuggets)

Link: https://youtu.be/IMSYKloMFrE

- Mental model: model (chip), then agent harness with prompts, `CLAUDE.md` and memory (operating system), then skills (apps).
- Skill anatomy: a folder anchored by `SKILL.md` whose frontmatter `name` and `description` govern triggering, plus templates, examples or scripts. Described as an open standard across many tools.
- Authoring levels: skill-creator conventions, "skillify" after an interactive session with corrections, screen and voice recording for non-MCP UI flows.
- Non-procedural skills: database skills, artifact skills (brand and layout), one-liner definition skills.
- Borrowed skills: audit for safety and tailor before adopting.
- Anti-hobbling: A/B with and without skills, periodically, so legacy instructions do not hold newer models back.

How Warden uses it: agents are skill folders compiled into the registry (`docs/04`), borrowed skills and tools are untrusted until audited and pinned (`docs/02`), the skillify authoring method, and the anti-hobbling ablation check. Skipped as scope creep: screen and voice recording, database and artifact skills, any marketplace.

## 3. Anthropic Unhobbling Skill (Free Setup Guide), Stride AI Academy, December 2026

File: `docs/research/Anthropic-Unhobbling-Skill-Setup-Guide.pdf`. Named primary sources in the PDF (not opened): https://claude.dev/blog/unhobbling-agent-harnesses/ and https://x.com/ClaudeDevs/status/2130377920824877172 .

What the PDF claims (unverified):
- Anthropic published "Unhobbling Agent Harnesses" on 2026-12-08 with two audit commands (`prompt-audit`, `harness-audit`) inside a `claude-api` skill, reachable as `/doctor prompt-audit`.
- Legacy workarounds help older models but hurt newer ones. Table in the PDF: verification rituals (plus 23 percent cost, no accuracy gain), a reviewer after every tool call (plus 89 percent cost, none), forced sub-agent routing (plus 55 percent cost from duplicate lookups), bloated system prompts (Claude Code reportedly cut over 80 percent of its legacy prompt with no loss on coding evals).
- Cut: verification rituals, "think out loud" scaffolds, rigid step-by-step recipes instead of goals, artificially small token or step limits.
- Keep: hard security and permission boundaries, real project facts the model cannot guess, one end-of-task verification.
- Always review the diff. Do not remove real security boundaries, secret handling or human approval gates for external actions.

How Warden uses it: the `boundary`, `fact`, `scaffold` tags and the ablation check (`docs/04`), loose caps with cap-hit tracking (D17), one final verification (D18). The ablation measures our own agents. Do not present these percentages as our results.

## Cross-source synthesis

Both Anthropic-derived sources favour a clean core loop over orchestration sprawl, treat tool and context clarity as the biggest lever, and warn that over-constraining capable models hurts. Zhang says when a loop is warranted and how to inspect its context. The skills and unhobbling material say how to package, reuse and prune task-specific instructions on a general harness. Warden's hard boundaries are the one place we deliberately constrain, and they live in the database, not in prompts.
