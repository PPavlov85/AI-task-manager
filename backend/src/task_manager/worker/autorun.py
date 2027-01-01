"""One bounded workflow step per turn, under the worker's exclusive host lock."""

import asyncio
import os
from pathlib import Path

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.github import Target, preflight
from task_manager.adapters.github.merge import GitHubMerge
from task_manager.adapters.github.publication import Publication
from task_manager.adapters.github.pulls import GitHubPulls
from task_manager.adapters.postgres.execution import Execution, locked, move
from task_manager.adapters.postgres.limits import (
    Exhausted,
    UnknownCharge,
    charge,
    summary,
)
from task_manager.adapters.postgres.merge import merge
from task_manager.adapters.postgres.publication import publish
from task_manager.adapters.postgres.pulls import submit
from task_manager.application.architecture import WEB_CHECKS
from task_manager.settings import Settings
from task_manager.worker.candidate import candidate
from task_manager.worker.recovery import recover_local


async def advance(
    db: AsyncEngine,
    p: int,
    root: Path,
    timeout: float,
    *,
    recover: bool = False,
    web_timeout: float | None = None,
) -> None:
    async with db.connect() as c:
        row = (
            (
                await c.execute(
                    text("""SELECT p.*,j.revision,j.state AS publication,r.id AS run,r.required_checks
            FROM projects p JOIN publication_jobs j ON j.project_id=p.id
            LEFT JOIN ticket_runs r ON r.project_id=p.id AND r.released_at IS NULL
            WHERE p.id=:p AND j.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=p.id)"""),
                    {"p": p},
                )
            )
            .mappings()
            .one()
        )
    gh = row["github"]
    target = Target(
        gh["owner"],
        gh["repository"],
        row["target_branch"],
        gh["project_number"],
        gh["owner_type"],
        repository_id=row["repository_id"],
        project_id=row["board_id"],
    )
    token = SecretStr(
        os.environ[
            "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
            if target.owner_type == "organization"
            else "TASK_MANAGER_GITHUB_USER_TOKEN"
        ]
    )
    report = await preflight(target, token)
    if set(report.gaps).intersection(
        {
            "repository_read_only",
            "personal_repository_write",
            "repository_push_unverified",
            "issues_disabled",
            "organization_projects_write",
            "personal_project_write",
        }
    ):
        raise PermissionError
    async with httpx.AsyncClient(
        base_url="https://api.github.com",
        headers={"Authorization": "Bearer " + token.get_secret_value()},
        trust_env=False,
        follow_redirects=False,
        timeout=20,
    ) as client:
        if recover and row["publication"] == "paused":
            await publish(
                db, p, row["revision"], Publication(client, report), observe_only=True
            )
            return
        if recover and (not row["run"] or row["publication"] != "done"):
            return
        if row["publication"] == "queued":
            await publish(db, p, row["revision"], Publication(client, report))
            return
        store = Execution(db)
        if not row["run"]:
            await store.claim(p, report.head_sha)
            return
        r = await store.get(row["run"])
        if (
            not r
            or r.project != p
            or r.revision != row["revision"]
            or r.target != target.branch
        ):
            return
        if recover and r.state not in ("pr_pending", "confirming"):
            return
        if r.state in ("escalating", "developing", "verifying"):
            if not os.environ.get("OPENROUTER_API_KEY"):
                raise PermissionError
            await candidate(
                db,
                r,
                root,
                f"https://github.com/{target.owner}/{target.repository}.git",
                token,
                web_timeout
                if web_timeout
                and set(row["required_checks"] or ()).intersection(WEB_CHECKS)
                else timeout,
            )
        elif r.state == "pr_pending":
            if not recover:
                await charge(db, r, 1)
            await submit(
                db,
                r.id,
                root,
                GitHubPulls(client, target, report, token),
                observe_only=recover,
                expected=r,
            )
        elif r.state in ("awaiting_merge", "confirming"):
            if r.state != "confirming":
                await charge(db, r, 1)
            await merge(
                db,
                r.id,
                GitHubMerge(client, target.owner, target.repository),
                expected=r,
            )


async def finish(db: AsyncEngine, p: int, reason: str | None) -> None:
    async with db.begin() as c:
        stopped = await c.scalar(
            text("""UPDATE worker_limits SET
            elapsed=elapsed+greatest(0,extract(epoch FROM clock_timestamp()-started)),started=NULL,
            stopped=CASE WHEN pending IS NOT NULL OR EXISTS (SELECT FROM provider_usage WHERE project_id=:p
                AND worker_invocation IS NOT NULL AND cost_usd IS NULL) THEN 'uncertain'
                WHEN CAST(:reason AS text)='budget' THEN 'budget' ELSE stopped END
            WHERE project_id=:p RETURNING stopped"""),
            {"p": p, "reason": reason},
        )
        run_id = await c.scalar(
            text(
                "SELECT id FROM ticket_runs WHERE project_id=:p AND released_at IS NULL"
            ),
            {"p": p},
        )
    if run_id and (stopped or reason):
        r = await Execution(db).get(run_id)
        if r:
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
                    await move(conn, r, "paused", stopped or reason)
    await summary(db, p)


