import hashlib
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

COLUMNS = "id,repository_id,target_branch,board_id,models,merge_mode,version,github,spending_cents"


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
            sql = """INSERT INTO projects(repository_id,target_branch,board_id,models,merge_mode,github,spending_cents)
                VALUES (:repository_id,:target_branch,:board_id,CAST(:models AS jsonb),:merge_mode,CAST(:github AS jsonb),:spending_cents)
                ON CONFLICT(repository_id) DO NOTHING"""
        else:
            sql = """UPDATE projects SET target_branch=:target_branch,board_id=:board_id,
                models=CAST(:models AS jsonb),merge_mode=:merge_mode,github=CAST(:github AS jsonb),spending_cents=:spending_cents,version=version+1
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
