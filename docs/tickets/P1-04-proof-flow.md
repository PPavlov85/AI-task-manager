# [P1-04] Prove plan approval, QA rejection and one correction offline

**Stage 1.0** · Local agent proof  
**Depends on** — P1-02, P1-03  
**Branch** — `feature/p1-04-proof-flow` from `develop`

## Outcome

Connect the CLI and roles with an in-memory implementation of the workflow. Use a local Git remote to simulate merge confirmation.

## Acceptance criteria

- [ ] Show a complete draft. A refusal leaves the fixture unchanged. An approval binds to the displayed revision.
- [ ] Require both passing tests and a positive QA verdict on the same candidate. Allow one Developer correction, then block on a second failure.
- [ ] Keep the second ticket waiting until the first merge is confirmed. Print the Manager summary and a short execution trace.

## Verification

Automate refusal, first-pass success, correction success and two failures. Assert at most two Developer attempts, zero model network traffic and no second ticket on failure.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
