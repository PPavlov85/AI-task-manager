import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.worker import (
    Claim,
    Queue,
    leased,
    process,
    safe_read,
    serve,
)


def claim(n: int) -> Claim:
    return Claim(n, n, n, "worker", 1, "proof", None)


def test_read_retry_limit() -> None:
    read = AsyncMock(side_effect=[TimeoutError(), ConnectionError(), True])
    assert asyncio.run(safe_read(read))
    assert read.await_count == 3
    read = AsyncMock(side_effect=TimeoutError())
    with pytest.raises(TimeoutError):
        asyncio.run(safe_read(read))
    assert read.await_count == 3


def test_busy_workspace(tmp_path: Path) -> None:
    tool = LocalTool(tmp_path)
    queue = AsyncMock(spec=Queue)
    with tool.exclusive(1):
        asyncio.run(process(queue, tool, claim(1)))
    queue.dispatch.assert_not_awaited()
    queue.pause.assert_awaited_once()


def test_shutdown_drains_and_renews(tmp_path: Path) -> None:
    async def exercise() -> None:
        stop = asyncio.Event()
        renewed = asyncio.Event()
        queue = AsyncMock(spec=Queue)
        queue.claim.side_effect = [claim(1), claim(2), claim(3)]
        queue.dispatch.side_effect = lambda c: f"{c.job:032x}"

        async def renew(c: Claim) -> bool:
            if queue.dispatch.await_count == 2:
                stop.set()
                renewed.set()
            return True

        queue.renew.side_effect = renew

        class Slow(LocalTool):
            async def write(self, operation: str) -> None:
                await renewed.wait()
                await super().write(operation)

        async with asyncio.timeout(3):
            await serve(queue, Slow(tmp_path), stop, concurrency=2, poll=1, lease=0.15)
        assert queue.claim.await_count == 2
        assert queue.finish.await_count == 2
        assert queue.renew.await_count >= 1

    asyncio.run(exercise())


def test_lease_loss_cancels_tool(tmp_path: Path) -> None:
    queue = AsyncMock(spec=Queue)
    queue.renew.return_value = False
    queue.dispatch.return_value = "a" * 32

    class Slow(LocalTool):
        async def write(self, operation: str) -> None:
            await asyncio.sleep(10)

    asyncio.run(leased(queue, Slow(tmp_path), claim(1), 0.15))
    queue.dispatch.assert_awaited_once()
    queue.finish.assert_not_awaited()
    queue.pause.assert_not_awaited()
