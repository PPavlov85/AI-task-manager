"""Resolve a workspace only from a live claim and a scoped role invocation."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.postgres.queue import pause_claim
from task_manager.application.context import TOOLS, versions
from task_manager.application.worker import Claim
from task_manager.application.workspace import Scope


class WorkspaceStore:
    def __init__(self, db: AsyncEngine):
        self.db = db

    @asynccontextmanager
    async def scope(
        self, claim: Claim, invocation: int, tool: str, root: Path
    ) -> AsyncIterator[Scope]:
        async with self.db.begin() as conn:
            row = (
                await conn.execute(
                    text("""
                SELECT p.repository_id, p.role_policy, r.context_snapshot, r.checkout_path,
                       r.feature_branch,r.base_sha,i.tools,i.role,i.policy_version
                FROM jobs j JOIN ticket_runs r ON r.id=j.run_id
                JOIN projects p ON p.id=r.project_id
                JOIN role_invocations i ON i.run_id=r.id AND i.ticket_id=r.ticket_id
                WHERE j.id=:job AND j.run_id=:run AND r.project_id=:project
                  AND j.lease_owner=:owner AND j.generation=:generation
                  AND j.state='running' AND j.lease_until>clock_timestamp()
                  AND r.released_at IS NULL AND lower(r.state) NOT IN ('paused','blocked','cancelled')
                  AND i.id=:invocation AND i.attempt=(SELECT max(attempt) FROM attempts WHERE run_id=r.id)
                  AND (SELECT approved FROM approvals WHERE project_id=r.project_id
                      AND revision=r.revision AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
                FOR UPDATE OF j,r
                """),
                    {**vars(claim), "invocation": invocation},
                )
            ).one_or_none()
            if row is None or not row.context_snapshot or not row.base_sha:
                raise PermissionError("missing or stale workspace authority")
            policy = row.role_policy
            if (
                not isinstance(policy, dict)
                or not isinstance(policy.get(row.role), list)
                or not isinstance(policy.get("files"), list)
                or row.policy_version != versions()[1]
                or tool not in TOOLS[row.role]
                or not isinstance(row.tools, list)
                or tool not in row.tools
                or tool not in policy[row.role]
            ):
                raise PermissionError("file tool denied")
            allowed = frozenset(row.context_snapshot["files"]).intersection(
                policy["files"]
            )
            fresh = row.checkout_path is None
            if fresh:
                key = uuid4().hex
                branch = f"feature/run-{claim.run}-{key}"
                path = root / key
                await conn.execute(
                    text("""UPDATE ticket_runs SET checkout_path=:path,feature_branch=:branch
                    WHERE id=:run"""),
                    {"path": str(path), "branch": branch, "run": claim.run},
                )
            else:
                path = Path(row.checkout_path)
                branch = row.feature_branch
                if (
                    len(path.name) != 32
                    or not all(c in "0123456789abcdef" for c in path.name)
                    or path.parent != root
                    or branch != f"feature/run-{claim.run}-{path.name}"
                ):
                    raise PermissionError("unexpected workspace location")
            yield Scope(row.repository_id, path, row.base_sha, branch, allowed, fresh)

    async def block(self, claim: Claim) -> None:
        await pause_claim(self.db, claim, "checkout needs owner review")
