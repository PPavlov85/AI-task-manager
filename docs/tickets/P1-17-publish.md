# [P1-17] Publish approved tickets to Issues and GitHub Projects once

**Stage 1.4** · GitHub integration  
**Depends on** — P1-13, P1-16  
**Branch** — `feature/p1-17-publish` from `develop`

## Outcome

Map each approved ticket to a GitHub Issue and one Project item while preserving approval and order in PostgreSQL.

## Acceptance criteria

- [ ] Reserve operation IDs before writes. Add stable ticket markers, acceptance criteria and dependency references. Store Issue and Project item IDs.
- [ ] Reconcile uncertain results before retrying. Keep execution paused on partial publication and avoid duplicating human edits.
- [ ] Map board statuses without treating manual board moves as execution permission.

## Verification

Simulate a lost response after issue creation and another after item creation. Resume to exactly one Issue and item per ticket. Show that a card move cannot bypass approval.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
