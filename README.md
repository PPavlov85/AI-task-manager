# AI Agent Task Manager

Local orchestration for a Manager, Architect, Developer and QA agent. The owner approves a plan, watches each change in VS Code and reviews the resulting pull request. The controller advances only after the merge is confirmed.

**Phase 1 is ready for implementation.** Start with the [architecture](docs/architecture.md), [implementation order](docs/phase-1.md) and [GitHub Issues](https://github.com/PPavlov85/AI-task-manager/issues). Each ticket includes its dependencies, branch name, acceptance criteria and verification steps. The application will be built one ticket at a time.

## Start in VS Code

```sh
git clone --branch develop https://github.com/PPavlov85/AI-task-manager.git
cd AI-task-manager
code .
```

Use [AGENTS.md](AGENTS.md) as the working agreement. Create a feature branch from `develop` for each ticket and open a PR back to `develop`. Leave merging to the owner. Reserve `main` for stable releases.

## First Codex task

> Read AGENTS.md, docs/architecture.md and docs/tickets/P1-01-cli.md. Implement only P1-01 on feature/p1-01-cli from develop. Run the acceptance checks, show the fixture path and test results, then stop for review. Keep all work offline.

Stage 1.0 uses a disposable Git repository. The first four tickets require no API keys. P1-05 is a separate, explicitly enabled live trial. Use a disposable target for the later GitHub integration tests. Keep this controller repository separate from all test targets. Never post credentials, private code or unsanitized test evidence in issues or PRs.
