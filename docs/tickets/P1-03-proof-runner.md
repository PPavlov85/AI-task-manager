# [P1-03] Apply a fixture patch and run a network-isolated test

**Stage 1.0** · Local agent proof  
**Depends on** — P1-01  
**Branch** — `feature/p1-03-proof-runner` from `develop`

## Outcome

Prove a Developer change is visible in the ticket checkout and QA can run the exact candidate independently.

## Acceptance criteria

- [ ] Initially allow a patch only to the fixture module. Reject changed preimages and modifications to the acceptance test.
- [ ] Run the trusted fixture command in a disposable non-root Docker container with fixed image, network disabled, read-only snapshot, temporary output and a timeout.
- [ ] Return exit status, bounded output and candidate identity. Keep .git, host credentials and Docker socket out of the container.

## Verification

Show a red baseline and green patch, a timed-out test, and rejection of an edit outside the module. Confirm the patch is visible through git diff.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
