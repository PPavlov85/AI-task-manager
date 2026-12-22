"""Reserve a single merge write and reconcile it independently across restarts."""

from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.github import PreflightError, identifier
from task_manager.adapters.github.merge import GitHubMerge
from task_manager.adapters.github.pulls import Drift
from task_manager.adapters.postgres.execution import Execution, locked, move
from task_manager.adapters.postgres.pulls import candidate
from task_manager.application.execution import Run


async def identity(c: AsyncConnection, r: Run) -> tuple[str, str, str]:
    row = (
        await c.execute(
            text("""SELECT o.result,r.feature_branch,p.merge_mode,p.target_branch
        FROM ticket_runs r JOIN projects p ON r.project_id=p.id
        JOIN external_operations o ON o.project_id=p.id AND o.operation_key=:key
        WHERE r.id=:run AND o.state='confirmed'"""),
            {"run": r.id, "key": f"pr:{r.id}:{r.head}"},
        )
    ).one_or_none()
    if (
        not row
        or not r.head
        or not r.pr
        or row.target_branch != r.target
        or row.result["head"] != r.head
        or row.result["number"] != r.pr
    ):
        raise Drift
    return identifier(row.result["node"]), row.feature_branch, row.merge_mode


def key(r: Run) -> str:
    return f"merge:{r.id}:{r.pr}:{r.base}:{r.head}"


async def reserve(
    db: AsyncEngine, r: Run, node: str, branch: str, enforced: bool
) -> Run | None:
    async with locked(db, r, "awaiting_merge") as c:
        if not c:
            return None
        current, feature, mode = await identity(c, r)
        if current != node or feature != branch:
            raise Drift
        if r.approval != r.head and not (mode == "automatic" and enforced):
            return None
        # Re-read the latest QA verdict, exact checks and policy under the run lock.
        path = await c.scalar(
            text("SELECT checkout_path FROM ticket_runs WHERE id=:id"), vars(r)
        )
        await candidate(c, r, Path(path).parent)
        operation = await c.scalar(
            text("""INSERT INTO external_operations(operation_id,project_id,operation_key,state)
            VALUES(:op,:project,:key,'pending') ON CONFLICT DO NOTHING RETURNING operation_id"""),
            {"project": r.project, "op": uuid4().hex, "key": key(r)},
        )
        if not operation:
            raise Drift
        return await move(c, r, "confirming")


async def finish(db: AsyncEngine, r: Run, node: str, commit: str) -> Run | None:
    async with locked(db, r, "confirming") as c:
        if not c:
            return None
        if (await identity(c, r))[0] != node:
            raise Drift
        confirmed = await c.scalar(
            text("""UPDATE external_operations SET state='confirmed',
            result=jsonb_build_object('merge_sha',CAST(:sha AS text),'pr',CAST(:pr AS bigint))
            WHERE project_id=:project AND operation_key=:key AND state='pending' RETURNING operation_id"""),
            {"project": r.project, "pr": r.pr, "key": key(r), "sha": commit},
        )
        if not confirmed:
            return await move(c, r, "paused", "uncertain")
        return await move(c, r, "merged")


async def merge(
    db: AsyncEngine,
    run_id: int,
    api: GitHubMerge,
    approve: str | None = None,
    *,
    expected: Run | None = None,
) -> Run | None:
    store = Execution(db)
    r = await store.get(run_id)
    if expected is not None and r != expected:
        return None
    if not r or r.state not in ("awaiting_merge", "confirming"):
        return r
    try:
        async with locked(db, r, r.state) as c:
            if not c:
                return None
            node, branch, mode = await identity(c, r)
        snapshot = await api.inspect(r, node, branch)
        if r.state == "awaiting_merge":
            if snapshot.state != "open":
                return await store.pause(r, "uncertain")
            if approve is not None:
                if approve != r.head:
                    return r
                if not r.approval:
                    approved = await store.approve(r, approve)
                    if not approved:
                        return None
                    r = approved
            if not snapshot.green or (not r.approval and mode != "automatic"):
                return r
            enforced = False
            if not r.approval:
                enforced = await api.protected(r)
                if not enforced:
                    return r
            latest = await api.inspect(r, node, branch)
            if latest.state != "open":
                return await store.pause(r, "uncertain")
            if not latest.green:
                return r
            pending = await reserve(db, r, node, branch, enforced)
            if not pending:
                return await store.get(run_id)
            r = pending
            try:
                await api.request(r)
            except httpx.TransportError:
                pass
            snapshot = await api.inspect(r, node, branch)
        if snapshot.state == "merged" and snapshot.commit:
            return await finish(db, r, node, snapshot.commit)
        if snapshot.state == "closed":
            return await store.pause(r, "uncertain")
        return r
    except Drift:
        async with locked(db, r, r.state) as c:
            if c:
                return await move(c, r, "blocked", "drift")
            return None
    except (
        PreflightError,
        httpx.HTTPError,
        TypeError,
        KeyError,
        ValueError,
        AttributeError,
        IndexError,
    ):
        return await store.pause(r, "uncertain")
