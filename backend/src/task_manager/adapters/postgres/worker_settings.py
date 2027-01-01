"""Owner controls for enrolled workers. Limits are cumulative per project."""

from typing import Annotated

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.postgres.execution import load, move
from task_manager.adapters.postgres.monitor import ACTIVE, held
from task_manager.adapters.postgres.projects import Conflict
from task_manager.application.context import digest
from task_manager.application.contracts import Contract

Limit = Annotated[int, Field(gt=0, le=2147483647)]


class Limits(Contract):
    request_limit: Limit
    tool_limit: Limit
    seconds_limit: Limit
    version: str


class UsageView(Limits):
    requests: int
    tools: int
    seconds: int
    busy: bool
    budget_stop: bool
    spending_available: bool
    revision: int | None
    ticket: str | None


class ResetUsage(Contract):
    version: str


class Change(Limits):
    resume: bool


async def read(c: AsyncConnection, project: int) -> UsageView | None:
    row = (
        await c.execute(
            text("""
        SELECT w.request_limit,w.tool_limit,w.seconds_limit,w.requests,w.tools,
          ceil(w.elapsed + coalesce(extract(epoch FROM clock_timestamp()-w.started),0)) AS seconds,
          w.started,w.pending,w.stopped,w.elapsed,p.version,p.spending_cents,
          v.revision,r.id,r.ticket_id,r.workflow_version,
          EXISTS(SELECT FROM project_requests WHERE result->>'discussion'=p.id::text
              AND result->>'pending'='true') AS discussing,
          (p.spending_cents > 100*coalesce((SELECT sum(cost_usd) FROM provider_usage WHERE project_id=p.id),0)
           AND NOT EXISTS(SELECT FROM provider_usage WHERE project_id=p.id AND cost_usd IS NULL)) AS funded
        FROM worker_limits w JOIN projects p ON p.id=w.project_id
        LEFT JOIN plan_revisions v ON v.project_id=p.id AND v.revision=(
          SELECT max(revision) FROM plan_revisions WHERE project_id=p.id)
        LEFT JOIN ticket_runs r ON r.project_id=p.id AND r.released_at IS NULL
        WHERE p.id=:p"""),
            {"p": project},
        )
    ).one_or_none()
    if not row:
        return None
    return UsageView(
        request_limit=row.request_limit,
        tool_limit=row.tool_limit,
        seconds_limit=row.seconds_limit,
        requests=row.requests,
        tools=row.tools,
        seconds=int(row.seconds),
        busy=row.started is not None or row.pending is not None or row.discussing,
        budget_stop=row.stopped == "budget",
        spending_available=bool(row.funded),
        revision=row.revision,
        ticket=row.ticket_id,
        version=digest(repr((project, tuple(row)))),
    )


async def change(db: AsyncEngine, project: int, body: Change | ResetUsage) -> UsageView:
    async with db.begin() as c:
        params = {"p": project}
        await c.execute(text("SELECT id FROM projects WHERE id=:p FOR UPDATE"), params)
        run_id = await c.scalar(
            text("""SELECT id FROM ticket_runs WHERE project_id=:p
            AND released_at IS NULL FOR UPDATE"""),
            params,
        )
        await c.execute(
            text("SELECT project_id FROM worker_limits WHERE project_id=:p FOR UPDATE"),
            params,
        )
        old = await read(c, project)
        if not old or old.busy or old.version != body.version:
            raise Conflict
        if isinstance(body, ResetUsage):
            if run_id or not (old.requests or old.tools or old.seconds):
                raise Conflict
            await c.execute(
                text("""UPDATE worker_limits SET requests=0,tools=0,elapsed=0
                    WHERE project_id=:p"""),
                params,
            )
            await c.execute(
                text("""INSERT INTO recovery_log(project_id,revision,decision,reason)
                    VALUES(:p,:rev,'reset_worker_usage',:prior)"""),
                {
                    **params,
                    "rev": old.revision,
                    "prior": f"{old.requests} requests, {old.tools} tools, {old.seconds} seconds",
                },
            )
            reset = await read(c, project)
            assert reset
            return reset
        remaining = min(
            body.request_limit - old.requests,
            body.tool_limit - old.tools,
            body.seconds_limit - old.seconds,
        )
        if remaining < 0 or (
            body.resume
            and (remaining == 0 or not old.budget_stop or not old.spending_available)
        ):
            raise Conflict
        await c.execute(
            text("""UPDATE worker_limits SET request_limit=:request_limit,
            tool_limit=:tool_limit,seconds_limit=:seconds_limit,
            stopped=CASE WHEN :resume THEN NULL ELSE stopped END WHERE project_id=:p"""),
            {**body.model_dump(), "p": project},
        )
        if body.resume:
            if not await c.scalar(
                text("""SELECT 1 FROM plan_revisions v JOIN publication_jobs j USING(project_id,revision)
                JOIN projects p ON p.id=v.project_id
                WHERE v.project_id=:p AND v.revision=:rev AND v.status='approved' AND j.state='done'
                AND p.github IS NOT NULL AND p.role_policy ? 'checks'
                AND (SELECT approved FROM approvals WHERE project_id=:p AND revision=:rev
                    AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
                AND NOT EXISTS(SELECT FROM worker_summaries WHERE project_id=:p AND revision=:rev)
                FOR SHARE OF v,j"""),
                {"p": project, "rev": old.revision},
            ):
                raise Conflict
            if run_id:
                r = await load(c, run_id)
                if (
                    not r
                    or r.revision != old.revision
                    or r.state != "paused"
                    or r.reason != "budget"
                    or not r.resume
                    or r.resume not in ACTIVE
                    or await held(c, project, run_id)
                ):
                    raise Conflict
                await move(c, r, r.resume)
            await c.execute(
                text("""INSERT INTO recovery_log(project_id,run_id,revision,decision,reason)
                VALUES(:p,:run,:rev,'resume_worker','budget')"""),
                {"p": project, "run": run_id, "rev": old.revision},
            )
        updated = await read(c, project)
        assert updated
        return updated
