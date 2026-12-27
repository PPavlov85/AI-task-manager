"""Reconcile before dispatch. Commit every intent before contacting GitHub."""

import asyncio
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.github import PreflightError
from task_manager.adapters.github.pulls import (
    Drift,
    GitHubPulls,
    Remote,
    Review,
    validate_tree,
)
from task_manager.adapters.postgres.execution import SHA, Execution, locked, move
from task_manager.adapters.runner.registry import PROFILES
from task_manager.adapters.workspace import files
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.architecture import TaskDesign
from task_manager.application.execution import Run


@dataclass(frozen=True)
class Candidate:
    path: Path
    review: Review
    allowed: frozenset[str]


async def candidate(c: AsyncConnection, r: Run, root: Path) -> Candidate:
    row = (
        await c.execute(
            text("""
        SELECT r.checkout_path,r.feature_branch,r.context_snapshot,r.required_checks,
            plan.architecture, p.role_policy,t.issue_number,v.verdict,v.evidence,a.id AS attempt,r.check_floor
        FROM ticket_runs r JOIN projects p ON p.id=r.project_id
        JOIN tickets t USING(project_id,revision,ticket_id)
        JOIN publication_jobs j USING(project_id,revision)
        JOIN plan_revisions plan USING(project_id,revision)
        JOIN attempts a ON a.run_id=r.id AND a.attempt=r.corrections+1
        JOIN reviews v ON v.attempt_id=a.id AND v.candidate_sha=a.candidate_sha
        WHERE r.id=:id AND p.target_branch=r.target_branch AND j.state='done'
          AND t.board_item_id IS NOT NULL AND t.issue_id IS NOT NULL
        ORDER BY v.id DESC LIMIT 1"""),
            vars(r),
        )
    ).one_or_none()
    if (
        not row
        or row.verdict != "accept"
        or not row.required_checks
        or not row.issue_number
        or not r.head
        or not SHA.fullmatch(r.head)
        or not SHA.fullmatch(r.base)
    ):
        raise Drift
    path = Path(row.checkout_path)
    branch = row.feature_branch
    if (
        path.parent != root
        or not re.fullmatch("[0-9a-f]{32}", path.name)
        or branch != f"feature/run-{r.id}-{path.name}"
        or branch == r.target
    ):
        raise Drift
    checks = (
        await c.execute(
            text("""SELECT DISTINCT ON (check_id) id,check_id,image_digest,output_digest,outcome
        FROM checks WHERE attempt_id=:attempt AND candidate_sha=:head AND id>:floor
        ORDER BY check_id,id DESC"""),
            {"attempt": row.attempt, "head": r.head, "floor": row.check_floor},
        )
    ).all()
    required = set(row.required_checks)
    enabled = set(row.role_policy.get("checks", []))
    expected = enabled
    if row.architecture is not None:
        design = row.architecture["work"].get(r.ticket)
        if not design:
            raise Drift
        spec = TaskDesign.model_validate(design)
        if set(row.context_snapshot["files"]) != spec.writable or not (
            spec.writable | spec.references
        ) <= set(row.role_policy["files"]):
            raise Drift
        expected = {spec.check}
    if (
        required != expected
        or not required <= enabled
        or required != {x.check_id for x in checks}
        or sorted(row.evidence) != sorted(x.id for x in checks)
    ):
        raise Drift
    lines = []
    for check in checks:
        if (
            check.outcome != "passed"
            or check.check_id not in PROFILES
            or check.image_digest != PROFILES[check.check_id].image.split("@")[1]
        ):
            raise Drift
        lines.append(
            f"- {check.check_id} passed, output SHA-256 `{check.output_digest}`"
        )
    body = (
        f"Closes #{row.issue_number}\n\nQA accepted candidate `{r.head}` against `{r.base}`.\n\n## Runner evidence\n\n"
        + "\n".join(lines)
    )
    allowed = frozenset(row.context_snapshot["files"]).intersection(
        row.role_policy["files"]
    )
    return Candidate(
        path,
        Review(r.repository, r.target, r.base, branch, r.head, row.issue_number, body),
        allowed,
    )


def validate(item: Candidate) -> dict[str, int]:
    path, r = item.path, item.review
    if (
        path.is_symlink()
        or (path / ".git").is_symlink()
        or not (path / ".git").is_dir()
        or files.git(path, "symbolic-ref", "HEAD").decode().strip()
        != "refs/heads/" + r.branch
        or files.git(path, "rev-parse", "HEAD").decode().strip() != r.head
        or files.git(path, "status", "--porcelain", "--untracked-files=all")
    ):
        raise Drift
    return validate_tree(path, r, item.allowed)


