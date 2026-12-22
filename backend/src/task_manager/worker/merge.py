"""Owner command for one reviewed PR. A confirming run only performs reconciliation."""

import argparse
import asyncio
import os

import httpx
from sqlalchemy.exc import SQLAlchemyError

from task_manager.adapters.github import PreflightError
from task_manager.adapters.github.merge import GitHubMerge
from task_manager.adapters.postgres import development_engine
from task_manager.adapters.postgres.merge import merge
from task_manager.application.execution import Run


async def run(args: argparse.Namespace) -> Run | None:
    name = (
        "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
        if args.organization
        else "TASK_MANAGER_GITHUB_USER_TOKEN"
    )
    token = os.environ.pop(name, "")
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise SystemExit("Missing or invalid GitHub credential")
    db = development_engine()
    try:
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={"Authorization": "Bearer " + token},
            timeout=20,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            return await merge(
                db,
                args.run,
                GitHubMerge(client, args.owner, args.repository),
                args.approve,
            )
    finally:
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge or reconcile a reviewed PR")
    parser.add_argument("run", type=int)
    parser.add_argument("owner")
    parser.add_argument("repository")
    parser.add_argument("--approve", metavar="REVIEWED_HEAD_SHA")
    parser.add_argument("--organization", action="store_true")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except (PreflightError, SQLAlchemyError, OSError):
        raise SystemExit("Merge unavailable. Check target and storage.") from None
    if not result or result.state != "merged":
        raise SystemExit("Merge unconfirmed. Inspect the run and its operation record.")
    print(f"Confirmed PR #{result.pr} merged")


if __name__ == "__main__":
    main()
