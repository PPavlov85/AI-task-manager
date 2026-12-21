# [P1-13] Build Manager chat and whole-plan approval

**Stage 1.3** · API and workflow  
**Depends on** — P1-08, P1-12  
**Branch** — `feature/p1-13-planning` from `develop`

## Outcome

Persist the Manager conversation, route its brief to Architect and expose the editable plan through API commands.

## Acceptance criteria

- [ ] Support project messages, revision retrieval, ticket edits, dependency validation and whole-revision approval or refusal.
- [ ] Approve one immutable revision atomically with the publication job. Editing creates a draft and pauses affected pending work.
- [ ] Require owner approval before publication and development. Only Manager responses enter the user conversation.

## Verification

Race approval with an edit, reject a cycle and replay an approval. Assert one publication job, no stale approval and no work from rejected drafts.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
