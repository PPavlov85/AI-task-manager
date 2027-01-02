import json
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.github.ticket_updates import sync_issues
from task_manager.adapters.postgres.architecture import approve_design, guard_draft
from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.adapters.postgres.events import record
from task_manager.adapters.postgres.projects import Conflict, remember, replay
from task_manager.application.architecture import Architecture
from task_manager.application.context import Gateway, digest, encode
from task_manager.application.contracts import Ticket
from task_manager.application.planning import Edit, Message, Version, propose


def turns(history: list[str]) -> list[dict[str, Any]]:
    result = []
    for entry in history:
        owner, reply = json.loads(entry)
        try:
            brief = json.loads(reply)
        except json.JSONDecodeError:
            brief = None
        result.append(
            {"owner": owner, "manager": brief if isinstance(brief, dict) else reply}
        )
    return result


async def workspace(db: AsyncEngine, project: int) -> dict[str, Any]:
    # One snapshot binds every visible ticket and publication count to the
    # version used for the owner's decision.
    async with db.connect() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        COMPLETION
                        + """
            SELECT NOT EXISTS(SELECT FROM changed) AND NOT EXISTS(
                       SELECT FROM ticket_runs WHERE project_id=p.id AND released_at IS NULL
                   ) AS all_merged,
                   EXISTS(SELECT FROM ticket_runs WHERE project_id=p.id AND released_at IS NULL
                     AND (state!='paused' OR reason IS DISTINCT FROM 'no_changes'
                       OR runner_token IS NOT NULL OR pr_number IS NOT NULL OR corrections>1))
                   OR EXISTS(SELECT FROM worker_limits WHERE project_id=p.id AND
                     (pending IS NOT NULL OR started IS NOT NULL OR stopped IS NOT NULL AND stopped!='awaiting_start'))
                     AS design_blocked,
                   EXISTS(SELECT FROM ticket_runs WHERE project_id=p.id AND released_at IS NULL AND corrections>0)
                     AS redesign_only,
                   p.version,p.github,p.board_id,p.repository_id,p.models,p.generation,p.target_branch,r.architecture,
                   (SELECT stopped='ticket_review' FROM worker_limits WHERE project_id=p.id) review_pending,
                   p.role_policy->'files' AS files,
                   (p.role_policy ? 'calculator_options') AS needs_interface,coalesce(m.turns,'[]') turns,
                   r.revision,r.status,j.state publication,
                   (SELECT approved FROM approvals WHERE project_id=p.id
                     AND revision=r.revision AND run_id IS NULL ORDER BY id DESC LIMIT 1) approved,
                   coalesce((SELECT jsonb_agg(jsonb_build_object(
                     'ticket_id',t.ticket_id,'description',t.description,
                     'acceptance_criteria',t.acceptance_criteria,
                     'dependencies',ARRAY(SELECT requires FROM dependencies d WHERE
                        (d.project_id,d.revision,d.ticket_id)=(t.project_id,t.revision,t.ticket_id) ORDER BY requires),
                     'issue_number',t.issue_number,'issue_node_id',t.issue_node_id,
                     'published',coalesce(t.issue_id>0 AND t.issue_number>0
                        AND t.issue_node_id IS NOT NULL AND trim(t.board_item_id)<>'',false))
                     ORDER BY t.position) FROM tickets t
                     WHERE t.project_id=p.id AND t.revision=r.revision),'[]') tickets
            FROM projects p LEFT JOIN manager_threads m ON m.project_id=p.id
            LEFT JOIN plan_revisions r ON r.project_id=p.id AND r.revision=(
                SELECT max(revision) FROM plan_revisions WHERE project_id=p.id)
            LEFT JOIN publication_jobs j ON j.project_id=p.id AND j.revision=r.revision
            WHERE p.id=:p
        """
                    ),
                    {"p": project},
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise Conflict
        result = dict(row)
        result["issue_nodes"] = {
            ticket["ticket_id"]: ticket.pop("issue_node_id")
            for ticket in result["tickets"]
        }
        result["turns"] = turns(row["turns"])
        published = bool(
            row["approved"]
            and row["status"] == "approved"
            and row["publication"] == "done"
            and row["tickets"]
        )
        result["complete"] = result.pop("all_merged") and published
        result["ready"] = published and all(
            ticket["published"] for ticket in row["tickets"]
        )
        if result["review_pending"] and result["ready"]:
            result["updates"] = interface_updates(result)
            result["ready"] = False
        return result


