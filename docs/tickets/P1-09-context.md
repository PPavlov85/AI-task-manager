# [P1-09] Isolate role prompts, model choices and project context

**Stage 1.2** · Role and workspace controls  
**Depends on** — P1-06, P1-07  
**Branch** — `feature/p1-09-context` from `develop`

## Outcome

Make each execution reproducible from its approved documentation and role settings.

## Acceptance criteria

- [ ] Version prompts and tool policies. Record actual model, prompt version, project, revision, role, ticket and attempt per invocation.
- [ ] Persist one Manager thread per project. Build fresh bounded contexts for the other roles using selected files, approved decisions and prior findings.
- [ ] Apply project privacy restrictions and tool allowlists in application code. Exclude secrets, raw credentials and unrelated history.

## Verification

Use two projects with identical file names and different sentinel values. Verify isolation, bounded context, missing model rejection and predictable settings after a restart.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
