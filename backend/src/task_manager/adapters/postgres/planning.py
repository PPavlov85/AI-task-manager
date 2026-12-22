import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.postgres.events import record
from task_manager.adapters.postgres.projects import Conflict, remember, replay
from task_manager.application.context import Gateway, digest, encode
from task_manager.application.contracts import Ticket
from task_manager.application.planning import Edit, Message, Version, propose


async def read(
    db: AsyncEngine, project: int, revision: int | None = None
) -> dict[str, Any]:
    async with db.connect() as conn:
        if revision is None:
            sql = """SELECT version,coalesce(turns,'[]') turns,
                (SELECT max(revision) FROM plan_revisions WHERE project_id=p.id) revision
                FROM projects p LEFT JOIN manager_threads m ON m.project_id=p.id WHERE p.id=:p"""
        else:
            sql = """SELECT p.version,r.revision,r.status,
                (SELECT jsonb_agg(jsonb_build_object('ticket_id',t.ticket_id,
                'description',t.description,'acceptance_criteria',t.acceptance_criteria,
                'dependencies',ARRAY(SELECT requires FROM dependencies d WHERE
                (d.project_id,d.revision,d.ticket_id)=(t.project_id,t.revision,t.ticket_id) ORDER BY requires))
                ORDER BY t.position) FROM tickets t WHERE t.project_id=p.id AND t.revision=r.revision) tickets
                FROM projects p JOIN plan_revisions r ON p.id=r.project_id
                WHERE p.id=:p AND r.revision=:r"""
        row = (
            (await conn.execute(text(sql), {"p": project, "r": revision}))
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise Conflict
        result = dict(row)
        if revision is None:
            result["turns"] = [
                {
                    "owner": owner,
                    "manager": json.loads(reply) if reply.endswith("}") else reply,
                }
                for owner, reply in map(json.loads, row["turns"])
            ]
        return result


async def draft(conn: AsyncConnection, p: int, r: int, tickets: list[Ticket]) -> None:
    params = {"p": p, "r": r}
    await conn.execute(
        text("""UPDATE plan_revisions SET status='superseded'
        WHERE project_id=:p AND status IN ('draft','approved')"""),
        params,
    )
    await conn.execute(
        text("""UPDATE publication_jobs SET state='paused'
        WHERE project_id=:p AND state='queued'"""),
        params,
    )
    await conn.execute(
        text("""UPDATE ticket_runs SET state='paused'
        WHERE project_id=:p AND released_at IS NULL AND lower(state)='ready'"""),
        params,
    )
    await conn.execute(
        text("""INSERT INTO plan_revisions(project_id,revision,status)
        VALUES (:p,:r,'draft')"""),
        params,
    )
    await conn.execute(
        text("""INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
        VALUES(:p,:r,:id,:n,:description,CAST(:criteria AS jsonb))"""),
        [
            {
                **params,
                "id": t.ticket_id,
                "n": n,
                "description": t.description,
                "criteria": encode(t.acceptance_criteria),
            }
            for n, t in enumerate(tickets, 1)
        ],
    )
    edges = [
        {**params, "id": t.ticket_id, "requires": dep}
        for t in tickets
        for dep in t.dependencies
    ]
    if edges:
        await conn.execute(
            text("""INSERT INTO dependencies(project_id,revision,ticket_id,requires)
            VALUES(:p,:r,:id,:requires)"""),
            edges,
        )


async def command(
    db: AsyncEngine,
    gateway: Gateway,
    project: int,
    key: str,
    action: str,
    revision: int,
    body: Version,
) -> dict[str, Any]:
    fingerprint = digest(encode([project, action, revision, body.model_dump()]))
    params = {"p": project, "r": revision, "v": body.expected_version}
    tickets: list[Ticket] = []
    if isinstance(body, Message):
        async with db.begin() as conn:
            previous = await replay(conn, key, fingerprint)
            if previous is not None:
                return previous
            source = (
                await conn.execute(
                    text("""SELECT models,coalesce(turns,'[]') turns FROM projects
                LEFT JOIN manager_threads ON project_id=id WHERE id=:p AND version=:v"""),
                    params,
                )
            ).one_or_none()
            if source is None:
                raise Conflict
        turn, plan, usage = await propose(
            gateway, source.models, source.turns, body.message
        )
        tickets = plan.tickets
    elif isinstance(body, Edit):
        tickets = body.tickets
    async with db.begin() as conn:
        previous = await replay(conn, key, fingerprint)
        if previous is not None:
            return previous
        version = await conn.scalar(
            text("""UPDATE projects SET version=version+1
            WHERE id=:p AND version=:v RETURNING version"""),
            params,
        )
        if not version:
            raise Conflict
        latest = await conn.scalar(
            text(
                """SELECT coalesce(max(revision),0) FROM plan_revisions WHERE project_id=:p"""
            ),
            params,
        )
        if isinstance(body, Message):
            await conn.execute(
                text("""INSERT INTO manager_threads(project_id,turns) VALUES(:p,CAST(:turn AS jsonb))
                ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns"""),
                {**params, "turn": encode([turn])},
            )
        elif latest != revision:
            raise Conflict
        if tickets:
            revision = latest + 1
            await draft(conn, project, revision, tickets)
            if isinstance(body, Message):
                for call in usage:
                    await record(conn, project, revision, None, call)
            status = "draft"
        else:
            approved = action == "approve"
            status = "approved" if approved else "refused"
            if not await conn.scalar(
                text("""UPDATE plan_revisions SET status=:status WHERE project_id=:p
                AND revision=:r AND status='draft' RETURNING revision"""),
                {**params, "status": status},
            ):
                raise Conflict
            await conn.execute(
                text("""INSERT INTO approvals(project_id,revision,approved)
                VALUES(:p,:r,:approved)"""),
                {**params, "approved": approved},
            )
            if approved:
                await conn.execute(
                    text(
                        "INSERT INTO publication_jobs(project_id,revision) VALUES(:p,:r)"
                    ),
                    params,
                )
        result: dict[str, Any] = {
            "version": version,
            "revision": revision,
            "status": status,
        }
        if status == "approved":
            result["job_id"] = f"publication-{revision}"
        return await remember(
            conn,
            key,
            fingerprint,
            result,
        )
