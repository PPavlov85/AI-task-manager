# [P1-05] Run a capped live OpenRouter proof with per-role model selection

**Stage 1.0** · Local agent proof  
**Depends on** — P1-04  
**Branch** — `feature/p1-05-openrouter` from `develop`

## Outcome

Prove the offline chain works against the owner’s paid provider on synthetic source only.

## Acceptance criteria

- [ ] Read OPENROUTER_API_KEY from the local environment, validate configured model IDs and require an explicit live flag and finite limits.
- [ ] Run two or more distinct compatible models across the four roles. Disable unsupported routing and capture request IDs, tokens, cost when available and elapsed time per role.
- [ ] Enforce request, tool and time limits. Redact secrets and distinguish unknown cost from zero. Keep paid calls out of CI.

## Verification

Run mocked success, bad credential, rate limit and exhausted budget cases. Document one opt-in local trial with real QA evidence and record any live check that could not run.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
