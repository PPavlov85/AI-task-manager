import asyncio
import json
import multiprocessing
import secrets
import signal
import socket
import subprocess
import time
from collections.abc import Generator, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from pydantic_ai.models.test import TestModel as Script
from sqlalchemy import URL, Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.agents.context import RoleGateway
from task_manager.adapters.github import Report, Target
from task_manager.adapters.github.merge import GitHubMerge
from task_manager.adapters.github.publication import Publication
from task_manager.adapters.github.pulls import Drift, GitHubPulls, Review, validate_tree
from task_manager.adapters.postgres import engine
from task_manager.adapters.postgres.context import ContextStore
from task_manager.adapters.postgres.execution import Execution
from task_manager.adapters.postgres.merge import merge
from task_manager.adapters.postgres.planning import workspace
from task_manager.adapters.postgres.publication import publish
from task_manager.adapters.postgres.pulls import submit
from task_manager.adapters.postgres.queue import PostgresQueue
from task_manager.adapters.postgres.workspace import WorkspaceStore
from task_manager.adapters.runner.registry import PROFILES
from task_manager.adapters.workspace import files
from task_manager.adapters.workspace.checkout import Checkout
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.api import create_app
from task_manager.application.context import Request, digest, invoke
from task_manager.application.execution import Pull, Run, reconcile
from task_manager.application.worker import Claim, leased
from task_manager.cli import create_fixture

IMAGE = (
    "postgres@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c"
)


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


@pytest.fixture
def disposable_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    for url, _ in isolated_database(monkeypatch):
        yield url


def isolated_database(monkeypatch: pytest.MonkeyPatch) -> Generator[tuple[URL, str]]:
    password = secrets.token_urlsafe(32)
    monkeypatch.setenv("POSTGRES_PASSWORD", password)
    container = docker(
        "run",
        "--rm",
        "-d",
        "--pull=never",
        "--tmpfs",
        "/var/lib/postgresql/data",
        "-e",
        "POSTGRES_PASSWORD",
        "-e",
        "POSTGRES_DB=isolated_test",
        "-p",
        "127.0.0.1::5432",
        IMAGE,
    )
    try:
        binding = docker("port", container, "5432/tcp")
        assert binding.startswith("127.0.0.1:")
        url = URL.create(
            "postgresql+psycopg",
            username="postgres",
            password=password,
            host="127.0.0.1",
            port=int(binding.split(":")[1]),
            database="isolated_test",
        )
        for _ in range(60):
            if (
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        container,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                        "-d",
                        "isolated_test",
                    ],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    timeout=5,
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            pytest.fail("Disposable database did not start")
        yield url, container
    finally:
        docker("rm", "-f", container)


def migrate(connection: Connection, revision: str) -> None:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    if revision == "base":
        command.downgrade(config, revision)
    else:
        command.upgrade(config, revision)


async def verify(url: URL) -> None:
    db = engine(url)
    try:
        async with db.begin() as conn:
            assert (
                await conn.scalar(text("select current_database()")) == "isolated_test"
            )
            await conn.run_sync(migrate, "head")
        await exercise(db)
        async with db.begin() as conn:
            await conn.run_sync(migrate, "base")
            assert (
                await conn.scalar(text("select to_regclass('public.projects')")) is None
            )
        async with db.begin() as conn:
            await conn.run_sync(migrate, "head")
            assert await conn.scalar(text("select count(*) from projects")) == 0
    finally:
        await db.dispose()


async def duplicate(conn: AsyncConnection, statement: str) -> None:
    with pytest.raises(IntegrityError) as error:
        async with conn.begin_nested():
            await conn.execute(text(statement))
    assert getattr(error.value.orig, "sqlstate", None) == "23505"


async def exercise(db: AsyncEngine) -> None:
    async with db.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO projects(repository_id,target_branch) VALUES (10,'develop'),(20,'develop')"
            )
        )
        await duplicate(
            conn,
            "INSERT INTO projects(repository_id,target_branch) VALUES (10,'develop')",
        )
        await conn.execute(
            text(
                "INSERT INTO plan_revisions(project_id,revision,status) VALUES (1,1,'approved'),(2,1,'approved')"
            )
        )
        await conn.execute(
            text("""INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
            VALUES (1,1,'A',1,'add','[]'),(1,1,'B',2,'document','[]'),(2,1,'A',1,'other','[]')""")
        )
        await conn.execute(text("INSERT INTO dependencies VALUES (1,1,'B','A')"))
        for statement in (
            "INSERT INTO commands VALUES (1,'cmd','hash',NULL)",
            "INSERT INTO external_operations VALUES ('op',1,'publish','pending',NULL)",
        ):
            await conn.execute(text(statement))
            await duplicate(conn, statement)
        await duplicate(
            conn,
            "INSERT INTO external_operations VALUES ('other',1,'publish','pending',NULL)",
        )

        await conn.execute(
            text(
                "INSERT INTO approvals(project_id,revision,approved) VALUES (1,1,true),(2,1,true)"
            )
        )

    barrier = asyncio.Barrier(3)

    async def claim(project: int, ticket: str) -> int | None:
        try:
            async with db.begin() as conn:
                await barrier.wait()
                result = await conn.scalar(
                    text("""INSERT INTO ticket_runs(project_id,revision,ticket_id,state)
                    VALUES (:project,1,:ticket,'ready') RETURNING id"""),
                    {"project": project, "ticket": ticket},
                )
                return int(result)
        except IntegrityError as error:
            assert "one_active_ticket_per_project" in str(error.orig)
            return None

    async with asyncio.timeout(15):
        first, second, other = await asyncio.gather(
            claim(1, "A"), claim(1, "B"), claim(2, "A")
        )
    assert (first is None) != (second is None)
    assert other is not None
    async with db.begin() as conn:
        for query in (
            "INSERT INTO jobs(run_id) VALUES (:run)",
            "INSERT INTO attempts(run_id,attempt,candidate_sha) VALUES (:run,1,'abc')",
            "INSERT INTO checks(attempt_id,candidate_sha,exit_code,output) VALUES (1,'abc',0,'passed')",
            "INSERT INTO reviews(attempt_id,candidate_sha,verdict,evidence) VALUES (1,'abc','accept','[1]')",
            "INSERT INTO provider_usage(project_id,revision,run_id,role,model,elapsed_ms) VALUES (1,1,:run,'qa','mock',10)",
            "INSERT INTO events(project_id,kind,payload) VALUES (1,'checked','{}')",
            "UPDATE ticket_runs SET released_at=now() WHERE id=:run",
            "INSERT INTO ticket_runs(project_id,revision,ticket_id,state) VALUES (1,1,'B','ready')",
        ):
            await conn.execute(text(query), {"run": first or second})
        assert (
            await conn.scalar(
                text("SELECT count(*) FROM ticket_runs WHERE released_at IS NULL")
            )
            == 2
        )


@pytest.mark.docker
def test_postgres(disposable_url: URL) -> None:
    asyncio.run(verify(disposable_url))


def child(url: URL, root: Path, phase: str) -> None:
    class InterruptibleTool(LocalTool):
        async def write(self, operation: str) -> None:
            if phase == "write":
                await super().write(operation)
            (root / "waiting").touch()
            await asyncio.Event().wait()

    async def work() -> None:
        db = engine(url)
        queue = PostgresQueue(db, 30)
        claim = await queue.claim()
        assert claim
        (root / "owner").write_text(claim.owner)
        if phase == "claim":
            (root / "waiting").touch()
            await asyncio.Event().wait()
        await leased(queue, InterruptibleTool(root), claim, 30)

    asyncio.run(work())


@pytest.mark.docker
def test_worker(disposable_url: URL, tmp_path: Path) -> None:
    asyncio.run(recovery(disposable_url, tmp_path))


async def recovery(url: URL, root: Path) -> None:
    db = engine(url)
    try:
        async with db.begin() as conn:
            await conn.run_sync(migrate, "head")
            await conn.execute(
                text("""
                INSERT INTO projects(repository_id,target_branch) VALUES (10,'develop');
                INSERT INTO plan_revisions(project_id,revision,status) VALUES (1,1,'approved');
                INSERT INTO approvals(project_id,revision,approved) VALUES (1,1,true);
                INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
                    VALUES (1,1,'A',1,'test','[]');
                INSERT INTO ticket_runs(project_id,revision,ticket_id,state) VALUES (1,1,'A','ready');
            """)
            )
        queue = PostgresQueue(db, 10)
        tool = LocalTool(root)
        # Skip a row locked by a different connection without waiting for it.
        async with db.begin() as conn:
            await conn.execute(text("INSERT INTO jobs(run_id,kind) VALUES (1,'proof')"))
        async with db.begin() as conn:
            await conn.execute(text("SELECT * FROM jobs FOR UPDATE"))
            assert await asyncio.wait_for(queue.claim(), 2) is None
        for job, phase in enumerate(("claim", "write", "uncertain"), 1):
            if job > 1:
                async with db.begin() as conn:
                    await conn.execute(
                        text("INSERT INTO jobs(run_id,kind) VALUES (1,'proof')")
                    )
            marker = root / "waiting"
            marker.unlink(missing_ok=True)
            worker = multiprocessing.get_context("spawn").Process(
                target=child, args=(url, root, phase)
            )
            worker.start()
            try:
                async with asyncio.timeout(15):
                    while not marker.exists():
                        assert worker.is_alive()
                        await asyncio.sleep(0.05)
                assert await queue.claim() is None
            finally:
                worker.kill()
                worker.join(5)
            assert worker.exitcode == -signal.SIGKILL
            async with db.begin() as conn:
                # Advance expiry deterministically after killing the process.
                await conn.execute(
                    text("UPDATE jobs SET lease_until=now() WHERE id=:job"),
                    {"job": job},
                )
            claim = await queue.claim()
            assert claim and claim.job == job and claim.generation == 2
            old = replace(claim, generation=1, owner=(root / "owner").read_text())
            if claim.operation:
                assert not await queue.finish(old, claim.operation)
                assert not await queue.finish(
                    replace(claim, generation=1), claim.operation
                )
            assert not await queue.renew(old)
            assert not await queue.pause(old, "stale")
            assert await queue.renew(claim)
            await leased(queue, tool, claim, 10)
            async with db.begin() as conn:
                row = (
                    await conn.execute(
                        text("""SELECT j.state,j.operation_id,o.state FROM jobs j
                    JOIN external_operations o USING (operation_id) WHERE j.id=:job"""),
                        {"job": job},
                    )
                ).one()
                assert (
                    await conn.scalar(
                        text(
                            "SELECT count(*) FROM ticket_runs WHERE released_at IS NULL"
                        )
                    )
                    == 1
                )
                assert (
                    await conn.scalar(text("SELECT count(*) FROM external_operations"))
                    == job
                )
            assert not await queue.finish(old, row[1])
            if phase == "uncertain":
                assert row[0] == "paused" and row[2] == "pending"
                assert not await tool.recorded(row[1])
            else:
                assert row[0] == "done" and row[2] == "confirmed"
                assert await tool.recorded(row[1])
        assert len(list(root.glob("*.receipt"))) == 2
        async with db.begin() as conn:
            await conn.execute(text("INSERT INTO jobs(run_id,kind) VALUES (1,'proof')"))
        assert await queue.claim() is None
    finally:
        await db.dispose()


@pytest.mark.docker
def test_project_context(disposable_url: URL) -> None:
    asyncio.run(isolation(disposable_url))


async def isolation(url: URL) -> None:
    db = engine(url)
    try:
        async with db.begin() as conn:
            await conn.run_sync(migrate, "head")
            for project, marker in enumerate(("orange", "purple"), 1):
                await conn.execute(
                    text("""INSERT INTO projects(repository_id,target_branch,models,role_policy)
                    VALUES (:project,'develop', '{"manager":"local/chat","developer":"local/code","qa":"local/review"}',
                    '{"files":["same.py",".env"],"developer":["read"],"qa":["read"]}')"""),
                    {"project": project},
                )
                await conn.execute(
                    text(
                        "INSERT INTO plan_revisions(project_id,revision,status) VALUES (:project,1,'approved')"
                    ),
                    {"project": project},
                )
                await conn.execute(
                    text("""INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,selected_files,decisions)
                    VALUES (:project,1,'A',1,'fix','["ok"]',CAST(:files AS jsonb),'["approved"]')"""),
                    {
                        "project": project,
                        "files": json.dumps(
                            {
                                "same.py": marker,
                                ".env": "excluded",
                                "other.py": "unselected",
                            }
                        ),
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO approvals(project_id,revision,approved) VALUES (:project,1,true)"
                    ),
                    {"project": project},
                )
                await conn.execute(
                    text(
                        "INSERT INTO ticket_runs(project_id,revision,ticket_id,state) VALUES (:project,1,'A','ready')"
                    ),
                    {"project": project},
                )
                await conn.execute(
                    text(
                        "INSERT INTO attempts(run_id,attempt,candidate_sha) VALUES (:project,1,'abc'),(:project,2,'def')"
                    ),
                    {"project": project},
                )
                await conn.execute(
                    text("""INSERT INTO reviews(attempt_id,candidate_sha,verdict,evidence)
                    SELECT id,'abc','reject',CAST(:data AS jsonb) FROM attempts WHERE run_id=:project AND attempt=1"""),
                    {"project": project, "data": json.dumps([marker + "-finding"])},
                )
            await conn.execute(
                text("""INSERT INTO checks(attempt_id,candidate_sha,exit_code,output)
                SELECT id,candidate_sha,0, CASE WHEN attempt=1 THEN 'old-check'
                ELSE 'current-' || run_id END FROM attempts""")
            )
        store = ContextStore(db)
        gateway = RoleGateway(
            {
                "local/chat": Script(
                    custom_output_args={"goal": "fix", "requirements": ["ok"]}
                )
            }
        )
        for i in (1, 2):
            await invoke(store, gateway, Request(i, i, 1, "manager", f"chat-{i}"))
        async with db.begin() as conn:
            await conn.execute(
                text("""UPDATE projects SET models='{"developer":"changed"}'""")
            )
            await conn.execute(
                text("""UPDATE tickets SET selected_files='{"same.py":"changed"}'""")
            )
    finally:
        await db.dispose()

    db = engine(url)
    try:
        store = ContextStore(db)
        for i, own, other in [(1, "orange", "purple"), (2, "purple", "orange")]:
            _, manager = await store.prepare(Request(i, i, 2, "manager"), remote=False)
            assert (
                f"chat-{i}" in manager.payload
                and f"chat-{3 - i}" not in manager.payload
            )
            _, ctx = await store.prepare(Request(i, i, 2, "developer"), remote=False)
            _, qa = await store.prepare(Request(i, i, 2, "qa"), remote=False)
            assert f"current-{i}" in qa.payload and f"current-{3 - i}" not in qa.payload
            assert "old-check" not in qa.payload and "chat-" not in qa.payload
            assert "current-" not in ctx.payload
            with pytest.raises(PermissionError):
                qa.authorize("patch")
            assert ctx.model == "local/code" and own + "-finding" in ctx.payload
            assert json.loads(ctx.payload)["files"] == {"same.py": own}
            assert all(
                x not in ctx.payload
                for x in (other, "chat-", "excluded", "unselected", "changed")
            )
        with pytest.raises(ValueError, match="model"):
            await store.prepare(Request(1, 1, 1, "architect"), remote=False)
        with pytest.raises(PermissionError):
            await store.prepare(Request(1, 2, 1, "manager"), remote=False)
        async with db.begin() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM manager_threads")) == 2
            assert (
                await conn.scalar(
                    text("""SELECT count(*) FROM role_invocations WHERE actual_model='test' AND role='manager'
                AND revision=1 AND attempt=1 AND ticket_id='A' AND requested_model='local/chat'
                AND length(prompt_version)=64 AND length(policy_version)=64""")
                )
                == 2
            )
            await conn.execute(text("UPDATE projects SET role_policy='{}' WHERE id=1"))
        _, restricted = await store.prepare(Request(1, 1, 2, "developer"), remote=False)
        assert not restricted.tools and "files" not in json.loads(restricted.payload)
        async with db.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO approvals(project_id,revision,approved) VALUES (1,1,false)"
                )
            )
        with pytest.raises(PermissionError):
            await store.prepare(Request(1, 1, 1, "manager"), remote=False)
    finally:
        await db.dispose()


