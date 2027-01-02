"""A consistent, project-scoped snapshot and versioned owner decisions."""

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.github.merge import GitHubMerge
from task_manager.adapters.github.pulls import Drift
from task_manager.adapters.postgres.check_results import (
    check_results,
    previous_candidate,
)
from task_manager.adapters.postgres.completion import COMPLETION
from task_manager.adapters.postgres.events import REASONS, STATES, summary
from task_manager.adapters.postgres.execution import (
    MAX_CORRECTIONS,
    Execution,
    correct,
    load,
    locked,
    move,
    next_attempt,
)
from task_manager.adapters.postgres.merge import merge
from task_manager.adapters.postgres.projects import Conflict, remember, replay
from task_manager.adapters.postgres.pulls import candidate
from task_manager.adapters.postgres.worker_settings import read as read_budget
from task_manager.application.context import digest, encode, safe
from task_manager.application.contracts import Contract


class Activity(BaseModel):
    sequence: int
    time: datetime
    kind: str
    job_id: str | None = None
    state: str | None = None
    reason: str | None = None
    role: str | None = None
    cost_usd: str | None = None


class CheckResult(BaseModel):
    name: str
    outcome: str
    detail: str | None = None


class PreviousCandidate(BaseModel):
    qa: str | None = None
    attempt: int
    head: str
    checks: list[CheckResult]


class Recovery(BaseModel):
    decision: str
    time: datetime
    version: int | None


class PendingRequest(BaseModel):
    invocation: int
    role: str
    model: str
    created: datetime
    failure: str | None


class Escalation(BaseModel):
    owner_answer: str | None = None
    role: str
    decision: str
    guidance: str


class RunView(BaseModel):
    escalation: Escalation | None = None
    remaining_corrections: int = 0
    developer_replied: bool = False
    previous: PreviousCandidate | None = None
    pending_request: PendingRequest | None = None
    history: list[Recovery]
    recovery_hold: bool
    id: int
    version: int
    revision: int
    ticket: str
    description: str
    issue: int | None
    pr: int | None
    state: str
    reason: str | None
    role: str | None
    attempt: int
    head: str | None
    diff: dict[str, int] | None
    checks: list[CheckResult]
    qa: str | None
    approved: bool
    expired: bool
    active: bool
    resumable: bool


class FinishedTicket(BaseModel):
    ticket_id: str
    description: str
    issue_number: int | None
    pr_number: int | None


class UsageSummary(BaseModel):
    role: str | None
    calls: int
    input_tokens: int | None
    output_tokens: int | None
    missing_tokens: int
    known_cost: str | None
    missing_cost: int


class Completion(BaseModel):
    totals: UsageSummary
    roles: list[UsageSummary]
    revision: int
    branch: str
    finished_at: datetime
    tickets: list[FinishedTicket]


class Monitor(BaseModel):
    execution_seconds: int = 0
    executing: bool = False
    completion: Completion | None = None
    needs_interface: bool = False
    start_revision: int | None = None
    budget_version: str | None = None
    idle_reason: str | None = None
    timeline: list[Activity]
    known: str | None
    unknown: int
    run: RunView | None


class Decision(Contract):
    feedback: str | None = Field(default=None, max_length=1024)
    action: Literal[
        "feedback", "pause", "cancel", "resolve", "merge", "hold", "reverify"
    ]
    expected_version: int = Field(ge=0)
    head: str | None = Field(default=None, pattern="^[a-f0-9]{40}$")


ACTIVE = ("escalating", "developing", "verifying", "pr_pending", "awaiting_merge")


async def held(c: AsyncConnection, project: int, run: int) -> bool:
    return bool(
        await c.scalar(
            text("""SELECT EXISTS(SELECT FROM worker_limits WHERE project_id=:p
        AND (stopped IS NOT NULL OR pending IS NOT NULL OR started IS NOT NULL))
        OR EXISTS(SELECT FROM ticket_runs WHERE id=:r AND runner_token IS NOT NULL)
        OR EXISTS(SELECT FROM jobs WHERE run_id=:r AND state!='done')"""),
            {"p": project, "r": run},
        )
    )


