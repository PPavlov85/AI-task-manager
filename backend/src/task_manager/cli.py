import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def git(cwd: Path, *args: str) -> None:
    # Ignore inherited repository paths, hooks and global URL rewrites.
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        stdout=subprocess.DEVNULL,
        env={
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
        },
    )


def create_fixture(destination: Path | None = None) -> Path:
    if destination is not None:
        if destination.is_symlink():
            raise ValueError("destination cannot be a symbolic link")
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(destination.iterdir()):
            raise ValueError("destination must be empty")

    run = Path(tempfile.mkdtemp(prefix="task-manager-", dir=destination))
    checkout = run / "checkout"
    remote = run / "origin.git"
    try:
        git(run, "init", "--bare", str(remote))
        git(run, "init", str(checkout))
        for repository in (remote, checkout):
            git(repository, "symbolic-ref", "HEAD", "refs/heads/develop")
        git(checkout, "config", "user.name", "Fixture")
        git(checkout, "config", "user.email", "fixture@example.invalid")
        (checkout / "calculator.py").write_text("def add(a, b):\n    return a - b\n")
        (checkout / "test_acceptance.py").write_text(
            "from calculator import add\n\n\n"
            "def test_add():\n    assert add(2, 3) == 5\n"
        )
        git(checkout, "add", "calculator.py", "test_acceptance.py")
        git(checkout, "commit", "-m", "Record failing addition baseline")
        git(checkout, "remote", "add", "origin", str(remote))
        git(checkout, "push", "-q", "-u", "origin", "develop")
    except BaseException:
        shutil.rmtree(run)
        raise
    return checkout


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a disposable Git fixture")
    parser.add_argument("--destination", type=Path, help="new or empty directory")
    args = parser.parse_args()
    try:
        print(create_fixture(args.destination))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
