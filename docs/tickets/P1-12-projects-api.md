# [P1-12] Expose owner authentication and project settings through FastAPI

**Stage 1.3** · API and workflow  
**Depends on** — P1-07, P1-09  
**Branch** — `feature/p1-12-projects-api` from `develop`

## Outcome

Create a loopback-only single-owner API under /api/v1 with project registration and per-project model and merge settings.

## Acceptance criteria

- [ ] Provide an authenticated HttpOnly SameSite session, CSRF protection for writes, strict origins and sanitized API errors.
- [ ] Validate repository identity, target branch, board and model configuration. Default to manual merge and reject duplicate repositories.
- [ ] Require idempotency keys and expected versions on mutations. Return the original result on exact replay and HTTP 409 on conflicts.

## Verification

Cover missing auth, cross-site requests, duplicate repository, stale settings, conflicting replay and absence of secrets in OpenAPI and responses.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
