"""Read short, bounded snapshots. Never hold a connection during network I/O."""

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.application.context import Usage

STATES = frozenset(
    [
        "queued",
        "running",
        "done",
        "ready",
        "developing",
        "escalating",
        "verifying",
        "pr_pending",
        "awaiting_merge",
        "confirming",
        "blocked",
        "merged",
        "paused",
        "cancelled",
        "failed",
    ]
)
REASONS = frozenset(
    [
        "correction_exhausted",
        "needs_decision",
        "review_unavailable",
        "qa_length",
        "qa_format",
        "drift",
        "infrastructure",
        "no_changes",
        "developer_format",
        "developer_path",
        "developer_size",
        "developer_filtered",
        "developer_checkout",
        "developer_commit",
        "cancelled",
        "uncertain",
        "worker_paused",
        "checkout",
        "budget",
        "owner",
    ]
)


async def record(
    c: AsyncConnection, project: int, revision: int, run: int | None, usage: Usage
) -> None:
    await c.execute(
        text("""INSERT INTO provider_usage(project_id,revision,run_id,role,model,
        input_tokens,output_tokens,cost_usd,elapsed_ms,retries,request_id)
        VALUES(:p,:r,:run,:role,:model,:input_tokens,:output_tokens,:cost_usd,:elapsed_ms,:retries,:request_id)"""),
        {**vars(usage), "p": project, "r": revision, "run": run},
    )


def summary(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    # Event payloads can include arbitrary historical data. Copy only typed fields.
    fields = ["revision", "run_id", "retries"]
    result: dict[str, Any] = {}
    if kind == "job":
        job = data.get("job_id")
        if isinstance(job, str) and re.fullmatch(
            r"(publication|worker|run)-[0-9]{1,19}", job
        ):
            result["job_id"] = job
        state = data.get("state")
        reason = data.get("reason")
        result["state"] = (
            state if isinstance(state, str) and state in STATES else "unknown"
        )
        result["reason"] = (
            reason if isinstance(reason, str) and reason in REASONS else None
        )
    elif kind == "usage":
        fields.extend(["elapsed_ms", "input_tokens", "output_tokens"])
        role = data.get("role")
        cost = data.get("cost_usd")
        result["role"] = (
            role if role in ("manager", "architect", "developer", "qa") else "unknown"
        )
        result["cost_usd"] = (
            cost
            if isinstance(cost, str) and re.fullmatch(r"[0-9]+(\.[0-9]+)?", cost)
            else None
        )
    for name in fields:
        value = data.get(name)
        result[name] = value if type(value) is int and value >= 0 else None
    return result


async def jobs(
    db: AsyncEngine, project: int, job: str | None = None
) -> list[dict[str, Any]]:
    async with db.connect() as c:
        sql = "SELECT * FROM job_status WHERE project_id=:p"
        if job is not None:
            sql += " AND job_id=:job"
        rows = await c.execute(
            text(sql + " ORDER BY revision,job_id"), {"p": project, "job": job}
        )
        return [summary("job", dict(row)) for row in rows.mappings()]


async def batch(
    db: AsyncEngine, project: int, after: int
) -> list[tuple[int, str, dict[str, Any]]]:
    async with db.connect() as c:
        rows = await c.execute(
            text("""SELECT sequence,kind,payload FROM events
            WHERE project_id=:p AND sequence>:after AND kind IN ('job','usage')
            ORDER BY sequence LIMIT 100"""),
            {"p": project, "after": after},
        )
        return [
            (
                row.sequence,
                row.kind,
                summary(row.kind, row.payload if isinstance(row.payload, dict) else {}),
            )
            for row in rows
        ]


async def exists(db: AsyncEngine, project: int) -> bool:
    async with db.connect() as c:
        return bool(
            await c.scalar(text("SELECT id FROM projects WHERE id=:p"), {"p": project})
        )
