import hashlib
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

COLUMNS = "id,repository_id,target_branch,board_id,models,merge_mode,version,github,spending_cents,generation"


class Conflict(Exception):
    pass


async def projects(db: AsyncEngine) -> list[dict[str, Any]]:
    async with db.connect() as conn:
        rows = await conn.execute(text(f"SELECT {COLUMNS} FROM projects ORDER BY id"))
        return [dict(row) for row in rows.mappings()]


async def replay(conn: AsyncConnection, key: str, digest: str) -> dict[str, Any] | None:
    # Serialize retries even before a project exists. Different keys race
    # through the unique repository constraint or version predicate.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": key}
    )
    previous = (
        await conn.execute(
            text("SELECT digest,result FROM project_requests WHERE request_key=:key"),
            {"key": key},
        )
    ).one_or_none()
    if previous:
        if previous.digest != digest:
            raise Conflict
        return dict(previous.result)
    return None


async def remember(
    conn: AsyncConnection, key: str, digest: str, result: dict[str, Any]
) -> dict[str, Any]:
    await conn.execute(
        text("""INSERT INTO project_requests(request_key,digest,result)
        VALUES (:key,:digest,CAST(:result AS jsonb))"""),
        {"key": key, "digest": digest, "result": json.dumps(result)},
    )
    return result


async def save(
    db: AsyncEngine,
    key: str,
    project_id: int | None,
    values: dict[str, Any],
    verified: int | None = None,
) -> dict[str, Any]:
    payload = json.dumps([project_id, values], sort_keys=True).encode()
    digest = hashlib.sha256(payload).hexdigest()
    async with db.begin() as conn:
        previous = await replay(conn, key, digest)
        if previous is not None:
            return previous
        if values.get("github") or values["merge_mode"] == "automatic":
            repository = (
                values.get("repository_id")
                if project_id is None
                else await conn.scalar(
                    text("SELECT repository_id FROM projects WHERE id=:id"),
                    {"id": project_id},
                )
            )
            if not verified or verified != repository:
                raise Conflict
        if project_id is None:
            if values["expected_version"] != 0:
                raise Conflict
            sql = """INSERT INTO projects(repository_id,target_branch,board_id,models,merge_mode,github,spending_cents,generation)
                VALUES (:repository_id,:target_branch,:board_id,CAST(:models AS jsonb),:merge_mode,CAST(:github AS jsonb),:spending_cents,coalesce(CAST(:generation AS jsonb),'{}'::jsonb))
                ON CONFLICT(repository_id) DO NOTHING"""
        else:
            sql = """UPDATE projects SET target_branch=:target_branch,board_id=:board_id,
                models=CAST(:models AS jsonb),merge_mode=:merge_mode,github=CAST(:github AS jsonb),generation=coalesce(CAST(:generation AS jsonb),generation),spending_cents=:spending_cents,version=version+1
                WHERE id=:id AND version=:expected_version"""
        row = (
            (
                await conn.execute(
                    text(sql + " RETURNING " + COLUMNS),
                    {
                        **values,
                        "id": project_id,
                        "github": json.dumps(values.get("github")),
                        "models": json.dumps(values["models"]),
                        "generation": json.dumps(values["generation"])
                        if values.get("generation")
                        else None,
                    },
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise Conflict
        result = dict(row)
        return await remember(conn, key, digest, result)


async def delete_project(db: AsyncEngine, project: int, version: int) -> None:
    params = {"p": project, "v": version}
    async with db.begin() as conn:
        if not await conn.scalar(
            text("SELECT id FROM projects WHERE id=:p AND version=:v FOR UPDATE"),
            params,
        ):
            raise Conflict
        if await conn.scalar(
            text("""
            SELECT EXISTS(SELECT FROM ticket_runs WHERE project_id=:p AND released_at IS NULL)
            OR EXISTS(SELECT FROM publication_jobs WHERE project_id=:p AND state NOT IN ('paused','done'))
            OR EXISTS(SELECT FROM worker_limits WHERE project_id=:p AND pending IS NOT NULL)
            OR EXISTS(SELECT FROM project_requests WHERE result->>'discussion'=CAST(:p AS text)
                AND result->>'pending'='true')
            OR EXISTS(SELECT FROM external_operations WHERE project_id=:p AND state='pending')
            """),
            params,
        ):
            raise Conflict

        # Remove dependents before their parents, within the same transaction.
        for table in ("checks", "reviews"):
            await conn.execute(
                text(f"""DELETE FROM {table} WHERE attempt_id IN
                (SELECT a.id FROM attempts a JOIN ticket_runs r ON r.id=a.run_id
                 WHERE r.project_id=:p)"""),
                params,
            )
        for table in (
            "recovery_log",
            "worker_limits",
            "provider_usage",
            "role_invocations",
        ):
            await conn.execute(text(f"DELETE FROM {table} WHERE project_id=:p"), params)
        for table in ("attempts", "jobs"):
            await conn.execute(
                text(f"""DELETE FROM {table} WHERE run_id IN
                (SELECT id FROM ticket_runs WHERE project_id=:p)"""),
                params,
            )
        for table in (
            "approvals",
            "ticket_runs",
            "dependencies",
            "tickets",
            "publication_jobs",
            "worker_summaries",
            "plan_revisions",
            "manager_threads",
            "commands",
            "external_operations",
            "events",
        ):
            await conn.execute(text(f"DELETE FROM {table} WHERE project_id=:p"), params)
        await conn.execute(
            text("DELETE FROM project_requests WHERE result->>'id'=CAST(:p AS text)"),
            params,
        )
        await conn.execute(text("DELETE FROM projects WHERE id=:p"), params)
