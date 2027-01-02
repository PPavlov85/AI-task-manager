"""Load role inputs and persist provenance in short transactions."""

from dataclasses import replace

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.adapters.postgres.events import record
from task_manager.application.context import (
    Context,
    Request,
    Snapshot,
    Usage,
    build,
    digest,
    encode,
    excerpt,
    safe,
    selected,
    versions,
)
from task_manager.application.generation import GenerationSettings


class ContextStore:
    def __init__(self, db: AsyncEngine):
        self.db = db

    async def prepare(
        self, request: Request, *, remote: bool, sources: dict[str, str] | None = None
    ) -> tuple[int, Context]:
        async with self.db.begin() as conn:
            row = (
                await conn.execute(
                    text("""
                SELECT r.workflow_version,r.revision,r.ticket_id,r.context_snapshot,p.models,p.role_policy,p.generation,
                       t.description,t.acceptance_criteria,t.decisions,t.selected_files
                FROM ticket_runs r JOIN projects p ON p.id=r.project_id
                JOIN tickets t USING(project_id, revision, ticket_id)
                JOIN attempts a ON a.run_id=r.id AND a.attempt=:attempt
                WHERE r.project_id=:project AND r.id=:run AND r.released_at IS NULL AND lower(r.state) NOT IN ('paused','blocked','cancelled')
                  AND EXISTS (SELECT FROM plan_revisions v WHERE v.project_id=r.project_id
                      AND v.revision=r.revision AND v.status='approved')
                  AND (SELECT approved FROM approvals
                       WHERE project_id=r.project_id AND revision=r.revision AND run_id IS NULL
                       ORDER BY id DESC LIMIT 1) IS TRUE
                FOR UPDATE OF r
            """),
                    vars(request),
                )
            ).one_or_none()
            if row is None:
                raise PermissionError("active approved scope required")
            if row.context_snapshot is None:
                prompt, policy = versions()
                files = {
                    name: excerpt(body, 1024)
                    for name, body in (row.selected_files or sources or {}).items()
                    if selected(name) and name in row.role_policy.get("files", [])
                }
                snapshot = Snapshot(
                    models=row.models,
                    policy=row.role_policy,
                    ticket_id=row.ticket_id,
                    description=row.description,
                    criteria=row.acceptance_criteria,
                    files=files,
                    decisions=row.decisions,
                    prompt_version=prompt,
                    policy_version=policy,
                )
                await conn.execute(
                    text(
                        "UPDATE ticket_runs SET context_snapshot=CAST(:data AS jsonb) WHERE id=:run"
                    ),
                    {"data": safe(snapshot.model_dump_json()), "run": request.run},
                )
            else:
                snapshot = Snapshot.model_validate(row.context_snapshot)
            history: list[str] = []
            findings: list[str] = []
            checks: list[str] = []
            if request.role == "manager":
                history = (
                    await conn.scalar(
                        text(
                            """SELECT jsonb_agg(item ORDER BY n) FROM (
                            SELECT item,n FROM manager_threads,
                                jsonb_array_elements(turns) WITH ORDINALITY AS t(item,n)
                            WHERE project_id=:project ORDER BY n DESC LIMIT 8
                        ) recent"""
                        ),
                        vars(request),
                    )
                    or []
                )
            if request.role in ("developer", "qa"):
                findings = list(
                    (
                        await conn.scalars(
                            text("""
                    SELECT v.evidence::text FROM reviews v JOIN attempts a ON a.id=v.attempt_id
                    WHERE a.run_id=:run AND a.attempt<:attempt
                    ORDER BY v.id DESC LIMIT 4"""),
                            vars(request),
                        )
                    ).all()
                )
            if request.role == "qa":
                checks = list(
                    (
                        await conn.scalars(
                            text("""
                    SELECT json_build_object('candidate',c.candidate_sha,'exit',c.exit_code,
                        'check',c.check_id,'image',c.image_digest,'outcome',c.outcome,'digest',c.output_digest,
                        'timeout',c.timed_out,'output',c.output)::text
                    FROM checks c JOIN attempts a ON a.id=c.attempt_id
                    WHERE a.run_id=:run AND a.attempt=:attempt AND c.id>(SELECT check_floor FROM ticket_runs WHERE id=:run)
                    ORDER BY c.id DESC LIMIT 4"""),
                            vars(request),
                        )
                    ).all()
                )
            context = build(
                request,
                snapshot,
                row.role_policy,
                history,
                findings,
                checks,
                remote=remote,
            )
            context = replace(
                context, generation=GenerationSettings.model_validate(row.generation)
            )
            invocation = await conn.scalar(
                text("""
                INSERT INTO role_invocations(project_id,revision,ticket_id,run_id,attempt,role,
                   requested_model,prompt_version,policy_version,context_digest,tools,workflow_version)
                VALUES (:project,:revision,:ticket,:run,:attempt,:role,:model,:prompt,:policy,:digest,CAST(:tools AS jsonb),:version)
                RETURNING id"""),
                {
                    **vars(request),
                    "revision": row.revision,
                    "ticket": row.ticket_id,
                    "model": context.model,
                    "prompt": context.prompt_version,
                    "policy": context.policy_version,
                    "digest": digest(context.payload),
                    "tools": encode(context.tools),
                    "version": row.workflow_version,
                },
            )
            return int(invocation), context

    async def complete(self, invocation: int, usage: Usage, turn: str | None) -> None:
        async with self.db.begin() as conn:
            row = (
                await conn.execute(
                    text("""
                UPDATE role_invocations SET actual_model=:model WHERE id=:id AND actual_model IS NULL
                RETURNING project_id,revision,run_id,role"""),
                    {"model": usage.model, "id": invocation},
                )
            ).one()
            if usage.role != row.role:
                raise ValueError("role mismatch")
            await record(conn, row.project_id, row.revision, row.run_id, usage)
            if turn is not None and row.role == "manager":
                await conn.execute(
                    text("""
                    INSERT INTO manager_threads(project_id,turns) VALUES (:project,CAST(:turn AS jsonb))
                    ON CONFLICT(project_id) DO UPDATE SET turns=manager_threads.turns || excluded.turns
                    """),
                    {"project": row.project_id, "turn": encode([turn])},
                )
