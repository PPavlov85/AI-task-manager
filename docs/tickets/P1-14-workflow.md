# [P1-14] Enforce ticket transitions and preserve recovery state

**Stage 1.3** · API and workflow  
**Depends on** — P1-08, P1-11, P1-13  
**Branch** — `feature/p1-14-workflow` from `develop`

## Outcome

Implement the persistent state machine using adapter interfaces and test doubles for GitHub.

## Acceptance criteria

- [ ] Claim eligible tickets in approved order after complete publication and dependency merges. Hold the project slot through QA, blocking and merge.
- [ ] Require runner evidence and QA acceptance for one candidate. Increment correction count atomically and block after the second code failure.
- [ ] Separate transient infrastructure faults from corrections. Pause cancellation and uncertain outcomes pending owner resolution.

## Verification

Test every transition in docs/architecture.md on PostgreSQL, including simultaneous claims, failed QA after correction, restart while blocked and skipped out-of-order events.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
