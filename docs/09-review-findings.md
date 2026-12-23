# 09. Review findings on the research report

A review of `docs/research/warden-research-report.md` (ponytail-review, 2026-12-20). The assistant did not open the report's source links. Four findings were must-fix. They are already folded into `docs/01` to `docs/06`. This file records them so the reasoning is not lost.

## Must fix (all addressed in the design)

1. **The wall is only as strong as the worker's database login.**
   - Problem: DBOS needs a login that can write its own tables. If agent tool code shares that process and login, a code bug can reuse it or switch to any role the login belongs to.
   - Fix applied: three processes and three logins (worker, applier, approver). `warden_worker` is not a member of any privileged role. Test S4 logs in as the worker and tries `SET ROLE` to each privileged role. See `docs/01-architecture.md`, `docs/02-security-governance.md`.
2. **The approval path had a hole.**
   - Problem: the report never said who can write consent rows, or that the apply function recomputes the hash. A caller-supplied hash allows a changed payload after approval, and any writer of consent can self-approve.
   - Fix applied: only `warden.grant_consent` writes consent, as definer, hashing the staging row itself and recording the approver. `apply_proposal` recomputes the hash. Tests S2, S6, S7, S8.
3. **No agent and no real users in the build order.**
   - Problem: the 4-week order never built an agent and had no live-use phase, which is the posting's "operational history" requirement.
   - Fix applied: `github-digest` lands in week 2. A live-use phase (L1, L2) with `INCIDENTS.md` is never cut. `docs/05-build-plan.md`.
4. **The caching example was wrong.**
   - Problem: 10 calls an hour is one call every 6 minutes. The standard cache lasts 5 minutes, so every call would be a cache write at 1.25 times price, about 25 percent more than not caching. With the 1-hour cache (2 times write) the saving is about 71 percent, not 78.5 percent.
   - Fix applied: no prompt caching in v1 (D06). Recheck TTL, prices and minimum prefix on the live pricing page before adding it.

## Should fix (addressed)

5. Scope too big. Cut pgmq, pg_cron, partitioning, Phoenix, early OpenTofu (D04, D11, D19).
6. Inspect costs a learning week for 30 to 50 cases. Start with pytest (D10).
7. Source tags look stronger than confirmed. Open each link before quoting it (U10 to U13).

## Nice to have

8. Log sizing assumed 100 runs a day. Real load is likely 5 to 20 a day. Use a 30-day delete job, revisit only if the table passes a few GB.

## Checked and found correct

The Wilson lower-bound examples (37 of 40 gives about 80.0 percent, 185 of 200 gives about 88.0 percent) were recomputed and match. The storage figure was slightly off (about 108 MB a day, not 114).

# Week 1 code review (2026-12-20)

Run under rule 13 in `CLAUDE.md`. Reviews run: `ponytail:ponytail-audit` (all Week 0-1 code) and `/security-review` (full files, no pending diff). `ponytail-review` and `/code-review` were not run yet. The security review found nothing high-confidence. The assistant ran both reviews and wrote the code, so they are not an independent audit.

