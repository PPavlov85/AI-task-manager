import argparse
import asyncio
import json
import os
import secrets
import time
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path as FilePath
from typing import Annotated, Any, Literal

import httpx
import uvicorn
from fastapi import FastAPI, Header, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.middleware.base import RequestResponseEndpoint

from task_manager.adapters.agents.catalog import check_models
from task_manager.adapters.agents.planning import OfflinePlanning
from task_manager.adapters.github import PreflightError, Target, preflight
from task_manager.adapters.github.ticket_updates import IssueChanged
from task_manager.adapters.postgres import (
    development_engine,
    events,
    monitor,
    worker_settings,
)
from task_manager.adapters.postgres.discussion import Discuss, discuss, recover
from task_manager.adapters.postgres.limits import reconcile_charge
from task_manager.adapters.postgres.planning import (
    approve_updates,
    choose_interface,
    command,
    read,
    workspace,
)
from task_manager.adapters.postgres.projects import (
    Conflict,
    delete_project,
    projects,
    save,
)
from task_manager.application.architecture import Architecture
from task_manager.application.context import Gateway
from task_manager.application.contracts import Brief, Ticket
from task_manager.application.generation import GenerationSettings
from task_manager.application.planning import (
    DiscussionDenied,
    Edit,
    Generation,
    Message,
    Version,
)
from task_manager.settings import load_settings

ProjectId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Revision = Annotated[int, Path(gt=0, le=2**31 - 1)]
PREFIX = "/api/v1"
TTL = 3600
MAX_ID = 2**63 - 1
ModelId = Annotated[
    str,
    Field(
        max_length=160,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*/[a-zA-Z0-9][a-zA-Z0-9._-]*(:[a-zA-Z0-9_-]+)?$",
    ),
]
Key = Annotated[
    str, Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9._-]{1,128}$")
]


class VerifiedCharge(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    invocation: int = Field(gt=0, le=MAX_ID)
    amount: str = Field(pattern=r"^[0-9]{1,8}(\.[0-9]{1,12})?$")


class Models(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    manager: ModelId
    architect: ModelId
    developer: ModelId
    qa: ModelId


class GitHubTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,38}$")
    repository: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,100}$")
    project_number: int = Field(gt=0, lt=2**31)
    owner_type: Literal["user", "organization"] = "user"


class Lookup(BaseModel):
    github: GitHubTarget
    target_branch: str


class Verified(BaseModel):
    repository_id: int
    board_id: str
    gaps: list[str]


class SettingsCommand(BaseModel):
    spending_cents: int = Field(default=0, ge=0, le=2147483647)
    github: GitHubTarget | None = None
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(ge=0, le=MAX_ID)
    target_branch: str = Field(
        max_length=255, pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_./-]*$"
    )
    board_id: str = Field(max_length=128, pattern=r"^PVT_[a-zA-Z0-9_-]+$")
    models: Models
    generation: GenerationSettings | None = None
    merge_mode: Literal["manual", "automatic"] = "manual"

    @field_validator("target_branch")
    @classmethod
    def branch(cls, value: str) -> str:
        if (
            ".." in value
            or value.endswith(".")
            or value == "HEAD"
            or any(
                not part or part.startswith(".") or part.endswith(".lock")
                for part in value.split("/")
            )
        ):
            raise ValueError("Invalid branch")
        return value


class Registration(SettingsCommand):
    repository_id: int = Field(gt=0, le=MAX_ID)


class Project(BaseModel):
    id: int
    version: int
    repository_id: int
    target_branch: str
    board_id: str | None
    models: dict[str, str]
    generation: GenerationSettings = Field(default_factory=GenerationSettings)
    merge_mode: str
    spending_cents: int = 0
    github: GitHubTarget | None = None


class Turn(BaseModel):
    owner: str
    manager: Brief | str


class ReviewTicket(Ticket):
    issue_number: int | None
    published: bool


class PlanningView(BaseModel):
    complete: bool = False
    design_blocked: bool = False
    redesign_only: bool = False
    architecture: Architecture | None = None
    updates: list[Ticket] | None = None
    needs_interface: bool = False
    discussion: bool = False
    version: int
    github: GitHubTarget | None
    turns: list[Turn]
    revision: int | None
    status: str | None
    publication: str | None
    tickets: list[ReviewTicket]
    ready: bool


