import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Claim:
    job: int
    run: int
    project: int
    owner: str
    generation: int
    kind: str
    operation: str | None


class Queue(Protocol):
    async def claim(self) -> Claim | None: ...
    async def renew(self, claim: Claim) -> bool: ...
    async def dispatch(self, claim: Claim) -> str | None: ...
    async def finish(self, claim: Claim, operation: str) -> bool: ...
    async def pause(self, claim: Claim, reason: str) -> bool: ...


class Tool(Protocol):
    def exclusive(self, project: int) -> AbstractContextManager[None]: ...
    async def recorded(self, operation: str) -> bool: ...
    async def write(self, operation: str) -> None: ...


async def safe_read(read: Callable[[], Awaitable[bool]]) -> bool:
    for delay in (0.05, 0.1):
        try:
            return await read()
        except (ConnectionError, TimeoutError):
            await asyncio.sleep(delay)
    return await read()


async def process(queue: Queue, tool: Tool, claim: Claim) -> None:
    if claim.kind != "proof":
        await queue.pause(claim, "unsupported job")
        return
    try:
        # The local tool runs in this process. A prior owner must exit or
        # release its checkout before we can even inspect its receipt.
        with tool.exclusive(claim.project):
            operation = claim.operation
            if operation is None:
                operation = await queue.dispatch(claim)
                if operation is None:
                    return
                await tool.write(operation)
            if await safe_read(lambda: tool.recorded(operation)):
                await queue.finish(claim, operation)
            else:
                await queue.pause(claim, "unconfirmed effect")
    except OSError:
        await queue.pause(claim, "workspace busy or uncertain tool outcome")


async def leased(queue: Queue, tool: Tool, claim: Claim, lease: float) -> None:
    work = asyncio.create_task(process(queue, tool, claim))
    try:
        while not work.done():
            done, _ = await asyncio.wait([work], timeout=lease / 3)
            if not done and not await queue.renew(claim):
                return
        await work
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)


async def serve(
    queue: Queue,
    tool: Tool,
    stop: asyncio.Event,
    *,
    concurrency: int,
    poll: float,
    lease: float,
) -> None:
    async def slot() -> None:
        while not stop.is_set():
            claim = await queue.claim()
            if claim is not None:
                await leased(queue, tool, claim, lease)
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll)
            except TimeoutError:
                pass

    async with asyncio.TaskGroup() as group:
        for _ in range(concurrency):
            group.create_task(slot())
