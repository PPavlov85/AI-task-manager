from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from task_manager.application.worker import Claim


@dataclass(frozen=True)
class Scope:
    repository: int
    path: Path
    base: str
    branch: str
    files: frozenset[str]
    fresh: bool


class Store(Protocol):
    def scope(
        self, claim: Claim, invocation: int, tool: str, root: Path
    ) -> AbstractAsyncContextManager[Scope]: ...
    async def block(self, claim: Claim) -> None: ...
