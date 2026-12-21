# [P1-16] Validate GitHub access to the target repository and Project

**Stage 1.4** · GitHub integration  
**Depends on** — P1-12  
**Branch** — `feature/p1-16-github-access` from `develop`

## Outcome

Implement GitHub REST and GraphQL clients behind HTTPX adapters with explicit read-only preflight.

## Acceptance criteria

- [ ] Resolve stable repository, branch, project, field and option IDs. Support the personal owner path and distinguish GitHub App permissions for organizations.
- [ ] Keep credentials in trusted code. Report missing permissions, rate limits and branch policy gaps without exposing tokens.
- [ ] Paginate complete results, reject ambiguous targets and avoid writes during preflight.

## Verification

Use recorded synthetic responses for pagination, a private repository, a missing Project, wrong owner, revoked credential and throttling. Verify zero mutation requests.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
