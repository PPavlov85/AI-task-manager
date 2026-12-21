# [P1-24] Reconcile interruptions and provide owner recovery controls

**Stage 1.6** · Autonomous execution  
**Depends on** — P1-22, P1-23  
**Branch** — `feature/p1-24-recovery` from `develop`

## Outcome

Recover from stopped workers, sleeping laptops and ambiguous external results without replaying unsafe actions.

## Acceptance criteria

- [ ] On startup reconcile outstanding jobs, checkouts, containers, GitHub operations and provider calls. Require current ownership before writes.
- [ ] Expose auditable owner decisions for uncertain outcomes and blocked work. Preserve previous evidence, correction budget and pending approvals.
- [ ] Clean up only verified owned, completed workspaces. Document recovery of local edits, database backup and restore.

## Verification

Inject interruption before and after each external write. Assert no duplicate PR, charge retry or automatic unblocking. Restore a disposable database and verify the timeline.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
