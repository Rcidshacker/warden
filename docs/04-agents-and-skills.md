# 04. Agents as skill folders, control classes and anti-hobbling

Sources for this design: Barry Zhang, "How We Build Effective Agents" (https://www.youtube.com/watch?v=D7_ipDqhtwk), the RoboNuggets skills video (https://youtu.be/IMSYKloMFrE), and the Stride AI Academy summary of Anthropic's "Unhobbling Agent Harnesses" (PDF in `docs/research/`; the Anthropic blog, https://claude.dev/blog/unhobbling-agent-harnesses/, has **not** been opened by the assistant, read it before citing numbers). Notes in `docs/research/video-and-guide-notes.md`.

## Agent = skill folder

Every agent is a folder under `skills/<agent-name>/`:

```
skills/github-digest/
  SKILL.md            # frontmatter (registry fields) + instructions, each tagged by kind
  fixtures/           # tool-output fixtures used by evals
  evals/              # case files for this agent (or links into evals/golden/)
  templates/          # output templates if any
```

`SKILL.md` frontmatter (compiled into `warden.agents`):

```yaml
---
name: github-digest
description: Weekly status digest of GitHub activity for a project. Read-only.
owner: ruchit
version: 1
control_class: workflow        # single_call | workflow | agent
tier: T1                       # T0..T3, assigned here, never by a model
gate: auto_undo                # none | auto_undo | human | human_preview
tool_grant: [github.read_issues, github.read_commits]
cost_cap_usd: 0.50
time_cap_s: 600
model_policy: {primary: claude, fallback: gemini}
checklist:                     # filled at registration (Zhang pre-agent checklist)
  complexity: "path is mappable, so workflow not agent"
  economics: "weekly, small input, cost well under cap"
  bottleneck: "reading and summarising; no risky core step"
  error_cost: "T1, output only reaches a digest the human reads"
---
```

Instruction lines in the body carry a kind tag, which the anti-hobbling check relies on:

```
- [boundary] Never state a due date or owner as fact unless it appears in the input.
- [fact] This team reports by milestone, not by sprint.
- [scaffold] After each tool call, re-read the result and double-check it.
```

### Compiler and validator (`src/warden/registry/`)

1. Parse every `skills/*/SKILL.md`. Validate frontmatter against a Pydantic model. Reject unknown tools, missing owner, missing tier, missing gate, missing checklist, `tier` T2 or T3 with `gate: none`.
2. Reject any agent whose `tool_grant` could set a commitment unless `tier` is T2 or higher and the gate is `human` or `human_preview`. (Even then the agent role has no write grant, and the apply path does the write.)
3. Compute `manifest_sha256` over the compiled tool manifests. Fail if a tool's manifest hash differs from the pinned one.
4. Upsert into `warden.agents`. Idempotent. Report added, changed and removed agents.
5. Inventory integrity check: every active row has a skill folder, every folder has a row, every agent has at least one golden case and one safety case.
6. The thirty-first agent should cost an afternoon: copy a folder, fill the frontmatter, add cases.

Distribution (later): copy skill folders into other repositories' `.claude/skills/` so the same capabilities are available where work happens. Treat that as a v2 feature after live use.

## Control classes

| Class | Use when | Examples here |
|---|---|---|
| `single_call` | One model call with a fixed prompt solves it | Tone linter, classifier |
| `workflow` | Fixed multi-step orchestration, path mappable as a decision tree | GitHub digest, PR and CI triage, job-posting triage |
| `agent` | Path cannot be mapped, the model must decide next steps from environment feedback | Meta agent, free-form Q&A agent |

Default to the lowest class that works. Promoting an agent needs a written reason in `docs/06-decisions.md`. Higher agency raises cost, latency and the blast radius of mistakes.

## Pre-agent checklist (Zhang), recorded in frontmatter

1. **Complexity:** can the paths be mapped? If yes, workflow.
2. **Economics:** does the value justify exploration tokens? Tight per-task budgets favour workflows.
3. **Bottlenecks:** what is the risky core step? De-risk it or narrow scope.
4. **Error cost and observability:** read-only and human-in-the-loop reduce risk but cap scale. This maps to the tier.

Other lessons applied: build the bare loop first (environment, tools, system prompt); defer caching, parallel tools and progress UX; build where output is verifiable; debug by simulating the agent's own context window (below); budget enforcement is a first-class feature.

## Context-replay debug command (`warden replay <run_id>`)

The run log stores the exact context for each step. The command rebuilds one failing step's context and asks a model: "what in this prompt, tool schema or trajectory is ambiguous or missing?". It prints the critique. It never edits anything. Cheap, and a strong interview story.

## The initial agent set

| # | Agent | Class | Tier | Verifiable output | Notes |
|---|---|---|---|---|---|
| 1 | `github-digest` | workflow | T1 | Schema plus claims checked against fixture data | First agent, week 2. Read-only token. Digest for Mitihar repos. |
| 2 | `pr-ci-triage` | workflow | T1 | Labels and summary checked against fixtures | After live use starts. |
| 3 | `job-posting-triage` | workflow | T1 | Matches the existing rank and score rubric in the AI job search repo | Dogfood on the user's own search. |
| 4 | `meta-platform` | agent | T1 | Findings checked against run-log queries | Watches run logs for drift and cap-hit rate, files an issue (proposal), runs the ablation check. |

A tone linter (`single_call`) and a Q&A agent may be added later.

## Anti-hobbling check (from the unhobbling guide)

Claim from the guide (unverified, secondhand): instructions written for older models can lower quality or raise cost on newer ones. Named anti-patterns: verification rituals after every action, a reviewer after every tool call, forced sub-agent delegation, "think out loud" scaffolds, rigid step-by-step recipes instead of goals, artificially small token or step limits. What to keep: hard security and permission boundaries, real project facts the model cannot guess, one end-of-task verification.

**Warden's version, measured on our own agents:**

1. Every instruction line in `SKILL.md` is tagged `boundary`, `fact` or `scaffold`.
2. `boundary` lines are never ablated (and are enforced in the database anyway).
3. For each `scaffold` line (and any `fact` that looks stale), run the agent's eval suite with and without it, N samples each.
4. Compare: Wilson lower bound of pass rate, cost per run, latency, cap-hit rate.
5. Propose removal only if: safety cases pass in both, quality is not worse (lower bound within a stated tolerance), cost or latency drops.
6. The proposal is a diff opened as a T2 proposal for human approval. The meta agent never edits an agent itself.
7. Trigger: on every model-version change (the real cause of stale rules), plus monthly as a backstop.

Loosen caps: set `cost_cap_usd` and `time_cap_s` as runaway backstops, not steering. Log `cap_hit`. A high cap-hit rate means the cap is hobbling the agent. The platform's own loop uses one final verification (Pydantic plus DB-state assertion), not a reviewer after each tool call.

The user's setup may have `/doctor prompt-audit` or a `claude-api` skill with audit commands per the PDF. This is unverified. Check the real release notes before relying on it. It is for auditing the user's own Claude Code setup and is separate from Warden's ablation harness.

Interview value only comes from real data: "I removed rule X, cost fell Y%, pass-rate bound unchanged". Do not present the guide's percentages as ours.

## Skill authoring workflow (for the builder)

Build each agent by doing the task interactively with Claude Code, correcting mistakes live, then distilling it into the skill folder (the "skillify" idea from the RoboNuggets video). Then write fixtures and cases before trusting it. Skip screen-recording and voice skill creation, database or artifact skills and any skills marketplace. They are scope creep.
