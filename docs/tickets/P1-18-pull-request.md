# [P1-18] Push a reviewed candidate and open one pull request

**Stage 1.4** · GitHub integration  
**Depends on** — P1-14, P1-16, P1-17  
**Branch** — `feature/p1-18-pull-request` from `develop`

## Outcome

Use trusted Git operations to publish the QA-approved feature commit and create or reconcile its PR.

## Acceptance criteria

- [ ] Verify base, head, branch ownership and the actual diff. Reject forbidden paths and stale reviews. Never force-push.
- [ ] Include the linked Issue, check evidence and QA summary in the PR. Persist external IDs and handle a lost push or PR response.
- [ ] A changed branch or unexpected closed PR pauses work. No agent receives push credentials.

## Verification

Test duplicate submission, target drift, a push timeout and a lost PR response against doubles. Exercise a dedicated test repository only when explicitly configured.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
