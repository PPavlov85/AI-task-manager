"""A discussion appends a conversation turn without changing ticket approval."""

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.postgres.architecture import (
    DesignConflict,
    completed,
    completed_files,
    guard_draft,
    validate_proposal,
)
from task_manager.adapters.postgres.check_results import previous_candidate
from task_manager.adapters.postgres.planning import draft, workspace
from task_manager.adapters.postgres.projects import Conflict, remember, replay
from task_manager.application.architecture import (
    Architecture,
    Clarification,
    TaskDesign,
    UnsupportedBuild,
)
from task_manager.application.context import MAX_BYTES, Usage, digest, encode, safe
from task_manager.application.planning import (
    DiscussionDenied,
    Edit,
    Generation,
    Message,
    Version,
)

Discuss = Callable[[int, str], Awaitable[tuple[str, Usage]]]


def parse_architect(answer: str) -> dict[str, Any]:
    raw = answer.strip().lstrip("\ufeff").strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.IGNORECASE | re.DOTALL)
    data = json.loads(fence[1] if fence else raw)
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    if not isinstance(data, dict):
        raise TypeError
    safe(encode(data))
    return data


async def save_draft(
    c: AsyncConnection,
    project: int,
    view: dict[str, Any],
    architecture: Architecture,
    plan: Edit,
) -> int:
    await guard_draft(c, project, redesign=bool(view.get("keep_tickets")), retire=True)
    revision = int(view["revision"] or 0) + 1
    await draft(c, project, revision, plan.tickets)
    await c.execute(
        text("""UPDATE plan_revisions SET architecture=CAST(:design AS jsonb)
        WHERE project_id=:p AND revision=:rev"""),
        {
            "p": project,
            "rev": revision,
            "design": architecture.model_dump_json(exclude_defaults=True),
        },
    )
    return revision


def integration_repair(
    view: dict[str, Any], checks: list[dict[str, Any]]
) -> tuple[Architecture, Edit] | None:
    """Only one additional path is covered by the built-in integration check."""
    ticket_id = view["failed_ticket"]
    remaining = [t for t in view["tickets"] if t["ticket_id"] not in view["completed"]]
    if (
        not view.get("keep_tickets")
        or not view["architecture"]
        or [t["ticket_id"] for t in remaining] != [ticket_id]
    ):
        return None
    old = TaskDesign.model_validate(view["architecture"]["work"][ticket_id])
    ticket = remaining[0]
    if (
        old.check != "calculator.integration"
        or old.operation != "edit"
        or old.edit_files
        or not {"index.html", "server.js"} <= set(view["files"] or [])
        or not any(
            view["completed_files"].get(dep) == "server.js"
            for dep in ticket["dependencies"]
        )
        or not any(x["name"] == old.check and x["outcome"] == "failed" for x in checks)
    ):
        return None
    spec = old.model_dump()
    spec.update(
        edit_files=["server.js"],
        read_files=[],
        instructions=(
            "Preserve the calculator UI and input validation. Serve index.html at GET / from server.js. "
            "On Calculate, POST numeric JSON fields a and b to /api/sum and display the returned sum. "
            "Keep HTTP 400 for invalid input and show request errors in the UI."
        ),
    )
    return validate_proposal(
        {
            "tickets": [
                {
                    k: ticket[k]
                    for k in (
                        "ticket_id",
                        "description",
                        "acceptance_criteria",
                        "dependencies",
                    )
                }
            ],
            "architecture": {
                "summary": "Local recovery draft. Review edits to the calculator page and its server together under the existing integration check.",
                "work": {ticket_id: spec},
            },
        },
        view,
    )