async def operation(
    db: AsyncEngine,
    r: Run,
    item: Candidate,
    key: str,
    *,
    dispatch: bool = False,
    result: Remote | None = None,
) -> str | None:
    async with locked(db, r, "pr_pending", "awaiting_merge") as c:
        if not c or await candidate(c, r, item.path.parent) != item:
            raise Drift
        params = {"p": r.project, "key": f"{key}:{r.id}:{r.head}", "op": uuid4().hex}
        if dispatch:
            if r.state != "pr_pending":
                raise Drift
            op = await c.scalar(
                text("""INSERT INTO external_operations(operation_id,project_id,operation_key,state)
                VALUES(:op,:p,:key,'pending') ON CONFLICT DO NOTHING RETURNING operation_id"""),
                params,
            )
            if not op:
                raise Drift
            return str(op)
        row = (
            await c.execute(
                text("""SELECT operation_id,result FROM external_operations
            WHERE project_id=:p AND operation_key=:key FOR UPDATE"""),
                params,
            )
        ).one_or_none()
        if result is None:
            return row.operation_id if row else None
        if not row or (row.result and row.result != vars(result)):
            raise Drift
        await c.execute(
            text("""UPDATE external_operations SET state='confirmed',result=CAST(:data AS jsonb)
            WHERE project_id=:p AND operation_key=:key"""),
            {**params, "data": json.dumps(vars(result))},
        )
        if key == "pr":
            if not result.number or (r.pr and r.pr != result.number):
                raise Drift
            if r.state == "pr_pending":
                await c.execute(
                    text("UPDATE ticket_runs SET pr_number=:number WHERE id=:id"),
                    {"id": r.id, "number": result.number},
                )
                await move(c, r, "awaiting_merge")
        return str(row.operation_id)


async def reconcile(
    db: AsyncEngine,
    r: Run,
    item: Candidate,
    api: GitHubPulls,
    *,
    observe_only: bool = False,
) -> int:
    review = item.review
    pushed = await operation(db, r, item, "push")
    opened = await operation(db, r, item, "pr")
    remote = await api.inspect(review, opened)
    if not remote.head:
        if observe_only or pushed or opened:
            raise Drift
        await asyncio.to_thread(validate, item)
        await operation(db, r, item, "push", dispatch=True)
        try:
            await api.push(item.path, review, item.allowed)
        except (subprocess.TimeoutExpired, TimeoutError, httpx.TimeoutException):
            pass
        remote = await api.inspect(review, None)
    elif not pushed:
        raise Drift
    if remote.head != review.head:
        raise Drift
    await operation(db, r, item, "push", result=Remote(remote.head))
    if not remote.number:
        if observe_only or opened:
            raise Drift
        await asyncio.to_thread(validate, item)
        opened = await operation(db, r, item, "pr", dispatch=True)
        if not opened:
            raise Drift
        try:
            await api.create(review, opened)
        except (httpx.TransportError, TimeoutError):
            pass
        remote = await api.inspect(review, opened)
    if not remote.number or remote.head != review.head:
        raise Drift
    await operation(db, r, item, "pr", result=remote)
    return remote.number


async def submit(
    db: AsyncEngine,
    run_id: int,
    root: Path,
    api: GitHubPulls,
    *,
    observe_only: bool = False,
    expected: Run | None = None,
) -> int | None:
    store = Execution(db)
    root = root.resolve()
    with LocalTool(root).lock(f"run-{run_id}.lock"):
        r = await store.get(run_id)
        if (
            not r
            or (expected is not None and r != expected)
            or r.state not in ("pr_pending", "awaiting_merge")
        ):
            return None
        try:
            async with locked(db, r, "pr_pending", "awaiting_merge") as c:
                if not c:
                    return None
                item = await candidate(c, r, root)
            counts = await asyncio.to_thread(validate, item)
            async with locked(db, r, "pr_pending", "awaiting_merge") as c:
                if not c:
                    return None
                await c.execute(
                    text("""UPDATE attempts SET diff_summary=CAST(:data AS jsonb)
                    WHERE run_id=:run AND attempt=:attempt AND candidate_sha=:head"""),
                    {
                        "data": json.dumps(counts),
                        "run": r.id,
                        "attempt": r.corrections + 1,
                        "head": r.head,
                    },
                )
            return await reconcile(db, r, item, api, observe_only=observe_only)
        except (
            Drift,
            PreflightError,
            httpx.HTTPError,
            subprocess.SubprocessError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ):
            await store.pause(r, "uncertain")
            return None
