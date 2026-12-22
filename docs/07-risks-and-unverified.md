# 07. Risks and unverified claims

## Ranked risks (likelihood x blast radius)

| Rank | Risk | L x B | Mitigation | Step |
|---|---|---|---|---|
| 1 | Prompt injection through tool output leads to exfiltration or an unauthorised action | High x High | Grants deny by default, plan-then-execute, egress allowlist, pinned MCP manifests, human gate | W1, W3.5 |
| 2 | A powerful credential (`service_role`, applier login, GitHub writer key) reaches agent context | Medium x Critical | Three processes, three logins, secrets split per process, CI grep for key patterns in worker env | W2.6, W4.4 |
| 3 | The worker login can reach privileged roles (review finding 1) | Medium x Critical | `warden_worker` has no membership in privileged roles. Test S4 | W1.2 |
| 4 | Judge drift or overfitting silently passes regressions | Medium x High | Pinned judge, canaries every run, kappa recalibration, rotating holdouts | W3.3, W3.4 |
| 5 | Outbox double-send or non-idempotent external write | Medium x High | Idempotency key, T3 tiering, kill-9 test | W2.8 |
| 6 | Project finishes with no real users or incidents, so the evidence is empty | High x High (for the goal) | Live-use phase L1 and L2 are never cut | L1, L2 |
| 7 | Scope too big for one fresher in 4 weeks | High x Medium | Cut list in `docs/05-build-plan.md` | all |
| 8 | Queue and log bloat, connection exhaustion on small Supabase compute | Medium x Medium | 30-day retention delete, short transactions, pooler discipline | W2.3 |
| 9 | Notification spam destroys trust | High x Medium | Per-person bucket, tier assigned in code | W4.1 |
| 10 | Ledger inflation destroys credibility | High x Medium | Baselines, holdouts, net of review time | W4.3, L6 |
| 11 | DBOS or LiteLLM breaking change or abandonment | Medium x Medium | Pin versions, MIT licences | W0.4 |
| 12 | Consent TOCTOU or rubber-stamp approvals | Medium x High | Hash computed from the staging row at approve and at apply, diff previews | W1.3 |
| 13 | Cost runaway from agent loops | Medium x Medium | Per-run caps and alerts (loose but present) | W2.2 |
| 14 | Anti-hobbling check removes a rule that mattered | Low x Medium | Never ablate `boundary`, safety cases must pass in both, human approves the diff | L5 |
| 15 | Fabricated or inflated claims in the CV or interviews | Medium x High | Honesty rules in `docs/00-goal-and-context.md` | always |

## Unverified items (treat as hypotheses until checked; record the result here)

Check each, then change its status. Source for the first block: `docs/research/warden-research-report.md`, section "Things I could not verify".