async def discuss(
    db: AsyncEngine, project: int, key: str, body: Version, reply: Discuss
) -> dict[str, Any]:
    generate = not isinstance(body, Message)
    fp = digest(
        encode(["generate" if generate else "discussion", project, body.model_dump()])
    )
    view = await workspace(db, project)
    if generate and view.get("review_pending"):
        raise Conflict
    params = {"p": project, "v": body.expected_version, "k": key}
    async with db.begin() as c:
        previous = await replay(c, key, fp)
        if previous is not None:
            if previous.get("failure"):
                raise DiscussionDenied(previous["failure"])
            if previous.get("pending"):
                if previous.get("expires", 0) < time.time():
                    raise DiscussionDenied("manager_interrupted")
                raise DiscussionDenied("manager_pending")
            return previous
        if view["version"] != body.expected_version or not await c.scalar(
            text("SELECT id FROM projects WHERE id=:p AND version=:v FOR UPDATE"),
            params,
        ):
            raise Conflict
        pending = await c.scalar(
            text(
                """SELECT result FROM project_requests WHERE result->>'discussion'=CAST(:p AS text) AND result->>'pending'='true' LIMIT 1"""
            ),
            {"p": str(project)},
        )
        if pending:
            if pending.get("expires", 0) < time.time():
                raise DiscussionDenied("manager_interrupted")
            raise DiscussionDenied("manager_pending")
        # Screen conversation content separately from verified GitHub identifiers.
        if generate and not view["turns"]:
            raise DiscussionDenied("conversation_empty")
        role = "architect" if generate else "manager"
        view["completed"] = await completed(c, project)
        if generate:
            try:
                view["active_run"] = await guard_draft(
                    c,
                    project,
                    redesign=isinstance(body, Generation) and body.keep_tickets,
                )
                view["completed_files"] = await completed_files(c, project)
            except Conflict as exc:
                raise DiscussionDenied("architect_busy") from exc
            if isinstance(body, Generation) and body.keep_tickets:
                if not view["ready"] or len(view["completed"]) == len(view["tickets"]):
                    raise DiscussionDenied("architect_empty")
                view["keep_tickets"] = True
        conversation = {
            "completed": view.get("completed", []),
            "allowed_files": view["files"] or [],
            "target_branch": view["target_branch"],
            "repository_id": view["repository_id"],
            "generate_plan": generate,
            "generation_options": view.get("generation", {}).get(role),
            "revise_requirements": isinstance(body, Generation)
            and body.revise_requirements
            and not body.keep_tickets,
            "keep_tickets": view.get("keep_tickets", False),
            "pending_question": "Choose calculator interface using the chat buttons: browser (HTML, CSS, JS) or desktop (Python Tkinter)."
            if view.get("needs_interface")
            else None,
            "project_id": project,
            "revision": view["revision"],
            "status": view["status"],
            "tickets": view["tickets"],
            "history": view["turns"] if generate else view["turns"][-8:],
            "message": body.message
            if isinstance(body, Message)
            else "Generate the agreed plan.",
        }
        if generate:
            conversation["completed_files"] = view["completed_files"]
            if view["active_run"]:
                previous = await previous_candidate(c, view["active_run"][0], 2)
                if previous:
                    ticket_id = view["active_run"][2]
                    conversation["previous_checks"] = previous["checks"]
                    conversation["failed_ticket"] = ticket_id
                    view["failed_ticket"] = ticket_id
                    repair = integration_repair(view, previous["checks"])
                    if repair:
                        # Keep validation, retirement, draft creation and replay atomic.
                        revision = await save_draft(c, project, view, *repair)
                        version = await c.scalar(
                            text(
                                "UPDATE projects SET version=version+1 WHERE id=:p RETURNING version"
                            ),
                            params,
                        )
                        return await remember(
                            c, key, fp, {"version": version, "revision": revision}
                        )
                    if view["architecture"]:
                        conversation["previous_design"] = view["architecture"][
                            "work"
                        ].get(ticket_id)
        if conversation["history"]:
            while (
                len(encode(conversation).encode()) > MAX_BYTES - 1024
                and len(conversation["history"]) > 1
            ):
                conversation["history"].pop(0)
        safe(encode(conversation))
        model = view["models"].get(role)
        if generate and not model:
            raise DiscussionDenied("architect_model")
        if model:
            conversation["planning_model"] = model
        payload = encode(
            {**conversation, "github": view["github"], "board_id": view["board_id"]}
        )
        if len(payload.encode()) > MAX_BYTES:
            raise DiscussionDenied("manager_context")
        if not await c.scalar(
            text(
                """SELECT spending_cents>100*coalesce((SELECT sum(cost_usd) FROM provider_usage WHERE project_id=:p),0) FROM projects WHERE id=:p"""
            ),
            params,
        ):
            raise DiscussionDenied("project_budget")
        await remember(
            c,
            key,
            fp,
            {"discussion": project, "pending": True, "expires": time.time() + 150},
        )
    failure = "provider_unconfirmed"
    try:
        async with asyncio.timeout(120):
            answer, u = await reply(project, payload)
        failure = "manager_save"
        return await save_reply(db, params, view, body, answer, u)
    except Conflict:
        raise
    except DiscussionDenied as exc:
        failure = str(exc)
    except httpx.HTTPStatusError as exc:
        failure = f"openrouter_{exc.response.status_code}"
    except (TimeoutError, httpx.TimeoutException):
        failure = "provider_timeout"
    except (KeyError, TypeError, IndexError, ValueError):
        if failure != "manager_save":
            failure = "provider_invalid"
    except Exception:  # noqa: BLE001 - record the failed stage without exposing provider data
        logging.getLogger(__name__).warning("Manager request failed at %s", failure)
    async with db.begin() as c:
        await c.execute(
            text("""UPDATE project_requests SET result=CAST(:error AS jsonb)
            WHERE request_key=:k AND digest=:fp AND result->>'pending'='true'"""),
            {
                "error": encode({"discussion": project, "failure": failure}),
                "k": key,
                "fp": fp,
            },
        )
    raise DiscussionDenied(failure)