def interface_updates(view: dict[str, Any]) -> list[Ticket]:
    filename, platform, check = {
        ("index.html",): (
            "index.html",
            "HTML, CSS and JavaScript",
            "Open index.html in a browser and verify",
        ),
        ("calculator.py",): (
            "calculator.py",
            "Python and Tkinter",
            "Run python calculator.py and verify",
        ),
    }[tuple(view["files"])]

    def extra(ticket: dict[str, Any]) -> str:
        description = ticket["description"].lower()
        if "input validation" in description:
            return (
                "an empty or invalid input displays an error and prevents calculation."
            )
        if "summation logic" in description:
            return "entering 2.5 and 3 then selecting Calculate displays 5.5."
        if "result display" in description:
            return "both labeled inputs, the Calculate button and the result area are visible."
        return "the behavior described above works in the selected interface."

    return [
        Ticket(
            ticket_id=t["ticket_id"],
            description=f"{t['description']} Implement in {filename} using {platform}.",
            acceptance_criteria=[*t["acceptance_criteria"], f"{check} {extra(t)}"],
            dependencies=t["dependencies"],
        )
        for t in view["tickets"]
    ]


async def approve_updates(
    db: AsyncEngine, project: int, version: int, client: httpx.AsyncClient
) -> None:
    view = await workspace(db, project)
    if view["version"] != version or not view.get("updates"):
        raise Conflict
    params = {
        "p": project,
        "v": version,
        "old": view["revision"],
        "r": view["revision"] + 1,
    }
    async with db.begin() as c:
        if not await c.scalar(
            text("""UPDATE projects SET version=version+1 WHERE id=:p AND version=:v
            AND NOT EXISTS(SELECT FROM ticket_runs WHERE project_id=:p) RETURNING id"""),
            params,
        ):
            raise Conflict
        if not await c.scalar(
            text("""UPDATE worker_limits SET stopped='awaiting_start'
            WHERE project_id=:p AND stopped='ticket_review' RETURNING project_id"""),
            params,
        ):
            raise Conflict
        await draft(c, project, params["r"], view["updates"])
        await c.execute(
            text("""UPDATE tickets t SET issue_id=o.issue_id,issue_number=o.issue_number,
            issue_node_id=o.issue_node_id,board_item_id=o.board_item_id,board_status=o.board_status,
            decisions=o.decisions,selected_files=o.selected_files FROM tickets o
            WHERE t.project_id=:p AND t.revision=:r AND o.project_id=:p AND o.revision=:old
            AND t.ticket_id=o.ticket_id"""),
            params,
        )
        await c.execute(
            text(
                "UPDATE plan_revisions SET status='approved' WHERE project_id=:p AND revision=:r"
            ),
            params,
        )
        await c.execute(
            text(
                "INSERT INTO approvals(project_id,revision,approved) VALUES(:p,:r,true)"
            ),
            params,
        )
        await c.execute(
            text(
                "INSERT INTO publication_jobs(project_id,revision,state) VALUES(:p,:r,'done')"
            ),
            params,
        )
        await sync_issues(
            client,
            view["repository_id"],
            [
                (dict(t, issue_node_id=view["issue_nodes"][t["ticket_id"]]), update)
                for t, update in zip(view["tickets"], view["updates"], strict=True)
            ],
        )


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
            result["turns"] = turns(row["turns"])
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
        if await conn.scalar(
            text(
                "SELECT 1 FROM worker_limits WHERE project_id=:p AND stopped='ticket_review'"
            ),
            params,
        ):
            raise Conflict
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
        design = await conn.scalar(
            text(
                "SELECT architecture FROM plan_revisions WHERE project_id=:p AND revision=:rev"
            ),
            {"p": project, "rev": latest},
        )
        if tickets:
            if design:
                await guard_draft(conn, project)
                # Manual text edits preserve the reviewed file mapping and dependencies.
                if not isinstance(body, Edit) or not await conn.scalar(
                    text("""
                    SELECT status='draft' FROM plan_revisions WHERE project_id=:p AND revision=:r
                """),
                    params,
                ):
                    raise Conflict
                existing = await conn.execute(
                    text("""
                    SELECT ticket_id,description,acceptance_criteria,
                    ARRAY(SELECT requires FROM dependencies d WHERE d.project_id=:p
                        AND d.revision=:r AND d.ticket_id=t.ticket_id ORDER BY requires) AS deps
                    FROM tickets t WHERE project_id=:p AND revision=:r ORDER BY position
                """),
                    params,
                )
                rows = existing.all()
                if len(rows) != len(tickets):
                    raise Conflict
                for item, old in zip(tickets, rows, strict=True):
                    if (
                        item.ticket_id != old.ticket_id
                        or sorted(item.dependencies) != old.deps
                        or (
                            item.ticket_id not in design["work"]
                            and (
                                item.description != old.description
                                or item.acceptance_criteria != old.acceptance_criteria
                            )
                        )
                    ):
                        raise Conflict
            revision = latest + 1
            await draft(conn, project, revision, tickets)
            if design:
                await conn.execute(
                    text("""UPDATE plan_revisions SET architecture=CAST(:data AS jsonb)
                    WHERE project_id=:p AND revision=:new"""),
                    {"p": project, "new": revision, "data": encode(design)},
                )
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
                if design:
                    await approve_design(
                        conn, project, revision, Architecture.model_validate(design)
                    )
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