@pytest.mark.docker
def test_workspaces(disposable_url: URL, tmp_path: Path) -> None:
    asyncio.run(workspaces(disposable_url, tmp_path))


async def workspaces(url: URL, root: Path) -> None:
    db = engine(url)
    try:
        sources = {i: create_fixture(root / f"source-{i}") for i in (1, 2)}
        async with db.begin() as conn:
            await conn.run_sync(migrate, "head")
            for project, source in sources.items():
                (source / "calculator.py").write_text(f"value = {project}\n")
                files.git(source, "commit", "-am", "seed")
                base = files.git(source, "rev-parse", "HEAD").decode().strip()
                await conn.execute(
                    text("""INSERT INTO projects(repository_id,target_branch,models,role_policy)
                    VALUES (:project,'develop','{"developer":"local/code","qa":"local/qa"}',
                    '{"files":["calculator.py"],"developer":["read","search","patch"],"qa":["read","diff","check"],"checks":["python.syntax"]}')"""),
                    {"project": project},
                )
                for sql in (
                    "INSERT INTO plan_revisions(project_id,revision,status) VALUES (:project,1,'approved')",
                    """INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,selected_files)
                        VALUES (:project,1,'A',1,'fix','["ok"]','{"calculator.py":"expected"}')""",
                    "INSERT INTO approvals(project_id,revision,approved) VALUES (:project,1,true)",
                    "INSERT INTO ticket_runs(project_id,revision,ticket_id,state,base_sha) VALUES (:project,1,'A','ready',:base)",
                    "INSERT INTO attempts(run_id,attempt) VALUES (:project,1)",
                    "INSERT INTO jobs(run_id,kind) VALUES (:project,'proof')",
                ):
                    await conn.execute(text(sql), {"project": project, "base": base})
        store = ContextStore(db)
        queue = PostgresQueue(db, 30)
        workspace = Checkout(WorkspaceStore(db), root / "clones", sources)
        a, b = await queue.claim(), await queue.claim()
        assert a and b
        dev, _ = await store.prepare(Request(1, 1, 1, "developer"), remote=False)
        qa, _ = await store.prepare(Request(1, 1, 1, "qa"), remote=False)
        other, _ = await store.prepare(Request(2, 2, 1, "developer"), remote=False)
        with pytest.raises(PermissionError):
            async with workspace.open(b, dev):
                pytest.fail("cross-project invocation")
        async with workspace.open(a, dev) as first, workspace.open(b, other) as second:
            assert first.path != second.path
            with pytest.raises(BlockingIOError):
                async with workspace.open(a, dev):
                    pytest.fail("lock not held")
            assert await first.list_files() == ["calculator.py"]
            assert await first.search("value = 1") == ["calculator.py"]
            assert await second.search("value = 1") == []
            old = await first.read("calculator.py")
            updated = await first.patch("calculator.py", old.sha256, "value = 3\n")
            assert (await second.read("calculator.py")).text == "value = 2\n"
            assert (sources[1] / "calculator.py").read_text() == "value = 1\n"
            async with db.begin() as conn:
                await conn.execute(
                    text("UPDATE jobs SET generation=generation+1 WHERE id=2")
                )
            with pytest.raises(PermissionError):
                await second.patch("calculator.py", digest("value = 2\n"), "stale")
            assert (second.path / "calculator.py").read_text() == "value = 2\n"
        with pytest.raises(PermissionError):
            await first.read("calculator.py")
        async with workspace.open(a, qa) as inspection:
            assert inspection.path == first.path
            with pytest.raises(PermissionError):
                await inspection.check("fixture.add")
            with pytest.raises(ValueError, match="frozen"):
                await inspection.check("python.syntax")
            sha = files.git(inspection.path, "rev-parse", "HEAD").decode().strip()
            async with db.begin() as conn:
                await conn.execute(
                    text("UPDATE attempts SET candidate_sha=:sha WHERE run_id=1"),
                    {"sha": sha},
                )
            evidence = await inspection.check("python.syntax")
            assert evidence.candidate_sha == sha and evidence.exit_code == 0
            async with workspace.store.scope(a, qa, "check", workspace.root) as scope:
                with pytest.raises(ValueError, match="another commit"):
                    replace(evidence, candidate_sha="0" * 40).require_candidate(
                        scope.candidate_sha
                    )
            with pytest.raises(ValueError, match="another commit"):
                await workspace.store.record(
                    a, qa, scope, replace(evidence, candidate_sha="0" * 40)
                )
            async with db.connect() as conn:
                assert (
                    await conn.scalar(
                        text(
                            "SELECT count(*) FROM checks WHERE outcome='passed' AND check_id='python.syntax' AND candidate_sha=:sha"
                        ),
                        {"sha": sha},
                    )
                    == 1
                )
            with pytest.raises(PermissionError):
                await inspection.patch("calculator.py", updated.sha256, "not allowed")
            with pytest.raises(PermissionError):
                await inspection.read(".git/config")
            assert "+value = 3" in await inspection.diff("calculator.py")
        async with workspace.open(a, dev) as editor:
            manual = editor.path / "calculator.py"
            manual.write_text("# saved in editor")
            with pytest.raises(files.Conflict):
                await editor.patch("calculator.py", updated.sha256, "overwrite")
        assert manual.read_text() == "# saved in editor"
        async with db.connect() as conn:
            assert (
                await conn.scalar(text("SELECT state FROM ticket_runs WHERE id=1"))
                == "paused"
            )
            assert (
                await conn.scalar(
                    text("SELECT count(DISTINCT feature_branch) FROM ticket_runs")
                )
                == 2
            )
    finally:
        await db.dispose()


@pytest.mark.docker
def test_projects_api(disposable_url: URL, monkeypatch: pytest.MonkeyPatch) -> None:
    async def lookup(target: Target, token: SecretStr) -> Report:
        return Report(
            111,
            "Repo",
            "Branch",
            "a" * 40,
            "PVT_example",
            "Status",
            {},
            "personal",
            () if target.project_number == 3 else ("required_checks_missing",),
        )

    monkeypatch.setattr("task_manager.api.preflight", lookup)
    asyncio.run(api_scenario(disposable_url))


async def api_scenario(url: URL) -> None:
    db = engine(url)
    try:
        async with db.begin() as conn:
            await conn.run_sync(migrate, "head")
        owner = secrets.token_urlsafe()
        origin = "http://127.0.0.1:8000"
        app = create_app(db, owner)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin + "/api/v1/"
        ) as client:
            assert (await client.get("projects")).status_code == 401
            auth = {"Authorization": "Bearer " + owner}
            assert (await client.post("session", headers=auth)).status_code == 403
            client.headers["Origin"] = origin
            assert (await client.post("session")).status_code == 401
            login = await client.post("session", headers=auth)
            cookie = login.headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=strict" in cookie
            assert owner not in login.text
            assert (await client.post("projects")).status_code == 403
            client.headers["X-CSRF-Token"] = login.json()["csrf"]
            schema = await client.get("openapi.json")
            assert schema.status_code == 200
            assert owner not in schema.text and login.json()["csrf"] not in schema.text
            assert (
                await client.post("projects", headers={"Origin": "http://evil.test"})
            ).status_code == 403
            assert (
                await client.get("projects", headers={"Host": "evil.test"})
            ).status_code == 403
            settings = {
                "expected_version": 0,
                "target_branch": "develop",
                "board_id": "PVT_example",
                "models": dict.fromkeys(
                    ("manager", "architect", "developer", "qa"), "provider/model"
                ),
            }
            settings["generation"] = {
                "qa": {"max_tokens": 3072, "effort": "low"},
                "retry_qa": False,
            }
            body = {**settings, "repository_id": 111}
            assert (await client.post("projects", json=body)).status_code == 422
            client.headers["Idempotency-Key"] = "register"
            invalid_cases: tuple[dict[str, object], ...] = (
                {"repository_id": True},
                {"target_branch": "../main"},
                {"board_id": owner},
                {"models": {}},
                {"token": owner},
                {"generation": {"qa": {"max_tokens": 0}}},
            )
            for invalid in invalid_cases:
                rejected = await client.post("projects", json=body | invalid)
                assert rejected.status_code == 422 and owner not in rejected.text
            first, retry = await asyncio.gather(
                *(client.post("projects", json=body) for _ in range(2))
            )
            assert first.status_code == retry.status_code == 201
            assert first.json() == retry.json()
            assert (
                first.json()["generation"]["qa"]["max_tokens"] == 3072
                and not first.json()["generation"]["retry_qa"]
            )
            assert (
                first.json()["merge_mode"] == "manual" and first.json()["version"] == 1
            )
            assert owner not in first.text
            assert (
                await client.post("projects", json=body | {"repository_id": 112})
            ).status_code == 409
            client.headers["Idempotency-Key"] = "duplicate"
            assert (await client.post("projects", json=body)).status_code == 409
            path = f"projects/{first.json()['id']}"
            change = settings | {"expected_version": 1, "merge_mode": "automatic"}
            client.headers["Idempotency-Key"] = "edit"
            assert (await client.put(path, json=change)).status_code == 409
            github = {"owner": "octo", "repository": "sample", "project_number": 2}
            change.update(github=github, spending_cents=10)
            for number in (2, 3):
                github["project_number"] = number
                checked = await client.post(
                    "preflight", json={"github": github, "target_branch": "develop"}
                )
                assert checked.status_code == 200
                if number == 2:
                    assert (await client.put(path, json=change)).status_code == 409
            edited = await client.put(path, json=change)
            assert edited.json()["spending_cents"] == 10
            assert (
                edited.json()["version"] == 2
                and edited.json()["merge_mode"] == "automatic"
            )
            assert (await client.put(path, json=change)).json() == edited.json()
            client.headers["Idempotency-Key"] = "stale"
            assert (await client.put(path, json=change)).status_code == 409
            client.headers["Idempotency-Key"] = "register"
            assert (await client.post("projects", json=body)).json() == first.json()
            assert (await client.get("projects")).json() == [edited.json()]
            await planning_scenario(client, db, path)
            version = (await client.get("projects")).json()[0]["version"]
            assert (
                await client.delete(path + "?expected_version=1")
            ).status_code == 409
            assert (
                await client.delete(f"{path}?expected_version={version}")
            ).status_code == 200
            assert (await client.get("projects")).json() == []
    finally:
        await db.dispose()


async def planning_scenario(
    client: httpx.AsyncClient, db: AsyncEngine, path: str
) -> None:
    async def post(url: str, key: str, v: int) -> httpx.Response:
        return await client.post(
            url, headers={"Idempotency-Key": key}, json={"expected_version": v}
        )

    view = path + "/planning"
    empty = (await client.get(view)).json()
    assert empty["turns"] == empty["tickets"] == [] and not empty["ready"]
    messages = path + "/messages"
    body = {"expected_version": 2, "message": "Add numbers\nDocument addition"}
    client.headers["Idempotency-Key"] = "chat"
    sent = await client.post(messages, json=body)
    assert sent.status_code == 200
    assert (await client.post(messages, json=body)).json() == sent.json()
    thread = (await client.get(messages)).json()
    assert thread["turns"] == [
        {
            "owner": body["message"],
            "manager": {
                "goal": body["message"],
                "requirements": str(body["message"]).splitlines(),
            },
        }
    ]
    first = path + "/plans/1"
    tickets = (await client.get(first)).json()["tickets"]
    assert [t["description"] for t in tickets] == str(body["message"]).splitlines()
    tickets[1]["dependencies"] = ["T1"]
    tickets[0]["dependencies"] = ["T2"]
    client.headers["Idempotency-Key"] = "edit-plan"
    edit = {"expected_version": 3, "tickets": tickets}
    assert (await client.put(first, json=edit)).status_code == 422
    tickets[0]["dependencies"] = []
    assert (await post(first + "/refuse", "refuse", 3)).status_code == 200
    assert (await post(first + "/approve", "invalid", 4)).status_code == 409
    async with db.begin() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM publication_jobs")) == 0
        assert await conn.scalar(text("SELECT count(*) FROM ticket_runs")) == 0
    with pytest.raises(IntegrityError):
        async with db.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO ticket_runs(project_id,revision,ticket_id,state) VALUES(1,1,'T1','ready')"
                )
            )
    edit["expected_version"] = 4
    assert (await client.put(first, json=edit)).json()["revision"] == 2
    second = path + "/plans/2"
    assert (await client.get(second)).json()["tickets"] == tickets
    assert (await post(first + "/approve", "old", 5)).status_code == 409
    edit["expected_version"] = 5
    client.headers["Idempotency-Key"] = "race-edit"
    approval, change = await asyncio.gather(
        post(second + "/approve", "race-approve", 5), client.put(second, json=edit)
    )
    assert sorted([approval.status_code, change.status_code]) == [200, 409]
    if approval.status_code == 409:
        assert (await post(second + "/approve", "stale", 6)).status_code == 409
        revision, version, key = 3, 6, "fresh"
        approval = await post(path + "/plans/3/approve", key, version)
    else:
        revision, version, key = 2, 5, "race-approve"
    assert approval.json()["status"] == "approved"
    queued = (await client.get(view)).json()
    assert queued["publication"] == "queued" and not queued["ready"]
    assert (
        await client.delete(f"{path}?expected_version={version + 1}")
    ).status_code == 409
    assert queued["turns"] == thread["turns"]
    assert [t["ticket_id"] for t in queued["tickets"]] == ["T1", "T2"]
    job = approval.json()["job_id"]
    assert (await client.get(path + "/jobs/" + job)).json()["state"] == "queued"
    async with db.connect() as conn:
        assert list(
            await conn.scalars(text("SELECT role FROM provider_usage ORDER BY id"))
        ) == ["manager", "architect"]
    current = path + f"/plans/{revision}"
    assert (await post(current + "/approve", key, version)).json() == approval.json()
    tickets[0]["description"] = "Changed"
    client.headers["Idempotency-Key"] = "after"
    edit["expected_version"] = version + 1
    assert (await client.put(current, json=edit)).json()["status"] == "draft"
    assert (await client.get(current)).json()["tickets"][0][
        "description"
    ] == "Add numbers"
    assert (await post(current + "/approve", key, version)).json() == approval.json()
    async with db.connect() as conn:
        assert (
            await conn.execute(text("SELECT revision,state FROM publication_jobs"))
        ).tuples().all() == [(revision, "paused")]
        assert (
            await conn.scalar(text("SELECT count(*) FROM approvals WHERE approved"))
            == 1
        )


