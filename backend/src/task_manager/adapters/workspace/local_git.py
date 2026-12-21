import os
import subprocess
from pathlib import Path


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
