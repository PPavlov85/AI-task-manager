"""Local PostgreSQL connection factory. Tests must supply their own connection URL."""

from pathlib import Path

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def engine(url: URL) -> AsyncEngine:
    return create_async_engine(
        url, hide_parameters=True, connect_args={"connect_timeout": 5}
    )


def development_engine() -> AsyncEngine:
    password = (
        (Path(__file__).resolve().parents[5] / ".local/pg-password").read_text().strip()
    )
    return engine(
        URL.create(
            "postgresql+psycopg",
            username="task_manager",
            password=password,
            host="127.0.0.1",
            port=55432,
            database="task_manager",
        )
    )
