import asyncio
import secrets
import subprocess
import time
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from task_manager.adapters.postgres import engine

IMAGE = (
    "postgres@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c"
)


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()


@pytest.mark.docker
def test_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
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
        asyncio.run(verify(url))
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
