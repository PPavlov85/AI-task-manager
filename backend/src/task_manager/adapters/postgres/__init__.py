"""Local PostgreSQL connection factory. Tests must supply their own connection URL."""

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def engine(url: URL) -> AsyncEngine:
    return create_async_engine(
        url, hide_parameters=True, connect_args={"connect_timeout": 5}
    )
