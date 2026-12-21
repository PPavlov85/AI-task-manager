import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from task_manager.adapters.workspace.fixture import ACCEPTANCE, TEST
from task_manager.adapters.workspace.local_git import git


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
        (checkout / TEST).write_bytes(ACCEPTANCE)
        git(checkout, "add", "calculator.py", "test_acceptance.py")
        git(checkout, "commit", "-m", "Record failing addition baseline")
        git(checkout, "remote", "add", "origin", str(remote))
        git(checkout, "push", "-q", "-u", "origin", "develop")
    except BaseException:
        shutil.rmtree(run)
        raise
    return checkout


def main() -> None:
    from task_manager.settings import load_settings

    load_settings()
    parser = argparse.ArgumentParser(description="Create a disposable Git fixture")
    parser.add_argument("--destination", type=Path, help="new or empty directory")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--budget-usd")
    mode.add_argument("--proof", choices=["success", "correct", "block"])
    args = parser.parse_args()
    if args.budget_usd is not None and not args.live:
        parser.error("--budget-usd requires --live")
    if args.live:
        os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"
        os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
        from task_manager.adapters.agents.openrouter import Trial, TrialError
        from task_manager.proof import prove_live

        try:
            trial = Trial.from_env(args.live, args.budget_usd)
            checkout = create_fixture(args.destination)
            print(checkout)
            if prove_live(checkout, trial) == "BLOCKED":
                raise SystemExit(1)
        except TrialError as error:
            parser.error(str(error))
        except (EOFError, ValueError, OSError, subprocess.CalledProcessError):
            parser.error(
                "Live proof interrupted or invalid fixture. Check local state."
            )
        return
    try:
        checkout = create_fixture(args.destination)
        print(checkout)
        if args.proof:
            os.environ["PYDANTIC_AI_NO_VERSION_CHECK"] = "1"
            os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
            from task_manager.proof import prove

            if prove(checkout, args.proof) == "BLOCKED":
                raise SystemExit(1)
    except (EOFError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
