# [P1-06] Establish application boundaries, configuration and CI

**Stage 1.1** · Durable foundation  
**Depends on** — P1-05  
**Branch** — `feature/p1-06-foundation` from `develop`

## Outcome

Move reusable proof components behind application interfaces in the architecture document and keep the CLI working.

## Acceptance criteria

- [ ] Separate domain, application, adapters, API and worker startup. Keep model SDKs, database and HTTP clients out of domain imports.
- [ ] Add typed settings, a safe example configuration, dependency locks and one documented local quality command.
- [ ] Run lint, types and offline tests on PRs. Pin action revisions and keep CI permissions read-only.

## Verification

Run from a fresh clone without credentials. Verify the fixture still works and an intentionally invalid configuration fails with a redacted diagnostic.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
