# [P1-21] Deliver the Manager chat and editable plan review

**Stage 1.5** · Manager web app  
**Depends on** — P1-13, P1-20  
**Branch** — `feature/p1-21-plan-ui` from `develop`

## Outcome

Give the owner one conversation and one complete approval screen per project.

## Acceptance criteria

- [ ] Show Manager replies, ordered tickets, descriptions, acceptance checks and dependencies. Support edits and refusal before approval.
- [ ] Show revision identity and explicit whole-plan approval. Surface concurrent edits and invalidate stale controls.
- [ ] Display publication progress and GitHub links. Disable execution until the complete revision is ready.

## Verification

Exercise keyboard navigation, empty and failed states, conflicting edits, a rejected draft and a successful revision with two tickets.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
