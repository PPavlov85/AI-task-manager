"""Validate the Architect handoff and bind technical scope to an owner decision."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.adapters.postgres.projects import Conflict
from task_manager.adapters.workspace.files import permitted
from task_manager.application.architecture import (
    Architecture,
    Proposal,
    UnsupportedBuild,
)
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


async def completed_files(c: AsyncConnection, project: int) -> dict[str, str]:
    # The current design omits completed work. Recover the actual primary
    # file from each prerequisite's confirmed merge on this target branch.
    rows = await c.execute(
        text(
            COMPLETION
            + """
            SELECT m.ticket_id,v.architecture->'work'->m.ticket_id->>'path' AS path
            FROM completed m JOIN plan_revisions v USING(project_id,revision)"""
        ),
        {"p": project},
    )
    return {r.ticket_id: r.path for r in rows if r.path and permitted(r.path)}


class DesignConflict(ValueError):
    """Only controller-authored guidance may be relayed to chat."""


def validate_proposal(
    data: dict[str, Any], view: dict[str, Any]
) -> tuple[Architecture, Edit]:
    result = Proposal.model_validate(data)
    done = set(view["completed"])
    # The controller restores completed tickets. Ignore redundant copies,
    # including any model-supplied changes to their requirements.
    result.tickets = [t for t in result.tickets if t.ticket_id not in done]
    for key in done:
        result.architecture.work.pop(key, None)
    if not result.tickets:
        raise DesignConflict(
            "The proposal only covers completed work. What new behavior should the next ticket deliver?"
        )
    for ticket in result.tickets:
        ticket.dependencies = list(dict.fromkeys(ticket.dependencies))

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
    if set(work) != {t.ticket_id for t in result.tickets}:
        raise DesignConflict(
            "The ticket list and file assignments do not match. Should we split the work into one ticket per primary file?"
        )
    tickets = sorted(
        kept + result.tickets, key=lambda t: int(t.ticket_id.removeprefix("T"))
    )
    # Resolve unambiguous read prerequisites before presenting a new
    # draft. Never infer write access or alter fixed ticket dependencies.
    if not view.get("keep_tickets"):
        sources: dict[str, list[str]] = {}
        for ticket in tickets:
            if ticket.ticket_id in done:
                continue
            task = work[ticket.ticket_id]
            reads = list(task.read_files)
            if task.check == "web.build":
                reads.append("package.json")
            for path in reads:
                candidates = sources.get(path, [])
                if len(candidates) != 1 or candidates[0] in ticket.dependencies:
                    continue
                if (
                    path == "package.json"
                    and work[candidates[0]].check != "web.install"
                ):
                    continue
                ticket.dependencies.append(candidates[0])
            sources.setdefault(task.path, []).append(ticket.ticket_id)
    plan = Edit(expected_version=view["version"], tickets=tickets)
    available = set(view["files"] or [])
    earlier: set[str] = set()
    creators: dict[str, str] = {}
    primary = dict(view.get("completed_files", {}))
    for i, t in enumerate(tickets, 1):
        if t.ticket_id != f"T{i}" or not set(t.dependencies) <= earlier:
            raise DesignConflict(
                "The tickets need consecutive IDs in dependency order. Can we keep the requirements and order the prerequisites first?"
            )
        earlier.add(t.ticket_id)
        if t.ticket_id in done:
            continue
        spec = work[t.ticket_id]
        dependencies = {
            primary[key] for key in t.dependencies if key in primary
        } & available
        dependencies.discard(spec.path)
        if (
            not permitted(spec.path)
            or not set(spec.edit_files + spec.read_files) <= dependencies
            or not all(permitted(path) for path in dependencies)
        ):
            raise DesignConflict(
                f"{t.ticket_id} needs a file outside its permitted dependencies. Can we add a prerequisite for the file or split this ticket?"
            )
        primary[t.ticket_id] = spec.path
        if spec.check == "web.build":
            if "package.json" not in dependencies:
                raise UnsupportedBuild
            manifest = next(
                (
                    work[key]
                    for key in t.dependencies
                    if key in work and work[key].path == "package.json"
                ),
                None,
            )
            if manifest:
                if manifest.check != "web.install" or (
                    spec.packages and set(spec.packages) != set(manifest.packages)
                ):
                    raise UnsupportedBuild
                spec.packages = list(manifest.packages)
            libraries = {pin.rsplit("@", 1)[0] for pin in spec.packages}
            if (spec.path.endswith((".tsx", ".jsx")) and "react" not in libraries) or (
                spec.path.endswith(".vue") and "vue" not in libraries
            ):
                raise UnsupportedBuild
        if spec.check == "calculator.integration":
            dependencies.add("server.js")
        # Access to prerequisite code is read-only unless explicitly included
        # in the file changes presented to the owner for this ticket.
        spec.read_files = sorted(dependencies - spec.writable)
        if len(spec.read_files) > 64:
            raise ValueError
        if spec.operation == "create":
            if spec.path in creators or any(
                other.startswith(spec.path + "/") or spec.path.startswith(other + "/")
                for other in available
            ):
                raise DesignConflict(
                    f"{t.ticket_id} conflicts with another file creation. Should it edit the earlier file instead?"
                )
            creators[spec.path] = t.ticket_id
            available.add(spec.path)
        elif (
            spec.path not in available
            or spec.path in creators
            and creators[spec.path] not in t.dependencies
        ):
            raise DesignConflict(
                f"{t.ticket_id} edits a file without an existing source or creator prerequisite. Should the plan create it first?"
            )
        if spec.check == "calculator.integration" and (
            "server.js" not in available
            or ("server.js" in creators and creators["server.js"] not in t.dependencies)
        ):
            raise DesignConflict(
                f"{t.ticket_id} needs the server as a prerequisite. Can we implement the server before integration?"
            )
    return result.architecture, plan


async def guard_draft(
    c: AsyncConnection, p: int, *, redesign: bool = False, retire: bool = False
) -> tuple[int, int, str] | None:
    # Only an explicit redesign may retire a failed first candidate when
    # its correction produced no commit. Retain the checkout and all evidence.
    row = (
        await c.execute(
            text("""SELECT id,workflow_version,state,reason,revision,ticket_id FROM ticket_runs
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
        return None
    if (
        row.state != "paused"
        or row.reason != "no_changes"
        or not await c.scalar(
            text("""SELECT id FROM ticket_runs
        WHERE id=:id AND pr_number IS NULL AND runner_token IS NULL
        AND (corrections=0 OR (:redesign AND corrections=1
            AND EXISTS (SELECT FROM attempts a JOIN checks k ON k.attempt_id=a.id
                AND k.candidate_sha=a.candidate_sha
                WHERE a.run_id=:id AND a.attempt=1 AND k.outcome='failed')
            AND EXISTS (SELECT FROM attempts WHERE run_id=:id AND attempt=2 AND candidate_sha IS NULL)))
        AND NOT EXISTS(SELECT FROM attempts WHERE run_id=:id AND attempt>corrections AND candidate_sha IS NOT NULL)
        AND NOT EXISTS(SELECT FROM jobs WHERE run_id=:id AND state!='done')
        AND NOT EXISTS(SELECT FROM recovery_log WHERE run_id=:id AND workflow_version=:previous AND decision='hold')"""),
            {"id": row.id, "previous": row.workflow_version - 1, "redesign": redesign},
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
    return row.id, row.workflow_version, row.ticket_id


async def approve_design(
    c: AsyncConnection, p: int, revision: int, design: Architecture
) -> None:
    await guard_draft(c, p)
    policy = await c.scalar(
        text("SELECT role_policy FROM projects WHERE id=:p"), {"p": p}
    )
    known = set(policy.get("files", []))
    available = known | {
        x.path for x in design.work.values() if x.operation == "create"
    }
    for ticket, spec in design.work.items():
        if not (spec.writable | spec.references) <= available:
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
                        *(
                            ["Additional edits approved: " + ", ".join(spec.edit_files)]
                            if spec.edit_files
                            else []
                        ),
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
