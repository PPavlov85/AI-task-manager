# AI Agent Task Manager
## Stage 1 architecture decisions

**21 December 2026 · Proposed baseline · Single owner, local Linux host, multiple GitHub projects**

Build one Python application with two entry points, an HTTP API and a background worker. Use **PydanticAI with OpenRouter** for each role. A small Python state machine decides when a role may act. PostgreSQL records approvals, work in progress and recovery information. GitHub Issues and Projects remain the team's task list and board.

**First milestone** — Demonstrate one approved change in a disposable local repository, observe the files in VS Code, and prove that failed checks stop the next ticket. Build the full UI and connect live GitHub writes after that test passes.

### 1. Decisions and trade-offs

| Decision | Why it fits | Cost or review trigger |
|---|---|---|
| Modular monolith, one repository, separate API and worker processes | A closed browser or API restart leaves long-running work with the worker. Both processes share one domain model and schema. | Deploy compatible versions together. Split services only when a trust boundary or independent scaling requires it. |
| PydanticAI with the OpenRouter integration | Supplies model calls, tool loops, typed outputs and usage limits. Python controls the fixed hand-offs. | We own workspace safety, context selection and recovery. Revisit Hermes if we need its ready-made channels, plugins or user-managed agents. |
| PostgreSQL for state and queued work | An approval, state transition and next job can commit atomically. | Polling adds a small delay. Add a broker only if measured queue latency or database load warrants it. |
| GitHub Projects as the only Kanban board | Users can keep working in GitHub. One internal ticket maps to one Issue and one Project item. | The worker must reconcile external edits and ambiguous API responses. |
| Dedicated local checkout for each ticket | VS Code can display the actual files and Git changes without an extension. | Requires local disk space and a cleanup policy. Keep failed runs until the owner resolves them. |

The initial deployment assumes one trusted operator and repositories they control. A public service running arbitrary customer repositories would require stronger execution isolation and tenant-specific authorization.

### 2. Runtime and ownership

```mermaid
flowchart TD
    UI["React UI"] -->|"Commands and event stream"| API["FastAPI"]
    API --> DB[("PostgreSQL")]
    W["Python worker"] <-->|"Claim jobs and record results"| DB
    W --> A["PydanticAI roles"]
    A --> OR["OpenRouter"]
    A -->|"Scoped tools"| T["Workspace adapter"]
    T --> FS["Ticket checkout"]
    T -->|"Test snapshot"| D["Disposable Docker runner"]
    W --> G["Trusted Git and GitHub adapter"]
    G --> FS
    G --> GH["Issues, Projects and PRs"]
    IDE["Local VS Code"] --> FS
```

- **API** authenticates the owner, validates commands and returns a job ID. Server-sent events (SSE) carry progress. Persist ordered events and resume from the last event ID after reconnecting.
- **Worker** claims work, builds a bounded context, invokes one role at a time and records the result. The application checks every requested action against the current role, project, ticket and attempt.
- **PostgreSQL** owns plan revisions, approvals, execution order, retry counts, jobs, events, external IDs and costs. GitHub owns published Issues, board presentation, PRs and merge status. Moving a card cannot authorize development or merge.
- **Local host** runs the API, worker and VS Code. Docker Compose starts PostgreSQL on loopback. The worker starts disposable test containers separately. Only the worker needs access to the Docker daemon. Work pauses when the laptop sleeps.

**API boundary.** Use same-origin HTTP under `/api/v1`, bound to loopback. Use a single-owner session with an HttpOnly, SameSite cookie and protect writes against cross-site requests. Examples include `POST /projects/{id}/messages`, `POST /plans/{id}/approve`, `POST /runs/{id}/merge` and `GET /projects/{id}/events`. Mutating commands carry an idempotency key and the expected resource version. Reject stale approvals with HTTP 409.

**Data model.** A project holds its repository ID, target branch, board ID, model choices and merge mode. A plan revision contains ordered tickets with stable IDs. Each ticket run owns its attempts, checks, reviews and PR reference. Persist command keys, approvals, job leases and event sequence numbers. Give each external write a unique operation ID and a durable record before dispatch.

### 3. Role contracts

