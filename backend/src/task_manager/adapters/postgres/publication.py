"""One explicit publication pass. No database transaction spans a remote call."""

import json
from dataclasses import asdict, dataclass
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.github import PreflightError, Report
from task_manager.adapters.github.publication import (
    Card,
    Issue,
    Publication,
    Unresolved,
)
from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.application.context import digest, encode, safe
from task_manager.application.contracts import Ticket


@dataclass(frozen=True)
class Job:
    project: int
    revision: int
    report: Report
    observe_only: bool = False

    @property
    def params(self) -> dict[str, int | str]:
        return {
            "p": self.project,
            "r": self.revision,
            "repo": self.report.repository_id,
            "board": self.report.project_id,
        }


async def authorized(c: AsyncConnection, job: Job) -> str:
    state = await c.scalar(
        text("""
        SELECT j.state FROM projects p JOIN publication_jobs j ON j.project_id=p.id
        JOIN plan_revisions v ON v.project_id=j.project_id AND v.revision=j.revision
        WHERE p.id=:p AND j.revision=:r AND p.repository_id=:repo AND p.board_id=:board
        AND v.status='approved' AND j.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=:p)
        AND (SELECT approved FROM approvals WHERE project_id=:p AND revision=:r
            AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
        FOR UPDATE OF j FOR SHARE OF p,v"""),
        job.params,
    )
    if state not in ("queued", "paused", "done"):
        raise Unresolved
    return str(state)


async def reserve(db: AsyncEngine, job: Job, key: str) -> str | None:
    async with db.begin() as c:
        if await authorized(c, job) == "done":
            raise Unresolved
        params = {**job.params, "key": key, "op": uuid4().hex}
        await c.execute(
            text("""INSERT INTO external_operations(operation_id,project_id,operation_key,state)
            VALUES(:op,:p,:key,'prepared') ON CONFLICT(project_id,operation_key) DO NOTHING"""),
            params,
        )
        prior = await c.scalar(
            text(
                """SELECT result FROM external_operations WHERE project_id=:p AND operation_key=:key"""
            ),
            params,
        )
        return (prior.get("node") or prior["id"]) if prior else None


async def dispatch(db: AsyncEngine, job: Job, key: str) -> str:
    if job.observe_only:
        raise Unresolved
    # Only the first dispatcher may send a mutation. A lost response leaves
    # pending intent for future readers to reconcile, never blindly replay.
    async with db.begin() as c:
        if await authorized(c, job) == "done":
            raise Unresolved
        op = await c.scalar(
            text("""UPDATE external_operations SET state='pending'
            WHERE project_id=:p AND operation_key=:key AND state='prepared'
            RETURNING operation_id"""),
            {**job.params, "key": key},
        )
        if not op:
            raise Unresolved
        return str(op)


async def confirm(
    db: AsyncEngine, job: Job, ticket: str, key: str, value: Issue | Card
) -> None:
    async with db.begin() as c:
        await authorized(c, job)
        params = {
            **job.params,
            **asdict(value),
            "ticket": ticket,
            "key": key,
            "result": json.dumps(asdict(value)),
        }
        if isinstance(value, Issue):
            update = "issue_id=:id,issue_number=:number,issue_node_id=:node"
        else:
            update = "board_item_id=:id,board_status=:status"
        await c.execute(
            text(f"""UPDATE tickets SET {update}
            WHERE project_id=:p AND revision=:r AND ticket_id=:ticket"""),
            params,
        )
        await c.execute(
            text("""UPDATE external_operations SET state='confirmed',result=CAST(:result AS jsonb)
            WHERE project_id=:p AND operation_key=:key"""),
            params,
        )


