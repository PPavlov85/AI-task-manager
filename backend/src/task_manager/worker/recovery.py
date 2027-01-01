"""Single-host recovery. Hold the host lock before scanning or archiving."""

import asyncio
import re
import subprocess
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.postgres.execution import Execution, locked, move
from task_manager.adapters.postgres.merge import key
from task_manager.adapters.runner.docker import retire
from task_manager.adapters.workspace import files
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.execution import Run
from task_manager.worker.candidate import clean, verify_marker


def inspect(
    root: Path, r: Run, path: Path, branch: str, marker: str | None, expected: str
) -> None:
    if (
        root.resolve() != root
        or path.parent != root
        or not re.fullmatch("[a-f0-9]{32}", path.name)
        or branch != f"feature/run-{r.id}-{path.name}"
    ):
        raise files.Conflict
    if marker:
        verify_marker(path, marker)
    clean(path, branch, expected)


async def archive(db: AsyncEngine, root: Path, run_id: int) -> None:
    """Move a verified checkout out of the active tree without deleting user data."""
    with LocalTool(root).lock(f"run-{run_id}.lock"):
        r = await Execution(db).get(run_id)
        if not r or r.state != "merged" or not r.head:
            raise PermissionError
        async with db.begin() as c:
            row = (
                await c.execute(
                    text("""SELECT checkout_path,feature_branch,checkout_marker FROM ticket_runs r
              JOIN external_operations o ON o.project_id=r.project_id AND o.operation_key=:key
              WHERE r.id=:id AND r.workflow_version=:version AND r.state='merged'
              AND r.released_at IS NOT NULL AND runner_token IS NULL AND archived_at IS NULL
              AND checkout_marker IS NOT NULL AND o.state='confirmed' AND o.result->>'merge_sha' ~ '^[0-9a-f]{40}$'
              AND NOT EXISTS (SELECT FROM jobs WHERE run_id=r.id AND state!='done')
              FOR UPDATE OF r"""),
                    {**vars(r), "key": key(r)},
                )
            ).one_or_none()
            if not row:
                raise PermissionError
            path = Path(row.checkout_path)
            inspect(root, r, path, row.feature_branch, row.checkout_marker, r.head)
            if files.git(
                path, "status", "--porcelain", "--ignored", "--untracked-files=all"
            ):
                raise files.Conflict
            destination = root.parent / "archive"
            destination.mkdir(exist_ok=True, mode=0o700)
            if destination.is_symlink():
                raise PermissionError
            folder = destination / path.name
            folder.mkdir(mode=0o700)
            path.rename(folder / "checkout")
            await c.execute(
                text("UPDATE ticket_runs SET archived_at=now() WHERE id=:id"), vars(r)
            )
            await c.execute(
                text("""INSERT INTO recovery_log(project_id,run_id,workflow_version,decision,prior_state,head)
                VALUES(:project,:id,:version,'archive',:state,:head)"""),
                vars(r),
            )


async def recover_local(db: AsyncEngine, root: Path, p: int) -> bool:
    async with db.connect() as c:
        row = (
            await c.execute(
                text("""SELECT r.id,checkout_path,feature_branch,checkout_marker,runner_token,
            (SELECT candidate_sha FROM attempts WHERE run_id=r.id AND candidate_sha IS NOT NULL ORDER BY attempt DESC LIMIT 1) AS prior
            FROM ticket_runs r WHERE project_id=:p AND released_at IS NULL AND target_branch IS NOT NULL"""),
                {"p": p},
            )
        ).one_or_none()
    if not row:
        return True
    r = await Execution(db).get(row.id)
    if not r:
        return False
    try:
        with LocalTool(root).lock(f"run-{r.id}.lock"):
            if row.runner_token:
                await asyncio.to_thread(retire, row.runner_token)
                async with db.begin() as c:
                    if not await c.scalar(
                        text("""UPDATE ticket_runs SET runner_token=NULL WHERE id=:id
                        AND workflow_version=:version AND runner_token=:token RETURNING id"""),
                        {**vars(r), "token": row.runner_token},
                    ):
                        return False
            if row.checkout_path:
                await asyncio.to_thread(
                    inspect,
                    root,
                    r,
                    Path(row.checkout_path),
                    row.feature_branch,
                    row.checkout_marker,
                    r.head or row.prior or r.base,
                )
        return True
    except (
        OSError,
        ValueError,
        PermissionError,
        files.Conflict,
        subprocess.SubprocessError,
    ):
        async with locked(
            db,
            r,
            "escalating",
            "developing",
            "verifying",
            "pr_pending",
            "awaiting_merge",
        ) as conn:
            if conn:
                await move(conn, r, "paused", "checkout")
        return False