| Role | Receives | Allowed actions | Validated output |
|---|---|---|---|
| Manager | The single project chat and current plan | Ask the owner questions, propose requirements and summarize results | `Brief` with scope, constraints and open questions |
| Architect | Brief, project documentation and selected source files | Read and search, draft ordered tickets with dependencies and acceptance tests | `PlanRevision` |
| Developer | One approved ticket, relevant files and any QA findings | Read, search, apply bounded patches, request named checks | `ChangeReport` with changed paths and check references |
| QA | Approved criteria, frozen candidate diff and check results | Inspect files and request independent checks on the same candidate | `Review` with verdict, findings and evidence IDs |

Only Manager speaks to the user. The worker passes validated records between roles. It derives the actual diff and test status from Git and the runner. A model's claim that tests passed cannot satisfy a check.

Store prompts and tool policies in version control. Snapshot their versions and model IDs on each run. Give each project its own conversation and approved documentation. Start a fresh execution context per role and ticket, with a size limit on file excerpts and test output.

### 4. Workflow and recovery

**Planning.** Manager and Architect prepare a complete editable plan. Validate dependencies and reject cycles. Approve an immutable revision of all tickets in one action. Edits create a new draft and invalidate approval for affected pending work. A material change during execution pauses the project for review. Publish approved tickets idempotently and start only when their GitHub mappings are complete.

**Execution.** Select the first eligible ticket in approved order whose prerequisites have merged. Create a feature branch from the project's configured target branch. Record the base commit and assign a dedicated checkout. The ticket keeps its project slot while waiting for review, correction, user action or merge confirmation.

| Current state | Event and guard | Next state |
|---|---|---|
| READY | Approved revision, dependencies merged, project slot claimed | DEVELOPING |
| DEVELOPING | Worker freezes candidate commit and records its SHA | VERIFYING |
| VERIFYING | Required checks pass and QA accepts the same candidate | PR_PENDING |
| VERIFYING | Code fails checks or QA rejects with corrections remaining | DEVELOPING |
| VERIFYING | Third automatic correction fails | ESCALATING |
| ESCALATING | Architect or Manager directs one final in-scope repair | DEVELOPING |
| ESCALATING | Owner input needed or no reviewer authorized | BLOCKED |
| VERIFYING | Directed repair fails | BLOCKED |
| PR_PENDING | PR created or matched to the same head and base | AWAITING_MERGE |
| AWAITING_MERGE | Merge authorized, exact candidate still valid, required checks green | CONFIRMING |
| AWAITING_MERGE | Head or base changed before merge, previous approval cleared | BLOCKED |
| CONFIRMING | GitHub confirms the reviewed PR merged into the intended branch | MERGED |

**Merge policy.** Manual by default. Record explicit approval against the reviewed head SHA. Automatic mode requires project opt-in and enforced repository checks, including an up-to-date branch. Recheck the target and pass the expected head SHA to GitHub. Changed head or base invalidates old evidence and approval. After resolving drift, return the refreshed candidate to VERIFYING with its correction count preserved. A change that needs new code must respect the same correction limit. An unexpected external merge or closed PR requires reconciliation. Never release the next ticket based on an HTTP success code alone.

**Failure policy.** Connected runs allow the initial implementation and three automatic corrections. The Developer receives specific failed check details or QA feedback. An unchanged correction consumes its slot. After the third failure, the worker sends the ticket and screened evidence to the authorized Architect, falling back to an authorized Manager when the Architect is unavailable in the saved policy. The reviewer can request an owner decision or direct a single final implementation within the approved scope. Every new commit must pass independent checks and QA. This handoff cannot restart the correction cycle. A missing dependency, provider outage or lost connection is an infrastructure failure. Pause or retry safe reads with bounded backoff. For an unknown write outcome, check GitHub for the existing Issue, PR or merge before retrying. An uncertain model call may already have incurred cost. Stop for reconciliation if the outcome cannot be established.

**Concurrency.** Keep one durable active ticket per project, even across worker restarts. A project can run alongside another project within a configurable host limit. Reject duplicate registration of the same repository in Stage 1.

```sql
CREATE UNIQUE INDEX one_active_ticket_per_project
    ON ticket_runs (project_id) WHERE released_at IS NULL;
```

