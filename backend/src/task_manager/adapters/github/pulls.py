"""Publish a fixed SHA from a clean Git directory and inspect the resulting PR."""

import asyncio
import base64
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from pydantic import SecretStr

from task_manager.adapters.github import Report, Target, identifier, read
from task_manager.adapters.workspace import files

QUERY = """query Review($repo:ID!, $base:String!, $head:String!, $branch:String!) {
 node(id:$repo) { ... on Repository {
 id nameWithOwner
 base:ref(qualifiedName:$base) { target { oid } }
 head:ref(qualifiedName:$head) { target { oid } }
 pullRequests(first:2,headRefName:$branch,states:[OPEN,CLOSED,MERGED]) {
 nodes { id number state body baseRefName headRefName baseRefOid headRefOid headRepository { id } }
 } } }
}"""
CREATE = """mutation OpenReview($input:CreatePullRequestInput!) {
 createPullRequest(input:$input) { clientMutationId pullRequest { id number } }
}"""


class Drift(Exception):
    """Stop when remote identity, ownership, or review evidence changes."""


@dataclass(frozen=True)
class Review:
    repository: int
    target: str
    base: str
    branch: str
    head: str
    issue: int
    body: str


@dataclass(frozen=True)
class Remote:
    head: str | None
    number: int | None = None
    node: str | None = None


def validate_tree(
    path: Path, review: Review, allowed: frozenset[str]
) -> dict[str, int]:
    if files.git(path, "rev-list", "--parents", "-1", review.head).decode().split() != [
        review.head,
        review.base,
    ]:
        raise Drift
    raw = files.git(
        path,
        "diff-tree",
        "--no-commit-id",
        "--no-renames",
        "--no-ext-diff",
        "--raw",
        "-r",
        "-z",
        review.base,
        review.head,
        "--",
    )
    if not raw:
        raise Drift
    entries = raw.rstrip(b"\0").split(b"\0")
    counts = {"A": 0, "M": 0, "D": 0}
    for metadata, name in zip(entries[::2], entries[1::2], strict=True):
        old, new, _, blob, change = metadata.decode().split()
        filename = name.decode()
        if (
            filename not in allowed
            or not files.permitted(filename)
            or "\\" in filename
            or old not in (":000000", ":100644", ":100755")
            or new not in ("100644", "100755", "000000")
            or change not in ("M", "A", "D")
        ):
            raise Drift
        counts[change] += 1
        if change != "D":
            if int(files.git(path, "cat-file", "-s", blob)) > files.LIMIT:
                raise Drift
            files.document(files.git(path, "cat-file", "blob", blob))

    return {"added": counts["A"], "modified": counts["M"], "deleted": counts["D"]}


def push(
    path: Path, review: Review, url: str, token: SecretStr, allowed: frozenset[str]
) -> None:
    # Copy objects without checkout configuration, hooks, remote URLs or helpers.
    with TemporaryDirectory() as temp:
        bare = Path(temp)
        files.git(bare, "init", "--bare", "--template=")
        files.git(bare, "fetch", "--no-tags", "--", str(path), review.head)
        validate_tree(bare, review, allowed)
        auth = base64.b64encode(
            ("x-access-token:" + token.get_secret_value()).encode()
        ).decode()
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "http.followRedirects=false",
                "push",
                "--",
                url,
                f"{review.head}:refs/heads/{review.branch}",
            ],
            cwd=bare,
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_ALLOW_PROTOCOL": "https",
                "GIT_TERMINAL_PROMPT": "0",
                # Quoted Git config also works on Git 2.25. Only base64 enters this value.
                "GIT_CONFIG_PARAMETERS": f"'http.https://github.com/.extraHeader=Authorization: Basic {auth}'",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=True,
        )


class GitHubPulls:
    def __init__(
        self,
        client: httpx.AsyncClient,
        target: Target,
        report: Report,
        token: SecretStr,
    ):
        target.validate()
        self.client = client
        self.report = report
        self.slug = f"{target.owner}/{target.repository}"
        self.token = token

    async def inspect(self, r: Review, operation: str | None) -> Remote:
        result = await read(
            self.client,
            "/graphql",
            "pull",
            query={
                "query": QUERY,
                "variables": {
                    "repo": self.report.repository_node,
                    "base": "refs/heads/" + r.target,
                    "head": "refs/heads/" + r.branch,
                    "branch": r.branch,
                },
            },
        )
        repo = result["data"]["node"]
        if (
            r.repository != self.report.repository_id
            or repo["id"] != self.report.repository_node
            or repo["nameWithOwner"].casefold() != self.slug.casefold()
            or not repo["base"]
            or repo["base"]["target"]["oid"] != r.base
        ):
            raise Drift
        head = repo["head"]["target"]["oid"] if repo["head"] else None
        if head is not None and head != r.head:
            raise Drift
        rows = repo["pullRequests"]["nodes"]
        if not rows:
            return Remote(head)
        row = rows[0]
        if (
            len(rows) != 1
            or not operation
            or head != r.head
            or row["state"] != "OPEN"
            or row["headRepository"]["id"] != repo["id"]
            or row["baseRefName"] != r.target
            or row["headRefName"] != r.branch
            or row["baseRefOid"] != r.base
            or row["headRefOid"] != r.head
            or f"<!-- ai-task-manager:pr:{operation} -->" not in row["body"]
            or type(row["number"]) is not int
            or row["number"] <= 0
        ):
            raise Drift
        return Remote(head, row["number"], identifier(row["id"]))

    async def push(self, path: Path, r: Review, allowed: frozenset[str]) -> None:
        await asyncio.to_thread(
            push, path, r, f"https://github.com/{self.slug}.git", self.token, allowed
        )

    async def create(self, r: Review, operation: str) -> None:
        payload = {
            "repositoryId": self.report.repository_node,
            "baseRefName": r.target,
            "headRefName": r.branch,
            "title": f"Resolve #{r.issue}",
            "body": f"{r.body}\n\n<!-- ai-task-manager:pr:{operation} -->",
            "clientMutationId": operation,
        }
        await read(
            self.client,
            "/graphql",
            "pull",
            query={"query": CREATE, "variables": {"input": payload}},
        )
