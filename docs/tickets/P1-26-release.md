# [P1-26] Run the opt-in live acceptance trial and document local operation

**Stage 1.7** · Release validation  
**Depends on** — P1-25  
**Branch** — `feature/p1-26-release` from `develop`

## Outcome

Validate Phase 1 end to end using a dedicated private test repository and board, synthetic data and a capped OpenRouter key.

## Acceptance criteria

- [ ] Check Linux prerequisites, model support, Docker isolation, permissions and budget before starting. Avoid the controller repository and all personal development data.
- [ ] Demonstrate a reviewed change visible in VS Code, a verified manual merge, and a second ticket starting only afterward. Confirm automatic mode fails closed without protections.
- [ ] Record sanitized evidence, measured cost, version locks, remaining limitations and a runbook for start, stop, recovery, upgrade and cleanup.

## Verification

Provide the exact commits, test results and links from the authorized trial. Mark any unavailable live check as pending. Do not claim release readiness with an unverified gate.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
