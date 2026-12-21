"""Single-host tool simulation with a durable, exclusive receipt per operation."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID


class LocalTool:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def lock(self, name: str) -> Iterator[None]:
        with (self.root / name).open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    @contextmanager
    def exclusive(self, project: int) -> Iterator[None]:
        with self.lock(f"project-{project}.lock"):
            yield

    def receipt(self, operation: str) -> Path:
        return self.root / f"{UUID(operation).hex}.receipt"

    async def recorded(self, operation: str) -> bool:
        try:
            return self.receipt(operation).read_text() == operation
        except FileNotFoundError:
            return False

    async def write(self, operation: str) -> None:
        with self.receipt(operation).open("x") as stream:
            stream.write(operation)
            stream.flush()
            os.fsync(stream.fileno())
