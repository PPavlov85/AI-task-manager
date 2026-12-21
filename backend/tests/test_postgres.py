import asyncio
import multiprocessing
import secrets
import signal
import subprocess
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.postgres import engine
from task_manager.adapters.postgres.queue import PostgresQueue
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.worker import leased

IMAGE = (
    "postgres@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c"
)


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


@pytest.fixture
def disposable_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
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
        yield url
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
            text("INSERT INTO plan_revisions(project_id,revision) VALUES (1,1),(2,1)")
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
            "INSERT INTO approvals(project_id,revision,approved) VALUES (1,1,true)",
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
                INSERT INTO plan_revisions(project_id,revision) VALUES (1,1);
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