| # | Finding | Status |
|---|---|---|
| 1 | Repo is public and exposes the project ref and role names; the `postgres` password was user-chosen | Open: rotate to a generated password (needs the user's yes) |
| 2 | A proposal without `external_ref` inserted a duplicate row on every apply | Fixed: `external_ref` is `not null` (migration `20261220163551`), test added |
| 3 | A proposal with an expired or failed approval was stuck; nothing could reject | Fixed: `grant_consent` re-approves when no live consent exists; new `reject_proposal`; 8 tests |
| 4 | Agent could set `created_at` and `proposal_id`, and send any payload size | Fixed: column-level insert grant and a 64 KB check; 3 tests |
| 5 | Single-use consent test passed because of the status, not `used_at` | Fixed: new test forces status back to approved |
| 6 | No tests for TTL limits, double consent, bad kind, or the applier, approver and reader grants | Fixed: 26 new pgTAP tests (68 total) |
| 7 | CI could pass while skipping every DB test | Fixed: DB-unreachable fails when `CI` is set; `pytest -rs`. The 6 pooler tests still skip in CI (they need hosted passwords) |
| 8 | CI used whatever Supabase CLI was newest | Fixed: pinned to 3.7.0 |
| 9 | Secrets scan missed common key formats and skipped `docs/` | Fixed: wider patterns, `docs/` scanned; checked against a synthetic positive |
| 10 | Worker output pipe was never drained during the wait | Fixed: output goes to a temp file |
| 11-13 | Dead `bench` mode; no job timeouts; actions pinned by tag | Not done (nice to have) |

Evidence: local `supabase db reset` then `supabase test db` passes 68 of 68. With four guards weakened on purpose (`used_at` check, column grant, size check, live-consent check), the matching 5 tests failed; the guards were then restored and all 68 pass. `uv run pytest` with `CI=true`: 2 passed, 6 skipped. Not yet applied to hosted `warden-dev`.

## Week 0-1 second pass (2026-12-20): `ponytail:ponytail-review` and `/code-review`

Both run over the whole Week 0-1 tree, read-only, by the assistant that wrote the code (not an independent audit). Findings reported, then fixed or decided (see the table). Local `db reset` then `supabase test db`: 76 of 76 pass (51 in file 02); ruff clean; `CI=true pytest` 2 passed, 6 skipped. The new migration `20261220181000` is not yet applied to hosted `warden-dev`. Update on the table above: the earlier review-fixes migration `20261220163551` is applied to hosted `warden-dev`; hosted pgTAP passes 68 of 68 and `pytest` passes 8 (pooler tests included). The `postgres` password rotation (finding 1 above) failed over SQL ("Only superusers can alter privileged roles") and is deferred to the final week as `L8` in `docs/05-build-plan.md`.

| # | Finding | Source | Status |
|---|---|---|---|
| A | `apply_proposal` upsert overwrites `owner`, `due_date` and `status` with NULL or `open` when the payload omits them; the update path has no test | both | Fixed: migration `20261220181000` keeps unnamed keys; 2 tests |
| B | Proposals never go stale: a pending proposal can be approved months later and overwrite newer edits; status `expired` is never set | both | Fixed (D31): approval refuses proposals older than 7 days; `expired` status removed; 2 tests |
| C | `grant_consent` approves proposals `apply_proposal` can never apply (unsupported kind, bad date or status); failed applies are not audited | code-review | Fixed: `grant_consent` checks kind, keys, status, date; 3 tests. Apply-failure audit not added (a raise rolls back its own audit row) |
| D | `reject_proposal` leaves the live consent unused until it expires | code-review | Fixed: reject ends open consents; 1 test |
| E | Approver identity is always the shared `warden_approver` login, so audit cannot name the person | code-review | Decided (D32): keep the shared login until L1, then one login per person; tracked as O7 |
| F | Deny tests assert only code 42501, which "permission denied" and "no valid consent" share; same in the pooler apply test | both | Fixed: expected messages in pgTAP and pooler tests |
| G | `lint-and-unit` runs no unit tests; no job timeouts; actions pinned by tag | both | Fixed: timeouts and SHA pins. Job not renamed: `lint-and-unit` is a required check name |
| H | Duplicate fixture and constants in two Python test files; dead `bench` mode in the spike worker | both | Fixed: `tests/conftest.py`; `bench` mode deleted |

Not checked in this pass: hosted dashboard settings, the `docs/` text, and any concurrency test with two real sessions.

# Week 2 code review (2026-12-22)

Run under rule 13 over all Week 2 code (`d1691bb^..69da132`): `ponytail:ponytail-audit`, `ponytail:ponytail-review`, `/security-review`, `/code-review` (high). The assistant wrote the code and ran the reviews in one session, without separate reviewer agents, so this is not an independent audit. Findings marked "run" were reproduced on the local database with a mock model; "read" means found by reading only. Fixes: see the Status column.

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| W2-1 | Must | A digest item with a due date crashes the run (`date` is not JSON serializable) and nothing is logged (`runtime.py` Final event, `runlog.py`) | run: `TypeError` | Fixed 2026-12-22 |
| W2-2 | Must | A proposal that omits owner, due date or status still sends `null`, `null`, `open`, so approving it erases the real values. Brings back Week 1 finding A (`github_digest.py`) | run: `in_progress / asha / 2027-01-15` became `open / null / null` | Fixed 2026-12-22 |
| W2-3 | Must | The claims check covers only status `done`. Invented `cancelled` or `blocked`, and `open` on a closed issue, are staged (`verify`) | run: all 3 staged | Fixed 2026-12-22 |
| W2-4 | Must | Caps do not limit `github-digest`: they are checked only before a call and it makes one call. No timeout is passed (LiteLLM default 6000 s). A model LiteLLM has no price for counts as $0 | run: a $99, 1.2 s call passed caps of $0.50 and 1 s | Fixed 2026-12-22 |
| W2-5 | Must | Redaction misses secrets: `sb_secret_`, `sbp_`, AWS and Slack keys, `password=...`, a secret-named key inside a JSON string (how tool arguments and the prompt data are logged), and URLs with a password but no user (`redact.py`). Security review: medium, the only finding in the first pass | run: all leaked | Fixed 2026-12-22 |
| W2-6 | Must | The failed-run log is lost with a normal caller: `run_digest` logs and re-raises on the same transaction, which then rolls back. Errors while staging or logging are never logged (`github_digest.py`) | run: 0 rows after `with psycopg.connect()` | Fixed 2026-12-22 |
| W2-7 | Must | `warden approve` shows nothing about what is being approved, and there is no command to list, show or reject proposals (`cli.py`). `docs/02` requires a diff preview | read | Fixed 2026-12-22 |
| W2-8 | Should | Outbox retries have no delay, so a short outage uses all 5 tries. The row is then `failed` for good: no alert and no way to requeue (`gate.py`) | run: `failed` after 0.04 s | Fixed 2026-12-22 |
| W2-9 | Should | Outbox rows are not sent in order. After one failed send, an older update can overwrite a newer one outside (`gate.py`; the table has no created time) | run: external title ended as the old one | Fixed 2026-12-22 |
| W2-10 | Should | A repeated event pays for the model call, then fails on the unique key. A failed event can never be retried (`github_digest.py`) | run: 2 paid calls, `UniqueViolation` | Fixed 2026-12-22 |
| W2-11 | Should | The run uses caps and instructions from the file on disk and checks only `status` in the registry. Changed instructions do not change the stored hash | run: ran with a $500 cap, registry said $0.50 | Fixed 2026-12-22 |
| W2-12 | Should | `check_integrity` is called only by tests, and CI does not run `warden registry validate` | read (grep) | Fixed 2026-12-22 |
| W2-13 | Should | The database transaction stays open during the model call | read | Fixed 2026-12-22 |
| W2-14 | Should | Every relay poll re-sends the wake-up for every run decided in the last 8 days (`worker.py`) | read | Open |
| W2-15 | Should | A run with zero proposals is never "decided", so a gate for it would wait 7 days. Start a gate only when something was staged (P12) | run: 0 rows in `decided_runs()` | Fixed 2026-12-22 |
| W2-16 | Should | Redaction is slow (5.3 s per 100 KB) and redacts the whole message history again for every model call | run | Open |
| W2-17 | Nice | The same database test fixture is copied into 4 test files | read | Open |
| W2-18 | Nice | Stale text: `docs/02` says the applier can only execute `apply_proposal`; the `runs.agent_name` comment promises a foreign key that was never added; `GATES.md` still says "(planned)" for W2.1 to W2.3 | read | Open |
| W2-19 | Must | Second pass. If the API reply cannot be stored, an effect that already succeeded is sent again on every poll without limit, and later rows are never reached (`gate.py`) | run: 7 polls, 7 sends, still `pending` with 0 attempts | Fixed 2026-12-22 |
| W2-20 | Should | Second pass. `registry sync` turns a manually retired agent back to `active` (`registry/core.py`) | run | Fixed 2026-12-22 |
| W2-21 | Should | Second pass. One issue can yield several conflicting proposals, and an empty title is accepted (`verify`) | run: 3 staged for one issue | Fixed 2026-12-22 |
| W2-22 | Should | Second pass. A valid JSON answer inside a Markdown code fence fails the whole run (`runtime.py`) | run with a mock reply; how often live models do this is not measured | Fixed 2026-12-22 |
| W2-23 | Should | Second pass. A NUL character in the model output crashes logging, so the paid run leaves no log (`runlog.py`) | run: `UntranslatableCharacter` | Fixed 2026-12-22 |
| W2-24 | Should | Second pass. An agent without its database role passes `check_integrity`, then fails after a paid model call | run | Fixed 2026-12-22 |
| W2-25 | Should | Second pass. Sender error text is stored in `warden.outbox.response` without redaction, so a token in an error message would be kept (`gate.py`). Matters once the real sender (P8) exists | run with a mock sender | Fixed 2026-12-22 |
| W2-26 | Should | Second pass, older than Week 2. The CI secrets scan does not match current Anthropic, OpenAI project, NVIDIA or Google key shapes (`ci.yml`) | run: none of 4 matched | Fixed 2026-12-22 |

Already tracked and not repeated: no `warden worker` command (P12), nothing calls `purge_old_logs()`, GitHub idempotency (P8), migrations not on hosted (P11). Not checked: hosted Supabase, live model providers, the spaCy and Presidio packages themselves, two real sessions racing each other.

Fixes (2026-12-22): new migration `20261222123148_week2_review_fixes.sql`, one or more tests per behaviour fix. Gates after a fresh `db reset`: pgTAP 135 of 135; `CI=true pytest` 123 passed (run in two parts, `test_pooler_wall.py` not run because it needs hosted logins); ruff clean; `warden registry validate` ok; the new CI secrets pattern finds nothing in the repository. Known limits: the claims check still accepts `open` for an issue that people moved to `in_progress` here (the approver sees that change before confirming); an outbox row that failed for good holds later updates of the same work item until `warden requeue`; a new agent still needs its own insert grant and policy on `staging.proposals`, which `check_integrity` does not check. Migrations pushed to hosted warden-dev the same day; pooler tests with the real logins: 10 passed (run by the user); GitHub CI run 51062275669 on `f9ec6d2` is green (pgTAP 135, pytest 123 passed, 10 pooler tests skipped because CI has no hosted logins).

# Week 3 code review (2026-12-22)

Run under rule 13 over `07473b0..eca4202`: `/code-review`, `/security-review`, `ponytail:ponytail-review` and `ponytail:ponytail-audit` (the audit over `src/warden`, `evals`, `tests`). Two separate reviewer agents that had not written the code ran them inline, read-only. "Repro" means the reviewer reproduced it with mocks and fake secrets.

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| W3-1 | Must | The prompt never asked for one item per issue, nor for status and owner, but 41 of 42 cases require them, so a live run would have failed for the wrong reason (`SKILL.md`) | repro on simulated replies | Fixed: SKILL.md version 3 |
| W3-2 | Must | A golden reply that leaks a secret still passed the gate (28 of 30) (`evals/gate.py`) | repro | Fixed |
| W3-3 | Must | A token cut short by Pydantic's error text passed redaction and reached `warden.runs.error`, then `warden replay` (`runlog.py`, older than Week 3) | repro | Fixed: `describe_error` |
| W3-4 | Must | `check_env` missed an inline writer key and `GH_TOKEN` / `GITHUB_TOKEN` | repro | Fixed |
| W3-5 | Must | Reverse DNS lookups bypassed the egress guard | repro | Fixed |
| W3-6 | Must | Recordings were not tied to the skill's `model_policy`, so changing the production model kept the gate green | repro | Fixed: policy is in the key, and the gate prints the recorded model |
| W3-7 | Must | Ordinary text such as "Bearer authentication" or "password: reset flow" failed as a secret | repro | Fixed |
| W3-8 | Must | Tier 1 cannot tell that a free-text summary is false: 31 of 42 cases pass with good items and the bad summary | repro | Accepted and stated in docs/05 W3.1: the judge's job; a human approves every item |
| W3-9 | Must | `egress.install()` had no caller, while docs/05 called the allowlist "in place" | grep | Wording fixed; wired with `warden worker` (P12) |
| W3-10 | Must | README said "build not started" | read | Fixed |
| W3-11 | Minor | `replay` could not use an unpriced model; an unreadable database URL could echo its password; model text could send control characters to the terminal; a labels file saved by Excel failed to load; safety cases could be weakened to one sample or no expectation; unused `position_flip_rate`; `presidio` imported at start by every process; copied redaction code; stale secrets-scan row in GATES.md | repro or read | Fixed |
| W3-12 | Minor | Someone who can edit the repository can edit recordings by hand, or delete them together with `evals/REQUIRED_RECORDINGS`. Pull request review is the only control | repro | Accepted |
| W3-13 | Minor | Canaries are judged only by `python -m evals.judge`, not in CI | read | Open until a judge model is chosen (W3.3) |

Gates after the fixes: ruff clean, registry valid, pgTAP 135 of 135, pytest 272 passed and 1 skipped (`no live baseline`), run in three parts; `test_pooler_wall.py` was not run because it needs hosted logins. No live model was called.

# Week 4 code review (2026-12-22)

Run under rule 13 over `5ae732d..5375ad0`: `/code-review`, `/security-review`, `ponytail:ponytail-review` and `ponytail:ponytail-audit` (the audit over `src/warden`, `evals`, `tests`, `infra`, `supabase/migrations`). Two separate reviewer agents that had not written the code ran them inline, read-only. "Repro" means a reviewer reproduced it with mocks and fake secrets. W4-1 to W4-5 were found by both.

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| W4-1 | Must | When a digest failed, DBOS stored the exception with the raw prompt and reply, unredacted, in tables that the 30-day purge does not cover (`processes.py`) | repro | Fixed: only a redacted line leaves the step. The test was seen red without the fix |
| W4-2 | Must | A digest that failed three times was never tried again that day, and nobody was told | repro | Fixed: tries after 1 minute, 1 hour and 4 hours, then a notification |
| W4-3 | Must | Approving a proposal removed every assignee but one from the GitHub issue | repro (mock API) | Fixed |
| W4-4 | Must | Approving an old proposal reopened an issue that a person had closed since, or reverted its title | repro (mock API) | Fixed: `seen` and `stale` (D44) |
| W4-5 | Must | An approved proposal whose one-hour consent ran out while the apply service was down vanished from `warden list` | repro | Fixed: listed as "approved, not applied" |
| W4-6 | Must | The value ledger credited a run whose proposal was approved but never applied | repro | Fixed: such a run is refused, and only `applied` counts |
| W4-7 | Must | A prompt over 1,000,000 characters made redaction fail after the paid model call, so the run was not logged at all | repro | Fixed: redacted in pieces |
| W4-8 | Must | `WARDEN_MODEL` can name a model that the evals never covered | grep | Now a warning at start. Not refused, because no live baseline exists for any model yet |
| W4-9 | Minor | Baselines timed after the agent's first runs counted for later runs; a misspelled task type was stored for good; `warden baseline t 0.001` and an empty person name ended in a traceback; a commit without an author failed the digest; the MCP cost tool offered 365 days of a 30-day log; two test timing problems; stale sentences in six files | repro or read | Fixed |
| W4-10 | Minor | `runs.started_at` is the time the run is logged, not the time it began, so a baseline typed during a run counts as earlier | read | Accepted: the window is the length of one run |
| W4-11 | Minor | Nothing consumes the approval gate's result | read | Accepted (D48) |

Found while integrating, before the review: Fly secrets are visible to a whole app, so the planned process groups would have shown the writer key to the worker (D42); a reader login with column grants broke "views only" (D43); a refused SQL statement leaves no audit row, which docs/02 had claimed (W4.6).

Not checked: live GitHub, a live model, Fly, hosted Supabase with the Week 4 migration, real logins for the two new processes.

Gates after the fixes: ruff clean, registry valid, pgTAP 181 of 181, pytest 368 passed and 1 skipped (`no live baseline`), run in three parts on a fresh `db reset`; `test_pooler_wall.py` was not run because it needs hosted logins.

# Final review (2026-12-22)

A third reviewer agent that had written none of the code reviewed the Week 4 fixes (`a1e8b2a`) and compared the project with docs/00, docs/05 and GATES.md.

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| F-1 | Must | Introduced by the W4-4 fix: with two proposals for one issue, Warden's own first title counted as a person's edit, so the second was dropped, and nobody was told about a `stale` field | repro (mock API) | Fixed: the last title Warden sent is accepted, and `stale` is logged as a warning |
| F-2 | Must | W4-9 was only partly fixed: baselines timed after the first agent run, but before it was recorded, still counted | repro | Fixed in a new migration, `20261222173000_ledger_baseline_cutoff.sql` |
| F-3 | Must | A digest stopped by its cost or time cap produced nothing and told nobody | repro in part | Fixed: a notification |
| F-4 | Must | docs/05 W3.1 said a broken prompt fails the gate, which needs a live recording that does not exist yet | run | Wording fixed |
| F-5 | Must | docs/00 and docs/01 described a checkpoint per call, an event queue, a rollback and holdouts that are not built | read | Wording fixed (D49) |
| F-6 | Minor | `warden approve` showed `seen` as a change; the advice in `warden list` was wrong after 7 days; stale GATES.md row; `WORKFLOW_VERSION` not raised | repro or read | Fixed; the version stays 1 because nothing is deployed |

Gates after these fixes: ruff clean, registry valid, pgTAP 181 of 181, pytest 370 passed and 1 skipped (`no live baseline`), in three parts on a fresh `db reset`. These last fixes had no further independent review.

After the final review, while checking the egress list:

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| F-7 | Must | LiteLLM loads any `.env` it finds at import, so a worker started in this folder received every login and key in the file after `check_env` had passed. No reviewer found it. It came to light when a debugging command printed the developer's real NVIDIA key into the assistant session. The key is not in git; rotating it is up to Ruchit | repro with a fake `.env` | Fixed: `LITELLM_MODE=PRODUCTION` is forced in `src/warden/__init__.py`, with a test |
| F-8 | Must | docs/00 and docs/01 still claimed four agents, a meta agent, a calibrated judge and OpenTofu | read | Wording fixed |

Gates after F-7 and F-8: ruff clean, registry valid, pgTAP 181 of 181, pytest 371 passed and 1 skipped, and the image was rebuilt and started locally. F-1 to F-8 had no further independent review.

# Rollback command review (2026-12-22)

One reviewer agent that had not written the code reviewed `warden rollback` (`a583955`, D50) for correctness and security.

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| R-1 | Must | A change whose GitHub send failed for good could never be rolled back, and it held back every later change of that item | repro | Fixed: the rollback gives the failed send up (`cancelled`) and says to check GitHub by hand |
| R-2 | Must | When GitHub took only a part of a change, the old values were lost, so the rollback left the new title there | repro | Fixed: they are kept across tries, the earliest wins |
| R-3 | Must | "Nothing to undo" was printed when the old value was only unknown | repro | Fixed |
| R-4 | Must | An apply that ran at the same moment as a rollback of the same item saved the undone state as its `before` | read, then a test with two sessions, red without the fix | Fixed: one lock per work item |
| R-5 | Minor | The sender's response could name another work item; one redacted field dropped the whole reverse change; a title was wrongly `stale` after an owner-only rollback; the drill's rebuild ignored rollbacks; missing tests | repro or read | Fixed |

Accepted limits: if the apply service dies between the GitHub write and the outbox mark, the old value is not recorded and the command says to check by hand; only the first of several replaced assignees comes back. Gates: ruff clean, pgTAP 197 of 197, pytest 376 passed and 1 skipped. Not checked: live GitHub, hosted Supabase. These fixes had no further independent review.

# Event queue review (2026-12-23)

One reviewer agent that had not written the code reviewed the uncommitted `warden emit` change (D51), by reading only. No Must finding.

| # | Level | Finding | Evidence | Status |
|---|---|---|---|---|
| E-1 | Should | A repeat of an event whose run had failed all its tries answered "already known" with exit 0 | read, then a test, red without the fix | Fixed: it says the run failed and exits 1 |
| E-2 | Should | `emit` pinned the workflow version, so raising `WORKFLOW_VERSION` would strand queued events | read, then a test, red without the fix | Fixed: a queued event carries no version |
| E-3 | Should | A large backlog starts all at once and can run out of database connections | read, not reproduced | Accepted, recorded in D51 |
| E-4 | Minor | The same event id with another repo is dropped | read | Accepted: ids must be unique across repos (D51 and the command help) |
| E-5 | Minor | "nothing queued" could be false after a lost connection | read | Wording fixed |
| E-6 | Minor | Tests could not tell a missing queue registration or an unfinished first run | read | Tests tightened |

Not checked: connection limits, the hosted pooler, hosted Supabase, live GitHub, a live model. The fixes for E-1 to E-6 had no further independent review.

Gates after the fixes, on a fresh `db reset`: ruff clean, registry valid, pgTAP 197 of 197, pytest 383 passed and 1 skipped (`no live baseline`), in two parts; `test_pooler_wall.py` was not run because it needs hosted logins.
