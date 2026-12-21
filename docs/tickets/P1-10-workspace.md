# [P1-10] Create dedicated ticket checkouts and guarded file tools

**Stage 1.2** · Role and workspace controls  
**Depends on** — P1-06, P1-07  
**Branch** — `feature/p1-10-workspace` from `develop`

## Outcome

Give each active ticket a dedicated local clone visible to VS Code without touching the owner’s normal checkout.

## Acceptance criteria

- [ ] Create a unique feature branch from the configured base SHA. Store its path and base and acquire an exclusive checkout lock.
- [ ] Implement bounded list, read, search, diff and patch tools with server-selected roots. Reject traversal, symlink escapes, secret files, Git metadata and workflow changes.
- [ ] Require expected preimage hashes for patches. Preserve manual edits and retain blocked runs for review.

## Verification

Test overlapping filenames, symlink escape, file changes by VS Code, stale lease and lock conflicts. Verify no cross-project changes or host hooks execute.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
