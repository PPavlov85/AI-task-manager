import asyncio
from pathlib import Path

from alembic import context
from sqlalchemy import URL, Connection

from task_manager.adapters.postgres import engine


def migrate(connection: Connection) -> None:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def development() -> None:
    password = (
        (Path(__file__).resolve().parents[2] / ".local/pg-password").read_text().strip()
    )
    db = engine(
        URL.create(
            "postgresql+psycopg",
            username="task_manager",
            password=password,
            host="127.0.0.1",
            port=55432,
            database="task_manager",
        )
    )
    try:
        async with db.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await db.dispose()


if "connection" in context.config.attributes:
    migrate(context.config.attributes["connection"])
else:
    asyncio.run(development())