@pytest.mark.docker
def test_workflow(disposable_url: URL) -> None:
    asyncio.run(workflow_scenario(disposable_url))


class ScriptGitHub:
    def __init__(self, pull: Pull):
        self.pull = pull

    async def inspect(self, run: Run) -> Pull:
        return self.pull


def require(run: Run | None, state: str) -> Run:
    assert run and run.state == state
    return run


async def evidence(db: AsyncEngine, r: Run, outcome: str = "passed") -> None:
    async with db.begin() as c:
        await c.execute(
            text("""INSERT INTO checks(attempt_id,candidate_sha,check_id,image_digest,exit_code,
            output_digest,outcome,timed_out,output)
            SELECT id,candidate_sha,'python.syntax',:image,:exit,:digest,:outcome,false,''
            FROM attempts WHERE run_id=:id AND attempt=:attempt"""),
            {
                "image": PROFILES["python.syntax"].image.split("@")[1],
                "exit": int(outcome != "passed"),
                "digest": "0" * 64,
                "outcome": outcome,
                "id": r.id,
                "attempt": r.corrections + 1,
            },
        )


async def workflow_scenario(url: URL) -> None:
    db = engine(url)
    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
                INSERT INTO projects(repository_id,target_branch,role_policy)
                    VALUES(17,'develop','{"checks":["python.syntax"]}');
                INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,1,'approved');
                INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
                INSERT INTO publication_jobs(project_id,revision) VALUES(1,1);
                INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id)
                    VALUES (1,1,'B',1,'second','[]',2),(1,1,'A',2,'first','[]',1),(1,1,'C',3,'third','[]',3);
                INSERT INTO dependencies VALUES(1,1,'B','A')
            """)
            )
        store = Execution(db)
        base, head, other = "a" * 40, "b" * 40, "c" * 40
        assert await store.claim(1, base) is None
        async with db.begin() as c:
            await c.execute(text("UPDATE publication_jobs SET state='done'"))
        assert await store.claim(1, base) is None
        async with db.begin() as c:
            await c.execute(
                text("UPDATE tickets SET board_item_id=ticket_id WHERE project_id=1")
            )
        claims = await asyncio.gather(store.claim(1, base), store.claim(1, base))
        assert claims.count(None) == 1
        run = require(claims[0] or claims[1], "developing")
        assert run.ticket == "A"
        gh = ScriptGitHub(Pull(17, 42, "develop", base, head, "open", green=True))
        assert await reconcile(store, gh, run) is None
        for reason in ("cancelled", "uncertain", "infrastructure"):
            paused = require(await store.pause(run, reason), "paused")
            assert await store.claim(1, base) is None
            assert await store.freeze(run, head) is None
            run = require(await store.owner_resume(paused), "developing")
        r = require(await store.freeze(run, head), "verifying")
        assert await store.verify(r, head, "accept") is None
        await evidence(db, r, "infrastructure")
        paused = require(await store.verify(r, head), "paused")
        assert paused.corrections == 0
        r = require(await store.owner_resume(paused), "verifying")
        await evidence(db, r)
        assert await store.verify(r, head) is None
        assert await store.verify(r, other, "accept") is None
        assert await store.claim(1, base) is None
        pending = require(await store.verify(r, head, "accept"), "pr_pending")
        waiting = require(await reconcile(store, gh, pending), "awaiting_merge")
        assert await reconcile(store, gh, waiting) is None
        assert await store.approve(waiting, other) is None
        approved = require(await store.approve(waiting, head), "awaiting_merge")
        confirming = require(await reconcile(store, gh, approved), "confirming")
        gh.pull = replace(gh.pull, head=other)
        drift = require(await reconcile(store, gh, confirming), "blocked")
        assert drift.approval is None
        r = require(await store.owner_rebase(drift, base), "verifying")
        await evidence(db, r)
        pending = require(await store.verify(r, head, "accept"), "pr_pending")
        gh.pull = replace(gh.pull, head=head)
        waiting = require(await reconcile(store, gh, pending), "awaiting_merge")
        approved = require(await store.approve(waiting, head), "awaiting_merge")
        gh.pull = replace(gh.pull, base=other)
        drift = require(await reconcile(store, gh, approved), "blocked")
        assert drift.approval is None
        assert await store.claim(1, base) is None
        r = require(await store.owner_rebase(drift, other), "verifying")
        assert await store.verify(r, head, "accept") is None
        await evidence(db, r)
        pending = require(await store.verify(r, head, "accept"), "pr_pending")
        waiting = require(await reconcile(store, gh, pending), "awaiting_merge")
        async with db.begin() as c:
            await c.execute(
                text("UPDATE projects SET merge_mode='automatic' WHERE id=1")
            )
        assert await reconcile(store, gh, waiting) is None
        gh.pull = replace(gh.pull, enforced=True)
        assert await reconcile(store, gh, waiting) is None
        gh.pull = replace(gh.pull, current=True, green=False)
        assert await reconcile(store, gh, waiting) is None
        gh.pull = replace(gh.pull, green=True)
        confirming = require(await reconcile(store, gh, waiting), "confirming")
        assert await reconcile(store, gh, confirming) is None
        assert await store.claim(1, other) is None
        gh.pull = replace(gh.pull, state="merged", number=99)
        assert await reconcile(store, gh, confirming) is None
        gh.pull = replace(gh.pull, number=42)
        require(await reconcile(store, gh, confirming), "merged")
        assert await reconcile(store, gh, confirming) is None
        run = require(await store.claim(1, other), "developing")
        assert run.ticket == "B"
        r = require(await store.freeze(run, head), "verifying")
        await evidence(db, r, "failed")
        results = await asyncio.gather(store.verify(r, head), store.verify(r, head))
        assert results.count(None) == 1
        fix = require(results[0] or results[1], "developing")
        assert fix.corrections == 1 and fix.head is None
        retry = require(await store.freeze(fix, base), "verifying")
        await evidence(db, retry)
        # A run blocked by the old one-correction policy requires owner opt-in.
        from task_manager.adapters.postgres.monitor import Decision, act

        async with db.begin() as c:
            await c.execute(
                text("""UPDATE ticket_runs SET state='blocked',reason='correction_exhausted',
            workflow_version=workflow_version+1 WHERE id=:id"""),
                vars(retry),
            )
        legacy = require(await store.get(retry.id), "blocked")
        decision = Decision(
            action="resolve", expected_version=legacy.version, head=legacy.head
        )
        for _ in range(2):
            await act(db, legacy.project, legacy.id, "upgrade", decision)
        second = require(await store.get(retry.id), "developing")
        assert second.corrections == 2
        retry = require(await store.freeze(second, head), "verifying")
        await evidence(db, retry, "failed")
        third = require(await store.verify(retry, head), "developing")
        assert third.corrections == 3
        retry = require(await store.freeze(third, base), "verifying")
        await evidence(db, retry)
        escalation = require(await store.verify(retry, base, "reject"), "escalating")
        from task_manager.worker.candidate import escalate

        await escalate(db, escalation)
        blocked = require(await store.get(escalation.id), "blocked")
        assert blocked.reason == "review_unavailable"
        await db.dispose()
        store = Execution(db)
        assert await store.get(blocked.id) == blocked
        assert await store.owner_resume(blocked) is None
        assert await store.claim(1, other) is None
        assert await store.verify(retry, base, "accept") is None
        async with db.begin() as c:
            await c.execute(
                text("""INSERT INTO jobs(run_id,state,lease_owner,lease_until)
                VALUES(:id,'running','late',now()+interval '1 minute')"""),
                {"id": blocked.id},
            )
        queue = PostgresQueue(db, 10)

        assert await queue.pause(
            Claim(1, blocked.id, 1, "late", 0, "unconfigured", None), "late"
        )
        assert await store.get(blocked.id) == blocked
    finally:
        await db.dispose()


@pytest.mark.docker
def test_event_replay(disposable_url: URL) -> None:
    asyncio.run(stream_scenario(disposable_url))


async def stream_scenario(url: URL) -> None:
    db = engine(url)
    owner = secrets.token_urlsafe()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(db, owner, port),
                log_level="error",
                access_log=False,
                lifespan="off",
            )
        )
        server_task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    await asyncio.sleep(0.01)
                async with db.begin() as c:
                    await c.run_sync(migrate, "head")
                    await c.execute(
                        text("""
                    INSERT INTO projects(repository_id,target_branch) VALUES (10,'develop'),(11,'other');
                    INSERT INTO plan_revisions(project_id,revision,status) VALUES (1,1,'approved');
                    INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
                    INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
                        VALUES (1,1,'A',1,'private-marker','[]');
                    INSERT INTO ticket_runs(project_id,revision,ticket_id,state) VALUES(1,1,'A','developing');
                    INSERT INTO jobs(run_id,kind) VALUES(1,'proof')
                    """)
                    )
                async with httpx.AsyncClient(
                    base_url=origin + "/api/v1/", trust_env=False
                ) as client:
                    await replay_scenario(db, client, origin, owner)
        finally:
            server.should_exit = True
            await server_task
            await db.dispose()


async def replay_scenario(
    db: AsyncEngine, client: httpx.AsyncClient, origin: str, owner: str
) -> None:
    path = "projects/1/events"
    assert (await client.get(path)).status_code == 401
    headers = {"Origin": origin, "Authorization": "Bearer " + owner}
    assert (await client.post("session", headers=headers)).status_code == 200
    assert (
        await client.get(path, headers={"Origin": "http://evil.test"})
    ).status_code == 403
    assert (await client.get(path, headers={"Last-Event-ID": "-1"})).status_code == 422
    assert (await client.get("projects/3/events")).status_code == 404
    assert (await client.get("projects/2/jobs/worker-1")).status_code == 404
    ids: list[int] = []
    data: list[str] = []

    async def consume(count: int) -> None:
        async with client.stream(
            "GET", path, headers={"Last-Event-ID": str(ids[-1] if ids else 0)}
        ) as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            async for line in response.aiter_lines():
                assert owner not in line and "private-marker" not in line
                if line.startswith("id: "):
                    ids.append(int(line[4:]))
                if line.startswith("data: "):
                    data.append(line[6:])
                    if len(data) == count:
                        return
            pytest.fail("stream ended early")

    queue = PostgresQueue(db, 30)
    claim = await queue.claim()
    assert claim
    await consume(3)
    assert json.loads(data[-1])["state"] == "running"
    operation = await queue.dispatch(claim)
    assert operation and await queue.finish(claim, operation)
    async with db.begin() as c:
        await c.execute(
            text("""
        INSERT INTO provider_usage(project_id,role,model,elapsed_ms) VALUES(2,'manager','private-marker',88);
        INSERT INTO provider_usage(project_id,revision,run_id,role,model,request_id,input_tokens,output_tokens,cost_usd,elapsed_ms,retries)
            VALUES(1,1,1,'qa','private-marker','private-marker',111,22,0.001,53,2);
        UPDATE ticket_runs SET state='blocked',reason='correction_exhausted' WHERE id=1;
        INSERT INTO events(project_id,kind,payload) VALUES(1,'job','{"reason":"private-marker","output":"private-marker"}')
        """)
        )
    await consume(7)
    async with db.connect() as c:
        assert ids == list(
            await c.scalars(
                text("SELECT sequence FROM events WHERE project_id=1 ORDER BY sequence")
            )
        )
    assert json.loads(data[3])["state"] == "done"
    assert json.loads(data[4]) == {
        "role": "qa",
        "revision": 1,
        "run_id": 1,
        "input_tokens": 111,
        "output_tokens": 22,
        "cost_usd": "0.001",
        "elapsed_ms": 53,
        "retries": 2,
    }
    assert json.loads(data[5])["reason"] == "correction_exhausted"
    jobs = await client.get("projects/1/jobs")
    assert "private-marker" not in jobs.text
    assert {j["job_id"]: j["state"] for j in jobs.json()} == {
        "run-1": "blocked",
        "worker-1": "done",
    }
    async with client.stream(
        "GET", path, headers={"Last-Event-ID": str(ids[-1])}
    ) as live:
        lines = live.aiter_lines()
        assert await anext(lines) == ": keep-alive"
        async with db.begin() as c:
            await c.execute(
                text("""INSERT INTO provider_usage(project_id,role,model,elapsed_ms)
                VALUES(1,'developer','private-marker',9)""")
            )
        async for line in lines:
            if line.startswith("data: "):
                assert json.loads(line[6:])["cost_usd"] is None
                break
        else:
            pytest.fail("live event missing")
        assert (await client.post("session", headers=headers)).status_code == 200
        async with db.begin() as c:
            await c.execute(text("UPDATE ticket_runs SET state='paused' WHERE id=1"))
        assert not any([line.startswith("data: ") async for line in lines])


@pytest.mark.docker
@pytest.mark.parametrize("cut", ["before_issue", "before_card", "lost"])
def test_publish(disposable_url: URL, cut: str) -> None:
    asyncio.run(publication_scenario(disposable_url, cut))


async def publication_scenario(url: URL, cut: str) -> None:
    db = engine(url)
    issues: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    operations: set[str] = set()
    hidden = True
    report = Report(
        17,
        "Repo",
        "Branch",
        "a" * 40,
        "PVT_demo",
        "Status",
        {"Todo": "todo", "Done": "done"},
        "personal",
        (),
    )

    async def github(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        query, variables = body["query"], body["variables"]
        if query.startswith("query"):
            kind = "issues" if variables["id"] == "Repo" else "items"
            rows = issues if kind == "issues" else items
            first = variables["after"] is None
            if not first:
                assert variables["after"] == "next"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "node": {
                            kind: {
                                "nodes": [] if first or hidden else rows,
                                "pageInfo": {
                                    "hasNextPage": first,
                                    "endCursor": "next" if first else None,
                                },
                            }
                        }
                    }
                },
            )
        payload = variables["input"]
        op = payload["clientMutationId"]
        async with db.connect() as c:
            assert (
                await c.scalar(
                    text(
                        "SELECT state FROM external_operations WHERE operation_id=:op"
                    ),
                    {"op": op},
                )
                == "pending"
            )
        assert op not in operations
        operations.add(op)
        if (cut == "before_issue" and query.startswith("mutation Issue")) or (
            cut == "before_card" and query.startswith("mutation Card")
        ):
            raise asyncio.CancelledError
        if query.startswith("mutation Issue"):
            assert payload["repositoryId"] == "Repo"
            n = len(issues) + 1
            issues.append(
                {
                    "id": f"I_{n}",
                    "number": n,
                    "fullDatabaseId": str(100 + n),
                    "body": payload["body"],
                }
            )
            if n == 1:
                raise httpx.ReadTimeout("Lost issue response")
            result = {"createIssue": {"clientMutationId": op, "issue": issues[-1]}}
        else:
            assert (
                query.startswith("mutation Card") and payload["projectId"] == "PVT_demo"
            )
            items.append(
                {
                    "id": f"Card_{len(items) + 1}",
                    "content": {"id": payload["contentId"]},
                    "fieldValues": {
                        "nodes": [{"field": {"id": "Status"}, "optionId": "done"}],
                        "pageInfo": {"hasNextPage": False},
                    },
                }
            )
            if len(items) == 1:
                raise httpx.ReadTimeout("Lost item response")
            result = {
                "addProjectV2ItemById": {"clientMutationId": op, "item": items[-1]}
            }
        return httpx.Response(200, json={"data": result})

    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
                INSERT INTO projects(repository_id,target_branch,board_id,role_policy)
                    VALUES(17,'develop','PVT_demo','{"checks":["python.syntax"]}');
                INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,1,'approved');
                INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
                    VALUES(1,1,'B',2,'document','["examples"]'),(1,1,'A',1,'add','["sum"]');
                INSERT INTO dependencies VALUES(1,1,'B','A');
                INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
                INSERT INTO publication_jobs(project_id,revision) VALUES(1,1)
            """)
            )
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer synthetic-marker"},
            transport=httpx.MockTransport(github),
        ) as client:
            api = Publication(client, report)
            work = Execution(db)
            if cut != "lost":
                if cut == "before_card":
                    assert not await publish(db, 1, 1, api)
                    hidden = False
                with pytest.raises(asyncio.CancelledError):
                    await publish(db, 1, 1, api)
                await db.dispose()
                count = len(operations)
                assert not await publish(db, 1, 1, api, observe_only=True)
                assert not await publish(db, 1, 1, api)
                assert len(operations) == count and not items
                return
            assert not await publish(db, 1, 1, api)
            assert len(issues) == 1 and not items
            assert not await publish(db, 1, 1, api)
            assert len(issues) == 1
            from task_manager.worker.recovery import resume_publication

            with pytest.raises(PermissionError):
                await resume_publication(db, 1, 1)
            hidden = False
            assert not await publish(db, 1, 1, api, observe_only=True)
            assert len(issues) == 1 and not items
            issues[0]["body"] += "\nHuman edit"
            assert not await publish(db, 1, 1, api)
            assert len(items) == 1
            assert await work.claim(1, "a" * 40) is None
            async with db.connect() as c:
                assert (
                    await c.scalar(text("SELECT state FROM publication_jobs"))
                    == "paused"
                )
            partial = await workspace(db, 1)
            assert not partial["complete"]
            assert not partial["ready"] and partial["publication"] == "paused"
            assert (
                partial["tickets"][0]["issue_number"] == 1
                and not partial["tickets"][0]["published"]
            )
            assert not await publish(db, 1, 1, api, observe_only=True)
            assert len(items) == len(issues) == 1
            await resume_publication(db, 1, 1)
            with pytest.raises(PermissionError):
                await resume_publication(db, 1, 1)
            issues[0]["body"] = "Human replaced the body"
            await db.dispose()
            assert await publish(db, 1, 1, api)
            assert await publish(db, 1, 1, api)
            assert len(operations) == 4 and len(issues) == len(items) == 2
            complete = await workspace(db, 1)
            assert complete["ready"] and complete["publication"] == "done"
            from task_manager.adapters.postgres.monitor import start_plan

            async with db.begin() as c:
                await c.execute(
                    text("""INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit,stopped)
                VALUES (1,8,48,900,'awaiting_start')""")
                )
                await c.execute(
                    text(
                        """UPDATE projects SET github='{}',spending_cents=10 WHERE id=1"""
                    )
                )
            from task_manager.adapters.postgres.planning import choose_interface
            from task_manager.adapters.postgres.projects import (
                Conflict as StartConflict,
            )

            async with db.begin() as c:
                await c.execute(
                    text(
                        """UPDATE projects SET role_policy=jsonb_build_object('calculator_options',jsonb_build_array('browser','desktop')) WHERE id=1"""
                    )
                )
            question = await workspace(db, 1)
            assert question["needs_interface"]
            with pytest.raises(StartConflict):
                await start_plan(db, 1, 1)
            await choose_interface(db, 1, question["version"], "browser")
            assert not (await workspace(db, 1))["needs_interface"]
            with pytest.raises(StartConflict):
                await choose_interface(db, 1, question["version"], "desktop")
            with pytest.raises(StartConflict):
                await start_plan(db, 1, 2)
            with pytest.raises(StartConflict):
                await start_plan(db, 1, 1)
            preview = await workspace(db, 1)
            assert not preview["ready"] and len(preview["updates"]) == 2
            assert "index.html" in preview["updates"][0].description
            async with db.begin() as c:
                await c.execute(
                    text(
                        "UPDATE worker_limits SET stopped='awaiting_start' WHERE project_id=1"
                    )
                )
            await start_plan(db, 1, 1)
            with pytest.raises(StartConflict):
                await start_plan(db, 1, 1)
            async with db.begin() as c:
                await c.execute(text("DELETE FROM worker_limits WHERE project_id=1"))
                await c.execute(
                    text(
                        "UPDATE projects SET github=NULL,role_policy=jsonb_build_object('checks',jsonb_build_array('python.syntax')) WHERE id=1"
                    )
                )
            assert all(t["published"] for t in complete["tickets"])
            assert issues[0]["body"] == "Human replaced the body"
            assert "ai-task-manager:ticket:" in issues[1]["body"]
            assert (
                "- [ ] examples" in issues[1]["body"]
                and "Dependencies\n\nA" in issues[1]["body"]
            )
            async with db.begin() as c:
                rows = (
                    (
                        await c.execute(
                            text(
                                "SELECT ticket_id,issue_id,board_item_id,board_status FROM tickets ORDER BY position"
                            )
                        )
                    )
                    .tuples()
                    .all()
                )
                assert rows == [
                    ("A", 101, "Card_1", "Done"),
                    ("B", 102, "Card_2", "Done"),
                ]
                assert (
                    await c.scalar(
                        text(
                            "SELECT count(*) FROM external_operations WHERE state='confirmed'"
                        )
                    )
                    == 4
                )
                assert await c.scalar(text("SELECT count(*) FROM ticket_runs")) == 0
            # Even a Done card still needs a confirmed merge before its dependent runs.
            first = require(await work.claim(1, "a" * 40), "developing")
            assert first.ticket == "A"
            async with db.begin() as c:
                await c.execute(
                    text("UPDATE ticket_runs SET released_at=now(),state='cancelled'")
                )
                await c.execute(text("UPDATE plan_revisions SET status='superseded'"))
            assert not await publish(db, 1, 1, api)
            assert await work.claim(1, "a" * 40) is None
            from decimal import Decimal

            from task_manager.adapters.postgres.discussion import discuss
            from task_manager.application.context import Usage
            from task_manager.application.planning import Generation, Message

            async with db.begin() as c:
                await c.execute(
                    text("""
                    UPDATE projects SET spending_cents=9,models='{"architect":"mock/architect"}';
                    INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,2,'approved');
                    INSERT INTO approvals(project_id,revision,approved) VALUES(1,2,true);
                    INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
                      VALUES(1,2,'A',1,'Calculator interface','["Visible buttons"]');
                    INSERT INTO publication_jobs(project_id,revision) VALUES(1,2)
                """)
                )
            assert await publish(db, 1, 2, api)
            updated = await workspace(db, 1)
            assert updated["tickets"][0]["issue_number"] == 3 and len(items) == 3
            calls = []

            async def answer(project: int, payload: str) -> tuple[str, Usage]:
                calls.append(project)
                assert "Calculator interface" in payload
                return "Try a keypad", Usage(
                    "manager", "test", 1, 2, Decimal(".001"), 1, 0, None
                )

            async def rejected(project: int, payload: str) -> tuple[str, Usage]:
                raise httpx.ReadTimeout("private-marker")

            for _ in range(2):
                with pytest.raises(PermissionError, match="provider_timeout"):
                    await discuss(
                        db,
                        1,
                        "failed-turn",
                        Message(message="Try", expected_version=updated["version"]),
                        rejected,
                    )
            for _ in range(2):
                await discuss(
                    db,
                    1,
                    "conversation",
                    Message(
                        message="Improve this", expected_version=updated["version"]
                    ),
                    answer,
                )
            after = await workspace(db, 1)
            assert calls == [1] and after["ready"] and after["revision"] == 2
            assert (
                after["tickets"] == updated["tickets"]
                and after["turns"][-1]["manager"] == "Try a keypad"
            )

            async def generate(project: int, payload: str) -> tuple[str, Usage]:
                assert "Try a keypad" in payload
                assert json.loads(payload)["planning_model"] == "mock/architect"
                calls.append(project)
                return (
                    json.dumps(
                        {
                            "architecture": {
                                "summary": "Browser keypad",
                                "work": {
                                    "T1": {
                                        "path": "index.html",
                                        "operation": "create",
                                        "check": "calculator.ui",
                                        "instructions": "Add keys",
                                    }
                                },
                            },
                            "tickets": [
                                {
                                    "ticket_id": "T1",
                                    "description": "Add keypad",
                                    "acceptance_criteria": ["Keys enter digits"],
                                    "dependencies": [],
                                }
                            ],
                        }
                    ),
                    Usage(
                        "architect", "mock/architect", 1, 1, Decimal(".001"), 1, 0, None
                    ),
                )

            for _ in range(2):
                await discuss(
                    db,
                    1,
                    "generate",
                    Generation(
                        expected_version=after["version"], revise_requirements=True
                    ),
                    generate,
                )
            generated = await workspace(db, 1)
            assert calls == [1, 1]
            assert generated["status"] == "draft" and generated["revision"] == 3
            assert generated["turns"] == after["turns"]
            assert generated["tickets"][0]["acceptance_criteria"] == [
                "Keys enter digits"
            ]
            # A synchronized issue can have a marker from before its scope changed.
            from task_manager.adapters.postgres.limits import summary

            async with db.begin() as c:
                await c.execute(
                    text("""
                    UPDATE ticket_runs SET state='merged' WHERE revision=1;
                    UPDATE plan_revisions SET status='superseded';
                    INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,4,'approved');
                    INSERT INTO approvals(project_id,revision,approved) VALUES(1,4,true);
                    INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
                      VALUES(1,4,'A',1,'add','["sum"]'),(1,4,'B',2,'document','["examples"]');
                    INSERT INTO dependencies VALUES(1,4,'B','A');
                    INSERT INTO publication_jobs(project_id,revision) VALUES(1,4)
                """)
                )
            issues[0]["body"] = "Updated after sync"
            assert await publish(db, 1, 4, api)
            assert len(issues) == len(items) == 3
            assert not await summary(db, 1)
            dependent = require(await work.claim(1, "b" * 40), "developing")
            assert dependent.ticket == "B" and dependent.revision == 4
            async with db.begin() as c:
                await c.execute(
                    text(
                        "UPDATE ticket_runs SET state='merged',released_at=now() WHERE revision=4"
                    )
                )
            assert await summary(db, 1)
            assert await work.claim(1, "c" * 40) is None
            async with db.begin() as c:
                await c.execute(
                    text("""UPDATE tickets SET acceptance_criteria='["new requirement"]'
                    WHERE revision=4 AND ticket_id='A'""")
                )
            assert require(await work.claim(1, "d" * 40), "developing").ticket == "A"
    finally:
        await db.dispose()


