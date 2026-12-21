import asyncio

from alembic import context
from sqlalchemy import Connection

from task_manager.adapters.postgres import development_engine


def migrate(connection: Connection) -> None:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def development() -> None:
    db = development_engine()
    try:
        async with db.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await db.dispose()


if "connection" in context.config.attributes:
    migrate(context.config.attributes["connection"])
else:
    asyncio.run(development())