async def choose_interface(
    db: AsyncEngine, project: int, version: int, choice: str
) -> None:
    options = {
        "browser": (
            "index.html",
            "calculator.ui",
            "Browser app with HTML, CSS and JavaScript in index.html",
        ),
        "desktop": (
            "calculator.py",
            "python.syntax",
            "Desktop app using Python Tkinter in calculator.py",
        ),
    }
    filename, check, decision = options[choice]
    turn = encode(
        [
            encode(
                [
                    decision,
                    "Review the proposed ticket changes below and approve them to update GitHub before starting execution.",
                ]
            )
        ]
    )
    async with db.begin() as conn:
        params = {
            "p": project,
            "v": version,
            "choice": choice,
            "file": filename,
            "check": check,
            "turn": turn,
            "decision": decision,
        }
        if not await conn.scalar(
            text("""
            UPDATE projects SET version=version+1,role_policy=(role_policy-'calculator_options') ||
            jsonb_build_object('files',jsonb_build_array(CAST(:file AS text)),
            'create',jsonb_build_array(CAST(:file AS text)),
            'checks',jsonb_build_array(CAST(:check AS text)))
            WHERE id=:p AND version=:v AND (role_policy->'calculator_options') ? CAST(:choice AS text)
            AND EXISTS(SELECT FROM worker_limits WHERE project_id=:p AND stopped='awaiting_start')
            AND NOT EXISTS(SELECT FROM ticket_runs WHERE project_id=:p) RETURNING id"""),
            params,
        ):
            raise Conflict
        await conn.execute(
            text(
                "UPDATE worker_limits SET stopped='ticket_review' WHERE project_id=:p"
            ),
            params,
        )
        await conn.execute(
            text("""UPDATE tickets SET decisions=decisions || jsonb_build_array(CAST(:decision AS text))
            WHERE project_id=:p AND revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=:p)"""),
            params,
        )
        await conn.execute(
            text("""INSERT INTO manager_threads(project_id,turns) VALUES(:p,CAST(:turn AS jsonb))
            ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns"""),
            params,
        )
