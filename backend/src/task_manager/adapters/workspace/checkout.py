import asyncio
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from task_manager.adapters.runner import registry
from task_manager.adapters.workspace import files
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.worker import Claim
from task_manager.application.workspace import Scope, Store
from task_manager.domain.checks import Evidence
from task_manager.settings import load_settings

MAX_FILES = 64


class Checkout:
    def __init__(self, store: Store, root: Path, repositories: dict[int, Path]):
        self.store = store
        self.root = root.resolve()
        self.locks = LocalTool(self.root)
        self.repositories = repositories.copy()

    @asynccontextmanager
    async def open(self, claim: Claim, invocation: int) -> AsyncIterator["Tools"]:
        with self.locks.lock(f"run-{claim.run}.lock"):
            async with self.store.scope(claim, invocation, "read", self.root) as scope:
                source = self.repositories[scope.repository].resolve(strict=True)
                if self.root.is_relative_to(source) or source.is_relative_to(self.root):
                    raise ValueError("workspace and source must be separate")
            try:
                if scope.fresh:
                    await asyncio.to_thread(
                        files.clone, source, scope.path, scope.base, scope.branch
                    )
                if (
                    scope.path.is_symlink()
                    or (scope.path / ".git").is_symlink()
                    or not (scope.path / ".git").is_dir()
                    or files.git(scope.path, "symbolic-ref", "--short", "HEAD")
                    .decode()
                    .strip()
                    != scope.branch
                ):
                    raise files.Conflict("checkout changed")
            except (files.Conflict, subprocess.SubprocessError, OSError):
                await self.store.block(claim)
                raise
            tools = Tools(self, claim, invocation, scope)
            try:
                yield tools
            finally:
                tools.closed = True


class Tools:
    def __init__(self, checkout: Checkout, claim: Claim, invocation: int, scope: Scope):
        self.checkout = checkout
        self.claim = claim
        self.invocation = invocation
        self.path = scope.path
        self.closed = False

    @asynccontextmanager
    async def _access(self, tool: str, name: str | None = None) -> AsyncIterator[Scope]:
        if self.closed:
            raise PermissionError("checkout lock released")
        async with self.checkout.store.scope(
            self.claim, self.invocation, tool, self.checkout.root
        ) as scope:
            if (
                scope.path != self.path
                or scope.fresh
                or (name is not None and name not in scope.files)
            ):
                raise PermissionError("path outside approved selection")
            yield scope

    async def read(self, name: str) -> files.Document:
        async with self._access("read", name):
            return files.read(self.path, name)

    async def patch(self, name: str, expected: str, replacement: str) -> files.Document:
        try:
            async with self._access("patch", name):
                try:
                    return files.patch(self.path, name, expected, replacement)
                except OSError as error:
                    raise files.Conflict("patch target unavailable") from error
        except files.Conflict:
            await self.checkout.store.block(self.claim)
            raise

    async def diff(self, name: str) -> str:
        async with self._access("diff", name) as scope:
            base = scope.base
        return await asyncio.to_thread(files.diff, self.path, base, name)

    async def check(self, check_id: str) -> Evidence:
        async with self._access("check") as scope:
            sha = scope.candidate_for(check_id)
        evidence = await asyncio.to_thread(
            registry.check,
            self.path,
            sha,
            scope.files,
            check_id,
            load_settings().check_timeout,
        )
        if self.closed:
            raise PermissionError("checkout lock released")
        await self.checkout.store.record(self.claim, self.invocation, scope, evidence)
        return evidence

    async def list_files(self) -> list[str]:
        async with self._access("read") as scope:
            names = scope.files
        return self._scan(names, None)

    async def search(self, query: str) -> list[str]:
        if not query or len(query) > 128:
            raise ValueError("invalid search length")
        async with self._access("search") as scope:
            names = scope.files
        return self._scan(names, query)

    def _scan(self, names: frozenset[str], query: str | None) -> list[str]:
        if len(names) > MAX_FILES:
            raise ValueError("file selection too large")
        matches = []
        for name in sorted(names):
            try:
                doc = files.read(self.path, name)
            except (OSError, ValueError):
                continue
            if query is None or query in doc.text:
                matches.append(name)
        return matches
