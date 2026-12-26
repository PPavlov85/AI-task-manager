"""A discussion appends a conversation turn without changing ticket approval."""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.postgres.planning import draft, workspace
from task_manager.adapters.postgres.projects import Conflict, remember, replay
from task_manager.application.context import MAX_BYTES, Usage, digest, encode, safe
from task_manager.application.planning import DiscussionDenied, Edit, Message, Version

Discuss = Callable[[int, str], Awaitable[tuple[str, Usage]]]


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
        conversation = {
            "generate_plan": generate,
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
        safe(encode(conversation))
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


async def save_reply(
    db: AsyncEngine,
    params: dict[str, Any],
    view: dict[str, Any],
    body: Version,
    answer: str,
    u: Usage,
) -> dict[str, Any]:
    plan = None
    failure = None
    if u.cost_usd is None:
        failure = "cost_unknown"
    elif not isinstance(answer, str) or not answer.strip():
        failure = "provider_empty"
    else:
        try:
            safe(answer)
        except ValueError:
            failure = "reply_filtered"
    if not failure and not isinstance(body, Message):
        try:
            plan = Edit(
                expected_version=body.expected_version,
                tickets=json.loads(answer)["tickets"],
            )
            if any(
                ticket.ticket_id != f"T{i}" for i, ticket in enumerate(plan.tickets, 1)
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            failure = "plan_invalid"
    async with db.begin() as c:
        await c.execute(
            text("""INSERT INTO provider_usage(project_id,revision,role,model,input_tokens,output_tokens,cost_usd,elapsed_ms,retries,request_id)
        VALUES(:p,:r,:role,:model,:input_tokens,:output_tokens,:cost_usd,:elapsed_ms,:retries,:request_id)"""),
            {**params, **vars(u), "r": view["revision"]},
        )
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
            if version and plan:
                revision = (view["revision"] or 0) + 1
                await draft(c, params["p"], revision, plan.tickets)
                result["revision"] = revision
            elif version and isinstance(body, Message):
                await c.execute(
                    text("""INSERT INTO manager_threads(project_id,turns) VALUES(:p,CAST(:turn AS jsonb))
                ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns"""),
                    {**params, "turn": encode([encode([body.message, answer])])},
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