def error(status: int) -> JSONResponse:
    return JSONResponse({"detail": "Request rejected"}, status_code=status)


def create_app(
    db: AsyncEngine,
    owner: str,
    port: int = 8000,
    planner: Gateway | None = None,
    discussion: Discuss | None = None,
    model_key: SecretStr | None = None,
) -> FastAPI:
    if (
        len(owner) < 32
        or not owner.isascii()
        or not owner.isprintable()
        or " " in owner
    ):
        raise SystemExit(
            "Set TASK_MANAGER_OWNER_TOKEN to a random token of at least 32 characters"
        )
    host = "127.0.0.1" + (f":{port}" if port != 80 else "")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=PREFIX + "/openapi.json")
    sessions: dict[str, tuple[str, float]] = {}

    verified: dict[str, tuple[Lookup, Verified, float]] = {}

    @app.middleware("http")
    async def guard(request: Request, call_next: RequestResponseEndpoint) -> Response:
        headers = request.headers
        write = request.method != "GET"
        origins = headers.getlist("origin")
        if headers.getlist("host") != [host] or (
            (write or origins) and origins != ["http://" + host]
        ):
            return error(403)
        if not write and not request.url.path.startswith("/api/"):
            return await call_next(request)
        if request.url.path != PREFIX + "/session" or request.method != "POST":
            session = sessions.get(request.cookies.get("owner", ""))
            if not session or session[1] <= time.monotonic():
                return error(401)
            if write and headers.getlist("x-csrf-token") != [session[0]]:
                return error(403)
        try:
            response = await call_next(request)
        except Conflict:
            return error(409)
        except Exception:  # noqa: BLE001 - prevent provider and database errors reaching clients
            return error(500)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> Response:
        if (
            request.method == "PUT"
            and "/plans/" in request.url.path
            and any(err["msg"].endswith("cyclic dependencies") for err in exc.errors())
        ):
            return JSONResponse({"detail": "dependency_cycle"}, status_code=422)
        return error(422)

    @app.post(PREFIX + "/session", response_model=None)
    async def login(request: Request, response: Response) -> Response | dict[str, str]:
        if not secrets.compare_digest(
            request.headers.get("authorization", "").encode(),
            f"Bearer {owner}".encode(),
        ):
            return error(401)
        sid, csrf = secrets.token_urlsafe(), secrets.token_urlsafe()
        sessions.clear()
        verified.clear()
        sessions[sid] = (csrf, time.monotonic() + TTL)
        response.set_cookie(
            "owner", sid, httponly=True, samesite="strict", max_age=TTL, path=PREFIX
        )
        return {"csrf": csrf}

    @app.get(PREFIX + "/session")
    async def session_info(request: Request) -> dict[str, str]:
        return {"csrf": sessions[request.cookies["owner"]][0]}

    @app.delete(PREFIX + "/session")
    async def logout(request: Request, response: Response) -> None:
        sid = request.cookies["owner"]
        sessions.pop(sid, None)
        verified.pop(sid, None)
        response.delete_cookie("owner", path=PREFIX)

    @app.post(PREFIX + "/preflight", response_model=Verified)
    async def lookup(request: Request, body: Lookup) -> Verified | Response:
        sid = request.cookies["owner"]
        verified.pop(sid, None)
        name = (
            "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
            if body.github.owner_type == "organization"
            else "TASK_MANAGER_GITHUB_USER_TOKEN"
        )
        try:
            report = await preflight(
                Target(branch=body.target_branch, **body.github.model_dump()),
                SecretStr(os.environ.get(name, "")),
            )
        except PreflightError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        result = Verified(
            repository_id=report.repository_id,
            board_id=report.project_id,
            gaps=list(report.gaps),
        )
        if sid in sessions:
            verified[sid] = (body, result, time.monotonic() + 300)
        return result

    def eligibility(request: Request, body: SettingsCommand) -> int | None:
        check = verified.get(request.cookies["owner"])
        if not check:
            return None
        lookup, result, expiry = check
        if (
            time.monotonic() >= expiry
            or body.github != lookup.github
            or body.target_branch != lookup.target_branch
            or body.board_id != result.board_id
            or (body.merge_mode == "automatic" and result.gaps)
        ):
            return None
        return result.repository_id

    @app.post(PREFIX + "/models/test")
    async def test_models(models: Models) -> dict[str, str]:
        return await check_models(
            models.model_dump(),
            model_key or SecretStr(os.environ.get("OPENROUTER_API_KEY", "")),
        )

    @app.get(PREFIX + "/projects", response_model=list[Project])
    async def listing() -> list[dict[str, Any]]:
        return await projects(db)

    @app.post(PREFIX + "/projects", response_model=Project, status_code=201)
    async def register(
        request: Request, command: Registration, key: Key
    ) -> dict[str, Any]:
        return await save(
            db, key, None, command.model_dump(), eligibility(request, command)
        )

    @app.put(PREFIX + "/projects/{project_id}", response_model=Project)
    async def update(
        request: Request,
        project_id: Annotated[int, Path(gt=0, le=MAX_ID)],
        command: SettingsCommand,
        key: Key,
    ) -> dict[str, Any]:
        return await save(
            db, key, project_id, command.model_dump(), eligibility(request, command)
        )

    @app.delete(PREFIX + "/projects/{project_id}")
    async def remove(project_id: ProjectId, expected_version: int) -> dict[str, bool]:
        await delete_project(db, project_id, expected_version)
        return {"deleted": True}

    gateway = planner or OfflinePlanning()
    base = PREFIX + "/projects/{project_id}"
    plan_path = base + "/plans/{revision}"

    @app.post(plan_path + "/start")
    async def start_plan(project_id: ProjectId, revision: Revision) -> dict[str, bool]:
        await monitor.start_plan(db, project_id, revision)
        return {"started": True}

    @app.post(base + "/budget/resume")
    async def resume_budget(
        project_id: ProjectId, body: worker_settings.Resume
    ) -> worker_settings.UsageView:
        return await worker_settings.change(db, project_id, body)

    @app.get(base + "/monitor", response_model=monitor.Monitor)
    async def execution_status(project_id: ProjectId) -> dict[str, Any]:
        return await monitor.snapshot(db, project_id)

    @app.post(base + "/runs/{run_id}/charge")
    async def record_charge(
        project_id: ProjectId, run_id: ProjectId, body: VerifiedCharge
    ) -> dict[str, bool]:
        try:
            await reconcile_charge(
                db, body.invocation, Decimal(body.amount), scope=(project_id, run_id)
            )
        except ValueError as exc:
            raise Conflict from exc
        return {"recorded": True}

    @app.post(base + "/runs/{run_id}/actions")
    async def run_action(
        project_id: ProjectId, run_id: ProjectId, key: Key, body: monitor.Decision
    ) -> Response:
        try:
            return JSONResponse(await monitor.act(db, project_id, run_id, key, body))
        except PermissionError:
            return error(503)

    @app.get(base + "/planning", response_model=PlanningView)
    async def planning(project_id: ProjectId) -> dict[str, Any]:
        return {**await workspace(db, project_id), "discussion": discussion is not None}

    @app.post(base + "/ticket-updates")
    async def ticket_updates(project_id: ProjectId, body: Version) -> Response:
        view = await workspace(db, project_id)
        if not view.get("updates") or not view["github"]:
            raise Conflict
        variable = (
            "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
            if view["github"].get("owner_type") == "organization"
            else "TASK_MANAGER_GITHUB_USER_TOKEN"
        )
        token = os.environ.get(variable)
        if not token:
            return error(503)
        try:
            async with httpx.AsyncClient(
                base_url="https://api.github.com",
                headers={"Authorization": "Bearer " + token},
                timeout=12,
                trust_env=False,
            ) as client:
                await approve_updates(db, project_id, body.expected_version, client)
        except IssueChanged:
            return JSONResponse({"detail": "issue_changed"}, status_code=422)
        except (httpx.HTTPError, ValueError):
            return error(503)
        return JSONResponse({"synced": True})

    @app.post(base + "/interface/{choice}")
    async def set_interface(
        project_id: ProjectId, choice: Literal["browser", "desktop"], body: Version
    ) -> dict[str, bool]:
        await choose_interface(db, project_id, body.expected_version, choice)
        return {"saved": True}

    @app.post(base + "/discussion/recover")
    async def recover_discussion(project_id: ProjectId) -> dict[str, bool]:
        await recover(db, project_id)
        return {"recovered": True}

    @app.post(base + "/plans/generate")
    async def generate_plan(
        project_id: ProjectId, key: Key, body: Generation
    ) -> Response:
        return await manager_request(project_id, key, body)

    @app.post(base + "/discussion")
    async def conversation(project_id: ProjectId, key: Key, body: Message) -> Response:
        return await manager_request(project_id, key, body)

    async def manager_request(project_id: int, key: str, body: Version) -> Response:
        if discussion is None:
            return error(503)
        try:
            return JSONResponse(await discuss(db, project_id, key, body, discussion))
        except DiscussionDenied as exc:
            return JSONResponse({"detail": str(exc)}, status_code=503)
        except PermissionError:
            return error(503)

    @app.get(base + "/messages")
    async def thread(project_id: ProjectId) -> dict[str, Any]:
        return await read(db, project_id)

    @app.post(base + "/messages")
    async def message(project_id: ProjectId, key: Key, body: Message) -> dict[str, Any]:
        return await command(db, gateway, project_id, key, "message", 0, body)

    @app.get(plan_path)
    async def plan(project_id: ProjectId, revision: Revision) -> dict[str, Any]:
        return await read(db, project_id, revision)

    @app.put(plan_path)
    async def edit(
        project_id: ProjectId, revision: Revision, key: Key, body: Edit
    ) -> dict[str, Any]:
        return await command(db, gateway, project_id, key, "edit", revision, body)

    @app.post(plan_path + "/{decision}")
    async def decide(
        project_id: ProjectId,
        revision: Revision,
        decision: Literal["approve", "refuse"],
        key: Key,
        body: Version,
    ) -> dict[str, Any]:
        return await command(db, gateway, project_id, key, decision, revision, body)

    @app.get(base + "/jobs", response_model=None)
    async def job_list(project_id: ProjectId) -> Response:
        if not await events.exists(db, project_id):
            return error(404)
        return JSONResponse(await events.jobs(db, project_id))

    @app.get(base + "/jobs/{job_id}")
    async def job_detail(project_id: ProjectId, job_id: str) -> Response:
        rows = await events.jobs(db, project_id, job_id)
        return JSONResponse(rows[0]) if rows else error(404)

    @app.get(base + "/events", response_class=StreamingResponse)
    async def stream(
        request: Request,
        project_id: ProjectId,
        last_event_id: Annotated[int, Header(ge=0, le=MAX_ID)] = 0,
    ) -> Response:
        if not await events.exists(db, project_id):
            return error(404)
        sid = request.cookies["owner"]

        def authorized() -> bool:
            current = sessions.get(sid)
            return current is not None and time.monotonic() < current[1]

        async def frames() -> AsyncIterator[str]:
            cursor = last_event_id
            heartbeat = time.monotonic()
            while authorized():
                rows = await events.batch(db, project_id, cursor)
                for sequence, kind, data in rows:
                    if not authorized():
                        return
                    yield f"id: {sequence}\nevent: {kind}\ndata: {json.dumps(data)}\n\n"
                    cursor = sequence
                if not rows:
                    if time.monotonic() >= heartbeat:
                        yield ": keep-alive\n\n"
                        heartbeat = time.monotonic() + 15
                    await asyncio.sleep(0.5)

        return StreamingResponse(
            frames(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    dist = FilePath(__file__).resolve().parents[4] / "frontend/dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app


def main() -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    if parser.parse_args().check:
        print(f"API configuration valid for 127.0.0.1:{settings.api_port}")
        return
    token = os.environ.pop("TASK_MANAGER_OWNER_TOKEN", "")
    uvicorn.run(
        create_app(development_engine(), token, settings.api_port),
        host="127.0.0.1",
        port=settings.api_port,
        proxy_headers=False,
        access_log=False,
    )
