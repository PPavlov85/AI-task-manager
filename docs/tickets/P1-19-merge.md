# [P1-19] Implement manual merge and verified automatic merge

**Stage 1.4** · GitHub integration  
**Depends on** — P1-18  
**Branch** — `feature/p1-19-merge` from `develop`

## Outcome

Protect the reviewed commit through merge and release the project slot only after GitHub confirms the result.

## Acceptance criteria

- [ ] Bind manual approval to the current PR head. Automatic mode requires explicit project opt-in, required checks and a current base enforced by the repository.
- [ ] Pass the expected head SHA to merge. Invalidate approval and evidence on head or base changes. Preserve correction count on re-verification.
- [ ] Confirm merged state and target branch independently. Reconcile lost responses, remote closures and external merges before advancing.

## Verification

Cover missing approval, stale SHA, absent protection, failing checks, successful merge with lost response and an unmerged PR returning HTTP success. Verify one slot release.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