def commit_file(path: Path, name: str, content: str) -> str:
    (path / name).parent.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(content)
    files.git(path, "add", "--", name)
    files.git(
        path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "fixture",
    )
    return files.git(path, "rev-parse", "HEAD").decode().strip()


def test_forbidden_diff(tmp_path: Path) -> None:
    files.git(tmp_path, "init", "--template=")
    base = commit_file(tmp_path, "a.py", "a=1")
    name = ".github/workflows/test.yml"
    head = commit_file(tmp_path, name, "forbidden")
    with pytest.raises(Drift):
        validate_tree(
            tmp_path,
            Review(1, "main", base, "feature/a", head, 1, ""),
            frozenset({name}),
        )


@pytest.mark.docker
@pytest.mark.parametrize(
    "cut", ["normal", "before_push", "after_push", "before_pr", "after_pr"]
)
def test_pull_submission(
    disposable_url: URL, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    asyncio.run(pull_scenario(disposable_url, tmp_path, monkeypatch, cut))


async def pull_scenario(
    url: URL, root: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    db = engine(url)
    store = Execution(db)
    path = root / ("1" * 32)
    path.mkdir()
    branch = f"feature/run-1-{path.name}"
    files.git(path, "init", "--template=")
    files.git(path, "symbolic-ref", "HEAD", "refs/heads/" + branch)
    base = commit_file(path, "a.py", "a=1")
    head = commit_file(path, "a.py", "a=2")
    remote = root / "bare"
    remote.mkdir()
    files.git(remote, "init", "--bare", "--template=")
    original = subprocess.run
    pushes = 0

    def git_double(
        args: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        nonlocal pushes
        if "push" in args and str(remote) not in args:
            if cut == "before_push":
                raise asyncio.CancelledError
            pushes += 1
            assert args[-2:] == [
                "https://github.com/octo/test.git",
                f"{head}:refs/heads/{branch}",
            ]
            assert not any("force" in arg for arg in args)
            assert kwargs["cwd"] != path
            assert "synthetic-marker" not in str(args)
            probe = original(
                ["git", "config", "--get-urlmatch", "http.extraHeader", args[-2]],
                env=kwargs["env"],
                cwd=kwargs["cwd"],
                capture_output=True,
                check=True,
            )
            assert probe.stdout.startswith(b"Authorization: Basic ")
            files.git(kwargs["cwd"], "push", str(remote), args[-1])
            if cut == "after_push":
                raise asyncio.CancelledError
            raise subprocess.TimeoutExpired(args, 60)
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", git_double)
    pulls: list[dict[str, Any]] = []
    target = base

    async def github(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if msg["query"].startswith("mutation"):
            payload = msg["variables"]["input"]
            assert "Closes #23" in payload["body"] and "QA accepted" in payload["body"]
            assert "python.syntax passed" in payload["body"] and head in payload["body"]
            async with db.connect() as c:
                assert (
                    await c.scalar(
                        text(
                            "SELECT state FROM external_operations WHERE operation_id=:id"
                        ),
                        {"id": payload["clientMutationId"]},
                    )
                    == "pending"
                )
            if cut == "before_pr":
                raise asyncio.CancelledError
            pulls.append(
                {
                    "id": "PR_1",
                    "number": 7,
                    "state": "OPEN",
                    "body": payload["body"],
                    "baseRefName": "develop",
                    "headRefName": branch,
                    "baseRefOid": base,
                    "headRefOid": head,
                    "headRepository": {"id": "R_test"},
                }
            )
            if cut == "after_pr":
                raise asyncio.CancelledError
            raise httpx.ReadTimeout("Lost PR response")
        tip = (
            files.git(remote, "branch", "--list", branch, "--format=%(objectname)")
            .decode()
            .strip()
        )
        return httpx.Response(
            200,
            json={
                "data": {
                    "node": {
                        "id": "R_test",
                        "nameWithOwner": "octo/test",
                        "base": {"target": {"oid": target}},
                        "head": {"target": {"oid": tip}} if tip else None,
                        "pullRequests": {"nodes": pulls},
                    }
                }
            },
        )

    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
                INSERT INTO projects(repository_id,target_branch,role_policy)
                    VALUES(17,'develop','{"checks":["python.syntax"],"files":["a.py"]}');
                INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,1,'approved');
                INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id,issue_number,board_item_id)
                    VALUES(1,1,'A',1,'add','["sum"]',101,23,'card');
                INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
                INSERT INTO publication_jobs(project_id,revision,state) VALUES(1,1,'done')
            """)
            )
        run = require(await store.claim(1, base), "developing")
        async with db.begin() as c:
            await c.execute(
                text("""UPDATE ticket_runs SET checkout_path=:path,feature_branch=:branch,
                context_snapshot='{"files":{"a.py":"a=1"}}' WHERE id=1"""),
                {"path": str(path), "branch": branch},
            )
        verifying = require(await store.freeze(run, head), "verifying")
        await evidence(db, verifying)
        require(await store.verify(verifying, head, "accept"), "pr_pending")
        report = Report(
            17, "R_test", "branch", base, "board", "status", {}, "personal", ()
        )
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer synthetic-marker"},
            transport=httpx.MockTransport(github),
        ) as client:
            api = GitHubPulls(
                client,
                Target("octo", "test", "develop", 1),
                report,
                SecretStr("synthetic-marker"),
            )
            target = "b" * 40
            assert await submit(db, 1, root, api) is None and pushes == 0
            paused = require(await store.get(1), "paused")
            target = base
            require(await store.owner_resume(paused), "pr_pending")
            if cut != "normal":
                with pytest.raises(asyncio.CancelledError):
                    await submit(db, 1, root, api)
                await db.dispose()
                prior = (pushes, len(pulls))
                result = await submit(db, 1, root, api, observe_only=True)
                if cut == "after_pr":
                    assert result == 7
                    require(await store.get(1), "awaiting_merge")
                else:
                    assert result is None
                    require(await store.get(1), "paused")
                await submit(db, 1, root, api, observe_only=True)
                assert (pushes, len(pulls)) == prior
                return
            assert await submit(db, 1, root, api) == 7
            await db.dispose()
            assert await submit(db, 1, root, api) == 7
            assert len(pulls) == pushes == 1
            async with db.connect() as c:
                assert (
                    await c.scalar(
                        text(
                            "SELECT count(*) FROM external_operations WHERE state='confirmed'"
                        )
                    )
                    == 2
                )
            pulls[0]["state"] = "CLOSED"
            assert await submit(db, 1, root, api) is None
            paused = require(await store.get(1), "paused")
            assert paused.pr == 7
            require(await store.owner_resume(paused), "awaiting_merge")
            from task_manager.adapters.postgres.monitor import snapshot

            assert sum((await snapshot(db, 1))["run"]["diff"].values()) == 1
            pulls[0]["state"] = "OPEN"
            files.git(path, "branch", "-m", "feature/not-owned")
            assert await submit(db, 1, root, api) is None
            paused = require(await store.get(1), "paused")
            files.git(path, "branch", "-m", branch)
            require(await store.owner_resume(paused), "awaiting_merge")
            await evidence(db, verifying, "failed")
            assert await submit(db, 1, root, api) is None
            require(await store.get(1), "paused")
            assert len(pulls) == pushes == 1
    finally:
        await db.dispose()


@pytest.mark.docker
def test_merge(disposable_url: URL) -> None:
    asyncio.run(merge_scenario(disposable_url))


async def merge_scenario(url: URL) -> None:
    db = engine(url)
    store = Execution(db)
    base, head, sha = "a" * 40, "b" * 40, "c" * 40
    protection: dict[str, Any] = {}
    writes: list[int] = []
    pr: dict[str, Any] = {}
    lost = False

    async def github(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            assert request.url.path == "/repos/octo/test/pulls/7/merge"
            assert json.loads(request.content) == {"sha": head, "merge_method": "merge"}
            async with db.connect() as c:
                assert (
                    await c.scalar(
                        text("""SELECT count(*) FROM external_operations WHERE
                    project_id=:p AND operation_key LIKE 'merge:%' AND state='pending'"""),
                        {"p": pr["repository"]["databaseId"]},
                    )
                    == 1
                )
            writes.append(pr["repository"]["databaseId"])
            if lost:
                pr["state"] = "MERGED"
                pr["repository"]["ref"]["target"]["oid"] = (
                    "d" * 40 if writes[-1] in (6, 8) else sha
                )
                if writes[-1] == 7:
                    pr["baseRefName"] = "main"
                raise httpx.ReadTimeout("Lost merge response")
            return httpx.Response(200, json={"merged": True})
        if request.method == "GET":
            if "/compare/" in request.url.path:
                assert (
                    request.url.path == f"/repos/octo/test/compare/{sha}..." + "d" * 40
                )
                return httpx.Response(
                    200,
                    json={
                        "status": "ahead" if writes[-1] == 6 else "diverged",
                        "merge_base_commit": {"sha": sha},
                    },
                )
            assert request.url.path == "/repos/octo/test/branches/develop/protection"
            return (
                httpx.Response(200, json=protection)
                if protection
                else httpx.Response(404)
            )
        assert (
            request.url.path == "/graphql"
            and json.loads(request.content)["variables"]["id"] == "PR_7"
        )
        project = pr["repository"]["databaseId"]
        if (
            project in (6, 11)
            and pr["state"] == "MERGED"
            and project not in stale_reads
        ):
            stale_reads.append(project)
            if project == 11:
                # The ref advanced before the PR state propagated to GraphQL.
                return httpx.Response(
                    200, json={"data": {"node": dict(pr, state="OPEN")}}
                )
            # The PR state propagated before the target ref.
            repo = dict(pr["repository"], ref={"target": {"oid": base}})
            return httpx.Response(
                200, json={"data": {"node": dict(pr, repository=repo)}}
            )
        return httpx.Response(200, json={"data": {"node": pr}})

    stale_reads: list[int] = []

    async def seed(project: int) -> Run:
        branch = f"feature/run-{project}-" + "1" * 32
        async with db.begin() as c:
            for sql in [
                """INSERT INTO projects(repository_id,target_branch,role_policy)
                    VALUES(:p,'develop','{"checks":["python.syntax"],"files":["a.py"]}')""",
                "INSERT INTO plan_revisions(project_id,revision,status) VALUES(:p,1,'approved')",
                """INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id,issue_number,board_item_id)
                    VALUES(:p,1,'A',1,'add','["sum"]',101,23,'card')""",
                "INSERT INTO approvals(project_id,revision,approved) VALUES(:p,1,true)",
                "INSERT INTO publication_jobs(project_id,revision,state) VALUES(:p,1,'done')",
                """INSERT INTO external_operations(operation_id,project_id,operation_key,state,result)
                    VALUES(:branch,:p,:key,'confirmed',CAST(:result AS jsonb))""",
            ]:
                await c.execute(
                    text(sql),
                    {
                        "p": project,
                        "branch": branch,
                        "key": f"pr:{project}:{head}",
                        "result": json.dumps(
                            {"number": 7, "node": "PR_7", "head": head}
                        ),
                    },
                )
        r = require(await store.claim(project, base), "developing")
        async with db.begin() as c:
            await c.execute(
                text("""UPDATE ticket_runs SET checkout_path=:path,feature_branch=:branch,
                context_snapshot='{"files":{"a.py":"a=1"}}',pr_number=7 WHERE id=:id"""),
                {
                    "path": f"/fixture/{project}/" + "1" * 32,
                    "branch": branch,
                    "id": r.id,
                },
            )
        r = require(await store.get(r.id), "developing")
        r = require(await store.freeze(r, head), "verifying")
        await evidence(db, r, "failed")
        r = require(await store.verify(r, head), "developing")
        r = require(await store.freeze(r, head), "verifying")
        await evidence(db, r)
        require(await store.verify(r, head, "accept"), "pr_pending")
        async with db.begin() as c:
            await c.execute(
                text("UPDATE ticket_runs SET state='awaiting_merge' WHERE id=:id"),
                {"id": r.id},
            )
        pr.update(
            id="PR_7",
            number=7,
            state="OPEN",
            isDraft=False,
            mergeStateStatus="CLEAN",
            headRefName=branch,
            headRefOid=head,
            baseRefName="develop",
            headRepository={"id": "R1"},
            repository={
                "id": "R1",
                "databaseId": project,
                "nameWithOwner": "octo/test",
                "ref": {"target": {"oid": base}},
            },
            commits={
                "nodes": [
                    {"commit": {"oid": head, "statusCheckRollup": {"state": "SUCCESS"}}}
                ]
            },
            mergeCommit={
                "oid": sha,
                "parents": {"nodes": [{"oid": base}, {"oid": head}]},
            },
        )
        return require(await store.get(r.id), "awaiting_merge")

    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer synthetic-marker"},
            transport=httpx.MockTransport(github),
        ) as client:
            api = GitHubMerge(client, "octo", "test")
            r = await seed(1)
            assert await merge(db, 1, api) == r
            assert await merge(db, 1, api, base) == r
            assert not writes
            pending = require(await merge(db, 1, api, head), "confirming")
            assert pending.approval == head and writes == [1]
            await db.dispose()
            assert await merge(db, 1, api) == pending
            assert await store.claim(1, base) is None
            pr["state"] = "CLOSED"
            require(await merge(db, 1, api), "paused")
            r = await seed(2)
            async with db.begin() as c:
                await c.execute(
                    text("UPDATE projects SET merge_mode='automatic' WHERE id=2")
                )
            assert await merge(db, 2, api) == r
            protection.update(
                required_status_checks={"strict": False, "contexts": ["quality"]},
                enforce_admins={"enabled": True},
            )
            assert await merge(db, 2, api) == r
            protection["required_status_checks"]["strict"] = True
            pr["mergeStateStatus"] = "BEHIND"
            assert await merge(db, 2, api) == r
            pr["mergeStateStatus"] = "CLEAN"
            checks = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
            checks["state"] = "FAILURE"
            assert await merge(db, 2, api) == r
            assert writes == [1]
            checks["state"] = "SUCCESS"
            lost = True
            await asyncio.gather(merge(db, 2, api), merge(db, 2, api))
            require(await merge(db, 2, api), "merged")
            assert writes == [1, 2]
            async with db.connect() as c:
                assert (
                    await c.scalar(
                        text(
                            "SELECT count(*) FROM ticket_runs WHERE released_at IS NOT NULL"
                        )
                    )
                    == 1
                )
                assert (
                    await c.scalar(
                        text(
                            """SELECT count(*) FROM events WHERE payload->>'state'='merged'"""
                        )
                    )
                    == 1
                )
            for i in (3, 4):
                r = await seed(i)
                require(await store.approve(r, head), "awaiting_merge")
                if i == 3:
                    pr["headRefOid"] = sha
                else:
                    pr["repository"]["ref"]["target"]["oid"] = sha
                blocked = require(await merge(db, i, api), "blocked")
                assert blocked.approval is None
                refreshed = require(
                    await store.owner_rebase(blocked, base), "verifying"
                )
                assert (
                    refreshed.corrections == 1
                    and await store.verify(refreshed, head, "accept") is None
                )
            await seed(5)
            pr["repository"]["ref"]["target"]["oid"] = sha
            pr["state"] = "MERGED"
            require(await merge(db, 5, api), "paused")
            await seed(6)
            await merge(db, 6, api, head)
            assert writes == [1, 2, 6]
            require(await store.get(6), "merged")
            for project in (7, 8):
                await seed(project)
                require(await merge(db, project, api, head), "blocked")
                assert await store.claim(project, base) is None
            from task_manager.adapters.postgres.monitor import (
                Decision,
                Monitor,
                act,
                snapshot,
            )
            from task_manager.adapters.postgres.projects import Conflict

            stale = await seed(9)
            view = Monitor.model_validate(await snapshot(db, 9))
            assert view.run and not view.run.expired and view.run.head == head
            assert view.run.ticket == "A" and view.run.checks and view.timeline
            pause = Decision(action="pause", expected_version=stale.version, head=head)
            with pytest.raises(Conflict):
                await act(db, 8, 9, "foreign", pause)
            receipt = await act(db, 9, 9, "pause", pause)
            assert receipt == await act(db, 9, 9, "pause", pause)
            with pytest.raises(Conflict):
                await act(db, 9, 9, "late", pause)
            paused = require(await store.get(9), "paused")
            await act(
                db,
                9,
                9,
                "resolve",
                Decision(action="resolve", expected_version=paused.version, head=head),
            )
            stale = require(await store.get(9), "awaiting_merge")
            with pytest.raises(Conflict):
                await act(
                    db,
                    9,
                    9,
                    "changed",
                    Decision(action="merge", expected_version=stale.version, head=base),
                )
            await evidence(db, stale, "failed")
            assert (await snapshot(db, 9))["run"]["expired"]
            require(await merge(db, 9, api, head), "blocked")
            assert writes == [1, 2, 6, 7, 8]
            with pytest.MonkeyPatch.context() as patch:
                patch.setenv("TASK_MANAGER_GITHUB_USER_TOKEN", "fixture")
                patch.setattr(
                    "task_manager.adapters.postgres.monitor.GitHubMerge", lambda *_: api
                )
                for project in (10, 11):
                    r = await seed(project)
                    async with db.begin() as c:
                        await c.execute(
                            text(
                                """UPDATE projects SET github='{"owner":"octo","owner_type":"user","repository":"test","project_number": 3}' WHERE id=:p"""
                            ),
                            {"p": project},
                        )
                    if project == 10:
                        pr["headRefOid"] = sha
                    decision = Decision(
                        action="merge", head=head, expected_version=r.version
                    )
                    key = f"accept-{project}"
                    assert await act(db, project, r.id, key, decision) == await act(
                        db, project, r.id, key, decision
                    )
                    require(
                        await store.get(r.id), "blocked" if project == 10 else "merged"
                    )
                from task_manager.adapters.postgres.merge import reserve

                pending_run = await seed(12)
                approved = require(
                    await store.approve(pending_run, head), "awaiting_merge"
                )
                reserved = require(
                    await reserve(db, approved, "PR_7", pr["headRefName"], False),
                    "confirming",
                )
                await db.dispose()
                assert await merge(db, 12, api) == reserved
                assert await store.claim(12, base) is None
                assert stale_reads == [6, 11]
                pr["repository"]["ref"]["target"]["oid"] = sha
                require(await merge(db, 12, api), "blocked")
                assert writes == [1, 2, 6, 7, 8, 11]
                blocked = require(await store.get(10), "blocked")
                await act(
                    db,
                    10,
                    10,
                    "restore",
                    Decision(
                        action="reverify", expected_version=blocked.version, head=head
                    ),
                )
                refreshed = require(await store.get(10), "verifying")
                assert refreshed.corrections == 1 and not refreshed.approval
                assert await store.verify(refreshed, head, "accept") is None
    finally:
        await db.dispose()


@pytest.mark.docker
def test_autorun(
    disposable_url: URL, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(autorun_scenario(disposable_url, tmp_path, monkeypatch))


async def autorun_scenario(url: URL, root: Path, patch: pytest.MonkeyPatch) -> None:
    from decimal import Decimal

    from task_manager.adapters.github.merge import Snapshot
    from task_manager.adapters.github.pulls import Remote
    from task_manager.adapters.postgres.limits import reconcile_charge, summary
    from task_manager.application.context import Context, Usage
    from task_manager.application.contracts import Contract
    from task_manager.settings import Settings
    from task_manager.worker import autorun, candidate
    from task_manager.worker.roles import Assessment, Edit

    db = engine(url)
    settings = Settings(worker_poll_seconds=0.03, worker_concurrency=2)
    repo = root / "source"
    repo.mkdir()
    files.git(repo, "init")
    files.git(repo, "symbolic-ref", "HEAD", "refs/heads/develop")
    (repo / "a.py").write_text("a=0\n")
    files.git(repo, "add", "a.py")
    files.git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-m",
        "base",
    )
    base = files.git(repo, "rev-parse", "HEAD").decode().strip()
    calls: list[tuple[str, str]] = []
    merges: list[str] = []
    remotes: dict[str, Remote] = {}
    active = peak = 0

    async def preflight(t: Target, k: SecretStr) -> Report:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.04)
        active -= 1
        return Report(
            int(t.repository),
            "repo",
            "ref",
            merges[-1] if merges and t.repository == "2" else base,
            "board",
            "status",
            {},
            "personal",
            (),
        )

    def clone(path: Path, url: str, token: SecretStr, r: Run, branch: str) -> None:
        files.clone(repo, path, r.base, branch)

    retries: list[str] = []

    async def model(ctx: Context) -> tuple[Usage, Contract]:
        data = json.loads(ctx.payload)
        if ctx.role == "architect":
            from task_manager.worker.roles import Direction

            assert len(data["attempts"]) == 4 and data["latest_qa"] == "reviewed"
            calls.append((data["ticket"]["description"], ctx.role))
            return Usage(
                ctx.role, "script", 1, 1, Decimal(".001"), 1, 0, None
            ), Direction(decision="repair", guidance="Use a different approach")
        name = json.loads(data["ticket"])["description"]
        calls.append((name, ctx.role))
        if (
            name == "8A"
            and ctx.role == "developer"
            and calls.count((name, ctx.role)) == 5
        ):
            assert "Use a different approach" in data["workspace"]["feedback"]
        if name == "5A":
            retries.append(ctx.instructions)
        if (
            ctx.role == "qa"
            and name in ("1A", "2A")
            and calls.count((name, ctx.role)) == 1
        ):
            from task_manager.worker.roles import InvalidReview

            return Usage(
                "qa",
                "script",
                10,
                50,
                Decimal(".05" if name == "1A" else ".001"),
                1,
                0,
                "gen-script-" + name,
                "length",
                48,
            ), InvalidReview(reason="qa_length")
        if name == "3A":
            raise asyncio.CancelledError
        output: Contract
        if ctx.role == "developer":
            output = Edit(
                path="a.py",
                replacement="a="
                + str(
                    calls.count((name, ctx.role)) if name == "8A" else len(merges) + 1
                )
                + "\n",
            )
        else:
            output = Assessment(
                candidate=data["workspace"]["candidate"],
                verdict="reject" if name in ("1A", "8A") else "accept",
                findings="reviewed",
            )
        if name == "5A" and len(retries) == 1:
            output = Edit(path="a.py", replacement=data["workspace"]["files"]["a.py"])
        return Usage(
            ctx.role,
            "script",
            1,
            1,
            None
            if name == "7A"
            else Decimal({"6A": ".01", "4A": ".10", "1A": ".05"}.get(name, ".001")),
            1,
            0,
            None,
        ), output

    class Pulls:
        async def inspect(self, r: Review, op: str | None) -> Remote:
            return remotes.get(r.branch, Remote(None))

        async def push(self, path: Path, r: Review, allowed: frozenset[str]) -> None:
            assert r.branch not in remotes
            files.git(repo, "fetch", str(path), r.head)
            remotes[r.branch] = Remote(r.head)

        async def create(self, r: Review, op: str) -> None:
            assert not remotes[r.branch].number
            remotes[r.branch] = Remote(r.head, 7, "PR_7")

    class Merge:
        async def protected(self, r: Run) -> bool:
            return True

        async def inspect(self, r: Run, node: str, branch: str) -> Snapshot:
            return (
                Snapshot("merged", True, r.head)
                if r.head in merges
                else Snapshot("open", True)
            )

        async def request(self, r: Run) -> None:
            assert r.head and r.head not in merges
            files.git(repo, "merge", "--ff-only", r.head)
            merges.append(r.head)

    patch.setenv("TASK_MANAGER_GITHUB_USER_TOKEN", "fixture")
    patch.setenv("OPENROUTER_API_KEY", "fixture")
    patch.setattr(autorun, "preflight", preflight)
    patch.setattr(autorun, "GitHubPulls", lambda *_: Pulls())
    patch.setattr(autorun, "GitHubMerge", lambda *_: Merge())
    patch.setattr(candidate, "checkout", clone)
    patch.setattr(candidate, "generate", model)

    async def until(sql: str) -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(autorun.serve(db, root / "runs", settings, stop))
        try:
            for _ in range(400):
                async with db.connect() as c:
                    if await c.scalar(text(sql)):
                        return
                if task.done():
                    await task
                await asyncio.sleep(0.05)
            async with db.connect() as c:
                raise AssertionError(
                    (
                        calls,
                        (
                            await c.execute(
                                text("SELECT project_id,state,reason FROM ticket_runs")
                            )
                        ).all(),
                    )
                )
        finally:
            stop.set()
            await task

    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
              INSERT INTO projects(repository_id,target_branch,board_id,models,role_policy,merge_mode,github,spending_cents)
              SELECT i,'develop','board','{"developer":"script","qa":"script"}'::jsonb,
              '{"developer":["read","patch"],"qa":["read","check","diff"],"remote_models":["script"],"files":["a.py"],"checks":["python.syntax"]}'::jsonb,
              'automatic',jsonb_build_object('owner','octo','repository',i::text,'owner_type','user','project_number',3),10 FROM generate_series(1,8) i;
              INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit)
                SELECT id,CASE WHEN id=1 THEN 2 ELSE 10 END,40,120 FROM projects;
              UPDATE projects SET models=models||'{"architect":"script"}'::jsonb,
                  role_policy=(role_policy-'remote_models')||'{"remote_roles":["developer","qa","architect"]}'::jsonb WHERE id=8;
              UPDATE worker_limits SET request_limit=12,tool_limit=80 WHERE project_id=8;
              UPDATE worker_limits SET tool_limit=1 WHERE project_id=4;
              UPDATE worker_limits SET elapsed=seconds_limit,stopped='budget' WHERE project_id=5;
              UPDATE worker_limits SET request_limit=1,tool_limit=1,elapsed=seconds_limit WHERE project_id=2;
              UPDATE projects SET spending_cents=1 WHERE id=6;
              INSERT INTO plan_revisions(project_id,revision,status) SELECT id,1,'approved' FROM projects;
              INSERT INTO approvals(project_id,revision,approved) SELECT id,1,true FROM projects;
              INSERT INTO publication_jobs(project_id,revision,state) SELECT id,1,'done' FROM projects;
              INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id,issue_number,board_item_id)
              SELECT id,1,'A',1,id||'A','["edit"]'::jsonb,101,1,'card' FROM projects;
              INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id,issue_number,board_item_id)
              VALUES(2,1,'B',2,'2B','["again"]',102,2,'other');
              INSERT INTO dependencies VALUES(2,1,'B','A')
            """)
            )
        # Simulate termination after the request reservation commits, before settlement.
        await autorun.turn(db, 3, root / "runs", settings)
        with pytest.raises(asyncio.CancelledError):
            await autorun.turn(db, 3, root / "runs", settings)
        await until("SELECT count(*)=6 FROM worker_limits WHERE stopped IS NOT NULL")
        await until("SELECT state='blocked' FROM ticket_runs WHERE project_id=8")
        await until("SELECT count(*)=1 FROM worker_summaries")
        await summary(db, 2)
        from task_manager.adapters.postgres.monitor import snapshot as worker_snapshot

        done = await worker_snapshot(db, 2)
        assert done["run"] is None
        assert (await workspace(db, 2))["complete"]
        report = done["completion"]
        assert report["totals"]["calls"] == sum(r["calls"] for r in report["roles"]) > 0
        assert report["totals"]["known_cost"] == done["known"]
        assert [t["ticket_id"] for t in done["completion"]["tickets"]] == ["A", "B"]
        assert peak == 2 and len(merges) == 2 and len(remotes) == 2
        assert calls.count(("3A", "developer")) == 1 and len(calls) == 22
        assert calls.count(("1A", "qa")) == 1 and calls.count(("2A", "qa")) == 2
        async with db.connect() as c:
            assert await c.scalar(
                text(
                    "select count(*)=2 from role_invocations where role='qa' and finish_reason='length' and reasoning_tokens=48"
                )
            )
        assert (
            calls.count(("8A", "architect")) == 1
            and calls.count(("8A", "developer")) == 5
        )
        async with db.connect() as c:
            assert (
                await c.scalar(
                    text(
                        "SELECT jsonb_array_length(turns) FROM manager_threads WHERE project_id=2"
                    )
                )
                == 1
            )
            assert (
                await c.scalar(
                    text(
                        "SELECT base_sha FROM ticket_runs WHERE project_id=2 AND ticket_id='B'"
                    )
                )
                == merges[0]
            )
            assert await c.scalar(
                text(
                    "SELECT requests=2 AND elapsed>0 AND tools>=5 AND stopped='budget' FROM worker_limits WHERE project_id=1"
                )
            )
            assert await c.scalar(
                text(
                    "SELECT reason='budget' AND state='paused' FROM ticket_runs WHERE project_id=1"
                )
            )
            unknown = await c.scalar(
                text(
                    "SELECT worker_invocation FROM provider_usage WHERE project_id=7 AND cost_usd IS NULL"
                )
            )
            assert await c.scalar(
                text(
                    "SELECT corrections=4 AND reason='correction_exhausted' AND escalation->>'decision'='repair' FROM ticket_runs WHERE project_id=8"
                )
            )
            pending = await c.scalar(
                text("SELECT pending FROM worker_limits WHERE project_id=3")
            )
            assert await c.scalar(
                text(
                    "SELECT count(*)=3 FROM worker_limits WHERE project_id IN (4,5,6) AND stopped='budget'"
                )
            )
            assert await c.scalar(
                text(
                    "SELECT tools>=1 AND requests=1 FROM worker_limits WHERE project_id=4"
                )
            )
            assert await c.scalar(
                text("SELECT requests=0 FROM worker_limits WHERE project_id=5")
            )
            assert await c.scalar(
                text("SELECT sum(cost_usd)=0.01 FROM provider_usage WHERE project_id=6")
            )
        from task_manager.adapters.postgres.monitor import Decision, act
        from task_manager.adapters.postgres.projects import Conflict
        from task_manager.worker.recovery import archive

        async with db.connect() as c:
            ids = dict(
                (
                    await c.execute(
                        text(
                            "SELECT project_id,id FROM ticket_runs WHERE ticket_id='A'"
                        )
                    )
                )
                .tuples()
                .all()
            )
            path = Path(
                await c.scalar(
                    text("SELECT checkout_path FROM ticket_runs WHERE id=:r"),
                    {"r": ids[2]},
                )
            )
        for project, state in [(3, "paused"), (8, "blocked")]:
            current = require(await Execution(db).get(ids[project]), state)
            with pytest.raises(Conflict):
                await act(
                    db,
                    project,
                    current.id,
                    "unsafe",
                    Decision(
                        action="resolve",
                        expected_version=current.version,
                        head=current.head,
                    ),
                )
            decision = Decision(
                action="hold", expected_version=current.version, head=current.head
            )
            for _ in range(2):
                await act(db, project, current.id, f"keep-{project}", decision)
            assert (
                require(await Execution(db).get(current.id), state).version
                == current.version + 1
            )
            with pytest.raises(PermissionError):
                await archive(db, root / "runs", current.id)
        original = (path / "a.py").read_bytes()
        (path / "a.py").write_text("local edits")
        with pytest.raises(files.Conflict):
            await archive(db, root / "runs", ids[2])
        (path / "a.py").write_bytes(original)
        marker = path / ".git" / "task-manager-owner"
        saved = marker.read_text()
        marker.write_text("foreign")
        with pytest.raises(files.Conflict):
            await archive(db, root / "runs", ids[2])
        marker.write_text(saved)
        await archive(db, root / "runs", ids[2])
        assert (
            not path.exists()
            and (root / "archive" / path.name / "checkout" / "a.py").read_bytes()
            == original
        )
        assert unknown and pending
        await reconcile_charge(db, unknown, Decimal(0))
        with pytest.raises(ValueError):
            await reconcile_charge(db, pending, Decimal(".002"), scope=(2, ids[3]))
        await reconcile_charge(db, pending, Decimal(".002"), scope=(3, ids[3]))
        with pytest.raises(ValueError):
            await reconcile_charge(db, pending, Decimal(".002"))
        assert await autorun.ready(db) == []
        from task_manager.adapters.postgres.worker_settings import Resume, change, read

        async def resume(project: int) -> Resume:
            async with db.connect() as conn:
                current = await read(conn, project)
            assert current
            return Resume(version=current.version)

        assert "spending threshold" in (await worker_snapshot(db, 5))["idle_reason"]
        for blocked in (2, 3, 4, 6):
            with pytest.raises(Conflict):
                await change(db, blocked, await resume(blocked))
        async with db.begin() as conn:
            assert await conn.scalar(
                text(
                    "SELECT requests>request_limit AND tools>tool_limit AND elapsed>seconds_limit FROM worker_limits WHERE project_id=2"
                )
            )
            await conn.execute(text("UPDATE projects SET spending_cents=20 WHERE id=4"))
        for project in (4, 5):
            command = await resume(project)
            assert not (await change(db, project, command)).budget_stop
            with pytest.raises(Conflict):
                await change(db, project, command)
        assert set(await autorun.ready(db)) == {4, 5}
        await autorun.turn(db, 5, root / "runs", settings)
        await autorun.turn(db, 5, root / "runs", settings)
        async with db.connect() as c:
            run5 = await c.scalar(text("SELECT id FROM ticket_runs WHERE project_id=5"))
        paused5 = require(await Execution(db).get(run5), "paused")
        assert paused5.reason == "no_changes" and 5 not in await autorun.ready(db)
        assert len(retries) == 1 and "Previous unchanged" not in retries[0]
        await act(
            db,
            5,
            run5,
            "retry-unchanged",
            Decision(action="resolve", expected_version=paused5.version, head=None),
        )
        await autorun.turn(db, 5, root / "runs", settings)
        assert (
            len(retries) == 2
            and "Previous unchanged responses on this attempt: 1" in retries[1]
        )
        assert require(await Execution(db).get(run5), "verifying").corrections == 0
        async with db.begin() as c:
            await c.execute(
                text(
                    "UPDATE worker_limits SET elapsed=3661.1,started=clock_timestamp()-interval '10 seconds' WHERE project_id=5"
                )
            )
        monitor = await worker_snapshot(db, 5)
        assert monitor["executing"] and monitor["execution_seconds"] >= 3671
        async with db.begin() as c:
            await c.execute(
                text("UPDATE worker_limits SET started=NULL WHERE project_id=5")
            )
        monitor = await worker_snapshot(db, 5)
        assert not monitor["executing"] and monitor["execution_seconds"] == 3661
    finally:
        await db.dispose()


