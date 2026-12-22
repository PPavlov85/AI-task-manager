"""Submit one reviewed run from the trusted controller."""

import argparse
import asyncio
import os
from pathlib import Path

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from task_manager.adapters.github import PreflightError, Target, preflight
from task_manager.adapters.github.pulls import GitHubPulls
from task_manager.adapters.postgres import development_engine
from task_manager.adapters.postgres.pulls import submit


async def run(args: argparse.Namespace) -> int | None:
    db = development_engine()
    try:
        async with db.connect() as c:
            project = (
                await c.execute(
                    text("""SELECT repository_id,board_id,p.target_branch
                FROM projects p JOIN ticket_runs r ON r.project_id=p.id WHERE r.id=:run"""),
                    {"run": args.run},
                )
            ).one_or_none()
        if not project or not project.board_id:
            return None
        target = Target(
            args.owner,
            args.repository,
            project.target_branch,
            args.number,
            "organization" if args.organization else "user",
            repository_id=project.repository_id,
            project_id=project.board_id,
        )
        name = (
            "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
            if args.organization
            else "TASK_MANAGER_GITHUB_USER_TOKEN"
        )
        token = SecretStr(os.environ.pop(name, ""))
        report = await preflight(target, token)
        if any(
            g in report.gaps
            for g in (
                "repository_read_only",
                "personal_repository_write",
                "repository_push_unverified",
            )
        ):
            return None
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer " + token.get_secret_value()},
            trust_env=False,
            follow_redirects=False,
            timeout=20,
        ) as client:
            return await submit(
                db, args.run, args.root, GitHubPulls(client, target, report, token)
            )
    finally:
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Publish a reviewed run and reconcile its pull request"
    )
    parser.add_argument("run", type=int)
    parser.add_argument("root", type=Path, help="Trusted workspace parent directory")
    parser.add_argument("owner")
    parser.add_argument("repository")
    parser.add_argument("number", type=int, help="GitHub Project number")
    parser.add_argument("--organization", action="store_true")
    args = parser.parse_args()
    try:
        number = asyncio.run(run(args))
    except PreflightError as error:
        raise SystemExit(str(error)) from None
    except (SQLAlchemyError, OSError):
        raise SystemExit("Run unavailable or workspace busy") from None
    if not number:
        raise SystemExit(
            "Submission incomplete. Check run state, access and recorded operations."
        )
    print(f"Pull request #{number} awaiting merge")


if __name__ == "__main__":
    main()
