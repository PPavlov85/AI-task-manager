"""One transaction per event. Stale or inapplicable observations return None."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.adapters.runner.registry import PROFILES
from task_manager.application.execution import Pull, Run

SHA = re.compile("[0-9a-f]{40}")
SELECT = """SELECT r.id,r.project_id,p.repository_id,r.revision,r.ticket_id,r.state,
    r.workflow_version,r.corrections,r.target_branch,r.base_sha,a.candidate_sha,
    r.pr_number,r.approved_sha,r.reason,r.resume_state
    FROM ticket_runs r JOIN projects p ON p.id=r.project_id
    JOIN attempts a ON a.run_id=r.id AND a.attempt=r.corrections+1
    WHERE r.id=:id AND r.target_branch IS NOT NULL"""


async def load(c: AsyncConnection, id: int) -> Run | None:
    row = (await c.execute(text(SELECT), {"id": id})).one_or_none()
    return Run(*row) if row else None


@asynccontextmanager
async def locked(
    db: AsyncEngine, run: Run, *states: str
) -> AsyncIterator[AsyncConnection | None]:
    async with db.begin() as c:
        if (
            run.state not in states
            or not await c.scalar(
                text("SELECT id FROM projects WHERE id=:project FOR SHARE"), vars(run)
            )
            or not await c.scalar(
                text("""
            SELECT r.id FROM ticket_runs r JOIN plan_revisions v USING(project_id,revision)
            WHERE r.id=:id AND r.released_at IS NULL AND v.status='approved'
            AND (SELECT approved FROM approvals WHERE project_id=r.project_id
                AND revision=r.revision AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
            FOR UPDATE OF r FOR SHARE OF v"""),
                {"id": run.id},
            )
            or await load(c, run.id) != run
        ):
            yield None
        else:
            yield c


async def move(
    c: AsyncConnection, r: Run, state: str, reason: str | None = None
) -> Run | None:
    await c.execute(
        text("""UPDATE ticket_runs SET state=:state,reason=:reason,
        check_floor=CASE WHEN CAST(:reason AS text)='drift' THEN (SELECT coalesce(max(id),0) FROM checks)
                         ELSE check_floor END,
        resume_state=CASE WHEN :state='paused' THEN state END,
        approved_sha=CASE WHEN :state IN ('blocked','developing','verifying') THEN NULL ELSE approved_sha END,
        released_at=CASE WHEN :state='merged' THEN now() END,
        workflow_version=workflow_version+1 WHERE id=:id"""),
        {"state": state, "reason": reason, "id": r.id},
    )
    return await load(c, r.id)


MAX_CORRECTIONS = 3


async def correct(c: AsyncConnection, r: Run) -> Run | None:
    if r.corrections == MAX_CORRECTIONS:
        return await move(c, r, "escalating")
    if r.corrections > MAX_CORRECTIONS:
        return await move(c, r, "blocked", "correction_exhausted")
    return await next_attempt(c, r)


async def next_attempt(c: AsyncConnection, r: Run) -> Run | None:
    await c.execute(
        text("UPDATE ticket_runs SET corrections=corrections+1 WHERE id=:id"),
        {"id": r.id},
    )
    await c.execute(
        text("INSERT INTO attempts(run_id,attempt) VALUES(:id,:attempt)"),
        {"id": r.id, "attempt": r.corrections + 2},
    )
    return await move(c, r, "developing")


class Execution:
    def __init__(self, db: AsyncEngine):
        self.db = db

    async def get(self, id: int) -> Run | None:
        async with self.db.connect() as c:
            return await load(c, id)

    async def claim(self, project: int, base: str) -> Run | None:
        if not SHA.fullmatch(base):
            raise ValueError("invalid base")
        async with self.db.begin() as c:
            p = (
                await c.execute(
                    text("""SELECT target_branch,role_policy FROM projects
                WHERE id=:p FOR UPDATE SKIP LOCKED"""),
                    {"p": project},
                )
            ).one_or_none()
            if not p:
                return None
            checks = p.role_policy.get("checks")
            if (
                not isinstance(checks, list)
                or not checks
                or not all(isinstance(k, str) and k in PROFILES for k in checks)
            ):
                return None
            id = await c.scalar(
                text(
                    COMPLETION
                    + """
                INSERT INTO ticket_runs(project_id,revision,ticket_id,state,base_sha,target_branch,required_checks)
                SELECT t.project_id,t.revision,t.ticket_id,'developing',:base,:target,
                CASE WHEN v.architecture IS NOT NULL THEN ARRAY[v.architecture->'work'->t.ticket_id->>'check'] ELSE CAST(:checks AS text[]) END
                FROM tickets t JOIN plan_revisions v USING(project_id,revision)
                JOIN publication_jobs j USING(project_id,revision)
                WHERE t.project_id=:p AND v.status='approved' AND j.state='done'
                AND (v.architecture IS NULL OR v.architecture->'work' ? t.ticket_id)
                AND (SELECT approved FROM approvals WHERE project_id=:p
                    AND revision=t.revision AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
                AND t.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=:p)
                AND NOT EXISTS (SELECT FROM tickets x WHERE x.project_id=:p AND x.revision=t.revision
                    AND (x.issue_id IS NULL OR x.issue_id<=0 OR coalesce(trim(x.board_item_id),'')=''))
                AND NOT EXISTS (SELECT FROM ticket_runs r WHERE r.project_id=:p
                    AND r.released_at IS NULL)
                AND NOT EXISTS (SELECT FROM completed m WHERE m.ticket_id=t.ticket_id)
                AND NOT EXISTS (SELECT FROM dependencies d WHERE d.project_id=:p AND d.revision=t.revision
                    AND d.ticket_id=t.ticket_id AND NOT EXISTS (
                        SELECT FROM completed m WHERE m.ticket_id=d.requires))
                ORDER BY t.position LIMIT 1 RETURNING id"""
                ),
                {
                    "p": project,
                    "base": base,
                    "target": p.target_branch,
                    "checks": checks,
                },
            )
            if not id:
                return None
            await c.execute(
                text("INSERT INTO attempts(run_id,attempt) VALUES(:id,1)"), {"id": id}
            )
            return await load(c, id)

    async def freeze(self, r: Run, head: str) -> Run | None:
        if not SHA.fullmatch(head) or head == r.base:
            return None
        async with locked(self.db, r, "developing") as c:
            if not c or r.head:
                return None
            await c.execute(
                text("""UPDATE attempts SET candidate_sha=:head
                WHERE run_id=:id AND attempt=:n"""),
                {"id": r.id, "head": head, "n": r.corrections + 1},
            )
            return await move(c, r, "verifying")

    async def verify(
        self, r: Run, head: str, qa: Literal["accept", "reject"] | None = None
    ) -> Run | None:
        async with locked(self.db, r, "verifying") as c:
            if not c or not r.head or r.head != head:
                return None
            rows = (
                await c.execute(
                    text("""
                SELECT a.id,k.name,b.outcome,b.image_digest,b.id AS evidence
                FROM ticket_runs r JOIN attempts a ON a.run_id=r.id AND a.attempt=r.corrections+1
                CROSS JOIN LATERAL unnest(r.required_checks) k(name)
                LEFT JOIN LATERAL (SELECT * FROM checks WHERE attempt_id=a.id AND
                    candidate_sha=a.candidate_sha AND check_id=k.name AND id>r.check_floor
                    ORDER BY id DESC LIMIT 1) b ON true WHERE r.id=:id"""),
                    {"id": r.id},
                )
            ).all()
            if not rows or any(
                not x.outcome
                or x.name not in PROFILES
                or PROFILES[x.name].image.split("@")[1] != x.image_digest
                for x in rows
            ):
                return None
            if any(x.outcome in ("timeout", "infrastructure") for x in rows):
                return await move(c, r, "paused", "infrastructure")
            if all(x.outcome == "passed" for x in rows):
                if qa not in ("accept", "reject"):
                    return None
                await c.execute(
                    text("""INSERT INTO reviews(attempt_id,candidate_sha,verdict,evidence)
                    VALUES(:attempt,:head,:qa,to_jsonb(CAST(:ids AS bigint[])))"""),
                    {
                        "attempt": rows[0].id,
                        "head": head,
                        "qa": qa,
                        "ids": [x.evidence for x in rows],
                    },
                )
                if qa == "accept":
                    return await move(c, r, "pr_pending")
            return await correct(c, r)

    async def approve(self, r: Run, head: str) -> Run | None:
        async with locked(self.db, r, "awaiting_merge") as c:
            if not c or r.head != head or r.approval:
                return None
            await c.execute(
                text("""INSERT INTO approvals(project_id,revision,run_id,head_sha,approved)
                VALUES(:project,:revision,:id,:head,true)"""),
                vars(r),
            )
            await c.execute(
                text("UPDATE ticket_runs SET approved_sha=:head WHERE id=:id"), vars(r)
            )
            return await move(c, r, r.state)

    async def observe(self, run: Run, pull: Pull) -> Run | None:
        r = run
        async with locked(
            self.db, r, "pr_pending", "awaiting_merge", "confirming"
        ) as c:
            if (
                not c
                or pull.repository != r.repository
                or pull.number <= 0
                or (r.pr and pull.number != r.pr)
            ):
                return None
            # Persisted GitHub PRs require the durable merge operation and ancestry check.
            if await c.scalar(
                text("""SELECT 1 FROM external_operations WHERE project_id=:p
                AND operation_key=:key"""),
                {"p": r.project, "key": f"pr:{r.id}:{r.head}"},
            ):
                return None
            policy = (
                await c.execute(
                    text(
                        "SELECT target_branch,merge_mode FROM projects WHERE id=:project FOR SHARE"
                    ),
                    vars(r),
                )
            ).one()
            if (
                pull.target != r.target
                or policy.target_branch != r.target
                or pull.head != r.head
                or (pull.state != "merged" and pull.base != r.base)
            ):
                return await move(c, r, "blocked", "drift")
            if pull.state == "merged" and r.state == "confirming":
                return await move(c, r, "merged")
            if pull.state != "open":
                return await move(c, r, "paused", "uncertain")
            if r.state == "pr_pending":
                await c.execute(
                    text("UPDATE ticket_runs SET pr_number=:pr WHERE id=:id"),
                    {"pr": pull.number, "id": r.id},
                )
                return await move(c, r, "awaiting_merge")
            automatic = (
                policy.merge_mode == "automatic" and pull.enforced and pull.current
            )
            if (
                r.state == "awaiting_merge"
                and pull.green
                and (automatic or r.approval == r.head)
            ):
                return await move(c, r, "confirming")
            return None

    async def pause(
        self, run: Run, reason: Literal["infrastructure", "cancelled", "uncertain"]
    ) -> Run | None:
        async with locked(
            self.db,
            run,
            "escalating",
            "developing",
            "verifying",
            "pr_pending",
            "awaiting_merge",
            "confirming",
        ) as c:
            return await move(c, run, "paused", reason) if c else None

    async def owner_resume(self, r: Run) -> Run | None:
        async with locked(self.db, r, "paused") as c:
            if not c or not r.resume:
                return None
            return await move(c, r, r.resume)

    async def owner_rebase(
        self, r: Run, base: str, *, needs_code: bool = False
    ) -> Run | None:
        """Restore the reviewed head for fresh checks, or charge new code to the correction budget."""
        async with locked(self.db, r, "blocked") as c:
            if (
                not c
                or r.reason != "drift"
                or not SHA.fullmatch(base)
                or base == r.head
            ):
                return None
            await c.execute(
                text("""UPDATE ticket_runs SET base_sha=:base,pr_number=NULL,
                check_floor=(SELECT coalesce(max(id),0) FROM checks) WHERE id=:id"""),
                {"base": base, "id": r.id},
            )
            if needs_code:
                return await correct(c, r)
            return await move(c, r, "verifying")
