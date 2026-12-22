"""Explicit local preflight. No credentials in arguments or repository settings."""

import argparse
import asyncio
import json
import os
from dataclasses import asdict

from pydantic import SecretStr

from task_manager.adapters.github import PreflightError, Target, preflight


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read GitHub repository, branch and Project metadata"
    )
    parser.add_argument("owner")
    parser.add_argument("repository")
    parser.add_argument("branch")
    parser.add_argument("project_number", type=int)
    parser.add_argument("--organization", action="store_true")
    parser.add_argument("--repository-id", type=int)
    parser.add_argument("--project-id")
    parser.add_argument("--field", default="Status")
    parser.add_argument("--option", action="append")
    args = parser.parse_args()
    target = Target(
        args.owner,
        args.repository,
        args.branch,
        args.project_number,
        "organization" if args.organization else "user",
        args.field,
        tuple(args.option or Target.options),
        args.repository_id,
        args.project_id,
    )
    name = (
        "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
        if args.organization
        else "TASK_MANAGER_GITHUB_USER_TOKEN"
    )
    try:
        report = asyncio.run(preflight(target, SecretStr(os.environ.pop(name, ""))))
    except PreflightError as error:
        raise SystemExit(str(error)) from None
    print(json.dumps(asdict(report), indent=2))
    if report.gaps:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