async def recover(db: AsyncEngine, project: int) -> None:
    async with db.begin() as c:
        if not await c.scalar(
            text("""UPDATE project_requests SET result=
            (result - 'pending') || '{"failure":"manager_abandoned"}'::jsonb
            WHERE result->>'discussion'=CAST(:project AS text)
              AND result->>'pending'='true'
              AND coalesce((result->>'expires')::double precision,0)<:now
            RETURNING request_key"""),
            {"project": str(project), "now": time.time()},
        ):
            raise Conflict


def field_question(exc: ValidationError) -> str:
    # Never echo an arbitrary model-supplied key, input, or exception message.
    err = exc.errors(include_input=False, include_context=False)[0]
    loc = err["loc"]
    fields = {
        "tickets",
        "summary",
        "instructions",
        "description",
        "dependencies",
        "acceptance_criteria",
        "work",
        "architecture",
        "check",
        "operation",
        "path",
        "read_files",
        "edit_files",
        "packages",
        "question",
        "ticket_id",
    }
    field = next(
        (str(k).replace("_", " ") for k in reversed(loc) if k in fields), "proposal"
    )
    ticket = next(
        (k for k in loc if isinstance(k, str) and re.fullmatch(r"T[1-9][0-9]{0,3}", k)),
        None,
    )
    where = f" for {ticket}" if ticket else ""
    if err["type"] == "missing":
        return f"The {field}{where} is missing. Can we keep the agreed behavior and complete that part of the design?"
    if err["type"] in ("string_too_long", "too_long"):
        return f"The {field}{where} exceeds the supported size. Can we split the work or shorten the technical details?"
    if field in (
        "path",
        "operation",
        "check",
        "work",
        "packages",
        "edit files",
        "read files",
    ):
        return f"The proposed {field}{where} is incompatible with the isolated worker. Can we use a supported file, dependency or check while preserving the requested behavior?"
    return f"The {field}{where} could not be validated. Can we keep the same requirements and rebuild the ticket list in dependency order?"


def changed_requirement(plan: Edit, view: dict[str, Any]) -> str | None:
    proposed = {t.ticket_id: t for t in plan.tickets}
    for previous in view["tickets"]:
        key = previous["ticket_id"]
        current = proposed.get(key)
        if (
            current is None
            or current.description != previous["description"]
            or sorted(current.acceptance_criteria)
            != sorted(previous["acceptance_criteria"])
        ):
            return (
                key if re.fullmatch(r"T[1-9][0-9]{0,3}", key) else "an approved ticket"
            )
    return None