Claim runnable jobs with `FOR UPDATE SKIP LOCKED` in short transactions. Commit before calling a model, Docker or GitHub. Use a renewable lease and increasing claim generation. Reject stale results. Before takeover, stop the old runner, acquire an exclusive checkout lock and reconcile outstanding effects. Keep the project paused if ownership is uncertain. Lease expiry alone never releases the project slot. A blocked or cancelled ticket pauses its project until the owner explicitly resolves it or revises the plan.

### 5. Workspaces, tools and credentials

Use a dedicated clone per ticket. Keep the controller repository, for example `~/projects/ai-task-manager/`, outside all ticket clones. For example, open `~/projects/workspaces/demo/issue-42/` in VS Code. The Developer's patches appear there immediately. The user's ordinary checkout remains untouched. Detect local edits with expected file hashes and pause on conflict. Keep editor workspace trust restricted for generated code.

- **File tools** expose listing, reading, search, diff and patch operations. Resolve workspace identity on the server. Reject absolute paths, traversal, symlink escapes, Git metadata, secrets and automation changes such as GitHub workflow edits. Apply the same restrictions to files sent to OpenRouter.
- **Checks** use a trusted registry of commands and pinned images. Run a clean snapshot of the candidate without Git metadata in a disposable non-root container. Mount source read-only, use temporary writable build space, disable networking, drop capabilities and set CPU, memory, process, time and output limits. Prebuild dependencies. Treat an unsupported project as blocked.
- **Secrets** stay outside checkouts, prompts, browser code, logs and test containers. Keep GitHub write credentials in the trusted integration layer. Never mount the Docker socket into a test container. Review target CI permissions before allowing automated pushes.
- **Remote inference** sends selected content off the laptop. Configure provider privacy restrictions per project, require supported parameters and fail closed when no approved route is available. Record request IDs, tokens, model and reported cost per role. Mark missing cost as unknown. Use request and tool limits, a project spending threshold and a separate OpenRouter key with a provider-side cap.

### 6. Repository and dependencies

Paths below are relative to the application repository. The domain depends only on Python. Adapters implement application interfaces. Only the startup modules assemble concrete clients.

| Path | Responsibility |
|---|---|
| `backend/src/task_manager/domain/` | Ticket states, approval rules, retry budget and merge policy |
| `backend/src/task_manager/application/` | Use cases and interfaces for role execution, workspace, checks, GitHub and storage |
| `backend/src/task_manager/adapters/agents/` | PydanticAI roles, prompt templates, tool registration and OpenRouter settings |
| `backend/src/task_manager/adapters/{postgres,github,workspace,runner}/` | SQL repositories and job claims, REST and GraphQL, Git and file tools, Docker checks |
| `backend/src/task_manager/{api,worker}/` | FastAPI routes and SSE, worker polling and recovery |
| `backend/{migrations,tests}/` | Alembic revisions, domain tests, integration tests and provider fixtures |
| `frontend/src/features/` | Projects, Manager chat, plan review, execution timeline and merge controls |
| `infra/`, `docs/adr/`, `.github/workflows/` | Compose, runner images, architecture records and CI |

| Group | Proposed direct dependencies and tools |
|---|---|
| Python 3.13 | `fastapi`, `uvicorn`, `pydantic`, `pydantic-settings`, `pydantic-ai-slim[openrouter]`, `httpx` |
| Database | PostgreSQL 17, `sqlalchemy[asyncio]`, `psycopg[binary]`, `alembic` |
| Local integrations | Git CLI and rootless Docker Engine through fixed argument lists. Use HTTPX for GitHub REST and Projects GraphQL. |
| Web | Node.js 24 LTS, React, TypeScript, Vite, TanStack Query, native EventSource, `openapi-typescript` |
| Quality | pytest, pytest-asyncio, Ruff, mypy, Vitest, Testing Library, Playwright and GitHub Actions |

Use `uv` and npm. Commit `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json` and runtime version files. CI runs `uv sync --locked` and `npm ci`. Pin validated container digests and GitHub Actions revisions. Resolve compatible patch versions during the first build. Keep model IDs configurable for each role.

### 7. Delivery gates

