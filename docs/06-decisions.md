# 06. Decisions log

Format: ID, date, decision, why, rejected alternatives, status. Add new rows at the bottom. Reverse a decision by adding a new row, not by editing the old one.

| ID | Date | Decision | Why | Rejected | Status |
|---|---|---|---|---|---|
| D01 | 2026-12-20 | Python 3.11+ with `uv` | The posting says Python. The user's backend skills are Python. Matches DBOS, LiteLLM, pytest. | Rust (see D14) | accepted |
| D02 | 2026-12-20 | One Postgres (Supabase) holds everything durable | Supabase's own stack. Fewest moving parts for one engineer. | Separate queue and warehouse services | accepted |
| D03 | 2026-12-20 | DBOS Transact (Python library) for durable runs and queues | Library not server. Checkpoints in our Postgres. Idempotent workflow IDs. Durable wait for approval. MIT. | Temporal, Hatchet, Inngest, Restate (extra servers), raw SKIP LOCKED (about 2k lines to own), Procrastinate (no workflow checkpoints) | accepted, pooler compatibility untested |
| D04 | 2026-12-20 | Drop pgmq, pg_cron and partitioning in v1 | DBOS has queues and dedupe. A nightly delete job suffices at this load. Review finding 5. | pgmq ingress, pg_cron maintenance, monthly partitions | accepted |
| D05 | 2026-12-20 | Thin custom loop plus LiteLLM **SDK** (not the proxy) | Portability of tool schemas, structured output and usage fields. No proxy attack surface. | LangGraph as core (duplicates DBOS durability), raw provider SDKs (N times M differences) | accepted |
| D06 | 2026-12-20 | No prompt caching in v1 | Bare loop first (Zhang). The research cache example was wrong for sparse agents (5-minute TTL). Add later with measured need and the 1-hour option. | Caching from day one | accepted |
| D07 | 2026-12-20 | Per-agent NOLOGIN roles, zero grants on commitments, consent-gated definer apply function | Structural enforcement. A prompt cannot grant a permission. | RLS only with a shared role, prompt rules plus output filters | accepted |
| D08 | 2026-12-20 | Three processes with three logins (worker, applier, approver) | Agent code must not share a credential with the applier. Review finding 1. | One worker doing everything | accepted |
| D09 | 2026-12-20 | Consent is written only by `grant_consent`, which hashes the staging row itself | Stops self-approval and TOCTOU. Review finding 2. | Caller-supplied hash, direct INSERT grant | accepted |
| D10 | 2026-12-20 | Evals: pytest plus own judge first, Inspect later if needed | Key checks are DB-state assertions. Avoid a framework learning week. | Inspect now, promptfoo (governance concern), DeepEval, Ragas | accepted |
| D11 | 2026-12-20 | Own log tables with OTel GenAI attribute names | Prompts are private work data. Langfuse self-host needs ClickHouse, Redis, S3. | Langfuse self-host, SaaS tracing, Phoenix now | accepted |
| D12 | 2026-12-20 | Agents are skill folders compiled into the registry, lowest control class by default | Build the generator not the artifact. Workflows are cheaper, safer and easier to eval. | Hand-registered agents, all agents free-roaming | accepted |
| D13 | 2026-12-20 | Anti-hobbling ablation check on model change plus monthly, human-approved diffs | Measure stale scaffolds on our own agents. Never touch boundaries. | Auto-editing prompts, leaving legacy rules forever | accepted |
| D14 | 2026-12-20 | Do not build in Rust | The posting asks for Python. DBOS and LiteLLM are Python. The wall is database-level so language adds nothing. User directs AI agents and needs reviewable code. Revisit only for a small hot component. | Pure Rust, Rust apply service (possible later story) | accepted |
| D15 | 2026-12-20 | No GCP | User's instruction. Postgres replaces the warehouse. Fly.io for workers. | Cloud Run, BigQuery | accepted |
| D16 | 2026-12-20 | Do not reuse mcp-signature-firewall | The user said it did not work. | Tool-output screening with it | accepted |
| D17 | 2026-12-20 | Loose cost and time caps, tracked cap-hit rate | Tight caps hobble agents (unhobbling guide). Caps are a runaway backstop. | Tight per-step limits | accepted |
| D18 | 2026-12-20 | One verification at the end of a run, no per-tool-call reviewer | Same source. Boundaries still enforced in the DB. | Reviewer after every tool call, "double-check" prompts | accepted |
| D19 | 2026-12-20 | Fly.io Machines for deploy, OpenTofu last | Simple per-process secrets. IaC last because provider is Beta and it is the first thing to cut. | Railway, Hetzner VPS, Terraform (BUSL), early IaC | accepted |
| D20 | 2026-12-20 | GitHub (Issues and Projects) is the external shared work system, `work.work_items` is the internal stand-in | Real API depth plus a table that pgTAP can test. | Slack or Linear first | accepted |
| D21 | 2026-12-20 | Week 0 tooling pins. `uv` 0.14.0 (per-user install). Dev group: pytest 9.2.0, ruff 0.17.8. `requires-python >=3.11`. No runtime deps yet. Supabase CLI 3.7.0 run through `npx supabase` (no global install). | Week 0 setup. Versions are what `uv`/`npx` resolved on 2026-12-20. | winget (not present on this machine) | accepted |
| D22 | 2026-12-20 | Candidate runtime pins, checked on PyPI 2026-12-20 and import-tested in a throwaway env (not in the project): `dbos` 3.9.0 (MIT, `>=3.10`), `litellm` 1.114.2, `pydantic` 2.14.4, `mcp` 2.4.0 (`>=3.11`), `psycopg` 3.3.10. Not added to `pyproject.toml` until a step needs them. | Pin when first used (W1.4 for dbos, W2.1 for litellm and pydantic, W4.2 for mcp). | none | proposed |
| D23 | 2026-12-20 | DBOS API names, confirmed in the installed 3.9.0 package: `DBOS.register_queue(name, worker_concurrency=, global_concurrency=, limiter=, polling_interval_sec=, on_conflict=)` (call after `DBOS.launch()`), `DBOS.enqueue_workflow(queue_name, func, *args)`, `Queue.enqueue` also exists, `SetWorkflowID(id)` with `DBOS.start_workflow` for idempotent starts, `SetEnqueueOptions(deduplication_id=, priority=)`, `DBOS.send(destination_id, message, topic=, idempotency_key=)`, `DBOS.recv(topic=None, timeout_seconds=60, *, suspend=False)`, `DBOSConfig` keys include `name`, `system_database_url`, `use_listen_notify`, `run_migrations`. Plan text `DBOS.recv("approval:<run_id>")` means topic `approval:<run_id>`. | Resolves U2. | none | accepted |
| D24 | 2026-12-20 | LiteLLM: `litellm.completion(model, messages, tools=, response_format=)`; usage in `response.usage.prompt_tokens/completion_tokens`; cost in `response._hidden_params["response_cost"]`; `mock_response=` for tests (all three confirmed on 1.114.2 with a mock call). Ollama models use the `ollama_chat/` prefix; tool support depends on the model (U8 stays open). | W0.4 docs read. | none | accepted |
| D25 | 2026-12-20 | Supabase facts for week 1: pgTAP tests run with `supabase test db`, scaffold with `supabase test new <name>`, files live under `supabase/tests/`; shared pooler session mode is port 5432, transaction mode 6543; transaction mode loses session state (SET, LISTEN/NOTIFY, advisory locks) and prepared statements. DBOS docs say: direct or session-mode pooler only, not transaction mode (`dbosctl sysdb migrate --no-listen-notify` exists for transaction-mode poolers). Not yet tested here (U1 open). | W0.4 docs read. | none | accepted |
| D26 | 2026-12-20 | Supabase dev project `warden-dev` (ref `cglwpdcdmypmtpddzmoc`, org "Rcidshacker's Org", region us-east-1, $0/month quote), created through the Supabase connector. `select version();` returned `PostgreSQL 17.12 on x86_64-pc-linux-gnu, compiled by gcc (GCC) 15.2.0, 64-bit`. | W0.3. The older project `tessera-life-calendar` is unrelated and untouched. | none | accepted |