async def save_reply(
    db: AsyncEngine,
    params: dict[str, Any],
    view: dict[str, Any],
    body: Version,
    answer: str,
    u: Usage,
) -> dict[str, Any]:
    plan = None
    architecture = None
    question = None
    review = None
    failure = None
    if u.cost_usd is None:
        failure = "cost_unknown"
    elif u.finish_reason == "length":
        failure = "generation_length"
    elif not isinstance(answer, str) or not answer.strip():
        failure = "provider_empty"
    else:
        try:
            safe(answer)
        except ValueError:
            failure = "reply_filtered"
    if not failure and not isinstance(body, Message):
        try:
            if u.role != "architect":
                raise ValueError
            response = parse_architect(answer)
            if isinstance(response, dict) and "question" in response:
                question = Clarification.model_validate(response).question
            else:
                if view.get("keep_tickets"):
                    if not isinstance(response, dict) or set(response) - {
                        "architecture",
                        "tickets",
                    }:
                        raise ValueError
                    # Ticket definitions always come from the approved revision.
                    work = response["architecture"]["work"]
                    if not isinstance(work, dict):
                        raise ValueError
                    for done in view["completed"]:
                        work.pop(done, None)
                    if set(work) != {t["ticket_id"] for t in view["tickets"]} - set(
                        view["completed"]
                    ):
                        raise DiscussionDenied("architect_ids")
                    response["tickets"] = [
                        {
                            field: t[field]
                            for field in (
                                "ticket_id",
                                "description",
                                "dependencies",
                                "acceptance_criteria",
                            )
                        }
                        for t in view["tickets"]
                        if t["ticket_id"] not in view["completed"]
                    ]
                architecture, plan = validate_proposal(response, view)
                if (
                    view.get("status") == "approved"
                    and not view.get("keep_tickets")
                    and not (isinstance(body, Generation) and body.revise_requirements)
                ):
                    changed = changed_requirement(plan, view)
                    if changed:
                        raise DesignConflict(
                            f"The Architect changed or removed the description or acceptance criteria for {changed}. Should we preserve the approved behavior? If you want a change, describe it here and select Allow requirement changes before generating again."
                        )
                if view.get("failed_ticket") and view["architecture"]:
                    ticket = view["failed_ticket"]
                    old = TaskDesign.model_validate(
                        view["architecture"]["work"][ticket]
                    )
                    new = architecture.work[ticket]
                    # Do not silently drop a failed check or reset the correction
                    # count for another run with the same permissions.
                    if new.check != old.check or not old.writable < new.writable:
                        raise DiscussionDenied("architect_unchanged_scope")
        except DiscussionDenied as exc:
            review = {
                "architect_ids": "The proposed design does not cover exactly the remaining tickets. Can we keep their IDs and assign each one a file and check?",
                "architect_unchanged_scope": "The failed check still needs a repair. Which dependency should the ticket also be allowed to edit while keeping that check?",
            }.get(str(exc))
            if not review:
                failure = str(exc)
        except json.JSONDecodeError:
            review = "The design was incomplete or unreadable. Can we split the plan into smaller stages while keeping the agreed behavior?"
        except UnsupportedBuild:
            review = "The build needs a compatible package.json prerequisite and supported package versions. Can we use the isolated build catalog for this project?"
        except DesignConflict as exc:
            review = str(exc)
        except ValidationError as exc:
            review = field_question(exc)
        except (ValueError, KeyError, TypeError):
            review = "The ticket structure or dependencies could not be verified. Can we keep the agreed behavior and rebuild the plan with prerequisites first?"
    if review:
        plan = architecture = None
        question = "Planning review. " + review + " The existing plan is unchanged."
    async with db.begin() as c:
        await c.execute(
            text("""INSERT INTO provider_usage(project_id,revision,role,model,input_tokens,output_tokens,cost_usd,elapsed_ms,retries,request_id)
        VALUES(:p,:r,:role,:model,:input_tokens,:output_tokens,:cost_usd,:elapsed_ms,:retries,:request_id)"""),
            {**params, **vars(u), "r": view["revision"]},
        )
        if not failure and plan:
            await c.execute(
                text("SELECT id FROM projects WHERE id=:p FOR UPDATE"), params
            )
            try:
                active = await guard_draft(
                    c, params["p"], redesign=bool(view.get("keep_tickets"))
                )
                if active != view["active_run"]:
                    failure = "architect_changed"
                if await completed(c, params["p"]) != view["completed"]:
                    failure = "architect_changed"
            except Conflict:
                failure = "architect_changed"
        if failure:
            result: dict[str, Any] = {"discussion": params["p"], "failure": failure}
        else:
            version = await c.scalar(
                text(
                    "UPDATE projects SET version=version+1 WHERE id=:p AND version=:v RETURNING version"
                ),
                params,
            )
            result = {"version": version}
            if version and plan and architecture:
                revision = await save_draft(c, params["p"], view, architecture, plan)
                result["revision"] = revision
            elif version and (isinstance(body, Message) or question):
                await c.execute(
                    text("""INSERT INTO manager_threads(project_id,turns) VALUES(:p,CAST(:turn AS jsonb))
                ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns"""),
                    {
                        **params,
                        "turn": encode(
                            [
                                encode(
                                    [body.message, answer]
                                    if isinstance(body, Message)
                                    else [
                                        "Design remaining tickets"
                                        if view.get("keep_tickets")
                                        else "Generate plan from conversation",
                                        str(question)
                                        if review
                                        else "The Architect needs your input. "
                                        + str(question),
                                    ]
                                )
                            ]
                        ),
                    },
                )
        await c.execute(
            text(
                "UPDATE project_requests SET result=CAST(:data AS jsonb) WHERE request_key=:k"
            ),
            {**params, "data": json.dumps(result)},
        )
    if failure:
        raise DiscussionDenied(failure)
    if not result["version"]:
        raise Conflict
    return result
