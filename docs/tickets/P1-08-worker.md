# [P1-08] Claim queued work and recover expired worker leases

**Stage 1.1** · Durable foundation  
**Depends on** — P1-07  
**Branch** — `feature/p1-08-worker` from `develop`

## Outcome

Implement the persistent worker process with short database transactions and a configurable host concurrency limit.

## Acceptance criteria

- [ ] Use SKIP LOCKED, renewable leases and an increasing claim generation. Commit before calling external tools.
- [ ] Reject stale worker results. Reconcile running tools and ambiguous effects before takeover. Lease expiry preserves the ticket slot.
- [ ] Implement graceful shutdown, bounded retry for safe reads and a paused state for unresolved work.

## Verification

Kill a test worker after claim and during a simulated external write. Restart and verify a single recorded effect, rejection of the old result and an intact project slot.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