| D27 | 2026-12-20 | Migrations and pgTAP tests live in `supabase/migrations/` and `supabase/tests/`, the Supabase CLI default. The empty `db/` folders are left in place until the user agrees to delete them. | CLI expects these paths; avoids custom config. Resolves flag (1) below. Local DB runs through the user's Kiri container runtime (`DOCKER_HOST=npipe:////./pipe/kiri`), not Docker Desktop. | `db/` plus CLI config | accepted |

Flags for the user (not decisions yet): (1) `docs/05` and `CLAUDE.md` name `db/migrations/` and `db/tests/`, but Supabase CLI expects `supabase/migrations/` and `supabase/tests/`. Decide in week 1 (move paths in docs, or configure). (2) `uv` created the venv on CPython 3.14.9; `dbos` 3.9.0 was only import-tested on 3.12. Consider pinning `.python-version` to 3.12 before W1.4.

## Open decisions (close them, write the answer above)

- O1: Does DBOS work through the Supabase transaction pooler? Decide direct or session connection for the worker (W1.4).
- O2: Canonical JSON hashing method for `payload_sha256` (W1.3).
- O3: Approver surface: CLI only, or a small web page (W2.6, later).
- O4: Which model is primary, and which is the judge (W2.1, W3.3). Pin versions.
- O5: Retention window and what to archive (W2.3).
- O6: The first live users and the first real task type for the ledger baseline (L1, W4.3).