@pytest.mark.docker
def test_restore_timeline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for url, container in isolated_database(monkeypatch):
        asyncio.run(restore_timeline(url, container, tmp_path))


async def restore_timeline(url: URL, container: str, root: Path) -> None:
    from task_manager.adapters.postgres.monitor import Decision, act, snapshot
    from task_manager.worker.recovery import expired_jobs

    db = engine(url)
    tool = LocalTool(root)
    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
              INSERT INTO projects(repository_id,target_branch) VALUES (10,'develop');
              INSERT INTO plan_revisions(project_id,revision,status) VALUES (1,1,'approved');
              INSERT INTO approvals(project_id,revision,approved) VALUES (1,1,true);
              INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria)
                  VALUES (1,1,'A',1,'test','[]');
              INSERT INTO ticket_runs(project_id,revision,ticket_id,state,base_sha,target_branch)
                  VALUES (1,1,'A','developing',repeat('a',40),'develop');
              INSERT INTO attempts(run_id,attempt) VALUES(1,1);
              INSERT INTO jobs(run_id,kind) VALUES(1,'proof'),(1,'proof')
            """)
            )
        queue = PostgresQueue(db, 30)
        for written in (True, False):
            claim = await queue.claim()
            assert claim
            op = await queue.dispatch(claim)
            assert op
            if written:
                await tool.write(op)
            await expired_jobs(db, tool)
            assert await queue.renew(claim)
            async with db.begin() as c:
                await c.execute(
                    text("UPDATE jobs SET lease_until=now() WHERE state='running'")
                )
            await expired_jobs(db, tool)
            assert not await queue.finish(claim, op)
        r = require(await Execution(db).get(1), "paused")
        await act(db, 1, 1, "hold", Decision(action="hold", expected_version=r.version))
        before = await snapshot(db, 1)
        assert before["timeline"] and before["run"]["history"][0]["decision"] == "hold"
        assert before["run"]["recovery_hold"]
        dump = await asyncio.to_thread(
            subprocess.check_output,
            [
                "docker",
                "exec",
                container,
                "pg_dump",
                "-U",
                "postgres",
                "-Fc",
                "isolated_test",
            ],
            timeout=30,
        )
        docker("exec", container, "createdb", "-U", "postgres", "restored")
        await asyncio.to_thread(
            subprocess.run,
            [
                "docker",
                "exec",
                "-i",
                container,
                "pg_restore",
                "-U",
                "postgres",
                "--exit-on-error",
                "-d",
                "restored",
            ],
            input=dump,
            check=True,
            timeout=30,
        )
        restored = engine(url.set(database="restored"))
        try:
            await expired_jobs(restored, tool)
            assert await snapshot(restored, 1) == before
            async with restored.connect() as c:
                assert list(
                    await c.scalars(text("SELECT state FROM jobs ORDER BY id"))
                ) == ["done", "paused"]
                assert list(
                    await c.scalars(
                        text(
                            "SELECT state FROM external_operations ORDER BY operation_key"
                        )
                    )
                ) == ["confirmed", "pending"]
        finally:
            await restored.dispose()
    finally:
        await db.dispose()


@pytest.mark.docker
@pytest.mark.parametrize(
    "target,check_id",
    [
        ("server.js", "calculator.api"),
        ("src/services/sum.js", "node.syntax"),
        ("app/package.json", "node.manifest"),
        ("package.json", "web.install"),
    ],
)
def test_architect_handoff(
    disposable_url: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    check_id: str,
) -> None:
    asyncio.run(
        architect_handoff(disposable_url, tmp_path, monkeypatch, target, check_id)
    )


async def architect_handoff(
    url: URL, root: Path, patch: pytest.MonkeyPatch, target: str, check_id: str
) -> None:
    from decimal import Decimal

    from task_manager.adapters.agents.planning import OfflinePlanning
    from task_manager.adapters.postgres.discussion import discuss
    from task_manager.adapters.postgres.monitor import snapshot, start_plan
    from task_manager.adapters.postgres.planning import command as plan_command
    from task_manager.application.context import Usage
    from task_manager.application.planning import Generation, Version

    manifest = check_id in ("node.manifest", "web.install")
    db = engine(url)
    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
              INSERT INTO projects(repository_id,target_branch,board_id,models,role_policy,github,spending_cents)
                VALUES(17,'develop','board','{"architect":"mock/architect","developer":"mock/dev","qa":"mock/qa"}',
                '{"remote_models":["mock/dev","mock/qa"],"files":["index.html"],"checks":["calculator.ui"],"developer":["read","patch"],"qa":["read","diff","check"]}',
                '{"owner":"octo","repository":"test","owner_type":"user","project_number": 1}',10);
              INSERT INTO manager_threads VALUES(1,'["[\\"UI and API\\",\\"Add a service\\"]"]');
              INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit) VALUES(1,10,20,180);
              INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,1,'approved');
              INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
              INSERT INTO publication_jobs(project_id,revision,state) VALUES(1,1,'done');
              INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id,issue_number,board_item_id,issue_node_id)
              VALUES(1,1,'T1',1,'UI','["visible"]',1,1,'card','I_1'),(1,1,'T2',2,'API','["sum"]',2,2,'other','I_2');
              INSERT INTO ticket_runs(project_id,revision,ticket_id,state,base_sha,target_branch,reason,released_at)
              VALUES(1,1,'T1','merged',repeat('a',40),'develop',null,now()),(1,1,'T2','paused',repeat('b',40),'develop','no_changes',null);
              INSERT INTO attempts(run_id,attempt) VALUES(1,1),(2,1);
            """)
            )
        answer: dict[str, Any] = {"question": "Use Node?"}

        async def generate(project: int, payload: str) -> tuple[str, Usage]:
            ctx = json.loads(payload)
            assert ctx["planning_model"] == "mock/architect" and ctx["completed"] == [
                "T1"
            ]
            return json.dumps(answer), Usage(
                "architect", "mock/architect", 1, 2, Decimal(".001"), 1, 0, None
            )

        view = await workspace(db, 1)
        await discuss(
            db, 1, "question", Version(expected_version=view["version"]), generate
        )
        view = await workspace(db, 1)
        assert view["revision"] == 1 and "Use Node?" in view["turns"][-1]["manager"]
        assert require(await Execution(db).get(2), "paused")
        answer = {"tickets": []}
        request_invalid = Version(expected_version=view["version"])
        for _ in range(2):
            await discuss(db, 1, "invalid", request_invalid, generate)
        view = await workspace(db, 1)
        assert view["revision"] == 1 and view["status"] == "approved"
        assert "Planning review" in view["turns"][-1]["manager"]
        assert "architecture" in view["turns"][-1]["manager"]
        assert len(view["turns"]) == 3
        assert require(await Execution(db).get(2), "paused")
        answer = {
            "architecture": {
                "summary": "Node",
                "work": {
                    "T2": {
                        "operation": "create",
                        "path": target,
                        "instructions": "POST /api/sum",
                        "check": check_id,
                    }
                },
            },
        }
        if manifest:
            answer["architecture"]["work"]["T2"]["packages"] = ["react@19.3.1"]
        answer["tickets"] = [
            {
                "ticket_id": "T2",
                "description": "Replace the approved API",
                "dependencies": ["T1", "T1"],
                "acceptance_criteria": ["subtract"],
            }
        ]
        await discuss(
            db,
            1,
            "changed business",
            Generation(expected_version=view["version"]),
            generate,
        )
        view = await workspace(db, 1)
        assert (
            view["revision"] == 1
            and "acceptance criteria for T2" in view["turns"][-1]["manager"]
        )
        assert require(await Execution(db).get(2), "paused")
        from task_manager.application.planning import Message

        async def manager(project: int, payload: str) -> tuple[str, Usage]:
            assert (
                "acceptance criteria for T2"
                in json.loads(payload)["history"][-1]["manager"]
            )
            return "We will keep addition.", Usage(
                "manager", "mock/manager", 1, 1, Decimal(".001"), 1, 0, None
            )

        await discuss(
            db,
            1,
            "clarify",
            Message(message="Keep the sum", expected_version=view["version"]),
            manager,
        )
        view = await workspace(db, 1)
        assert (
            view["revision"] == 1
            and view["turns"][-1]["manager"] == "We will keep addition."
        )
        answer["tickets"] = [{"description": "ignore model rewrite"}]
        answer["architecture"]["work"]["T1"] = {"ignored": True}
        for _ in range(2):
            await discuss(
                db,
                1,
                "design",
                Generation(expected_version=view["version"], keep_tickets=True),
                generate,
            )
        view = await workspace(db, 1)
        del answer["architecture"]["work"]["T1"]
        assert view["tickets"][1]["description"] == "API"
        assert (
            view["architecture"] == answer["architecture"] and view["status"] == "draft"
        )
        assert view["tickets"][0]["description"] == "UI"
        assert require(await Execution(db).get(2), "cancelled")
        async with db.connect() as c:
            assert (
                await c.scalar(
                    text("select count(*) from provider_usage where role='architect'")
                )
                == 4
            )
            assert await c.scalar(
                text("select role_policy->'files' from projects")
            ) == ["index.html"]
        await plan_command(
            db,
            OfflinePlanning(),
            1,
            "approve",
            "approve",
            2,
            Version(expected_version=view["version"]),
        )
        async with db.begin() as c:
            assert await c.scalar(
                text("select role_policy->'create' from projects")
            ) == [target]
            await c.execute(
                text("""
                UPDATE publication_jobs SET state='done' WHERE revision=2;
                UPDATE tickets SET issue_id=position,issue_number=position,board_item_id='item'||position WHERE revision=2
            """)
            )
        assert (await snapshot(db, 1))["start_revision"] == 2
        await start_plan(db, 1, 2)
        from test_architecture import SERVER

        from task_manager.application.context import Context
        from task_manager.application.contracts import Contract
        from task_manager.worker import candidate
        from task_manager.worker.roles import Assessment
        from task_manager.worker.roles import Edit as Replacement

        source = root / "source"
        source.mkdir()
        files.git(source, "init")
        base = commit_file(source, "index.html", "<html></html>")
        r = require(await Execution(db).claim(1, base), "developing")
        assert r.ticket == "T2"
        async with db.connect() as c:
            assert await c.scalar(
                text("select required_checks from ticket_runs where id=:id"),
                {"id": r.id},
            ) == [check_id]

        def clone(
            path: Path, url: str, token: SecretStr, run: Run, branch: str
        ) -> None:
            files.clone(source, path, run.base, branch)

        async def scripted(ctx: Context) -> tuple[Usage, Contract]:
            body = json.loads(ctx.payload)
            ticket = json.loads(body["ticket"])
            assert "POST /api/sum" in ticket["decisions"]
            assert body["workspace"]["approved_design"]["path"] == target
            result: Contract
            if ctx.role == "developer":
                assert body["workspace"]["files"] == {target: ""}
                result = Replacement(
                    path=target,
                    replacement='{"dependencies":{"react":"19.3.1"}}'
                    if manifest
                    else SERVER.decode(),
                )
            else:
                result = Assessment(
                    candidate=body["workspace"]["candidate"],
                    verdict="accept",
                    findings="tested",
                )
            return Usage(ctx.role, ctx.model, 1, 1, Decimal(".001"), 1, 0, None), result

        patch.setattr(candidate, "checkout", clone)
        patch.setattr(candidate, "generate", scripted)
        async with db.begin() as c:
            await c.execute(text("UPDATE worker_limits SET started=clock_timestamp()"))
        for state in ("verifying", "pr_pending"):
            await candidate.candidate(db, r, root, "fixture", SecretStr("fake"), 10)
            r = require(await Execution(db).get(r.id), state)
        from task_manager.adapters.postgres import pulls

        async with db.begin() as c:
            item = await pulls.candidate(c, r, root)
            assert pulls.validate(item)["added"] == 1
            await c.execute(
                text(
                    """UPDATE projects SET role_policy=jsonb_set(role_policy,'{checks}','["calculator.ui"]') WHERE id=1"""
                )
            )
            with pytest.raises(Drift):
                await pulls.candidate(c, r, root)
    finally:
        await db.dispose()