async def snapshot(db: AsyncEngine, project: int) -> dict[str, Any]:
    async with db.begin() as c:
        await c.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        params = {"p": project}
        if not await c.scalar(text("SELECT id FROM projects WHERE id=:p"), params):
            raise Conflict
        events = (
            await c.execute(
                text("""SELECT sequence,kind,payload,created_at FROM events
            WHERE project_id=:p AND kind IN ('job','usage') ORDER BY sequence DESC LIMIT 100"""),
                params,
            )
        ).all()
        timeline = [
            {
                "sequence": e.sequence,
                "time": e.created_at,
                "kind": e.kind,
                **summary(e.kind, e.payload),
            }
            for e in events
            if isinstance(e.payload, dict)
        ]
        costs = (
            await c.execute(
                text("""SELECT sum(cost_usd)::text AS known,count(*) FILTER(WHERE cost_usd IS NULL) AS unknown
            FROM provider_usage WHERE project_id=:p"""),
                params,
            )
        ).one()
        clock = (
            await c.execute(
                text("""
            SELECT floor(elapsed + greatest(0,extract(epoch FROM clock_timestamp()-started))) AS seconds,
                   started IS NOT NULL AS running
            FROM worker_limits WHERE project_id=:p"""),
                params,
            )
        ).one_or_none()
        result: dict[str, Any] = {
            "execution_seconds": int(clock.seconds) if clock else 0,
            "executing": bool(clock and clock.running),
            "timeline": timeline,
            "known": costs.known,
            "unknown": costs.unknown,
            "run": None,
        }
        budget = await read_budget(c, project)
        if (
            budget
            and budget.budget_stop
            and budget.spending_available
            and not budget.busy
        ):
            result["budget_version"] = budget.version
        row = (
            await c.execute(
                text("""
            SELECT r.id,r.revision,r.workflow_version,r.state,r.reason,r.resume_state,r.ticket_id,r.pr_number,r.escalation,
                r.corrections+1 attempt,r.approved_sha,r.released_at,r.checkout_path,r.check_floor,
                a.id attempt_id,a.candidate_sha,a.diff_summary,t.issue_number,t.description,
                EXISTS(SELECT FROM role_invocations i JOIN provider_usage u ON u.worker_invocation=i.id
                    WHERE i.run_id=r.id AND i.attempt=a.attempt AND i.role='developer'
                    AND i.workflow_version=r.workflow_version-1 AND u.cost_usd IS NOT NULL
                    AND r.resume_state='developing' AND a.candidate_sha IS NULL) developer_replied,
                (SELECT role FROM role_invocations WHERE run_id=r.id AND workflow_version=r.workflow_version
                    ORDER BY id DESC LIMIT 1) AS role,
                (SELECT verdict FROM reviews WHERE attempt_id=a.id AND candidate_sha=a.candidate_sha ORDER BY id DESC LIMIT 1) AS verdict,
                (v.status='approved' AND (SELECT approved FROM approvals WHERE project_id=:p
                    AND revision=r.revision AND run_id IS NULL ORDER BY id DESC LIMIT 1)) AS approved
            FROM ticket_runs r JOIN tickets t USING(project_id,revision,ticket_id)
            JOIN plan_revisions v USING(project_id,revision)
            JOIN attempts a ON a.run_id=r.id AND a.attempt=r.corrections+1
            WHERE r.project_id=:p AND r.target_branch IS NOT NULL
            ORDER BY (r.released_at IS NULL) DESC,r.id DESC LIMIT 1
        """),
                params,
            )
        ).one_or_none()
        if not row or row.released_at is not None:
            finished = (
                await c.execute(
                    text(
                        COMPLETION
                        + """
                SELECT t.revision,p.target_branch,t.ticket_id,t.description,t.issue_number,
                    m.pr_number,m.released_at
                FROM current_plan t JOIN completed m USING(ticket_id,project_id)
                JOIN projects p ON p.id=t.project_id
                JOIN plan_revisions v ON (v.project_id,v.revision)=(t.project_id,t.revision)
                JOIN publication_jobs j ON (j.project_id,j.revision)=(t.project_id,t.revision)
                WHERE v.status='approved' AND j.state='done'
                  AND (SELECT approved FROM approvals WHERE project_id=:p
                       AND revision=t.revision AND run_id IS NULL ORDER BY id DESC LIMIT 1)
                  AND NOT EXISTS (SELECT FROM changed)
                  AND NOT EXISTS (SELECT FROM ticket_runs WHERE project_id=:p AND released_at IS NULL)
                ORDER BY t.position
            """
                    ),
                    params,
                )
            ).all()
            if finished:
                usage = (
                    (
                        await c.execute(
                            text("""
                    SELECT role,count(*) AS calls,sum(input_tokens) AS input_tokens,
                        sum(output_tokens) AS output_tokens,
                        count(*) FILTER (WHERE input_tokens IS NULL OR output_tokens IS NULL) AS missing_tokens,
                        sum(cost_usd)::text AS known_cost,count(*)-count(cost_usd) AS missing_cost
                    FROM provider_usage WHERE project_id=:p
                    GROUP BY GROUPING SETS ((),(role)) ORDER BY grouping(role) DESC,role
                """),
                            params,
                        )
                    )
                    .mappings()
                    .all()
                )
                result["completion"] = {
                    "totals": dict(usage[0]),
                    "roles": [dict(row) for row in usage[1:]],
                    "revision": finished[0].revision,
                    "branch": finished[0].target_branch,
                    "finished_at": max(t.released_at for t in finished),
                    "tickets": [
                        FinishedTicket.model_validate(
                            t, from_attributes=True
                        ).model_dump()
                        for t in finished
                    ],
                }
                return result
        if (not row or row.released_at is not None) and await c.scalar(
            text("SELECT stopped='budget' FROM worker_limits WHERE project_id=:p"),
            params,
        ):
            result["idle_reason"] = (
                "Execution paused. Review the spending threshold in Settings before resuming."
            )
            return result
        if not row or (
            row.released_at is not None
            and await c.scalar(
                text(
                    "SELECT stopped='awaiting_start' FROM worker_limits WHERE project_id=:p"
                ),
                params,
            )
        ):
            setup = (
                await c.execute(
                    text("""
              SELECT v.revision,v.status,j.state,w.project_id,w.stopped,w.started,w.pending,
                p.spending_cents,p.role_policy FROM projects p
              LEFT JOIN plan_revisions v ON p.id=v.project_id
              LEFT JOIN publication_jobs j ON j.project_id=p.id AND j.revision=v.revision
              LEFT JOIN worker_limits w ON w.project_id=p.id
              WHERE p.id=:p ORDER BY v.revision DESC LIMIT 1"""),
                    params,
                )
            ).one()
            if setup.status != "approved":
                result["idle_reason"] = "Approve a plan in Manager & plan to begin."
            elif setup.state != "done":
                result["idle_reason"] = (
                    "Waiting for GitHub publication. Check the publication status in Manager & plan."
                )
            elif setup.stopped == "ticket_review":
                result["needs_interface"] = True
                result["idle_reason"] = (
                    "Review and sync the proposed ticket changes in Manager & plan before starting."
                )
            elif "calculator_options" in setup.role_policy:
                result["needs_interface"] = True
                result["idle_reason"] = (
                    "The Manager needs your interface choice before execution."
                )
            elif not setup.project_id or not setup.role_policy:
                result["idle_reason"] = (
                    "Tickets published. Configure worker permissions and checks on the server to enable execution."
                )
            elif not setup.spending_cents:
                result["idle_reason"] = (
                    "Set a positive spending threshold in Settings to enable execution."
                )
            elif (
                setup.stopped == "awaiting_start"
                and not setup.pending
                and not setup.started
            ):
                result["start_revision"] = setup.revision
                result["idle_reason"] = (
                    "Tickets published. Start the approved plan to run Developer and QA using the project budget."
                )
            elif setup.stopped or setup.pending:
                result["idle_reason"] = (
                    "Worker stopped. Check spending and unresolved provider requests."
                )
            else:
                result["idle_reason"] = (
                    "Waiting for the worker to claim the first ticket. Check worker connectivity if this continues."
                )
            return result
        expired = not row.approved or row.reason == "drift"
        if row.state == "awaiting_merge" and not expired:
            current = await load(c, row.id)
            if current is None or not row.checkout_path:
                expired = True
            else:
                try:
                    await candidate(c, current, Path(row.checkout_path).parent)
                except (Drift, TypeError, KeyError):
                    expired = True
        history = (
            (
                await c.execute(
                    text("""SELECT decision,recorded_at AS time,workflow_version AS version
            FROM recovery_log WHERE run_id=:id AND project_id=:p ORDER BY id DESC LIMIT 20"""),
                    {"id": row.id, "p": project},
                )
            )
            .mappings()
            .all()
        )
        pending = (
            (
                await c.execute(
                    text("""
            SELECT i.id invocation, i.role, i.requested_model model, i.created_at created,
                CASE WHEN u.id IS NOT NULL THEN 'unpriced' ELSE i.failure_code END failure
            FROM role_invocations i JOIN worker_limits w ON w.project_id=i.project_id
            LEFT JOIN provider_usage u ON u.worker_invocation=i.id
            WHERE i.project_id=:p AND i.run_id=:r AND w.stopped='uncertain'
              AND (w.pending=i.id OR (u.id IS NOT NULL AND u.cost_usd IS NULL))
            ORDER BY i.id DESC LIMIT 1"""),
                    {"p": project, "r": row.id},
                )
            )
            .mappings()
            .first()
        )
        result["run"] = {
            "developer_replied": row.developer_replied,
            "pending_request": dict(pending) if pending else None,
            "history": [dict(entry) for entry in history],
            "recovery_hold": await held(c, project, row.id),
            "id": row.id,
            "version": row.workflow_version,
            "revision": row.revision,
            "ticket": row.ticket_id,
            "description": row.description,
            "issue": row.issue_number,
            "pr": row.pr_number,
            "state": row.state if row.state in STATES else "unknown",
            "reason": row.reason if row.reason in REASONS else None,
            "role": row.role,
            "attempt": row.attempt,
            "escalation": row.escalation,
            "remaining_corrections": max(0, MAX_CORRECTIONS + 1 - row.attempt),
            "head": row.candidate_sha,
            "diff": row.diff_summary,
            "previous": await previous_candidate(c, row.id, row.attempt),
            "checks": await check_results(
                c, row.attempt_id, row.candidate_sha, row.check_floor
            ),
            "qa": row.verdict,
            "approved": bool(
                row.approved_sha and row.approved_sha == row.candidate_sha
            ),
            "expired": expired,
            "active": row.released_at is None and bool(row.approved),
            "resumable": row.resume_state in (*ACTIVE, "confirming")
            and row.state == "paused",
        }
        return result