async def turn(db: AsyncEngine, p: int, root: Path, settings: Settings) -> None:
    if await summary(db, p):
        return
    async with db.begin() as c:
        remaining = await c.scalar(
            text("""UPDATE worker_limits SET started=clock_timestamp(),served=clock_timestamp()
            WHERE project_id=:p AND started IS NULL AND stopped IS NULL
            RETURNING seconds_limit-elapsed"""),
            {"p": p},
        )
    if remaining is None:
        return
    reason = None
    try:
        if remaining <= 0:
            raise Exhausted
        async with asyncio.timeout(float(remaining)) as deadline:
            await advance(
                db,
                p,
                root,
                settings.check_timeout,
                web_timeout=settings.web_check_timeout,
            )
    except Exhausted:
        reason = "budget"
    except TimeoutError:
        reason = "budget" if deadline.expired() else "infrastructure"
    except UnknownCharge:
        reason = "uncertain"
    except Exception:  # noqa: BLE001 - isolate untrusted adapter failures
        # Never log model responses, repository data or SDK exceptions.
        reason = "infrastructure"
    await finish(db, p, reason)


async def ready(db: AsyncEngine) -> list[int]:
    async with db.connect() as c:
        return list(
            await c.scalars(
                text("""
            SELECT w.project_id FROM worker_limits w JOIN projects p ON p.id=w.project_id
            JOIN plan_revisions v USING(project_id)
            JOIN publication_jobs j USING(project_id,revision)
            LEFT JOIN ticket_runs r ON r.project_id=p.id AND r.released_at IS NULL
            WHERE v.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=p.id)
            AND v.status='approved' AND j.state IN ('queued','done')
            AND w.stopped IS NULL AND w.started IS NULL AND w.pending IS NULL AND p.github IS NOT NULL
            AND r.runner_token IS NULL AND NOT EXISTS (SELECT FROM jobs WHERE run_id=r.id AND state!='done')
            AND NOT EXISTS (SELECT FROM worker_summaries s WHERE s.project_id=p.id AND s.revision=v.revision)
            AND (r.id IS NULL OR r.state IN ('escalating','developing','verifying','pr_pending','confirming')
                OR (r.state='awaiting_merge' AND (r.approved_sha IS NOT NULL OR p.merge_mode='automatic')))
            ORDER BY w.served NULLS FIRST,w.project_id
        """)
            )
        )


async def serve(
    db: AsyncEngine, root: Path, settings: Settings, stop: asyncio.Event
) -> None:
    await startup(db, root, settings)
    active: dict[int, asyncio.Task[None]] = {}
    async with asyncio.TaskGroup() as group:
        while not stop.is_set():
            active = {p: t for p, t in active.items() if not t.done()}
            for p in await ready(db):
                if len(active) >= settings.worker_concurrency:
                    break
                if p not in active:
                    active[p] = group.create_task(turn(db, p, root, settings))
            try:
                await asyncio.wait_for(stop.wait(), settings.worker_poll_seconds)
            except TimeoutError:
                pass


async def startup(db: AsyncEngine, root: Path, settings: Settings) -> None:
    async with db.connect() as c:
        projects = (
            await c.execute(
                text("""
          SELECT w.project_id,w.started,w.pending,r.state,
            EXISTS(SELECT FROM publication_jobs j WHERE j.project_id=w.project_id AND j.state='paused'
             AND j.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=w.project_id)) AS publication,
            EXISTS(SELECT FROM external_operations o WHERE o.project_id=w.project_id AND o.state='pending'
             AND o.operation_key IN ('push:'||r.id||':'||a.candidate_sha,'pr:'||r.id||':'||a.candidate_sha)) AS pending_pr,
            EXISTS(SELECT FROM provider_usage u WHERE u.project_id=w.project_id AND u.worker_invocation IS NOT NULL AND u.cost_usd IS NULL) AS unknown
          FROM worker_limits w LEFT JOIN ticket_runs r ON r.project_id=w.project_id AND r.released_at IS NULL
          LEFT JOIN attempts a ON a.run_id=r.id AND a.attempt=r.corrections+1
        """)
            )
        ).all()
    for row in projects:
        p = row.project_id
        valid = await recover_local(db, root, p)
        uncertain = row.pending is not None or row.unknown
        if (
            valid
            and not uncertain
            and (
                row.publication
                or row.state == "confirming"
                or (row.state == "pr_pending" and row.pending_pr)
            )
        ):
            try:
                await advance(db, p, root, settings.check_timeout, recover=True)
            except Exception:  # noqa: BLE001 - never disclose transport errors
                valid = False
        if row.started or uncertain or not valid:
            await finish(db, p, "uncertain")
