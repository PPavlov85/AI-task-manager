"""A discussion appends a conversation turn without changing ticket approval."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.postgres.planning import workspace
from task_manager.adapters.postgres.projects import Conflict, remember, replay
from task_manager.application.context import MAX_BYTES, Usage, digest, encode, safe
from task_manager.application.planning import DiscussionDenied, Message

Discuss = Callable[[int, str], Awaitable[tuple[str, Usage]]]


async def discuss(
    db: AsyncEngine, project: int, key: str, body: Message, reply: Discuss
) -> dict[str, Any]:
    fp = digest(encode(["discussion", project, body.model_dump()]))
    view = await workspace(db, project)
    params = {"p": project, "v": body.expected_version, "k": key}
    async with db.begin() as c:
        previous = await replay(c, key, fp)
        if previous is not None:
            if previous.get("pending"):
                raise DiscussionDenied("manager_pending")
            return previous
        if view["version"] != body.expected_version or not await c.scalar(
            text("SELECT id FROM projects WHERE id=:p AND version=:v FOR UPDATE"),
            params,
        ):
            raise Conflict
        if await c.scalar(
            text(
                """SELECT EXISTS(SELECT FROM project_requests WHERE result->>'discussion'=CAST(:p AS text) AND result->>'pending'='true')"""
            ),
            {"p": str(project)},
        ):
            raise DiscussionDenied("manager_pending")
        # Screen conversation content separately from verified GitHub identifiers.
        conversation = {
            "project_id": project,
            "revision": view["revision"],
            "status": view["status"],
            "tickets": view["tickets"],
            "history": view["turns"][-8:],
            "message": body.message,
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
        await remember(c, key, fp, {"discussion": project, "pending": True})
    try:
        answer, u = await reply(project, payload)
    except DiscussionDenied:
        async with db.begin() as c:
            await c.execute(
                text(
                    "DELETE FROM project_requests WHERE request_key=:k AND digest=:fp"
                ),
                {"k": key, "fp": fp},
            )
        raise
    except httpx.HTTPError as exc:
        raise DiscussionDenied("provider_unconfirmed") from exc
    async with db.begin() as c:
        await c.execute(
            text("""INSERT INTO provider_usage(project_id,revision,role,model,input_tokens,output_tokens,cost_usd,elapsed_ms,retries,request_id)
        VALUES(:p,:r,:role,:model,:input_tokens,:output_tokens,:cost_usd,:elapsed_ms,:retries,:request_id)"""),
            {**params, **vars(u), "r": view["revision"]},
        )
        if u.cost_usd is not None:
            version = await c.scalar(
                text(
                    "UPDATE projects SET version=version+1 WHERE id=:p AND version=:v RETURNING version"
                ),
                params,
            )
            result = {"version": version}
            if version:
                await c.execute(
                    text("""INSERT INTO manager_threads(project_id,turns) VALUES(:p,CAST(:turn AS jsonb))
                ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns"""),
                    {**params, "turn": encode([encode([body.message, safe(answer)])])},
                )
            await c.execute(
                text(
                    "UPDATE project_requests SET result=CAST(:data AS jsonb) WHERE request_key=:k"
                ),
                {**params, "data": json.dumps(result)},
            )
    if u.cost_usd is None:
        raise DiscussionDenied("cost_unknown")
    if not version:
        raise Conflict
    return result
