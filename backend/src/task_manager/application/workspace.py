from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from task_manager.application.worker import Claim
from task_manager.domain.checks import Evidence


@dataclass(frozen=True)
class Scope:
    repository: int
    path: Path
    base: str
    branch: str
    files: frozenset[str]
    fresh: bool
    candidate_sha: str | None
    checks: frozenset[str]

    def candidate_for(self, check_id: str) -> str:
        if check_id not in self.checks:
            raise PermissionError("check not approved")
        if not self.candidate_sha:
            raise ValueError("no frozen candidate")
        return self.candidate_sha


class Store(Protocol):
    def scope(
        self, claim: Claim, invocation: int, tool: str, root: Path
    ) -> AbstractAsyncContextManager[Scope]: ...
    async def record(
        self, claim: Claim, invocation: int, scope: Scope, evidence: Evidence
    ) -> None: ...
    async def block(self, claim: Claim) -> None: ...
