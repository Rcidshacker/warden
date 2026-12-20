# 08. References

Status tags: **opened** means a human or the assistant read the primary page in this project. **listed** means the link came from the research report or a conversation and has not been opened for this project. Treat "listed" as unverified (see `docs/07-risks-and-unverified.md`). Everything below is currently **listed** unless marked opened. The posting text was fetched from Ashby's public job-board API on 2026-12-20 (**opened**).

## The target

- Supabase AI Platform Engineer posting: https://jobs.ashbyhq.com/supabase/3b5d54ca-741b-45ac-bd3f-31605a0d3541 (opened 2026-12-20 via https://api.ashbyhq.com/posting-api/job-board/supabase)
- Snapshot of its requirements: `docs/research/supabase-posting-snapshot.md`

## Input material from the user

- Barry Zhang, "How We Build Effective Agents" (Anthropic, AI Engineer Summit 2025): https://www.youtube.com/watch?v=D7_ipDqhtwk
- RoboNuggets (Jay E), "Anthropic's Engineers Stopped Building AI Agents": https://youtu.be/IMSYKloMFrE
- Stride AI Academy guide (PDF in repo): `docs/research/Anthropic-Unhobbling-Skill-Setup-Guide.pdf`
- Anthropic "Unhobbling Agent Harnesses" blog (named in the PDF): https://claude.dev/blog/unhobbling-agent-harnesses/
- ClaudeDevs post (named in the PDF): https://x.com/ClaudeDevs/status/2130377920824877172
- Research report: `docs/research/warden-research-report.md`
- Notes on the videos and the guide: `docs/research/video-and-guide-notes.md`

## Durable execution and queues

- DBOS Transact (Python): https://github.com/dbos-inc/dbos-transact-py (README, LICENSE)
- DBOS workflow suspend (2026-11-18): https://www.dbos.dev/blog/workflow-suspend
- DBOS transactional steps (2026-06-18): https://www.dbos.dev/blog/why-postgres-durable-execution
- Supabase Queues (pgmq): https://supabase.com/docs/guides/queues
- Supabase Cron (pg_cron): https://supabase.com/docs/guides/cron
- Procrastinate: https://procrastinate.readthedocs.io/en/stable/discussions.html
- Hatchet architecture and guarantees: https://docs.hatchet.run/v1/architecture-and-guarantees
- Restate architecture: https://restate.dev/blog/building-a-modern-durable-execution-engine-from-first-principles
- Inngest self-hosting: https://www.inngest.com/blog/inngest-1-0-announcing-self-hosting-support
- PgBouncer config (pool modes): https://www.pgbouncer.org/config.html
- Postgres as a job queue pitfalls (Microsoft): https://techcommunity.microsoft.com/blog/adforpostgresql/potential-consequences-of-using-postgres-as-a-job-queue/4514332

## Runtime and models

- LiteLLM Anthropic provider: https://docs.litellm.ai/docs/providers/anthropic
- LiteLLM JSON mode: https://docs.litellm.ai/docs/completion/json_mode
- LiteLLM drop_params: https://docs.litellm.ai/docs/completion/drop_params
- Ollama structured outputs: https://ollama.com/blog/structured-outputs and https://docs.ollama.com/capabilities/structured-outputs
- Claude prompt caching: https://platform.claude.com/docs/en/build-with-claude/prompt-caching
- Gemini implicit caching: https://developers.googleblog.com/gemini-2-5-models-now-support-implicit-caching/
- Gemini context caching: https://docs.cloud.google.com/gemini/platform/models/capabilities/context-caching
- LangGraph interrupts: https://docs.langchain.com/oss/python/langgraph/interrupts
- LangGraph persistence: https://docs.langchain.com/oss/python/langgraph/persistence

## Security and governance

