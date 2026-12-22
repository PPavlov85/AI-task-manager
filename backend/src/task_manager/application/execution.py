"""Typed inputs to the durable workflow. Network reads precede database locks."""

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class Run:
    id: int
    project: int
    repository: int
    revision: int
    ticket: str
    state: str
    version: int
    corrections: int
    target: str
    base: str
    head: str | None
    pr: int | None
    approval: str | None
    reason: str | None
    resume: str | None


@dataclass(frozen=True)
class Pull:
    repository: int
    number: int
    target: str
    base: str
    head: str
    state: Literal["open", "closed", "merged"]
    green: bool = False
    enforced: bool = False
    current: bool = False


class GitHub(Protocol):
    async def inspect(self, run: Run) -> Pull: ...


class Workflow(Protocol):
    async def observe(self, run: Run, pull: Pull) -> Run | None: ...
    async def pause(
        self, run: Run, reason: Literal["infrastructure", "cancelled", "uncertain"]
    ) -> Run | None: ...


async def reconcile(store: Workflow, github: GitHub, run: Run) -> Run | None:
    if run.state not in ("pr_pending", "awaiting_merge", "confirming"):
        return None
    try:
        pull = await github.inspect(run)
    except (TimeoutError, ConnectionError):
        return await store.pause(run, "infrastructure")
    return await store.observe(run, pull)
