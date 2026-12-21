# [P1-07] Persist projects, revisions, jobs, runs and evidence

**Stage 1.1** · Durable foundation  
**Depends on** — P1-06  
**Branch** — `feature/p1-07-postgres` from `develop`

## Outcome

Start PostgreSQL 17 in Compose on loopback and add Alembic migrations with async SQLAlchemy and Psycopg.

## Acceptance criteria

- [ ] Store unique repository IDs, ordered tickets, dependencies, revisions, approvals, runs, attempts, checks, reviews, provider usage, events and external operation IDs.
- [ ] Enforce one unreleased ticket per project with a partial unique index. Deduplicate command and external operation keys.
- [ ] Provide isolated test databases and a migration recovery procedure. Never reuse development data for tests.

## Verification

Apply migrations to an empty PostgreSQL database. Race two inserts for one project and prove a different project still succeeds. Test rollback and reapplication on the disposable database.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
