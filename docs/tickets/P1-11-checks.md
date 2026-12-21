# [P1-11] Implement the trusted Docker check registry

**Stage 1.2** · Role and workspace controls  
**Depends on** — P1-03, P1-10  
**Branch** — `feature/p1-11-checks` from `develop`

## Outcome

Generalize the fixture runner into an allowlisted check service with evidence tied to a frozen Git commit.

## Acceptance criteria

- [ ] Choose commands and pinned images from trusted configuration. Accept only check IDs from agents. Reject unknown profiles.
- [ ] Run a clean read-only snapshot without network, secrets or Docker socket. Bound CPU, memory, processes, logs and duration. Drop capabilities.
- [ ] Record SHA, check ID, image digest, exit code and output digest. Distinguish check failure, infrastructure outage and timeout.

## Verification

Use a disposable image to verify no network, no source writes and no secrets. Test a failed check, unavailable image, process timeout and cleanup. Reject evidence for another SHA.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