async def expired_jobs(db: AsyncEngine, tool: LocalTool) -> None:
    """Recover proof receipts without dispatching tools or stealing an unexpired lease."""
    async with db.connect() as c:
        jobs = (
            await c.execute(
                text("""SELECT j.id,j.generation,j.operation_id,j.kind,r.project_id FROM jobs j
           JOIN ticket_runs r ON r.id=j.run_id WHERE j.state='running' AND j.lease_until<=clock_timestamp()""")
            )
        ).all()
    for j in jobs:
        try:
            with tool.exclusive(j.project_id):
                async with db.begin() as c:
                    params = {
                        "id": j.id,
                        "generation": j.generation,
                        "op": j.operation_id,
                        "p": j.project_id,
                    }
                    run = await c.scalar(
                        text("""SELECT run_id FROM jobs WHERE id=:id AND state='running'
                        AND generation=:generation AND lease_until<=clock_timestamp() FOR UPDATE"""),
                        params,
                    )
                    if not run:
                        continue
                    if (
                        j.kind == "proof"
                        and j.operation_id
                        and await tool.recorded(j.operation_id)
                        and await c.scalar(
                            text("""UPDATE external_operations SET state='confirmed'
                            WHERE operation_id=:op AND project_id=:p AND operation_key='job:'||CAST(:id AS text)
                            RETURNING operation_id"""),
                            params,
                        )
                    ):
                        await c.execute(
                            text(
                                "UPDATE jobs SET state='done',lease_owner=NULL,lease_until=NULL WHERE id=:id"
                            ),
                            params,
                        )
                        continue
                    if j.operation_id:
                        await c.execute(
                            text("""UPDATE jobs SET state='paused',pause_reason='unconfirmed effect',
                            lease_owner=NULL,lease_until=NULL WHERE id=:id"""),
                            params,
                        )
                        await c.execute(
                            text(
                                "UPDATE ticket_runs SET state='paused',resume_state=state,reason='uncertain',workflow_version=workflow_version+1 WHERE id=:run AND released_at IS NULL AND state NOT IN ('blocked','paused','cancelled')"
                            ),
                            {"run": run},
                        )
        except (OSError, ValueError):
            continue


async def resume_publication(db: AsyncEngine, project: int, revision: int) -> None:
    """Only queue the current approved revision. Existing operation keys remain fenced."""
    async with db.begin() as c:
        params = {"p": project, "r": revision}
        if not await c.scalar(
            text("""UPDATE publication_jobs j SET state='queued'
            WHERE project_id=:p AND revision=:r AND state='paused'
            AND (SELECT max(revision) FROM plan_revisions WHERE project_id=:p)=:r
            AND EXISTS (SELECT FROM plan_revisions WHERE project_id=:p AND revision=:r AND status='approved')
            AND (SELECT approved FROM approvals WHERE project_id=:p AND revision=:r AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
            AND NOT EXISTS (SELECT FROM worker_limits WHERE project_id=:p AND (started IS NOT NULL OR stopped IS NOT NULL OR pending IS NOT NULL))
            AND NOT EXISTS (SELECT FROM external_operations WHERE project_id=:p AND state='pending'
              AND (operation_key LIKE 'issue:%' OR operation_key LIKE 'card:%'))
            RETURNING revision"""),
            params,
        ):
            raise PermissionError
        await c.execute(
            text("""INSERT INTO recovery_log(project_id,decision,revision,prior_state)
            VALUES(:p,'resume_publication',:r,'paused')"""),
            params,
        )
