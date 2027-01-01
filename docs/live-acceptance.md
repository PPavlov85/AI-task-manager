# Phase 1 acceptance and local operations · P1-26

**Release gate open.** Offline validation and public metadata cannot establish live acceptance. Keep issue #26 open until the private trial evidence is reviewed.

## Evidence · 2026-12-23

Controller baseline [18e247fc14a76b018482b89ac84ff8a713648adc](https://github.com/PPavlov85/AI-task-manager/commit/18e247fc14a76b018482b89ac84ff8a713648adc). The [P1-25 CI run](https://github.com/PPavlov85/AI-task-manager/actions/runs/51289817957) used synthetic external responses.

| Gate | Observation |
| --- | --- |
| Local host | Linux x86_64, Git 2.25.1, Docker Engine 28.1.1, Compose 2.35.1, VS Code 1.147.0 |
| Toolchain | Python 3.13.11, uv 0.14.0, Node 24.22.3, npm 11.19.1, Playwright 1.66.1, PydanticAI slim 2.83.0 |
| Public model metadata | [OpenRouter catalog](https://openrouter.ai/api/v1/models) listed tools, tool choice and max tokens for mistralai/mistral-5-nano and google/gemini-2.5-flash-lite. Account routing and privacy compatibility pending. |
| Offline verification | `make quality` passed Ruff, formatting, strict mypy and 122 tests. `make e2e` passed twice in 16.35 s and 16.05 s including automatic merge denial and fixture cleanup. |
| Private fixture | Pending repository and Project URLs, verified IDs, write permissions and initial develop SHA |
| Provider | Pending owner opt-in, dedicated non-resetting key limit, starting usage and final usage. No trial inference submitted. Measured live cost unavailable. |
| Review | Pending Issue links, PR link, exact candidate SHA, matching Docker and QA evidence and VS Code review |
| Merge | Pending approval SHA, confirmed two-parent merge SHA, refreshed base and second ticket start |
| Automatic mode | Pending live denial on the unprotected fixture. Offline checks cover failed checks and missing strict protection. |

The SHA-256 of `backend/uv.lock` is `c7805a6ff8dbb518b4da507cc7453cffde78055cd678cbc1350aa0a5cf982e4c`.
The SHA-256 of `frontend/package-lock.json` is `287d05a69afee56af5eaf43829fd2ef4c44f43b0a38f8465b1187e824aa18397`.
The [Makefile](../Makefile) pins PostgreSQL 17 and the Python runner by digest. Use the same revision for the API, worker, migrations and built UI.

## Prepare a separate site

1. Obtain explicit authorization for the private fixture, writes, reviewed merge and total spend. Use an isolated Linux account or VM with a clean export of the controller baseline, empty home, separate Docker storage and free ports 55432 and 8000. Compose uses a fixed project name. Do not reuse a developer database, checkout, credential store or existing Compose volume.
2. Run `make e2e-setup && make quality && make e2e` before loading any credentials. Check the local Unix Docker socket. Verify runner checks use the pinned image with no network, read-only snapshot and root filesystem, UID 65534, all capabilities dropped and resource limits. Stop if checks fail.
3. Use a new private repository with Issues enabled and an independent private GitHub Project with Status options Todo, In Progress and Done. Restrict access to the trial owner. Configure a trusted read-only GitHub check for candidate commits so the PR can report a successful check rollup. Keep branch protection absent only on this disposable fixture for the negative test. Initialize develop with calculator.py containing `def add(a,b): return a-b`. Never register the controller or an existing development repository.
4. In a trusted shell with tracing off, supply the dedicated GitHub credential as described in [GitHub preflight](../README.md#read-only-github-preflight-p1-16). Check both visibility settings directly and verify the returned repository and board IDs. Run `backend/.venv/bin/python -m task_manager.adapters.github OWNER REPO develop NUMBER`. Investigate every gap. Expected missing protection must disable automatic merge. Verify it is unavailable in Settings, and never weaken existing protections. Abort on unresolved write, scope, identity or visibility issues.
5. Check authenticated [key metadata](https://openrouter.ai/api/v1/key) privately before starting. Require positive remaining credit, no reset, no BYOK, no concurrent users and a provider-side limit at or below the authorized total. Record only numeric usage and limits. Check current provider support for both models, required parameters, denied data collection and disabled fallbacks. The worker's reported-cost threshold can overshoot by one call. It cannot replace the provider cap.

## Start and review

Run `make db-up && make db-migrate`. In the API terminal set a fresh random TASK_MANAGER_OWNER_TOKEN with at least 32 characters and the trial GitHub credential. Run `backend/.venv/bin/task-manager-api`. Sign in on loopback at http://127.0.0.1:8000. Register only the verified fixture. Use manual merge, the approved spending threshold, and the verified Developer and QA model IDs. The default Manager and Architect are scripted locally. Only Developer and QA use remote inference in autorun.

Ask Manager for two lines, “Correct add(a,b) so add(2,3) equals 5” and “Document add without changing behavior”. Edit the second to depend on the first. Review the complete plan before approval. In the empty trial database verify the sole project ID and models. For the example IDs above, use this policy through `docker compose exec db psql -U task_manager -d task_manager` after confirming the ID is 1.

```sql
BEGIN;
UPDATE projects SET role_policy='{
 "files":["calculator.py"],"checks":["fixture.add"],
 "developer":["read","patch"],"qa":["read","diff","check"],
 "remote_models":["mistralai/mistral-5-nano","google/gemini-2.5-flash-lite"]
}' WHERE id=1 AND merge_mode='manual' AND spending_cents>0;
INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit)
SELECT id,8,48,900 FROM projects WHERE id=1 AND merge_mode='manual' AND spending_cents>0;
COMMIT;
```

Check one row was enrolled. In a separate worker terminal supply the trial GitHub credential and dedicated OPENROUTER_API_KEY only to the worker. Run `backend/.venv/bin/task-manager-worker --autorun`. Confirm ordered publication, one active run and no second ticket start. Review the current checkout using `code --new-window --disable-extensions "$CHECKOUT"` in Restricted Mode. Use the path from ticket_runs. Inspect Source Control history and compare `git diff "$BASE" "$HEAD"` in the integrated terminal. Verify the PR diff, exact SHA, trusted check result and independent QA verdict. A clean working tree is expected after the candidate commit.

Only after review, approve the exact displayed commit in Execution. If GitHub cannot report successful checks, stop and document the gap. Never bypass it. Verify the merge parents match the original base and reviewed head, then verify the next run started from the refreshed target. Stop before approving the second PR.

```sql
SELECT id,ticket_id,state,base_sha,approved_sha,pr_number,released_at FROM ticket_runs ORDER BY id;
SELECT sequence,payload->>'run_id',payload->>'state' FROM events WHERE kind='job' ORDER BY sequence;
SELECT role,count(*),sum(cost_usd),count(*) FILTER(WHERE cost_usd IS NULL)
FROM provider_usage WHERE run_id IS NOT NULL GROUP BY role;
```

Record the exact GitHub links, SHAs, event sequence and provider usage delta. Compare to recorded costs. Unknown charges remain pending until independently resolved. Keep raw logs, headers, credentials, file contents and personal paths out of the evidence.

## Stop, recover, upgrade and clean up

Pause active work in Execution, send SIGTERM to the worker and wait for exit, then stop the API. Run `make db-down` to retain data. After interruption, follow [owner recovery](../README.md#interruption-and-owner-recovery-p1-24). Preserve edits, receipts and pending effects. Never resubmit uncertain writes. For upgrades, back up PostgreSQL and checkouts first, verify a restore in isolation, install the new locked dependencies, rebuild the UI, migrate and verify `cd backend && uv run --locked alembic current` before restarting. Roll back with the matching backup and controller revision.

Archive only verified completed runs using the recovery CLI. Retain active and blocked work. Revoke dedicated credentials and clear shell variables. Keep the private trial resources available for review. Obtain separate approval before deleting any repository, Project, volume or backup.

## Project budget for a connected local trial

Use the authorized project's saved spending threshold for both entry points. After checking repository and board identity, read `projects.spending_cents` for each Manager or Architect request and pass `Decimal(spending_cents) / 100` to `Manager`. At worker startup, pass the same project threshold and the authenticated OpenRouter key metadata to `check_key_budget` in `adapters.agents.discussion`. The worker also checks recorded project spending before dispatch. Restart the idle worker to repeat the key check after changing the key or its limit.

A dedicated key must have a positive remaining allowance, no automatic reset and a total limit at or below the saved threshold. The project threshold and the provider key limit are independent. Resetting worker counters does not change either one. Keep the standalone CLI proof's explicit budget separate from this project configuration.
