"""Single host writer, durable reservations before dispatch, no network in transactions."""

from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.adapters.postgres.execution import locked
from task_manager.application.context import Usage, encode
from task_manager.application.execution import Run


class Exhausted(Exception):
    pass


async def charge(
    db: AsyncEngine,
    r: Run,
    tools: int = 0,
    invocation: int | None = None,
    policy: dict[str, list[str]] | None = None,
) -> None:
    async with locked(db, r, r.state) as c:
        if not c:
            raise PermissionError
        if policy is not None and policy != await c.scalar(
            text("SELECT role_policy FROM projects WHERE id=:project"), vars(r)
        ):
            raise PermissionError
        ok = await c.scalar(
            text("""
        UPDATE worker_limits w SET requests=requests+:n,tools=tools+:tools,pending=:inv
        FROM projects p WHERE p.id=:project AND w.project_id=p.id
        AND stopped IS NULL AND pending IS NULL AND started IS NOT NULL
        AND NOT EXISTS (SELECT FROM provider_usage WHERE project_id=p.id AND run_id IS NOT NULL AND cost_usd IS NULL)
        AND 100*coalesce((SELECT sum(cost_usd) FROM provider_usage WHERE project_id=p.id),0)<p.spending_cents
        RETURNING w.project_id"""),
            {
                **vars(r),
                "n": int(invocation is not None),
                "tools": tools,
                "inv": invocation,
            },
        )
        if not ok:
            raise Exhausted


async def settle(
    db: AsyncEngine, inv: int, u: Usage, *, failure: str | None = None
) -> None:
    async with db.begin() as c:
        params = {**vars(u), "inv": inv, "failure": failure}
        p = await c.scalar(
            text("""UPDATE role_invocations SET actual_model=:model,failure_code=:failure,finish_reason=:finish_reason,reasoning_tokens=:reasoning_tokens WHERE id=:inv
            AND actual_model IS NULL AND role=:role RETURNING project_id"""),
            params,
        )
        if not p or not await c.scalar(
            text("""UPDATE worker_limits SET pending=NULL WHERE project_id=:p
            AND pending=:inv RETURNING project_id"""),
            {**params, "p": p},
        ):
            raise PermissionError
        await c.execute(
            text("""INSERT INTO provider_usage(project_id,revision,run_id,role,model,
          input_tokens,output_tokens,cost_usd,elapsed_ms,retries,request_id,worker_invocation)
          SELECT project_id,revision,run_id,role,:model,:input_tokens,:output_tokens,:cost_usd,
          :elapsed_ms,:retries,:request_id,id FROM role_invocations WHERE id=:inv"""),
            params,
        )
    if u.cost_usd is None:
        raise UnknownCharge


class UnknownCharge(Exception):
    pass


async def reconcile_charge(
    db: AsyncEngine, inv: int, amount: Decimal, *, scope: tuple[int, int] | None = None
) -> None:
    """Owner supplies the verified amount, including zero for a confirmed non-dispatch."""
    if not amount.is_finite() or amount < 0:
        raise ValueError
    async with db.begin() as c:
        if scope is not None and not await c.scalar(
            text("""
          SELECT 1 FROM ticket_runs r JOIN role_invocations i ON i.run_id=r.id AND i.project_id=r.project_id
          WHERE r.id=:run AND r.project_id=:project AND i.id=:inv
          AND r.state='paused' AND r.reason='uncertain' AND r.released_at IS NULL
          FOR UPDATE OF r"""),
            {"project": scope[0], "run": scope[1], "inv": inv},
        ):
            raise ValueError
        params = {"inv": inv, "amount": amount}
        p = await c.scalar(
            text("""SELECT project_id FROM worker_limits WHERE stopped='uncertain' AND started IS NULL AND (pending IS NULL OR pending=:inv)
            AND (pending=:inv OR project_id IN (SELECT project_id FROM provider_usage
            WHERE worker_invocation=:inv AND cost_usd IS NULL)) FOR UPDATE"""),
            params,
        )
        if not p:
            raise ValueError
        await c.execute(
            text("""INSERT INTO provider_usage(project_id,revision,run_id,role,model,cost_usd,
            elapsed_ms,worker_invocation) SELECT project_id,revision,run_id,role,requested_model,:amount,0,id
            FROM role_invocations WHERE id=:inv ON CONFLICT(worker_invocation) DO UPDATE SET cost_usd=:amount
            WHERE provider_usage.cost_usd IS NULL"""),
            params,
        )
        await c.execute(
            text("""INSERT INTO recovery_log(project_id,run_id,workflow_version,decision,invocation,amount)
            SELECT project_id,run_id,workflow_version,'reconcile_charge',id,:amount FROM role_invocations WHERE id=:inv"""),
            params,
        )
        await c.execute(
            text(
                "UPDATE worker_limits SET pending=NULL,stopped=NULL WHERE project_id=:p"
            ),
            {"p": p},
        )


async def summary(db: AsyncEngine, p: int) -> bool:
    async with db.begin() as c:
        row = (
            await c.execute(
                text(
                    COMPLETION
                    + """
          SELECT v.revision,count(*) AS total FROM plan_revisions v JOIN tickets t USING(project_id,revision)
          WHERE v.project_id=:p AND v.status='approved'
          AND v.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=:p)
          GROUP BY v.revision HAVING bool_and(EXISTS(SELECT FROM completed m WHERE m.ticket_id=t.ticket_id))
        """
                ),
                {"p": p},
            )
        ).one_or_none()
        if row and await c.scalar(
            text("""INSERT INTO worker_summaries VALUES(:p,:rev)
            ON CONFLICT DO NOTHING RETURNING revision"""),
            {"p": p, "rev": row.revision},
        ):
            turn = encode(
                [
                    "Execution update",
                    f"Revision {row.revision} complete. Confirmed merges for all {row.total} tickets.",
                ]
            )
            await c.execute(
                text("""INSERT INTO manager_threads(project_id,turns) VALUES(:p,CAST(:turn AS jsonb))
              ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns"""),
                {"p": p, "turn": encode([turn])},
            )
        return row is not None
