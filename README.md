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

## Local Git fixture (P1-01)

Full verification requires a local Linux Docker daemon and the pinned image below. Use Git, Python 3.13 and uv (tested with 0.14.0). From the repository root, install uv locally if needed and run the checks.

```sh
python3.13 -m venv .local/tools
.local/tools/bin/python -m pip install uv==0.14.0
export PATH="$PWD/.local/tools/bin:$PATH"
cd backend
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy src tests
docker pull python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
uv run --locked pytest -q
```

After setup the fixture needs no network, accounts or API keys. Run from `backend`.

```sh
checkout=$(uv run --locked task-manager)
echo "$checkout"
code "$checkout"
.venv/bin/python -m pytest -q "$checkout/test_acceptance.py"
```

The last command intentionally exits 1 with one failure in `test_add`. The initial module subtracts, so `add(2, 3)` returns -1 instead of 5. The backend tests verify this baseline on two independent runs.

Each invocation creates a private temporary directory containing `checkout` and a bare `origin.git` with the same initial commit on `develop`. Use `--destination PATH` to place the unique run under a new or empty directory. Failed setup removes only the generated run. Successful runs remain for inspection until temporary storage is cleared or you manually delete that run directory. Keep fixtures outside the controller repository.

## Isolated fixture verification (P1-03)

From `backend`, run `uv run --locked pytest -v tests/test_runner.py`. The Docker tests require the image in the local daemon cache. The runner never pulls images. Use a local Unix socket via `DOCKER_HOST` for rootless Docker. The runner uses an empty Docker client configuration to exclude saved credentials and proxy settings.

The controller supplies a dedicated checkout and the expected identity from `capture`. Only `calculator.py` can be replaced. Keep the checkout exclusive during the preimage check and atomic replacement. Pass the returned frozen candidate to both checks so later edits cannot change the QA input.

The runner calls the fixed Python acceptance function directly as UID 65534. It mounts just the two fixture files read-only, with networking disabled and temporary space in memory. The result includes a SHA-256 identity over the fixed test and module, exit code, first 8192 combined output bytes and timeout flag. A timeout defaults to 10 seconds and returns code 124. Use this proof only with the controlled fixture. Code under test shares the interpreter with the assertion and could interfere with it.

## Offline approval proof (P1-04)

From `backend`, with the Docker image above loaded, run one scenario per fresh fixture.

```sh
uv run --locked task-manager --proof success
uv run --locked task-manager --proof correct
uv run --locked task-manager --proof block
```

The CLI prints a checkout path and a full two-ticket draft. Enter the displayed approval phrase including the revision and content digest. Any other answer refuses the plan and leaves the new fixture unchanged.

- `success` passes the test and scripted QA on attempt one.
- `correct` passes the example with a hardcoded result. QA rejects it and the Developer fixes it once.
- `block` fails the Docker check twice despite scripted QA acceptance. The CLI exits 1 and leaves B waiting.

After both checks pass, inspect the fixture commit with `git show` in the printed checkout. Enter the separate merge phrase containing the commit SHA to fast-forward only the disposable bare remote. Any other answer leaves the commit local. B becomes ready only after the remote reports that SHA. The demo ends there. All role responses are scripted, real model requests are disabled and no workflow state persists across invocations.