async def act(
    db: AsyncEngine, project: int, run_id: int, key: str, body: Decision
) -> dict[str, Any]:
    fields = body.model_dump()
    if body.feedback is None:
        fields.pop("feedback")
    elif body.action != "feedback":
        raise Conflict
    fingerprint = digest(encode(["monitor", project, run_id, fields]))
    async with db.begin() as conn:
        previous = await replay(conn, key, fingerprint)
        if previous is not None:
            return previous
    r = await Execution(db).get(run_id)
    if not r or r.project != project:
        raise Conflict
    async with locked(db, r, *ACTIVE, "paused", "blocked") as c:
        if not c:
            raise Conflict
        previous = await replay(c, key, fingerprint)
        if previous is not None:
            return previous
        if r.version != body.expected_version or body.head != r.head:
            raise Conflict
        if body.action in ("feedback", "resolve", "reverify", "merge") and await held(
            c, project, r.id
        ):
            raise Conflict
        if body.action == "hold":
            if r.state not in ("blocked", "paused"):
                raise Conflict
            await c.execute(
                text(
                    "UPDATE ticket_runs SET workflow_version=workflow_version+1 WHERE id=:id"
                ),
                vars(r),
            )
        elif body.action == "feedback":
            if (
                r.state != "blocked"
                or r.reason != "needs_decision"
                or r.corrections != MAX_CORRECTIONS
                or not body.feedback
                or not body.feedback.strip()
                or r.pr
            ):
                raise Conflict
            try:
                answer = safe(body.feedback.strip())
            except ValueError as exc:
                raise Conflict from exc
            if not await c.scalar(
                text("""UPDATE ticket_runs SET escalation=escalation || CAST(:answer AS jsonb)
                WHERE id=:id AND escalation->>'decision'='ask_owner' RETURNING id"""),
                {
                    "id": r.id,
                    "answer": encode({"decision": "repair", "owner_answer": answer}),
                },
            ):
                raise Conflict
            await next_attempt(c, r)
        elif body.action == "reverify":
            if r.state != "blocked" or not r.head:
                raise Conflict
            if r.reason == "review_unavailable":
                if (
                    r.pr
                    or r.corrections != MAX_CORRECTIONS
                    or not await c.scalar(
                        text("SELECT escalation IS NULL FROM ticket_runs WHERE id=:id"),
                        vars(r),
                    )
                ):
                    raise Conflict
            elif r.reason != "drift":
                raise Conflict
            await c.execute(
                text("""UPDATE ticket_runs SET check_floor=(SELECT coalesce(max(id),0) FROM checks)
                WHERE id=:id"""),
                vars(r),
            )
            await move(c, r, "verifying")
        elif body.action == "merge":
            if r.state != "awaiting_merge" or not r.head:
                raise Conflict
            github = await c.scalar(
                text("SELECT github FROM projects WHERE id=:p"), {"p": project}
            )
            if not github:
                raise Conflict
            name = (
                "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
                if github["owner_type"] == "organization"
                else "TASK_MANAGER_GITHUB_USER_TOKEN"
            )
            token = os.environ.get(name, "")
            if not token or not token.isascii() or not token.isprintable():
                raise PermissionError
        elif body.action == "resolve":
            if (
                r.state == "blocked"
                and r.reason == "correction_exhausted"
                and r.head
                and not r.pr
                and r.corrections < MAX_CORRECTIONS
            ):
                # Old runs stopped after one correction. Require an explicit
                # owner action to use the remaining budget after upgrade.
                await correct(c, r)
            elif r.state == "paused" and r.resume in (*ACTIVE, "confirming"):
                await move(c, r, r.resume)
            else:
                raise Conflict
        elif r.state in ACTIVE:
            await move(
                c, r, "paused", "cancelled" if body.action == "cancel" else "owner"
            )
        else:
            raise Conflict
        await c.execute(
            text("""INSERT INTO recovery_log(project_id,run_id,workflow_version,decision,prior_state,reason,head)
          VALUES(:project,:id,:version,:action,:state,:reason,:head)"""),
            {**vars(r), "action": body.action},
        )
        receipt = await remember(c, key, fingerprint, {"accepted": True})
    if body.action == "merge":
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer " + token},
            timeout=20,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            await merge(
                db,
                r.id,
                GitHubMerge(client, github["owner"], github["repository"]),
                r.head,
                expected=r,
            )
    return receipt


async def start_plan(db: AsyncEngine, project: int, revision: int) -> None:
    async with db.begin() as c:
        if not await c.scalar(
            text("""
            UPDATE worker_limits w SET stopped=NULL FROM projects p
            JOIN plan_revisions v ON v.project_id=p.id
            JOIN publication_jobs j ON j.project_id=p.id AND j.revision=v.revision
            WHERE w.project_id=p.id AND p.id=:p AND v.revision=:r
            AND w.stopped='awaiting_start' AND w.started IS NULL AND w.pending IS NULL
            AND p.github IS NOT NULL AND p.spending_cents>0 AND p.role_policy ? 'checks'
            AND v.status='approved' AND j.state='done'
            AND v.revision=(SELECT max(revision) FROM plan_revisions WHERE project_id=p.id)
            AND (SELECT approved FROM approvals WHERE project_id=p.id AND revision=v.revision
                 AND run_id IS NULL ORDER BY id DESC LIMIT 1) IS TRUE
            AND NOT EXISTS(SELECT FROM ticket_runs WHERE project_id=p.id AND (released_at IS NULL OR revision=v.revision))
            RETURNING w.project_id"""),
            {"p": project, "r": revision},
        ):
            raise Conflict
