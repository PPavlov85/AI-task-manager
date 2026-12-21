# [P1-01] Bootstrap the Python CLI and disposable Git fixture

**Stage 1.0** · Local agent proof  
**Depends on** — None  
**Branch** — `feature/p1-01-cli` from `develop`

## Outcome

Create the smallest runnable backend package for the local proof. No accounts or external services are needed.

## Acceptance criteria

- [ ] Use Python 3.13, uv, a src layout, pytest, Ruff and mypy. Commit a lockfile and document clean setup.
- [ ] Provide a CLI that creates a temporary Git repository with a small Python module, a fixed acceptance test and a local bare remote. Print the checkout path for VS Code.
- [ ] Use a unique run directory, reject existing nonempty paths and limit cleanup to owned fixture directories.

## Verification

Run from a clean checkout twice. Prove independent paths and preserve a sentinel in a neighbouring directory. Record the initial failing acceptance test as the fixture baseline.

## Handoff

Include the ticket ID, changed paths, reproducible test commands and results, any skipped checks and remaining risks in the PR to `develop`. Follow `AGENTS.md`. Leave merge to the owner.
