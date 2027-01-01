"""Read only controller-defined diagnostics for the specified attempt and SHA."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from task_manager.adapters.runner.calculator import describe
from task_manager.adapters.runner.registry import PROFILES


async def check_results(
    c: AsyncConnection, attempt_id: int, head: str | None, floor: int = 0
) -> list[dict[str, Any]]:
    rows = await c.execute(
        text("""SELECT DISTINCT ON(check_id) check_id,outcome,output FROM checks
            WHERE attempt_id=:id AND id>:floor AND candidate_sha=:head
            ORDER BY check_id,id DESC"""),
        {"id": attempt_id, "head": head, "floor": floor},
    )
    return [
        {
            "name": x.check_id,
            "outcome": x.outcome,
            "detail": describe(x.check_id, x.outcome, x.output),
        }
        for x in rows
        if x.check_id in PROFILES
    ]


async def previous_candidate(
    c: AsyncConnection, run_id: int, attempt: int
) -> dict[str, Any] | None:
    if attempt <= 1:
        return None
    prior = (
        await c.execute(
            text("""SELECT id,attempt,candidate_sha,
            (SELECT verdict FROM reviews WHERE attempt_id=a.id AND candidate_sha=a.candidate_sha
            ORDER BY id DESC LIMIT 1) AS verdict
        FROM attempts a WHERE run_id=:run AND attempt<=:previous AND candidate_sha IS NOT NULL ORDER BY attempt DESC LIMIT 1"""),
            {"run": run_id, "previous": attempt - 1},
        )
    ).one_or_none()
    if not prior:
        return None
    return {
        "attempt": prior.attempt,
        "head": prior.candidate_sha,
        "qa": prior.verdict,
        "checks": await check_results(c, prior.id, prior.candidate_sha),
    }