async def publish_ticket(
    db: AsyncEngine, job: Job, api: Publication, t: Ticket
) -> None:
    safe(t.model_dump_json())
    async with db.connect() as c:
        merged = (
            await c.execute(
                text(
                    COMPLETION
                    + """
            SELECT issue_id,issue_number,issue_node_id,board_item_id FROM completed
            WHERE ticket_id=:ticket AND revision<:r"""
                ),
                {**job.params, "ticket": t.ticket_id},
            )
        ).one_or_none()
    if merged:
        if not merged.issue_node_id or not merged.board_item_id:
            raise Unresolved
        remote_issue = await api.find_issue(None, merged.issue_node_id)
        if remote_issue != Issue(
            merged.issue_id, merged.issue_number, merged.issue_node_id
        ):
            raise Unresolved
        existing = await api.find_card(merged.issue_node_id)
        if not existing or existing.id != merged.board_item_id:
            raise Unresolved
        async with db.begin() as c:
            await authorized(c, job)
            await c.execute(
                text("""UPDATE tickets SET issue_id=:issue_id,issue_number=:issue_number,
                issue_node_id=:issue_node_id,board_item_id=:board_item_id,board_status=:status
                WHERE project_id=:p AND revision=:r AND ticket_id=:ticket"""),
                {
                    **job.params,
                    **merged._mapping,
                    "status": existing.status,
                    "ticket": t.ticket_id,
                },
            )
        return
    # Older deployments keyed Issues by ticket ID alone. Keep the original
    # mapping only for the same scope, even if a later draft reuses T1.
    legacy = digest(encode([job.report.repository_id, t.ticket_id]))
    async with db.connect() as c:
        prior = (
            await c.execute(
                text("""
            SELECT t.description,t.acceptance_criteria,
                ARRAY(SELECT requires FROM dependencies d WHERE d.project_id=t.project_id
                  AND d.revision=t.revision AND d.ticket_id=t.ticket_id ORDER BY requires) dependencies
            FROM tickets t JOIN publication_jobs j USING(project_id,revision)
            WHERE t.project_id=:p AND t.ticket_id=:ticket AND t.revision<=:r
              AND (t.issue_id IS NOT NULL OR j.state='paused')
              AND EXISTS(SELECT FROM external_operations WHERE project_id=:p AND operation_key=:key)
            ORDER BY (t.issue_id IS NULL),t.revision LIMIT 1
        """),
                {**job.params, "ticket": t.ticket_id, "key": "issue:" + legacy},
            )
        ).one_or_none()
    identity = (
        legacy
        if prior
        and (prior.description, prior.acceptance_criteria, prior.dependencies)
        == (t.description, t.acceptance_criteria, t.dependencies)
        else digest(encode([job.report.repository_id, t.model_dump()]))
    )
    marker = f"<!-- ai-task-manager:ticket:{identity} -->"
    key = f"issue:{identity}"
    known = await reserve(db, job, key)
    remote = await api.find_issue(marker, known)
    if not remote:
        criteria = "\n".join(f"- [ ] {item}" for item in t.acceptance_criteria)
        deps = ", ".join(t.dependencies) or "None"
        title = " ".join(f"[{t.ticket_id}] {t.description}".split())[:200]
        body = f"{marker}\n\n{t.description}\n\n## Acceptance criteria\n\n{criteria}\n\n## Dependencies\n\n{deps}"
        if body.count("<!-- ai-task-manager:") != 1:
            raise Unresolved
        remote = await api.create(await dispatch(db, job, key), title, body)
    await confirm(db, job, t.ticket_id, key, remote)
    key = f"card:{job.report.project_id}:{remote.node}"
    known = await reserve(db, job, key)
    card = await api.find_card(remote.node)
    if not card:
        card = await api.add(await dispatch(db, job, key), remote.node)
    if known and known != card.id:
        raise Unresolved
    await confirm(db, job, t.ticket_id, key, card)


async def publish(
    db: AsyncEngine,
    project: int,
    revision: int,
    api: Publication,
    *,
    observe_only: bool = False,
) -> bool:
    job = Job(project, revision, api.report, observe_only)
    try:
        async with db.begin() as c:
            if await authorized(c, job) == "done":
                return True
            rows = (
                (
                    await c.execute(
                        text("""
                SELECT t.ticket_id,t.description,t.acceptance_criteria,
                    ARRAY(SELECT d.requires FROM dependencies d WHERE d.project_id=:p
                        AND d.revision=:r AND d.ticket_id=t.ticket_id ORDER BY d.requires) dependencies
                FROM tickets t WHERE t.project_id=:p AND t.revision=:r ORDER BY position
            """),
                        job.params,
                    )
                )
                .mappings()
                .all()
            )
            if not rows:
                raise Unresolved
            await c.execute(
                text("""UPDATE publication_jobs SET state='paused'
                WHERE project_id=:p AND revision=:r AND state='queued'"""),
                job.params,
            )
        for row in rows:
            await publish_ticket(db, job, api, Ticket.model_validate(dict(row)))
        if observe_only:
            return False
        async with db.begin() as c:
            await authorized(c, job)
            return bool(
                await c.scalar(
                    text("""UPDATE publication_jobs SET state='done'
                WHERE project_id=:p AND revision=:r AND NOT EXISTS (
                    SELECT FROM tickets WHERE project_id=:p AND revision=:r AND
                    (issue_id IS NULL OR issue_node_id IS NULL OR board_item_id IS NULL))
                RETURNING true"""),
                    job.params,
                )
            )
    except (
        Unresolved,
        PreflightError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return False