1. **Local proof.** Use a disposable Python fixture, a CLI and a local Git remote. Run all four roles with scripted model responses first. Test approval refusal, one repair, a second rejection and a passing run. Then run one capped live OpenRouter trial with two distinct chosen models. Verify a real file change and an independent test result. In this gate a local adapter substitutes for GitHub publication and merge confirmation. The evidence covers the agent loop only.
2. **Durable execution.** Add PostgreSQL, the worker and FastAPI. Race two claims for one project, run a second project concurrently and restart during an active job. Require no duplicate writes, no cross-project reads and no lost approval.
3. **GitHub integration.** Test against a dedicated repository and board. Use a GitHub App for an organization or a separately scoped user credential for a personal Project. Confirm permissions first. Simulate a lost PR response, changed head, blocked checks and manual merge. Verify the next ticket starts only after confirmed merge.
4. **Web and automation.** Add the React interface and replayable event stream. Exercise the entire flow in Playwright. Enable automatic merge only after the same checks pass with branch protection enforced.

**Status.** This is a design proposal. No live model call, GitHub write, dependency installation or end-to-end run is implied.

### Engineering references

- [PydanticAI OpenRouter](https://ai.pydantic.dev/models/openrouter/), [application-controlled hand-offs](https://ai.pydantic.dev/multi-agent-applications/), [usage limits](https://ai.pydantic.dev/agents/#usage-limits) and [test models](https://ai.pydantic.dev/testing/)
- [OpenRouter routing](https://openrouter.ai/docs/guides/routing/provider-selection), [data handling](https://openrouter.ai/docs/guides/privacy/data-collection) and [key limits](https://openrouter.ai/docs/guides/overview/auth/management-api-keys)
- [PostgreSQL row locking](https://www.postgresql.org/docs/current/sql-select.html) and [partial unique indexes](https://www.postgresql.org/docs/current/indexes-partial.html)
- [GitHub Projects API](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-api-to-manage-projects), [merge API](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) and [branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
- [Docker rootless mode](https://docs.docker.com/engine/security/rootless/), [mounts](https://docs.docker.com/engine/storage/bind-mounts/), [resource limits](https://docs.docker.com/engine/containers/resource_constraints/) and [network isolation](https://docs.docker.com/engine/network/drivers/none/)

### Approved project files

The Manager discusses requirements and the Architect proposes one primary file per ticket. New paths can include directories such as `src/services` or `tests`. The current file list identifies authorized existing files. New paths require a create operation in the reviewed plan. Only whole-plan approval extends the worker's permissions. Creating a missing parent directory grants no access to sibling files. A direct prerequisite provides read-only context unless an additional edit is explicitly reviewed and covered by the check.

Use `node.syntax` for JavaScript, `node.test` for a Node test file with its source tickets as direct prerequisites, and `web.static` for HTML and CSS structural smoke checks. Keep the calculator behavior checks for calculator tickets. For example, create `src/sum.mjs` first and have `tests/sum.test.mjs` depend on that ticket. The Node runner requires a passing test case.

For `node.manifest`, propose a package.json with an exact list of dependencies such as `["react@19.2.0"]` in the design's `packages` field. The sandbox compares the candidate dependencies to that approved list and rejects scripts. It does not install dependencies, render web pages or run framework builds. Use the separate web profiles below for installations and builds.

### Offline installation and web builds

The controller lock pins the allowed npm archives, including transitive dependencies and compiler tools. A preparation step fetches only fixed HTTPS registry URLs with no redirects or candidate input. The worker verifies SHA-512 before staging archives. It never gives the networked preparation step repository content. Only the approved file snapshot and trusted toolchain are mounted read-only in a disposable, unprivileged Docker container with networking disabled. The repository has no control over the command, lockfile, npm settings or compiler configuration.

`web.install` verifies root package.json against approved dependencies and runs offline npm CI with lifecycle scripts and bin links disabled. `web.build` repeats the isolated installation, checks TypeScript and Vue types, and bundles a browser entry using the WebAssembly build of esbuild. The compiler runs with one CPU, 768 MiB memory, 32 processes and a 256 MiB temporary filesystem. `TASK_MANAGER_WEB_CHECK_TIMEOUT` defaults to 25 seconds with a maximum of 30 seconds. Only the check outcome and bounded evidence are recorded. The runner exports no artifacts. Containers share the host kernel, so keep Docker updated and prefer a rootless daemon or a dedicated VM for less trusted workloads.
