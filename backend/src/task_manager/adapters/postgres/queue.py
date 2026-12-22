from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.application.worker import Claim

# Database time fences results even before another owner has reclaimed the job.
OWNED = """id=:job AND state='running' AND generation=:generation
    AND lease_owner=:owner AND lease_until>clock_timestamp()"""
EXPIRY = "clock_timestamp() + :lease * interval '1 second'"


class PostgresQueue:
    def __init__(self, db: AsyncEngine, lease: float):
        self.db = db
        self.lease = lease
        self.owner = uuid4().hex

    async def claim(self) -> Claim | None:
        async with self.db.begin() as conn:
            result = await conn.execute(
                text(f"""
                WITH candidate AS (
                    SELECT j.id,r.project_id FROM jobs j JOIN ticket_runs r ON r.id=j.run_id
                    WHERE r.released_at IS NULL AND lower(r.state) NOT IN ('paused','blocked','cancelled')
                      AND EXISTS (SELECT FROM plan_revisions p WHERE p.project_id=r.project_id
                          AND p.revision=r.revision AND p.status='approved')
                      AND ((j.state='running' AND j.lease_until<=clock_timestamp())
                        OR (j.state='queued' AND j.available_at<=clock_timestamp()
                            AND NOT EXISTS (SELECT 1 FROM jobs active
                                WHERE active.run_id=j.run_id AND active.state='running')))
                    ORDER BY j.available_at,j.id
                    FOR UPDATE OF j,r SKIP LOCKED LIMIT 1
                )
                UPDATE jobs SET state='running',lease_owner=:owner,lease_until={EXPIRY},
                    generation=generation+1 FROM candidate c WHERE jobs.id=c.id
                RETURNING jobs.id,run_id,c.project_id,lease_owner,generation,kind,operation_id
            """),
                {"lease": self.lease, "owner": self.owner},
            )
            row = result.one_or_none()
            return Claim(*row) if row else None

    async def renew(self, claim: Claim) -> bool:
        async with self.db.begin() as conn:
            return bool(
                await conn.scalar(
                    text(
                        f"UPDATE jobs SET lease_until={EXPIRY} WHERE {OWNED} RETURNING id"
                    ),
                    {**vars(claim), "lease": self.lease},
                )
            )

    async def dispatch(self, claim: Claim) -> str | None:
        operation = uuid4().hex
        async with self.db.begin() as conn:
            if not await conn.scalar(
                text(
                    f"""SELECT id FROM jobs WHERE {OWNED} AND operation_id IS NULL
                    AND EXISTS (SELECT FROM ticket_runs r WHERE r.id=jobs.run_id
                        AND r.released_at IS NULL AND lower(r.state) NOT IN ('paused','blocked','cancelled')
                        FOR SHARE) FOR UPDATE"""
                ),
                vars(claim),
            ):
                return None
            await conn.execute(
                text("""INSERT INTO external_operations(operation_id,project_id,operation_key,state)
                VALUES (:op,:project,:key,'pending')"""),
                {"op": operation, "project": claim.project, "key": f"job:{claim.job}"},
            )
            await conn.execute(
                text("UPDATE jobs SET operation_id=:op WHERE id=:job"),
                {"op": operation, "job": claim.job},
            )
        return operation

    async def finish(self, claim: Claim, operation: str) -> bool:
        async with self.db.begin() as conn:
            if not await conn.scalar(
                text(f"""UPDATE jobs SET state='done',lease_owner=NULL,lease_until=NULL
                WHERE {OWNED} AND operation_id=:op RETURNING id"""),
                {**vars(claim), "op": operation},
            ):
                return False
            await conn.execute(
                text(
                    "UPDATE external_operations SET state='confirmed' WHERE operation_id=:op"
                ),
                {"op": operation},
            )
        return True

    async def pause(self, claim: Claim, reason: str) -> bool:
        return await pause_claim(self.db, claim, reason)


async def pause_claim(db: AsyncEngine, claim: Claim, reason: str) -> bool:
    async with db.begin() as conn:
        run = await conn.scalar(
            text(f"""UPDATE jobs SET state='paused',pause_reason=:reason,
            lease_owner=NULL,lease_until=NULL WHERE {OWNED} RETURNING run_id"""),
            {**vars(claim), "reason": reason},
        )
        if not run:
            return False
        await conn.execute(
            text("""UPDATE ticket_runs SET state='paused',resume_state=state,
                 reason='uncertain',workflow_version=workflow_version+1
                 WHERE id=:run AND released_at IS NULL
                 AND lower(state) NOT IN ('blocked','paused','cancelled')"""),
            {"run": run},
        )
    return True