- Supabase Row Level Security: https://supabase.com/docs/guides/database/postgres/row-level-security
- Supabase database testing (pgTAP): https://supabase.com/docs/guides/database/testing
- Supabase MCP docs: https://supabase.com/docs/guides/ai-tools/mcp
- Supabase Vault: https://supabase.com/docs/guides/database/vault
- Postgres GRANT: https://www.postgresql.org/docs/current/sql-grant.html
- GitHub fine-grained PAT permissions table: https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens
- Design Patterns for Securing LLM Agents against Prompt Injections: https://arxiv.org/abs/2506.08837
- CaMeL: https://arxiv.org/abs/2503.18813
- AgentDojo (NeurIPS 2024): https://proceedings.neurips.cc/paper_files/paper/2024/file/97091a5177d8dc64b1da8bf3e1f6fb54-Paper-Datasets_and_Benchmarks_Track.pdf
- Invariant Labs, MCP tool poisoning: https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks
- Invariant Labs, WhatsApp MCP exfiltration: https://invariantlabs.ai/blog/whatsapp-mcp-exploited
- Invariant Labs, GitHub MCP vulnerability: https://invariantlabs.ai/blog/mcp-github-vulnerability
- github-mcp-server issue 844: https://github.com/github/github-mcp-server/issues/844
- Simon Willison, lethal trifecta: https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/
- EchoLeak CVE-2025-32711: https://www.cve.org/CVERecord?id=CVE-2025-32711 and analysis https://arxiv.org/html/2509.10540v1
- Noma, GitHub agent leak (2026-07): https://noma.security/blog/how-we-tricked-githubs-ai-agent-into-leaking-private-repos/
- Replit agent database deletion (Fortune, 2025-07-23): https://fortune.com/2025/07/23/ai-coding-tool-replit-wiped-database-called-it-a-catastrophic-failure/

## Evals

- Inspect (UK AISI): https://inspect.aisi.org.uk/ and https://github.com/UKGovernmentBEIS/inspect_ai
- Anthropic, a statistical approach to model evals: https://www.anthropic.com/research/statistical-approach-to-model-evals and https://arxiv.org/pdf/2411.00640
- LLM-as-a-judge (MT-Bench): https://arxiv.org/abs/2306.05685
- promptfoo and OpenAI announcement (2026-03-09): https://openai.com/index/openai-to-acquire-promptfoo/ and https://www.promptfoo.dev/blog/promptfoo-joining-openai/
- DeepEval: https://github.com/confident-ai/deepeval
- tau-bench (pass^k): arXiv:2406.12045

## Observability

- OpenTelemetry GenAI semantic conventions: https://opentelemetry.io/docs/specs/semconv/gen-ai/
- Langfuse self-hosting: https://langfuse.com/self-hosting
- Phoenix self-hosting and licence: https://arize.com/docs/phoenix/self-hosting and https://arize.com/docs/phoenix/self-hosting/license

## Notifications and measurement

- Fitz et al. 2019, batching notifications: https://www.sciencedirect.com/science/article/abs/pii/S0747563219302596
- Mark, CHI 2008, cost of interrupted work: https://ics.uci.edu/~gmark/chi08-mark.pdf
- METR RCT on AI and developer speed: https://metr.org/blog/2025-07-10-early-2025-ai-experienced-os-dev-study/ , https://arxiv.org/abs/2507.09089 , update https://metr.org/blog/2026-02-24-uplift-update/

## Infrastructure

- Supabase Terraform provider: https://github.com/supabase/terraform-provider-supabase , https://registry.terraform.io/providers/supabase/supabase/latest/docs , https://supabase.com/docs/guides/deployment/terraform
- OpenTofu state encryption: https://opentofu.org/docs/language/state/encryption/
- Fly.io pricing: https://docs.fly.io/about/pricing
- Fly.io background workers: https://fly.io/learn/background-workers/

## Prior art

- Windmill flow approval: https://www.windmill.dev/docs/flows/flow_approval
- HumanLayer: https://github.com/humanlayer/humanlayer

## The user's own related work (for context and reuse)

- Profile and project facts: `C:\Users\ruchi\Desktop\Work folder\AI job search\documents\projects\my_projects.md`
- Candidate profile: `C:\Users\ruchi\Desktop\Work folder\AI job search\.claude\skills\job-application-assistant\01-candidate-profile.md`
- Existing MCP work: Obsidian-MCP-server (17 tools), creel (MCP server). GitHub: github.com/Rcidshacker
- Sibling project folders in `C:\Users\ruchi\Desktop\Work folder\Commercial projects\` (do not touch from here)
