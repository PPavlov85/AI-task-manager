"""Explicitly process a single approved publication job from the trusted host."""

import argparse
import asyncio
import os

import httpx
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from task_manager.adapters.github import PreflightError, Target, preflight
from task_manager.adapters.github.publication import Publication
from task_manager.adapters.postgres import development_engine
from task_manager.adapters.postgres.publication import publish


async def run(args: argparse.Namespace) -> bool:
    db = development_engine()
    try:
        async with db.connect() as c:
            project = (
                await c.execute(
                    text("""SELECT repository_id,board_id,target_branch
                FROM projects WHERE id=:p"""),
                    {"p": args.project},
                )
            ).one_or_none()
        if not project or not project.board_id:
            return False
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
            gap
            in (
                "repository_read_only",
                "issues_disabled",
                "organization_projects_write",
                "personal_project_write",
                "personal_repository_write",
            )
            for gap in report.gaps
        ):
            return False
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer " + token.get_secret_value()},
            trust_env=False,
            follow_redirects=False,
            timeout=20,
        ) as client:
            return await publish(
                db, args.project, args.revision, Publication(client, report)
            )
    finally:
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Publish or reconcile one approved plan on GitHub"
    )
    parser.add_argument("project", type=int)
    parser.add_argument("revision", type=int)
    parser.add_argument("owner")
    parser.add_argument("repository")
    parser.add_argument("number", type=int, help="GitHub Project number")
    parser.add_argument("--organization", action="store_true")
    args = parser.parse_args()
    try:
        success = asyncio.run(run(args))
    except PreflightError as error:
        raise SystemExit(str(error)) from None
    except (SQLAlchemyError, OSError):
        raise SystemExit("Publication storage unavailable") from None
    if not success:
        raise SystemExit(
            "Publication incomplete. Review access, approval and operation records."
        )
    print(f"publication-{args.revision} done")


if __name__ == "__main__":
    main()