@pytest.mark.docker
def test_dependency_correction(
    disposable_url: URL, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(dependency_correction(disposable_url, tmp_path, monkeypatch))


async def dependency_correction(
    url: URL, root: Path, patch: pytest.MonkeyPatch
) -> None:
    """A failed UI cannot change the API until the owner approves a redesign."""
    from decimal import Decimal

    from test_architecture import SERVER, UI

    from task_manager.adapters.agents.planning import OfflinePlanning
    from task_manager.adapters.postgres import pulls
    from task_manager.adapters.postgres.discussion import discuss
    from task_manager.adapters.postgres.monitor import snapshot, start_plan
    from task_manager.adapters.postgres.planning import command as plan_command
    from task_manager.application.context import Context, Usage
    from task_manager.application.contracts import Contract
    from task_manager.application.planning import DiscussionDenied, Generation, Version
    from task_manager.worker import candidate
    from task_manager.worker.roles import Assessment, Edit, Replacement

    broken_server = SERVER.replace(
        b"require('fs').readFileSync('index.html')", b"'API'"
    ).decode()
    broken_ui = UI.replace(b"a:field", b"number1:field").decode()
    source = root / "source"
    source.mkdir()
    files.git(source, "init")
    commit_file(source, "server.js", broken_server)
    base = commit_file(source, "index.html", "<html></html>")
    db = engine(url)
    store = Execution(db)
    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
            await c.execute(
                text("""
              INSERT INTO projects(repository_id,target_branch,board_id,models,role_policy,github,spending_cents)
                VALUES(17,'develop','board','{"architect":"mock/architect","developer":"mock/dev","qa":"mock/qa"}',
                '{"remote_models":["mock/dev","mock/qa"],"files":["index.html","server.js"],"checks":["calculator.api","calculator.integration"],"developer":["read","patch"],"qa":["read","diff","check"]}',
                '{"owner":"octo","repository":"test","owner_type":"user","project_number": 1}',10);
              INSERT INTO manager_threads VALUES(1,'["[\\"UI and API\\",\\"Integrate them\\"]"]');
              INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit,started) VALUES(1,10,50,180,now());
              INSERT INTO plan_revisions(project_id,revision,status,architecture) VALUES(1,1,'approved',
                '{"summary":"Calculator","work":{
                "T1":{"path":"server.js","operation":"create","check":"calculator.api","instructions":"Serve API"},
                "T2":{"path":"index.html","operation":"edit","check":"calculator.integration","instructions":"Use API"}}}');
              INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
              INSERT INTO publication_jobs(project_id,revision,state) VALUES(1,1,'done');
              INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria,issue_id,issue_number,board_item_id,issue_node_id)
              VALUES(1,1,'T1',1,'API','["sum"]',1,1,'card','I_1'),(1,1,'T2',2,'UI','["use API"]',2,2,'other','I_2');
              INSERT INTO dependencies VALUES(1,1,'T2','T1');
              INSERT INTO ticket_runs(project_id,revision,ticket_id,state,base_sha,target_branch,released_at)
              VALUES(1,1,'T1','merged',repeat('a',40),'develop',now());
            """)
            )

        def clone(
            path: Path, url: str, token: SecretStr, run: Run, branch: str
        ) -> None:
            files.clone(source, path, run.base, branch)

        calls = []

        async def scripted(ctx: Context) -> tuple[Usage, Contract]:
            body = json.loads(ctx.payload)["workspace"]
            calls.append(ctx.role)
            output: Contract
            if ctx.role == "qa":
                assert set(body["diff"]) == {"index.html", "server.js"}
                output = Assessment(
                    candidate=body["candidate"], verdict="accept", findings="tested"
                )
            elif len(calls) <= 2:
                assert set(body["files"]) == {"index.html"}
                assert body["read_only"] == {"server.js": broken_server}
                if len(calls) == 2:
                    assert "calculator.integration failed" in body["feedback"]
                    assert (
                        "GET /" in body["feedback"]
                        and "numeric fields a and b" in body["feedback"]
                    )
                output = Edit(path="index.html", replacement=broken_ui)
            else:
                assert body["read_only"] == {}
                assert body["files"]["server.js"] == broken_server
                assert ctx.edit_paths == ("index.html", "server.js")
                output = Edit(
                    path="index.html",
                    replacement=UI.decode(),
                    additional=[
                        Replacement(
                            path="wrong.js" if len(calls) == 3 else "server.js",
                            replacement=SERVER.decode(),
                        )
                    ],
                )
            return Usage(ctx.role, ctx.model, 1, 1, Decimal(".001"), 1, 0, None), output

        patch.setattr(candidate, "checkout", clone)
        patch.setattr(candidate, "generate", scripted)
        run = require(await store.claim(1, base), "developing")
        for state in ("verifying", "developing", "developing"):
            await candidate.candidate(db, run, root, "fixture", SecretStr("fake"), 10)
            run = require(await store.get(run.id), state)
        assert run.corrections == 2 and run.head is None
        # Simulate the prior release's unchanged pause for the redesign compatibility test.
        async with db.begin() as c:
            await c.execute(
                text("DELETE FROM attempts WHERE run_id=:id AND attempt=3"), vars(run)
            )
            await c.execute(
                text(
                    "UPDATE ticket_runs SET corrections=1,state='paused',reason='no_changes',resume_state='developing' WHERE id=:id"
                ),
                vars(run),
            )
        run = require(await store.get(run.id), "paused")
        view = (await snapshot(db, 1))["run"]
        assert view["head"] is None and not view["checks"] and view["qa"] is None
        previous = view["previous"]
        assert previous["attempt"] == 1 and len(previous["head"]) == 40
        check = previous["checks"][0]
        assert (
            check["outcome"] == "failed"
            and "numeric fields a and b" in check["detail"]
            and "GET /" in check["detail"]
        )
        async with db.begin() as c:
            await c.execute(text("UPDATE worker_limits SET started=NULL"))
            saved = await c.scalar(
                text("select context_snapshot from ticket_runs where id=:id"),
                {"id": run.id},
            )
            assert set(saved["files"]) == {"index.html"}

        extra_files: list[str] = []

        async def architect(project: int, payload: str) -> tuple[str, Usage]:
            data = json.loads(payload)
            assert data["previous_checks"] == previous["checks"]
            assert data["completed_files"] == {"T1": "server.js"}
            return json.dumps(
                {
                    "architecture": {
                        "summary": "Repair both sides",
                        "work": {
                            "T2": {
                                "path": "index.html",
                                "operation": "edit",
                                "check": "calculator.integration",
                                "instructions": "Repair both sides",
                                "edit_files": extra_files,
                            }
                        },
                    }
                }
            ), Usage("architect", "mock/architect", 1, 1, Decimal(".001"), 1, 0, None)

        version = (await workspace(db, 1))["version"]
        with pytest.raises(DiscussionDenied, match="architect_busy"):
            await discuss(
                db, 1, "ordinary", Version(expected_version=version), architect
            )
        # Other designs still go through the Architect and its scope guard.
        with patch.context() as remote:
            remote.setattr(
                "task_manager.adapters.postgres.discussion.integration_repair",
                lambda *_: None,
            )
            await discuss(
                db,
                1,
                "no new permissions",
                Generation(expected_version=version, keep_tickets=True),
                architect,
            )
        review = await workspace(db, 1)
        version = review["version"]
        assert "failed check" in review["turns"][-1]["manager"]
        assert require(await store.get(run.id), "paused")

        async def offline(project: int, payload: str) -> tuple[str, Usage]:
            pytest.fail("Local recovery must not call the provider")

        request = Generation(expected_version=version, keep_tickets=True)
        result = await discuss(db, 1, "redesign", request, offline)
        assert result == await discuss(db, 1, "redesign", request, offline)
        async with db.connect() as c:
            assert (
                await c.scalar(
                    text("SELECT count(*) FROM provider_usage WHERE role='architect'")
                )
                == 1
            )
        draft = await workspace(db, 1)
        assert draft["status"] == "draft" and draft["architecture"]["work"]["T2"][
            "edit_files"
        ] == ["server.js"]
        assert require(await store.get(run.id), "cancelled")
        assert await store.claim(1, base) is None
        async with db.connect() as c:
            assert (
                await c.scalar(
                    text(
                        "SELECT candidate_sha FROM attempts WHERE run_id=:id AND attempt=1"
                    ),
                    {"id": run.id},
                )
                == previous["head"]
            )
        await plan_command(
            db,
            OfflinePlanning(),
            1,
            "approve",
            "approve",
            2,
            Version(expected_version=draft["version"]),
        )
        async with db.begin() as c:
            assert (
                await c.scalar(text("SELECT stopped FROM worker_limits"))
                == "awaiting_start"
            )
            await c.execute(
                text("""
                UPDATE publication_jobs SET state='done' WHERE revision=2;
                UPDATE tickets SET issue_id=position,issue_number=position,board_item_id='item'||position WHERE revision=2
            """)
            )
        await start_plan(db, 1, 2)
        async with db.begin() as c:
            await c.execute(text("UPDATE worker_limits SET started=clock_timestamp()"))
        run = require(await store.claim(1, base), "developing")
        assert run.ticket == "T2" and run.revision == 2
        await candidate.candidate(db, run, root, "fixture", SecretStr("fake"), 10)
        run = require(await store.get(run.id), "paused")
        paused = (await snapshot(db, 1))["run"]
        assert paused["developer_replied"] and paused["reason"] == "developer_path"
        assert not run.head and not run.corrections
        run = require(await store.owner_resume(run), "developing")
        for state in ("verifying", "pr_pending"):
            await candidate.candidate(db, run, root, "fixture", SecretStr("fake"), 10)
            run = require(await store.get(run.id), state)
        assert calls == ["developer", "developer", "developer", "developer", "qa"]
        async with db.begin() as c:
            item = await pulls.candidate(c, run, root)
            assert pulls.validate(item)["modified"] == 2
            assert files.git(item.path, "rev-parse", "HEAD^").decode().strip() == base
            await c.execute(
                text(
                    "UPDATE projects SET role_policy=jsonb_set(role_policy,'{files}','[\"index.html\"]')"
                )
            )
            with pytest.raises(Drift):
                await pulls.candidate(c, run, root)
    finally:
        await db.dispose()


@pytest.mark.docker
def test_recheck_review_block(disposable_url: URL) -> None:
    from task_manager.adapters.postgres.monitor import Decision, act
    from task_manager.adapters.postgres.projects import Conflict

    async def scenario() -> None:
        db = engine(disposable_url)
        try:
            async with db.begin() as c:
                await c.run_sync(migrate, "head")
                await c.execute(
                    text("""
                INSERT INTO projects(repository_id,target_branch) VALUES (10,'develop');
                INSERT INTO plan_revisions(project_id,revision,status) VALUES(1,1,'approved');
                INSERT INTO approvals(project_id,revision,approved) VALUES(1,1,true);
                INSERT INTO tickets(project_id,revision,ticket_id,position,description,acceptance_criteria) VALUES(1,1,'A',1,'test','[]');
                INSERT INTO ticket_runs(project_id,revision,ticket_id,state,base_sha,target_branch,reason,corrections)
                  VALUES (1,1,'A','blocked',repeat('a',40),'develop','review_unavailable',3);
                INSERT INTO attempts(run_id,attempt,candidate_sha) VALUES(1,4,repeat('b',40));
                """)
                )
            run = require(await Execution(db).get(1), "blocked")
            request = Decision(
                action="reverify", expected_version=run.version, head=run.head
            )
            with pytest.raises(Conflict):
                await act(
                    db, 1, 1, "wrong", request.model_copy(update={"head": "f" * 40})
                )
            for _ in range(2):
                await act(db, 1, 1, "retry", request)
            verified = require(await Execution(db).get(1), "verifying")
            assert verified.corrections == 3 and verified.head == run.head
        finally:
            await db.dispose()

    asyncio.run(scenario())
