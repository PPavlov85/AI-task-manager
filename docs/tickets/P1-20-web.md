# [P1-20] Bootstrap the web app and project settings

**Stage 1.5** · Manager web app  
**Depends on** — P1-12, P1-16  
**Branch** — `feature/p1-20-web` from `develop`

## Outcome

Build the React and TypeScript application with Vite, TanStack Query, generated OpenAPI types and same-origin local development.

## Acceptance criteria

- [ ] Use Node 24, npm lockfile, strict TypeScript and documented startup. Add CI type checks, Vitest and Testing Library.
- [ ] Provide owner login, project registration, target branch, board, four model selectors, manual default, safe automatic-mode eligibility and a spending threshold.
- [ ] Render actionable preflight errors. Never store API keys in the browser or expose them through client configuration.

## Verification

Validate a clean npm ci and production build. Exercise invalid settings, authentication expiry and an unavailable board with mocked API responses.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
