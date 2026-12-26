"""Validate the Architect handoff and bind technical scope to an owner decision."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.adapters.postgres.projects import Conflict
from task_manager.adapters.workspace.files import permitted
from task_manager.application.architecture import Architecture, Proposal
from task_manager.application.context import encode
from task_manager.application.contracts import Ticket
from task_manager.application.planning import Edit


async def completed(c: AsyncConnection, project: int) -> list[str]:
    return list(
        await c.scalars(
            text(COMPLETION + " SELECT ticket_id FROM completed ORDER BY position"),
            {"p": project},
        )
    )


def validate_proposal(
    data: dict[str, Any], view: dict[str, Any]
) -> tuple[Architecture, Edit]:
    result = Proposal.model_validate(data)
    done = set(view["completed"])
    kept = [
        Ticket(
            ticket_id=t["ticket_id"],
            description=t["description"],
            acceptance_criteria=t["acceptance_criteria"],
            dependencies=t["dependencies"],
        )
        for t in view["tickets"]
        if t["ticket_id"] in done
    ]
    work = result.architecture.work
    if set(work) != {t.ticket_id for t in result.tickets} or done.intersection(work):
        raise ValueError
    tickets = sorted(
        kept + result.tickets, key=lambda t: int(t.ticket_id.removeprefix("T"))
    )
    plan = Edit(expected_version=view["version"], tickets=tickets)
    available = set(view["files"] or [])
    earlier: set[str] = set()
    creators: dict[str, str] = {}
    for i, t in enumerate(tickets, 1):
        if t.ticket_id != f"T{i}" or not set(t.dependencies) <= earlier:
            raise ValueError
        earlier.add(t.ticket_id)
        if t.ticket_id in done:
            continue
        spec = work[t.ticket_id]
        if not permitted(spec.path):
            raise ValueError
        if spec.operation == "create":
            if spec.path in creators:
                raise ValueError
            creators[spec.path] = t.ticket_id
            available.add(spec.path)
        elif (
            spec.path not in available
            or spec.path in creators
            and creators[spec.path] not in t.dependencies
        ):
            raise ValueError
        if spec.check == "calculator.integration" and (
            "server.js" not in available
            or ("server.js" in creators and creators["server.js"] not in t.dependencies)
        ):
            raise ValueError
    return result.architecture, plan


async def guard_draft(c: AsyncConnection, p: int, *, retire: bool = False) -> None:
    # Never discard a candidate, pending charge, owner hold or in-flight operation.
    row = (
        await c.execute(
            text("""SELECT id,workflow_version,state,reason,revision FROM ticket_runs
        WHERE project_id=:p AND released_at IS NULL FOR UPDATE"""),
            {"p": p},
        )
    ).one_or_none()
    if await c.scalar(
        text("""SELECT 1 FROM worker_limits WHERE project_id=:p AND
        (pending IS NOT NULL OR started IS NOT NULL OR stopped IS NOT NULL AND stopped!='awaiting_start') FOR UPDATE"""),
        {"p": p},
    ):
        raise Conflict
    if not row:
        return
    if (
        row.state != "paused"
        or row.reason != "no_changes"
        or not await c.scalar(
            text("""SELECT id FROM ticket_runs
        WHERE id=:id AND pr_number IS NULL AND runner_token IS NULL AND corrections=0
        AND NOT EXISTS(SELECT FROM attempts WHERE run_id=:id AND candidate_sha IS NOT NULL)
        AND NOT EXISTS(SELECT FROM jobs WHERE run_id=:id AND state!='done')
        AND NOT EXISTS(SELECT FROM recovery_log WHERE run_id=:id AND workflow_version=:previous AND decision='hold')"""),
            {"id": row.id, "previous": row.workflow_version - 1},
        )
    ):
        raise Conflict
    if retire:
        await c.execute(
            text("""INSERT INTO recovery_log(project_id,run_id,revision,workflow_version,decision,prior_state,reason)
            VALUES(:p,:id,:revision,:workflow_version,'replace_plan',:state,:reason)"""),
            {"p": p, **row._mapping},
        )
        await c.execute(
            text("""UPDATE ticket_runs SET state='cancelled',reason='cancelled',released_at=now(),
            resume_state=NULL,workflow_version=workflow_version+1 WHERE id=:id"""),
            {"id": row.id},
        )


async def approve_design(
    c: AsyncConnection, p: int, revision: int, design: Architecture
) -> None:
    await guard_draft(c, p)
    policy = await c.scalar(
        text("SELECT role_policy FROM projects WHERE id=:p"), {"p": p}
    )
    known = set(policy.get("files", []))
    for ticket, spec in design.work.items():
        if (
            spec.operation == "edit"
            and spec.path not in known
            and not any(
                x.operation == "create" and x.path == spec.path
                for x in design.work.values()
            )
        ):
            raise Conflict
        await c.execute(
            text("""UPDATE tickets SET decisions=CAST(:details AS jsonb)
            WHERE project_id=:p AND revision=:rev AND ticket_id=:ticket"""),
            {
                "p": p,
                "rev": revision,
                "ticket": ticket,
                "details": encode(
                    [
                        f"{spec.operation} {spec.path}. Check: {spec.check}",
                        spec.instructions[:512],
                        spec.instructions[512:],
                        design.summary[:512],
                    ]
                ),
            },
        )
    if policy.get("developer") and policy.get("qa"):
        # Only the owner approval extends the enrolled worker's file and check lists.
        policy.pop("calculator_options", None)
        for key, extra in (
            ("files", [x.path for x in design.work.values()]),
            (
                "create",
                [x.path for x in design.work.values() if x.operation == "create"],
            ),
            ("checks", [x.check for x in design.work.values()]),
        ):
            policy[key] = sorted(set(policy.get(key, [])).union(extra))
        await c.execute(
            text("UPDATE projects SET role_policy=CAST(:policy AS jsonb) WHERE id=:p"),
            {"policy": encode(policy), "p": p},
        )
        await c.execute(
            text(
                "UPDATE worker_limits SET stopped='awaiting_start' WHERE project_id=:p"
            ),
            {"p": p},
        )