| # | Item | How to check | Result |
|---|---|---|---|
| U1 | DBOS works through Supabase's transaction pooler (LISTEN/NOTIFY, session state) | W1.4 | partly resolved 2026-12-20 (W1.4, closed as D35). Docs (via Context7 dbos-docs FAQ and production checklist): session mode or direct only, transaction mode not supported. Tested against hosted warden-dev through the Supabase pooler with dbos 3.9.0: the kill-and-resume test and the same-event-twice test pass in session mode (port 5432) and also in transaction mode (port 6543). The transaction-mode pass covers plain workflows only: queues and `DBOS.recv` (LISTEN/NOTIFY) were not tested there, so the worker stays on session mode or a direct connection. `DBOS.recv` through the pooler is still untested. Hosted per-step latency not measured (local direct connection: 5.12 ms per step). First launch applies about 115 DBOS schema migrations over the network (minutes), later launches about 12 s |
| U2 | Current DBOS API names (`DBOS.register_queue` vs `Queue(...).enqueue`) and version | W0.4 | **resolved 2026-12-20.** Both exist in dbos 3.9.0; `DBOS.register_queue` and `DBOS.enqueue_workflow` are the documented current API. Names in `docs/06-decisions.md` D23 |
| U3 | GitHub Projects v2 field-level permissions with a read-only token | W0.5 | **resolved 2026-12-20 for org-owned projects.** Real run against `warden-sandbox-ruchit/sandbox` and org board `sandbox-board`, with installation tokens. Reader (Issues read, org Projects read): can read issue and board; `PATCH` issue assignee returned 403 "Resource not accessible by integration", header `X-Accepted-GitHub-Permissions: issues=write; pull_requests=write`, assignee read back unchanged (empty); `updateProjectV2ItemFieldValue` returned HTTP 200 with a GraphQL error of type FORBIDDEN, and the Notes field read back unchanged (null). Writer (Issues write, org Projects write): PATCH 200, assignee read back as set; field write succeeded, Notes read back as the written text. Caveats: GraphQL denial arrives as HTTP 200 plus `errors`, so Warden code must check `errors`, not only the status. Only an organization-owned project was tested; a user-owned Projects v2 board was not tested, so "an App cannot reach user-owned boards" is still unverified. Run by `w05_test.py` in the session scratchpad (not in the repo); sandbox assignee was reset afterwards |
| U4 | Supabase plan storage quotas, PITR availability and price | Supabase pricing page | open |
| U5 | Supabase Terraform provider coverage beyond project and settings, Beta breaking-change policy | provider docs and changelog | open |
| U6 | Fly.io pricing beyond the docs page, free-tier status for new orgs | Fly pricing page | open |
| U7 | Postgres version on Supabase and role syntax (`WITH INHERIT`/`SET`) | W0.3 | **partly resolved 2026-12-20.** Version is PostgreSQL 17.12 on `warden-dev` (queried). Role syntax `grant ... with inherit false, set true` **verified 2026-12-20** on the local Supabase image `postgres:17.12.0.010`: migration 001 applies and `pg_auth_members` shows the intended flags. Not yet run on the hosted `warden-dev` |
| U8 | LiteLLM streaming tool-call delta parity and Ollama per-model tool support | W2.1 | open |
| U9 | OpenAI cached-input pricing (only if OpenAI is used) | pricing page | open |
| U10 | The Anthropic unhobbling blog and its figures (+23%, +89%, +55%, over 80% prompt cut). Seen only in a third-party PDF | open https://claude.dev/blog/unhobbling-agent-harnesses/ | **partly verified 2026-12-20.** Page opens (author Lance Martin, dated 2026-12-08). All four figures appear, but with different meaning than the PDF summary suggests. +89% is a per-call reviewer (cost per ticket); +55% is mandated sub-agent delegation (cost per ticket); +23% appears twice (a verification ritual raised cost; the audit commands cut cost by 23%). All are the authors' own toy support-desk benchmark. "Over 80%" is a claim that Claude Code cut over 80% of its own system prompt for two models; the linked source post was not opened. Cite as theirs, never as Warden numbers |
| U11 | Whether `/doctor prompt-audit` and `harness-audit` exist as the PDF describes | Claude Code release notes | **partly verified.** The blog says `/doctor prompt-audit` (Claude Code) and `/claude-api harness-audit` (note: not `/doctor`). Release notes not checked and the commands not run, so existence is unverified |
| U12 | The research report's 2026-dated claims (for example the promptfoo acquisition, 2026 incident write-ups) | open each link | **partly verified.** promptfoo.dev blog listing (dated 2026-03-09) says it "has agreed to be acquired" by OpenAI: say "agreed to be acquired"; the post itself and OpenAI's side not opened. Noma post: URL returned 404, **unverified**. Replit (Fortune 2025-07-23): confirmed as reported by Lemkin, not independently verified. Other 2026 claims (KPATH, ConvOps, HumanLayer, etc.) not checked: still open |
| U13 | Price figures used in cost estimates (they were assumed) | live pricing pages | **checked 2026-12-20, pages show no date.** Anthropic: Haiku 5.5 $0.10 in / $0.50 out (prompts up to 100k tokens); Sonnet 5.5 $2 / $10; $3 / $15 now matches only Sonnet 4.6. Gemini: no model at $0.10 / $0.50 (2.5 Flash-Lite $0.10 / $0.40, from a summarised page). The report's $0.28 per PR and $1.73 nightly used $3 / $15 for the judge: recompute from the live price table (W2.3) |
| U14 | pgmq and Supabase Queues DLQ behaviour (not used in v1) | n/a unless reintroduced | n/a |
| U15 | The "23 minutes 15 seconds" refocus figure provenance | do not quote it | n/a |
| U16 | Claims in the pasted video summaries (see `docs/research/video-and-guide-notes.md`) | watch the videos | open |

## Things that can look done but are not

- A green pgTAP run on a direct connection says nothing about the pooled path (S9).
- A working demo run is not an incident record or operating history.
- A kappa from easy cases is not a calibrated judge.
- A staged failure is a drill. Label it.
- A worker process that is still running. If its main thread died, DBOS's threads can keep it alive: it takes recovered runs off the queue and never executes them, so they stay `PENDING` even when a healthy worker is up. Reproduced 2026-12-22 (dbos 3.9.0): recovery hung with two half-dead workers alive and finished once they were stopped. Fix: exit hard on a main-loop failure (P12).

## Known gaps relative to the posting (do not hide)

GCP experience. Sole ownership of a platform for months. Public track record (stars, citations). Years of professional experience. State these plainly; do not paper over them.
