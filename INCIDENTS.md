# INCIDENTS.md

Honest log of things that really broke while Warden was in use. Rules:

- Only real failures from real runs or real use. **Never invent or stage one.** Staged failures and red-team tests are drills and go in the Drills section.
- Write the entry the same day. Do not rewrite history later. Add a follow-up note instead.
- Blameless tone. Facts first.
- Each entry links to the commit or test that fixed it.

## Entry template

```
### YYYY-MM-DD: short title
- Detected: how and when it was noticed (alert, a user, log query)
- Impact: who or what was affected, for how long
- What happened: sequence of events from the run log (run_id, step numbers)
- Root cause:
- Fix: commit or PR link
- Prevention: test, gate or design change added
- Still open:
```

## Incidents

None yet. The project has not run with real users. (Set up 2026-12-20.)

## Drills (staged, not incidents)

- 2026-12-22: DRILL, local database: an agent "decides" to delete data (W4.6). `docs/drills/2026-12-22-delete-tabletop.md`
