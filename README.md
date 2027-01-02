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

## Opt-in OpenRouter proof (P1-05)

Use only a dedicated OpenRouter key, supplied through the local environment. Keep it outside the repository. Even free models require [OpenRouter authentication](https://openrouter.ai/docs/api/reference/authentication). Run from `backend` after the setup and Docker image pull above. The following Bash example uses a subshell and a hidden prompt to keep the key out of shell history. Disable shell tracing first.

```bash
(
  set +x
  read -rsp 'OpenRouter key: ' OPENROUTER_API_KEY
  echo
  export OPENROUTER_API_KEY
  export OPENROUTER_MANAGER_MODEL=google/gemma-4-26b-a4b-it:free
  export OPENROUTER_ARCHITECT_MODEL=z-ai/glm-5.3:free
  export OPENROUTER_DEVELOPER_MODEL="$OPENROUTER_MANAGER_MODEL"
  export OPENROUTER_QA_MODEL="$OPENROUTER_ARCHITECT_MODEL"
  .venv/bin/task-manager --live --budget-usd 0
)
```

With a zero budget the CLI requires explicit `:free` IDs, checks [catalog prices and capabilities](https://openrouter.ai/api/v1/models) before each model request, and sets zero prompt, completion and request price ceilings. Availability can change. If a model disappears, select another compatible free ID. Provider fallback is disabled. A positive budget is a separate paid opt-in and requires a dedicated non-resetting [provider key limit](https://openrouter.ai/docs/api/reference/limits) no larger than the specified cap. Avoid BYOK and shared keys. Provider enforcement governs in-flight costs.

The Manager and Architect run before the first approval prompt. Review the complete two-ticket draft and type its approval phrase to authorize Developer and QA on the synthetic addition task. Inspect the printed checkout and QA evidence before confirming the separate disposable merge. No project files, checkout paths, Git data or raw test logs are sent. The proof sends the synthetic task, structured role outputs, proposed module, test exit code and candidate digest. Treat generated source as untrusted.

Each role prints JSON with its model, request ID, token counts, elapsed milliseconds, HTTP status and reported USD cost. A null cost is unknown and stops the trial. Reconcile ambiguous responses before another invocation. There are at most six inference requests, one output tool per request, no executable agent tools, 1024 generated tokens per call, 30 seconds per role call and 120 seconds total provider time. No automatic retries. CI and normal tests use no live credentials.

### Verification record

The automated four-role trial used mocked HTTP responses, a real Docker test and a local bare Git remote. The test required a passing exit code and a QA verdict citing the exact candidate digest. It also checked the simulated merge. On 22 December 2026 the authenticated zero-budget trial stopped before a draft was produced. Manager requests to Gemma 4 26B, Gemma 4 31B and GLM 5.3 returned HTTP 429. Nemotron 3.5 Lightning, Liquid LFM 3 1.7B and Intellect 4 returned HTTP 404. The latter two explicitly reported data-policy restrictions. No privacy policy was relaxed. Individual costs were unavailable. The provider reported zero aggregate key usage after the attempts.

### Live verification on 22 December 2026

The owner authorized a non-resetting USD 0.10 cap. To reproduce with a dedicated capped key, use the same local setup above with `openai/gpt-4.1-nano` for Manager and Developer and `google/gemini-2.5-flash-lite` for Architect and QA. Use `--live --budget-usd 0.10` only with explicit spending approval.

The first draft incorrectly required subtraction. Refusal left the checkout clean. After clarifying the prompts, the owner approved revision 1 (`2278beb7a04b`). The Developer changed only calculator.py. Docker exited 0 and Gemini QA accepted candidate `7ba5ea62e492fd81cab3662cb886a6dcac6dd0067ad01ceb296907c8ffcec4d4` on attempt one. The local bare remote confirmed commit `45e2d65a792e9f60bea893b7da939af1ca838690` before B became ready. B did not run.

| Draft | Role | Input tokens | Output tokens | Elapsed ms | USD |
|---|---|---:|---:|---:|---:|
| Refused | Manager | 91 | 50 | 1802 | 0.0000291 |
| Refused | Architect | 205 | 111 | 760 | 0.0000649 |
| Approved | Manager | 108 | 37 | 2626 | 0.0000256 |
| Approved | Architect | 213 | 117 | 1102 | 0.0000681 |
| Approved | Developer | 155 | 42 | 1873 | 0.0000323 |
| Approved | QA | 249 | 84 | 879 | 0.0000585 |

Reported total for six calls was USD 0.0002785. The proof uses synthetic source only. Review each plan for correctness even when it passes schema validation.

## Backend foundation (P1-06)

From the repository root with Git, Make, Docker and uv 0.14.0 on PATH, run `make quality`. The first run downloads Python 3.13 if needed, locked dependencies and the pinned fixture image. PR CI runs the same command with read-only repository access. The test phase uses offline uv, scripted models and mock HTTP responses. No OpenRouter key or database is required.

The CLI assembles the proof with local workspace, runner and agent adapters. The application workflow depends on interfaces and domain values. The domain uses only the Python standard library. The API and worker `--check` commands validate settings and exit.

Settings come from the process environment. The optional root `.env.example` shows defaults. The API port accepts 1–65535, the polling interval accepts positive values up to 3600 seconds and the Docker timeout accepts positive values up to 30 seconds.

```sh
backend/.venv/bin/task-manager-api --check
backend/.venv/bin/task-manager-worker --check
backend/.venv/bin/task-manager
TASK_MANAGER_CHECK_TIMEOUT=invalid backend/.venv/bin/task-manager-worker
```

The last command intentionally exits nonzero and names the invalid variable without displaying its value.

## Local persistence (P1-07)

With Docker Compose v2 and uv available, run from the project root.

```sh
make db-up
make db-migrate
(cd backend && uv run --locked alembic current)
make quality
```

Compose starts a pinned PostgreSQL 17 image at `127.0.0.1:55432`. The development user and database are both `task_manager`. Make creates a private random password in ignored `.local/pg-password` on first start. Keep that file for the lifetime of the named volume. Changing it alone will not rotate an initialized database password. `make db-down` stops the service and retains the data volume.

The quality command needs no running development service. It caches the pinned PostgreSQL image and runs the database test against a separate container with temporary storage, a random loopback port and its own password. The test passes its own SQLAlchemy connection to Alembic and exercises upgrade, same-project contention, independent projects, key deduplication, release, downgrade and reapplication. To repeat only that test after setup, run `cd backend && uv run --locked pytest -q tests/test_postgres.py`.

### Migration recovery

1. Stop writers. Before migrating an existing database, create a protected backup outside Git. From the project root, run `(umask 077 && set -C && docker compose exec -T db pg_dump -U task_manager -d task_manager -Fc > .local/before-migration.dump)`. Use a fresh filename for each backup. Check that the dump completed successfully and test restoration in a separate empty database before relying on it.
2. On failure, inspect `docker compose ps` and run `uv run --locked alembic current` and `uv run --locked alembic history` from `backend`. Revision 0001 uses transactional DDL. If the previous schema and revision are intact, correct the cause and retry `make db-migrate` from the root.
3. If the schema and revision disagree, keep writers stopped. Restore the verified backup into a clean, separate PostgreSQL 17 database with `pg_restore --exit-on-error --single-transaction`. Verify the revision and project records before switching over. Avoid stamping a failed migration as complete.
4. Downgrading 0001 to base drops all application tables. Exercise that path only on the disposable database through the integration test. Never downgrade development to clear a test failure.

## Persistent local worker (P1-08)

Run from the root of one editable checkout on Linux. Stop any previous worker before migrating.

```sh
make db-up
make db-migrate
backend/.venv/bin/task-manager-worker --check
backend/.venv/bin/task-manager-worker
```

The foreground worker polls until Ctrl+C or SIGTERM. Shutdown stops polling, drains claims already in flight and keeps renewing their leases. A host lock in `.local/worker` enforces one supervisor per installation. Use one controller checkout per host. The supervisor runs up to `TASK_MANAGER_WORKER_CONCURRENCY` jobs at once (1–16, default 2). The default lease is 30 seconds, configurable from 1 to 3600 with `TASK_MANAGER_WORKER_LEASE_SECONDS`. Renewal runs every third of the lease period.

Only jobs of kind `proof` have a tool implementation at this stage. This local simulation records a receipt under `.local/worker`. It runs inside the worker, so terminating the process also stops the tool. There are no provider calls, GitHub writes or detached runners. Unsupported jobs pause for review.

PostgreSQL claims eligible rows using `SKIP LOCKED`. A claim increments the generation and commits before tool work. The worker holds an exclusive project lock and commits the external operation ID before dispatch. After expiry, the new generation checks any previous receipt under the same lock. An exact match confirms the operation without dispatching it again. A missing receipt after dispatch, busy workspace or unresolved read pauses both job and run. Only transient read errors are retried, at most twice. Completion and pause require a matching owner, generation and unexpired database lease. None of these transitions releases a project slot.

For a paused job, stop the worker and inspect `jobs.pause_reason`, `jobs.operation_id`, the corresponding `external_operations` row and the local receipt. Preserve the receipt directory. Leave ambiguous work paused until the owner reconciles the actual outcome. Do not clear the lease or replay a write to resolve ambiguity. Downgrading 0002 loses dispatch links and pause reasons.

After `make quality`, repeat the isolated crash and lifecycle tests with `cd backend && uv run --locked pytest -q tests/test_worker.py tests/test_postgres.py`. The tests kill only their own spawned processes and advance lease expiry in the disposable database.

## Project-scoped role context (P1-09)

Apply revision 0003 with `make db-migrate`. The application entry point `task_manager.application.context.invoke` accepts a context store, a trusted model gateway and a request containing project, run, attempt and role. Only Manager accepts a user message. The PostgreSQL store derives the ticket and revision from the active run, requires the latest plan decision to be approval and checks attempt membership before any model call.

The first invocation snapshots the ticket, approved decisions, selected file excerpts, role models, project permissions and hashes of the checked-in prompt and tool definitions. Model changes apply to new runs. Permissions can narrow during a run. A changed prompt or tool definition stops an incompatible snapshot. Configure `projects.models` by role and `projects.role_policy` with exact lists, for example

```json
{
  "files": ["src/calculator.py"],
  "architect": ["read"],
  "developer": ["read", "patch"],
  "qa": ["read", "check"],
  "remote_models": []
}
```

Only approved text from `tickets.selected_files` and `tickets.decisions` belongs in the plan. File keys are labels for approved excerpts. This layer does no filesystem reads. The application intersects role and project permissions. Tool adapters must call `Context.authorize` before dispatch. The role gateway registers no executable file tools. Remote access defaults to denied and requires separate owner authorization and budget controls before connecting paid providers.

Only Manager receives recent turns from its project thread. Other roles start fresh. Developer and QA receive prior findings for that run. QA also receives current-attempt checks. The combined instruction and payload limit is 16 KiB, with up to 1024 bytes per selected file and 512 bytes per finding, test excerpt or prior turn. Oversized contexts fail closed. Sensitive filenames are excluded and common credential patterns rejected. Pattern checks cannot identify every possible secret, so review inputs before approval.

Invocation records store requested and reported models separately, versions, scope, permitted tools and a payload digest. A missing reported model means no completed response was recorded. To verify offline after setup, run `cd backend && uv run --locked pytest -q tests/test_context.py tests/test_postgres.py::test_project_context`.

## Ticket workspaces (P1-10)

Apply revision 0004 with `make db-migrate`. In the controller, construct `Checkout(WorkspaceStore(db), workspace_root, repositories)` with a private absolute root outside the controller and source repositories. The trusted repository map associates numeric repository IDs with local Git sources. The scheduler supplies a live worker claim and current role invocation ID. Use `async with checkout.open(claim, invocation) as tools` to hold the exclusive run lock. Open `tools.path` in VS Code with Restricted Mode enabled.

The first open reserves a path and unique feature branch in PostgreSQL, then clones the committed source at the full `ticket_runs.base_sha`. Local uncommitted changes stay in the owner's checkout. Git runs with isolated configuration and disabled hooks. Reopening retains the same branch and working files. The approved ticket selection, current project policy, role permissions, invocation, worker generation and lease constrain access.

- `await tools.list_files()` lists readable selected names using read permission. `await tools.search(query)` returns matching paths for a literal query of 1–128 characters. Both scan at most 64 files.
- `await tools.read(name)` returns UTF-8 text and its SHA-256 digest. `await tools.diff(name)` compares a selected file with the configured base. Files and diff output are limited to 32 KiB and diff inputs to 2048 lines each.
- `await tools.patch(name, expected, replacement)` replaces an existing regular file using its expected digest. It rechecks content and file identity immediately before atomic replacement. A conflicting save pauses the run and retains the checkout. Avoid simultaneous editing during writes because external editors do not participate in the controller lock.

The tools exclude hidden paths, links, Git metadata, workflow paths and common credential names and content. They operate on explicitly approved files. Review selections for secrets that pattern matching cannot identify. If the run pauses, inspect the stored checkout and reconcile any manual changes before resuming. No checkout cleanup runs on failure.

After setup run `cd backend && uv run --locked pytest tests/test_workspace.py tests/test_postgres.py::test_workspaces -q` for focused verification.

## Trusted Docker checks (P1-11)

Apply migration 0005 with `make db-migrate`. The controller freezes a full Git commit in `attempts.candidate_sha` before verification. In an open ticket checkout the agent-facing call is `await tools.check("python.syntax")`. The agent supplies only the check ID. Commands and image digests come from the controller's registry in `backend/src/task_manager/adapters/runner/registry.py`.

| ID | Behavior |
| --- | --- |
| `fixture.add` | Run the controller's fixed addition test against the committed calculator module. |
| `python.syntax` | Compile the selected Python sources in memory. |
| `python.unittest` | Run standard-library test discovery. Finding zero tests fails. |

Before the first invocation, include the approved IDs in the project's `role_policy.checks` list, for example `["python.syntax","python.unittest"]`. Grant the role read and check permissions. The snapshot contains only selected, still-allowed regular UTF-8 blobs from the frozen commit, up to 64 files of 32 KiB each. Select all required modules and tests. The pinned Python image has no project dependency installation step. Hidden paths, detected credentials and links are rejected. Keep the host Docker daemon local and pre-pull the image with `make quality`.

Checks use the same disposable non-root sandbox as the fixture. The time budget includes Git extraction. The runner retains at most 8192 combined output bytes. Registry evidence stores the SHA-256 digest of that bounded output, not raw logs. The database rechecks the active lease, scope, current permissions and candidate before inserting evidence. QA receives the check ID, image digest, outcome, candidate, exit code and output digest. Older rows lack registry provenance.

A nonzero test result is a failure. Timeout uses code 124 with the timeout flag. Docker launch errors (125–127), lost infrastructure and unavailable images are infrastructure outcomes. Investigate those before retrying. Treat test code as untrusted. Container isolation does not guarantee that a repository's own tests are meaningful.

After setup run `cd backend && uv run --locked pytest tests/test_registry.py tests/test_postgres.py::test_workspaces tests/test_runner.py -q`.

### Local projects API (P1-12)

Run `make db-up` and `make db-migrate`. Use a random owner token from a password manager with at least 32 printable ASCII characters excluding spaces. Run in Bash with tracing disabled.

```bash
(
  read -rsp 'Owner token: ' TASK_MANAGER_OWNER_TOKEN
  echo
  export TASK_MANAGER_OWNER_TOKEN
  backend/.venv/bin/task-manager-api
)
```

Use `http://127.0.0.1:8000/api/v1` by default. Every write needs the exact Origin `http://127.0.0.1:8000`. POST to `/session` with `Authorization: Bearer <owner token>`. Keep the HttpOnly cookie and send the returned `csrf` value as `X-CSRF-Token` on project writes. Signing in again, restarting the API or reaching one hour invalidates the session. Use a trusted local machine only.

GET `/openapi.json` for schemas and GET `/projects` for current versions. Supply a new `Idempotency-Key` for each project command. Reuse it for retries with the same validated input. POST `/projects` with a numeric GitHub repository ID and initial settings, for example

```json
{
  "repository_id": 123,
  "expected_version": 0,
  "target_branch": "develop",
  "board_id": "PVT_example",
  "models": {
    "manager": "provider/model",
    "architect": "provider/model",
    "developer": "provider/model",
    "qa": "provider/model"
  }
}
```

PUT `/projects/{project_id}` replaces settings. Omit repository_id and use the current version. Omitted merge_mode defaults to manual. Choosing automatic records a preference only. Registration checks formats locally. Remote existence, permissions, model availability and merge enforcement belong to later integrations.

### Manager chat and plan review (P1-13)

Use the authenticated API above under `/api/v1/projects/{project_id}`. Send the current project `expected_version` and a new idempotency key with each write. Each successful command returns the new project version, plan revision and status. On HTTP 409, reload the project and revision before deciding again.

- POST `/messages` with `message` to create a draft. GET `/messages` returns the owner and Manager turns and latest revision number.
- GET `/plans/{revision}` to review the ordered tickets. PUT the complete edited `tickets` list plus `expected_version` to the latest revision. This creates a new draft and pauses queued publication and ready work. Prior ticket content stays available.
- POST `/plans/{revision}/approve` or `/plans/{revision}/refuse` with just `expected_version`. Only approval of the current draft queues a publication job.

The default offline PydanticAI script treats each requirement line as a ticket. It sends the Manager brief to the Architect without remote inference. Review and refine the draft before approval. Publication jobs are durable in PostgreSQL. GitHub dispatch and ticket scheduling are separate integration steps.

### Ticket workflow (P1-14)

The PostgreSQL `Execution` adapter claims the first eligible ticket in plan order. It requires the latest approved revision, a completed publication job (`done`), an Issue and Project item on every ticket, merged dependencies and a nonempty trusted `role_policy.checks` list of registered check IDs. A new project stays idle until these prerequisites are configured.

Each transition takes the previously read run snapshot. A stale snapshot or an inapplicable event returns `None`. Reload with `get(run_id)` before acting again. Only confirmation of the reviewed merge releases the slot. Infrastructure faults, cancellation and uncertain outcomes retain the slot until owner resolution. If a PR drifts, restore the reviewed head and recheck against the refreshed base, or use the remaining correction for new code.

The workflow accepts GitHub observations through an interface. The PostgreSQL test supplies scripted observations and runner evidence. Live publication, PR creation and merge dispatch are separate tickets.

```bash
cd backend
uv run --locked pytest -q tests/test_postgres.py::test_workflow
```

### Job status and live events (P1-15)

After `make db-migrate`, use the owner session under `/api/v1/projects/{project_id}`. Plan approval returns a stable `job_id`. GET `/jobs` lists publication, run and worker IDs for the project. GET `/jobs/{job_id}` returns one current status. IDs are scoped to the project.

Open GET `/events` with a same-origin EventSource. Listen for named `job` and `usage` events. Each SSE `id` is a PostgreSQL sequence number. On reconnect, `Last-Event-ID` resumes strictly after that number. Keep the last displayed ID per project to deduplicate on a fresh page load. Other projects and rolled back transactions can leave gaps in the global numbering. Closing the stream only stops the reader. A new login or session expiry ends the old stream.

Usage summaries contain role, token counts, elapsed milliseconds, retry count and provider-reported USD cost as a decimal string. Unknown measurements are null. The stream excludes raw tool output, prompts and provider identifiers. Jobs and usage created before migration have no generated event history. The reader polls every half second when idle.

Run the loopback disconnect and replay test with a local Docker daemon and the PostgreSQL image from `make quality`.

```bash
cd backend
uv run --locked pytest -q tests/test_postgres.py::test_event_replay
```

### Read-only GitHub preflight (P1-16)

Run this explicitly from the trusted controller checkout after setup. The owner must own both the repository and the Project. Use the Project number from its URL. The example uses a personal Project, a dedicated user token and a hidden Bash prompt. Disable shell tracing first.

```bash
(
  read -rsp 'GitHub user token: ' TASK_MANAGER_GITHUB_USER_TOKEN
  echo
  export TASK_MANAGER_GITHUB_USER_TOKEN
  backend/.venv/bin/python -m task_manager.adapters.github octo example develop 3
)
```

For an organization, add `--organization` and supply a GitHub App installation token through `TASK_MANAGER_GITHUB_INSTALLATION_TOKEN` instead. Check the installation's repository selection, Contents, Issues, Pull requests and organization Projects permissions separately. Inspecting classic branch protection can require Administration read access. See GitHub's [Projects authentication guide](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-api-to-manage-projects) and [branch protection permissions](https://docs.github.com/en/rest/branches/branch-protection).

Use `--repository-id` and `--project-id` to compare against saved identities. The default field is Status with Todo, In Progress and Done options. Override it with `--field` and one `--option` per required value.

The command issues REST reads and a fixed GraphQL query. It reports repository and ref IDs, head SHA, Project and field IDs, option mappings and detected gaps. Exit 1 indicates a lookup or access failure. Exit 2 with JSON means the target resolved with gaps. Exit 0 means no gap was detected by these reads. Read access cannot establish every write grant or effective ruleset. Recheck permissions and branch policy before any later write. No repository or Project settings are saved.

Run the synthetic suite without credentials using `cd backend && uv run --locked pytest -q tests/test_github.py`.

### Publish an approved revision (P1-17)

This explicit worker command **writes to GitHub**. Use a dedicated test repository and Project for integration testing. Run `make db-migrate`, verify the target with the P1-16 preflight and supply the corresponding credential only to the trusted process. Publication needs Issue and Project write access. For an organization installation add `--organization`. The current worker uses the default Status field and Todo, In Progress and Done options.

```bash
backend/.venv/bin/python -m task_manager.worker.publish LOCAL_PROJECT_ID REVISION OWNER REPOSITORY PROJECT_NUMBER
```

The worker checks the latest whole-plan approval and registered repository and board IDs. It publishes tickets in plan order, using stable ticket IDs for dependency references. It preserves existing Issue bodies and board positions. A Done card cannot approve a revision, confirm a merge or release a dependency. The recorded board status is a snapshot at publication.

Repeat the same command after interruption. The worker reconciles Issue markers, saved node IDs and linked Project items before creating anything. A prepared operation can still dispatch. A pending operation with no visible result requires owner investigation and stays paused. A completed publication returns without writing again. Reusing a ticket ID across revisions preserves its Issue, so review changed requirements against the existing Issue manually.

Run the offline lost-response test with `cd backend && uv run --locked pytest -q tests/test_postgres.py::test_publish`. It uses a disposable PostgreSQL container and a synthetic GitHub transport.

### Submit a reviewed candidate (P1-18)

This explicit controller command pushes a Git commit and opens a GitHub pull request. Use only a configured test repository and Project with reviewed CI permissions. Supply the P1-16 user or installation credential to the trusted process. Add `--organization` for installations. The workspace root must be the same parent directory used by the checkout adapter.

```bash
backend/.venv/bin/python -m task_manager.worker.pull_request RUN_ID WORKSPACE_ROOT OWNER REPOSITORY PROJECT_NUMBER
```

Submission requires a published ticket, current passing runner evidence and an accepting QA review for the exact commit. The controller accepts a clean, owned feature branch with one candidate commit directly atop the recorded base. It checks paths and content again in an isolated bare repository before pushing the SHA without force. The PR links the Issue and includes check digests and QA verdict.

Repeat the command to reconcile a pending submission or inspect an awaiting PR. The controller checks operation records, branch tips, PR identity and its operation marker. It retains the project slot on drift, unexpected closure or unresolved outcomes. Review paused runs before owner resumption. No merge is performed.

Run `cd backend && uv run --locked pytest -q tests/test_postgres.py -k 'pull_submission or forbidden_diff'` for local verification with disposable Git repositories, PostgreSQL and HTTPX doubles.

### Manual and automatic merge (P1-19)

This trusted controller command can **merge a GitHub pull request**. Supply the P1-16 user or installation credential only to the controller. Use `--organization` for installations. Review the PR and full SHA first. The default manual mode records the owner's explicit approval of that SHA.

```bash
backend/.venv/bin/python -m task_manager.worker.merge RUN_ID OWNER REPOSITORY --approve REVIEWED_HEAD_SHA
```

Omit `--approve` to use an existing matching approval or the project's automatic policy. Automatic authorization requires explicit project opt-in, visible classic branch protection with required checks, strict up-to-date enforcement and administrator enforcement. Ruleset-only protection cannot currently authorize automatic dispatch. Both paths require fresh runner and QA evidence, a clean GitHub merge state and a successful head check rollup.

The worker reserves one operation and sends GitHub the expected head SHA. Rerunning the command in `confirming` only reads the outcome. It releases the slot after verifying the stored PR identity, merged state, intended branch, merge parents and target ancestry. This supports merge commits. A changed head or base invalidates prior evidence and approval. Re-verification retains the correction count. Unexpected closure or an external merge pauses the run for owner review.

Run `cd backend && uv run --locked pytest -q tests/test_postgres.py::test_merge` with disposable PostgreSQL and synthetic HTTP responses.

### Web workspace (P1-20)

Use Node 24 (the exact version is in `frontend/.nvmrc`), Python 3.13, uv and Docker. From the repository root, build before starting FastAPI so it can mount the web assets.

```bash
(cd backend && uv sync --locked)
make db-up
make db-migrate
(cd frontend && npm ci && npm run build)
```

With shell tracing disabled, start the API in a subshell. Use a random owner token of at least 32 printable ASCII characters without spaces. Keep GitHub credentials in the trusted API process. For an organization, substitute `TASK_MANAGER_GITHUB_INSTALLATION_TOKEN` for the user credential below.

```bash
(
  read -rsp 'Owner token: ' TASK_MANAGER_OWNER_TOKEN
  echo
  read -rsp 'GitHub user token: ' TASK_MANAGER_GITHUB_USER_TOKEN
  echo
  export TASK_MANAGER_OWNER_TOKEN TASK_MANAGER_GITHUB_USER_TOKEN
  backend/.venv/bin/task-manager-api
)
```

Open [the local workspace](http://127.0.0.1:8000/) and sign in with the owner token. Never enter a GitHub or OpenRouter key in the UI. For development, run `cd frontend && npm run dev` in another terminal. Vite watches and rebuilds the assets. Refresh the browser after a rebuild. The API and UI share the same loopback origin.

Enter the repository as `owner/repository`, its target branch and the number from the GitHub Project URL. Verify access before saving. Verification is bound to the session and target for five minutes. Automatic merge requires a clean preflight and the worker independently checks again before merging. Manual approval is the default. Model suggestions are editable examples. Model availability is not checked here. The USD threshold is stored in integer cents and defaults to zero. Saving settings does not initiate inference or change a provider-side cap.

Run `cd frontend && npm run types && npm test && npm run build` to regenerate the OpenAPI contract from the installed backend, run Vitest and check strict TypeScript before bundling. Commit `src/schema.ts` with API changes. CI checks the generated file for drift. Run `make quality` from the repository root for the backend.

### Manager chat and plan review (P1-21)

Open a registered project in the workspace and select **Manager & plan**. Each message starts a new draft. The offline Manager script treats separate requirement lines as separate tickets. The conversation contains only owner messages and Manager replies.

Use **Edit tickets** to change descriptions, acceptance checks, dependencies or ordering. Saving creates a new revision. Refusal leaves execution locked and allows a revised draft. To queue publication, review every ticket, select the confirmation checkbox and approve the entire numbered revision. A concurrent change disables stale controls. Copy any unsaved edits you want to keep before reloading the latest plan.

The screen refreshes every four seconds while open. It shows the publication job state, mapped ticket count and links for projects with GitHub details. Approval queues the publication job described in P1-17. Execution stays locked until the approved revision has a completed job and every ticket has an Issue and a Project item. The screen does not start a worker.

Run `cd frontend && npm test && npm run build` for component tests and strict TypeScript checks. Run `make quality` at the repository root for the authenticated planning view and publication recovery tests.

### Execution monitor (P1-22)

Run `make db-migrate` with the local database running, rebuild the web app with
`cd frontend && npm run build`, then start the API as above. Select a project
and open **Execution**. The latest 100 project events appear newest first.
Spend covers all recorded project calls. Calls without prices are counted
separately. Older candidates may lack file counts until validated again.

The browser resumes the event stream with Last-Event-ID and replaces its view
from a consistent snapshot on reconnect, on changes and every 15 seconds.
Controls remain disabled while disconnected or refreshing. Pause and Cancel
attempt retain the project slot. Cancellation fences future dispatch and stale
results. It cannot undo external requests already sent. Reconcile outstanding
work before choosing **Resolve and resume**. The initial implementation gets up to three automatic corrections. The Developer receives the latest failed check or QA feedback. After three failures the Architect, or an authorized Manager if no Architect is configured for execution, can direct one final repair or request an owner decision. When the reviewer asks a question, answer it in **Execution → Send feedback to Developer**. This authorizes the same single directed repair. Every call uses the project budget and every new commit needs checks and QA. Spending accumulates across tickets.

Check the full SHA, diff counts, checks and QA before using **Merge displayed
head**. This records approval for that commit and requests merge when GitHub
checks permit. The API uses the configured server GitHub credential. A changed
head or base invalidates evidence and requires fresh verification. Only a
confirmed merge releases the slot.

Verify with `make quality` and `cd frontend && npm run types && npm test && npm run build`.

### Autonomous worker (P1-23)

The default worker remains the local queue demonstration. Run `make db-migrate`
and `cd backend && uv run --locked task-manager-worker --autorun --check`
to check installation without starting execution. No project is enrolled by
migration. With the worker stopped, register the repository, verify the target
and set models and a positive spending threshold in project settings.
Configure worker permissions for each authorized project in PostgreSQL.
With `remote_roles`, each listed role can use its model from Settings. The worker
captures the selected models at the first successful context preparation for a run.
Revoking a role blocks further dispatch. Optional review by the Architect or Manager
requires including that role too. Projects without `remote_roles` retain their
existing `remote_models` restrictions. Provider availability, supported features,
privacy requirements and spending checks still apply.

```sql
BEGIN;
UPDATE projects SET role_policy = '{
  "files":["calculator.py"],
  "checks":["python.syntax"],
  "developer":["read","patch"],
  "qa":["read","diff","check"],
  "remote_roles":["developer","qa"]
}' WHERE id=1;
INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit)
VALUES (1, 12, 64, 900);
COMMIT;
```

With explicit permission for live inference and GitHub writes, supply a
dedicated provider-capped OPENROUTER_API_KEY and the appropriate GitHub
credential described above through the worker environment. Run
`cd backend && uv run --locked task-manager-worker --autorun`.
This mode can publish approved plans, send selected source off-host, create
branches and PRs, and merge under the configured merge policy. The application
checks reported project spend before dispatch. One call can cross the
threshold. Use the provider-side key cap for a hard monetary ceiling.
No fallback routes or automatic SDK retries are enabled.

TASK_MANAGER_WORKER_CONCURRENCY defaults to two concurrent projects. Run one
controller per host. The host lock spans the polling loop. Each turn handles one
workflow step in least-recently-served order. Paused, blocked and pending manual
approval runs keep their ticket slot and free host capacity. After a confirmed
merge the next claim uses a fresh GitHub base. The Manager thread gets one
completion message derived from confirmed merges per revision.

Checkouts live under `~/.local/share/task-manager/checkouts`. Explicit ticket
file selections narrow the project allowlist. Keep selections small enough
for the 16 KiB role context. This first adapter replaces one existing selected
text file per Developer attempt. Checks run on the frozen commit using the
trusted registry. QA receives the actual diff and check evidence.

#### Accounting and recovery

The three legacy limit columns are ignored. Request, tool and runtime counters are informational and persist across tickets, corrections and restarts. Requests
are reserved before inference. Tools count selected reads, diffs, required
checks, patches and PR or merge steps. Reservations are conservative if a
step fails. Time counts active turns, including interruption until recovery.
Inspect accounting with the worker stopped.

```sql
SELECT project_id,requests,tools,elapsed,stopped,pending FROM worker_limits;
SELECT project_id,worker_invocation,request_id FROM provider_usage
WHERE worker_invocation IS NOT NULL AND cost_usd IS NULL;
```

For an uncertain charge check provider records first. Use the pending or
unpriced invocation ID and the verified USD amount with
`cd backend && uv run --locked task-manager-worker --reconcile INVOCATION USD`.
Use zero only for a verified zero charge. An unresolved amount keeps the
project stopped. For a budget stop, review the project, authorize any increase,
save the spending threshold in Settings and choose Resume execution in Execution.
Preserve accumulated counters. Inspect local and remote effects before
resolving a paused run in Execution. Restart the worker afterward.

Run `make quality` for the offline suite or, with the test images loaded,
`cd backend && uv run --locked pytest -q tests/test_postgres.py tests/test_openrouter.py -k 'autorun or worker_inference'`.
The scenario uses disposable PostgreSQL, local Git, Docker and scripted providers.

### Interruption and owner recovery (P1-24)

Apply `make db-migrate` with the worker stopped. Keep a single controller
installation and a single local Docker daemon. On startup the worker takes
the host lock, checks expired job leases against durable receipts and leaves
live leases alone. Autorun additionally checks enrolled projects, checkout
locks, branch and commit identity, recorded runner containers, outstanding
GitHub writes and provider accounting. Only containers matching both a
stored name and ownership label can be retired. A pending merge is checked
by reading GitHub again. An open PR alone cannot confirm a merge.
Neither a missing receipt nor an invisible GitHub effect proves that a
request failed.

In **Execution**, check the run, exact commit and evidence. **Record decision
to keep on hold** leaves the project occupied. Use **Resolve and resume**
only after reconciling outstanding effects. After restoring the original base
and reviewed head, **Reverify restored commit** requires new checks and QA.
It preserves prior evidence and the correction count. Runs blocked under the old one-correction rule stay on hold until the owner selects **Continue automatic corrections**. The first correction still counts. A rejected directed repair stays blocked. Owner decisions include the prior version and are available
in the monitor and `recovery_log`. A stale page cannot authorize another run.

With the worker stopped, run recovery commands from `backend`. Review the
following records in PostgreSQL first.

```sql
SELECT id,project_id,state,reason,workflow_version,checkout_path,feature_branch,
       base_sha,approved_sha,runner_token FROM ticket_runs WHERE released_at IS NULL;
SELECT project_id,operation_key,state FROM external_operations WHERE state <> 'confirmed';
SELECT project_id,run_id,decision,invocation,amount,recorded_at FROM recovery_log
ORDER BY id DESC LIMIT 50;
```

- For missing provider responses or unknown prices, follow **Accounting and recovery** above. Reconciliation records the verified amount. Resume separately.
- For interrupted publication, check Issue markers and board membership. After startup has confirmed outstanding writes, `uv run --locked task-manager-worker --resume-publication PROJECT REVISION` queues the latest approved paused revision. Unresolved writes prevent this. Never delete operation records to force a retry.
- For local edits, stop editors and copy the entire checkout, including Git metadata and untracked files, to a private backup outside the checkout root. Inspect `git status --ignored`, `git diff`, `git diff --cached` and `git log -1`. Preserve any new commits separately. Restore the recorded branch, exact commit and clean file contents from a trusted copy. Keep the original ownership marker. If identity cannot be verified, leave the run paused. Restart to recheck the checkout before resuming.
- To retire a completed run use `uv run --locked task-manager-worker --archive RUN_ID`. This moves an owned clean checkout with a confirmed merge into `~/.local/share/task-manager/archive/<checkout-id>/checkout`. It refuses edited, ignored, unmarked or unfinished workspaces. Pre-migration workspaces lack a marker. Retain them for manual review. If interrupted after the move, preserve the archive and inspect both locations before taking further action.

#### Backup and restore

Stop the API and worker and back up the checkout and receipt directories
alongside the database. Keep files private and encrypted off-repository.
From the repository root with Compose PostgreSQL running, use a new filename.

```sh
umask 077
backup="$HOME/task-manager-$(date +%Y%m%d-%H%M%S).dump"
docker compose exec -T db pg_dump -U task_manager -Fc task_manager > "$backup"
docker compose exec -T db pg_restore --list < "$backup" > /dev/null
```

Restore first into a new empty database. Keep automation stopped. Use the
matching application and schema version and compare the timeline, approvals,
active slots, outstanding operations and charges against the original.

```sh
docker compose exec -T db createdb -U task_manager task_manager_restore
docker compose exec -T db pg_restore --exit-on-error --single-transaction -U task_manager -d task_manager_restore < "$backup"
docker compose exec -T db psql -U task_manager -d task_manager_restore -c 'SELECT project_id,sequence,kind,created_at FROM events ORDER BY sequence DESC LIMIT 20'
```

For cutover, disconnect all clients and rename the original database to an
unused backup name via `psql -U task_manager -d postgres`. Rename the verified
restore to `task_manager`. Retain the original for rollback. Restore matching
local workspaces and receipts. Check external writes and spending **since
the backup** independently before enabling automation. A snapshot cannot
record later requests. Never run two controllers against the same projects.

Run `make quality` for interruption and restore coverage. The restore test
dumps a disposable database, restores into another database in the test
container and compares the timeline, holds, job receipts and pending effects.

### Repeatable offline browser validation (P1-25)

From the repository root on Linux with Git, local Docker, Node 24, Python
3.13 and uv installed, run

```sh
make e2e-setup && make e2e
```

Setup downloads locked dependencies and the two digest-pinned images when
needed. It uses Google Chrome if available and otherwise installs Playwright's
Chromium headless shell. Ensure the browser's system libraries are installed.
After setup, `make e2e` builds the SPA and runs the same offline scenario twice
in separate Python processes. Do not start a development API or database.
No live account or credentials are required.

Each pass starts an ephemeral loopback API, browser context, PostgreSQL
container with temporary storage, worker and four Git repositories. The
test uses the application’s offline planning roles and scripted Developer
and QA responses. GitHub preflight and HTTP replies are scripted. Fetch,
push, merge and isolated Docker checks use real local tools. Only the
project policy and worker enrollment are provisioned directly in PostgreSQL.

The browser checks denied credentials, refusal, editing and approving a
dependent plan, ordered publication, one QA correction and manual merge.
It verifies the next ticket uses the confirmed merge as its base. Other
projects exercise automatic merge with failing checks and missing strict
protection, automatic escalation, and spending exhaustion. The worker and
HTTP listener restart while a manual approval is pending. The app session
survives the listener restart so Playwright can check the browser's event
cursor, disabled stale controls and timeline count after reconnect.

On failure, inspect `backend/test-results/offline.json`. CI uploads this
sanitized sequence of checkpoints, HTTP statuses and Playwright action names
for seven days. The trace excludes input values, headers, response bodies,
screenshots and DOM snapshots. Raw tracing stays inside the temporary
workspace. Teardown closes the listener, worker, database pool and browser,
then checks that the temporary repository tree, test PostgreSQL container
and labeled check containers are gone. The next run clears the old report.

### Phase 1 live acceptance (P1-26)

See the [live gate evidence and local operations runbook](docs/live-acceptance.md) before enabling a private trial.

### Architect planning for connected projects

In **Settings**, use **Test models** to verify the Manager and Architect choices.
The connected conversation uses the saved Manager model. **Generate plan from conversation**
uses the saved Architect model and the Manager conversation as the brief. For a published
plan, **Design remaining tickets** keeps ticket IDs, text, acceptance criteria and
dependencies fixed. If the sole remaining ticket edits `index.html`, its integration
check failed and the correction made no changes, the app can draft a repair locally.
This requires a merged direct dependency for `server.js` and both files in the
project policy. Review **Also edit server.js** before approving. This local draft
uses no provider request. Other designs can incur one provider charge. The app checks
provider credit and the Architect's JSON support first.

The Architect receives the current tickets, completed IDs, recent conversation and
screened excerpts of selected root files from a single GitHub commit. The input
is bounded to 16 KiB. Older turns may be dropped to fit. A clarification appears
in Manager chat. Answer it, then repeat the planning action. Questions and invalid
proposals leave the existing plan intact. The Architect chooses technical details.
New drafts can infer a missing read prerequisite from a single earlier producer.
Fixed redesigns preserve dependencies. When a proposal cannot run safely, the app
posts a planning question in the Manager conversation without a second paid request.
Reply there, then generate again. To change approved descriptions or acceptance
criteria, discuss the requested behavior and select **Allow requirement changes**
for that draft. Whole-plan approval is still required.

Review the architecture, paths, operations and named checks in the draft.
Each ticket has one primary file, which can be in a subdirectory. The Developer can read screened excerpts
from the approved files of direct prerequisites. **Also edit** lists extra files
the Architect proposes changing in the same commit. The whole-plan approval
authorizes those changes. The integration check covers `index.html` and
`server.js` together. Python checks can cover up to three additional prerequisite
Python files. Split unrelated changes into dependent tickets.

If a correction makes no changes, it counts toward the limit and the worker continues from the latest candidate. **Execution** shows the previous commit and
check results separately. The Developer receives the failed check and safe
diagnostics on correction. Older checks without recorded diagnostics show the
expected contract. **Resolve and resume** retries with existing permissions.
If the fix needs another file, choose **Manager & plan → Design remaining tickets**.
A valid replacement draft retires the unchanged run and retains its history.
A failed candidate can be retired this way only if the correction produced no
commit, no PR exists and no operation or hold is pending. Review the new scope,
approve the entire revision and start execution explicitly after publication.

Only the controller selects runner commands. See the isolated web checks below for package and framework support.

For the calculator service, the Node profiles use a pinned image. Preload it
with the image pull in `make quality` before starting the worker.
`calculator.api` exercises a standalone server.js on loopback port 3000 with
POST /api/sum, numeric JSON fields a and b, a sum result and HTTP 400 for bad input.
It also checks that GET / serves a supplied test page. `calculator.integration`
verifies GET / against the committed index.html, runs its inline click handler
with a small DOM test double and checks the POST request and displayed result. It does not test
browser rendering. The container runs without external networking.

### Isolated web checks

Prepare the worker account with `make web-packages` and the pinned Node image from `make quality`. The Make target downloads missing npm archives to `~/.cache/ai-task-manager/web-packages/` and verifies them against the controller lock. No package is unpacked on the host. A missing or corrupt archive stops a check. Restore it with the same Make target before resuming.

In Manager & plan request a React, Vue or TypeScript project. Review the versions, dependencies and entry paths before approving the whole plan. The Architect can propose the following sequence.

1. Create root `package.json` with `web.install`. Use exact dependencies from the controller catalog in `backend/src/task_manager/adapters/runner/toolchain/package.json`. For React DOM include both React and React DOM. Use the `dependencies` object and optionally `name`, `version`, `private` and `type`. Scripts and other fields are rejected.
2. Build components or modules with `web.build`. Each build must depend directly on the manifest ticket and each source or CSS ticket it imports. For example, a React entry importing a card component needs both the manifest and card as prerequisites.
3. Review the Docker check and QA result in Execution. Each check discards installed packages and build outputs when it finishes. A passing build verifies compilation and bundling. It does not host the app or test browser behavior.

The runtime catalog is limited to React, React DOM, Vue, TypeScript, Day.js and Zod. Adding a dependency requires a controller change to the catalog and lockfile, a review of transitive packages and install hooks, and an isolated test. Repository-supplied install commands, custom compiler configuration and plugins are unsupported.

For a stable working directory, keep your own clone under `~/projects/<repository>/`. Reserve separate disposable clones for the worker. Moving an active worker checkout breaks its recorded path and recovery checks.

### Execution monitoring

Total execution time counts active worker turns across project revisions, including
checks and provider waits. It excludes time between turns, including owner pauses.
The display follows the worker's saved elapsed counter and current start time.
Recent activity scrolls separately from the ticket and shows the latest 100 events.

A worker enrolled by role can use the configured Architect and Manager for review
when both roles are included in its `remote_roles` list alongside Developer and QA.
For a blocked review with a commit, restore reviewer access first. **Recheck and
resume** verifies the same head, retaining the correction count and requiring fresh
checks and QA. Normal spending and merge settings apply. Calculator service checks
include approved JavaScript prerequisites. Node tests may also use approved HTML
and CSS fixtures from the same commit.

### Role generation settings

Settings → Agent models configures the maximum output per connected request and
reasoning effort for each role. Manager defaults to 2,048 tokens, Architect to
16,384, Developer to 12,288 and QA to 4,096. QA requests low effort when supported,
and the other roles use provider defaults. Use Auto for models without configurable
reasoning. Saved limits apply at the next request, including a retry on a paused
commit. The run's selected models, permitted files and tool permissions stay fixed.

QA asks for a single structured verdict on the exact candidate using the current
diff, approved design and check evidence. A valid rejection follows the correction
workflow. A truncated or invalid assessment cannot approve a candidate. The worker
records available cost, generation ID, finish reason and token counts. When enabled,
one additional request can be made for an incomplete assessment on the same head
after settlement and a fresh spending check. Unknown charges still stop the worker.

For a legacy or unconfirmed request, verify the exact USD cost in provider activity
before entering it in Execution. **Record verified charge** updates accounting and
leaves the ticket paused. **Resolve and resume** is a separate paid action.
