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
