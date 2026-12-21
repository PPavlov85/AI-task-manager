# [P1-23] Connect the worker to real adapters and enforce project limits

**Stage 1.6** · Autonomous execution  
**Depends on** — P1-09, P1-14, P1-17, P1-19  
**Branch** — `feature/p1-23-autorun` from `develop`

## Outcome

Run approved tickets autonomously through the full workflow with fair scheduling across registered projects.

## Acceptance criteria

- [ ] Select one active ticket per project and apply a host-wide limit. A blocked project must leave capacity for other projects.
- [ ] Track request, time, tool and spend budgets across role changes, corrections and restarts. Stop at configured limits and reconcile uncertain charges.
- [ ] After a confirmed merge, refresh the base and schedule the next eligible ticket exactly once. Send a final Manager summary.

## Verification

Run two projects concurrently with scripted models. Block one, exhaust a budget and restart the worker. Verify the other progresses without duplicate effects.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
