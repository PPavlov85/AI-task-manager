import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from task_manager.adapters.workspace.fixture import apply_patch, capture
from task_manager.domain.fixture import ACCEPTANCE, MODULE, TEST, Candidate


def git(cwd: Path, *args: str) -> bytes:
    # Ignore inherited repository paths, hooks and global URL rewrites.
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        stdout=subprocess.PIPE,
        env={
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
        },
    ).stdout


@dataclass(frozen=True)
class LocalWorkspace:
    checkout: Path

    def snapshot(self) -> tuple[Candidate, bytes]:
        return capture(self.checkout), git(self.checkout, "rev-parse", "HEAD").strip()

    def patch(self, expected: str, source: str) -> Candidate:
        return apply_patch(self.checkout, MODULE, expected, source)

    def commit(self, candidate: Candidate, base: bytes) -> str | None:
        checkout = self.checkout
        if (
            capture(checkout) != candidate
            or git(checkout, "rev-parse", "HEAD").strip() != base
        ):
            return None
        git(checkout, "commit", "-m", "Fix addition", "--", MODULE)
        head = git(checkout, "rev-parse", "HEAD").decode().strip()
        if (
            git(checkout, "show", f"{head}:{MODULE}") != candidate.module
            or git(checkout, "show", f"{head}:{TEST}") != ACCEPTANCE
        ):
            return None
        return head

    def merge(self, candidate: Candidate, base: bytes, head: str) -> bool:
        checkout = self.checkout
        remote = checkout.parent / "origin.git"
        if (
            git(remote, "rev-parse", "refs/heads/develop").strip() != base
            or git(checkout, "rev-parse", "HEAD").decode().strip() != head
            or capture(checkout) != candidate
        ):
            return False
        git(checkout, "push", "-q", str(remote), f"{head}:refs/heads/develop")
        return git(remote, "rev-parse", "refs/heads/develop").decode().strip() == head
