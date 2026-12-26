"""Inspect a persisted PR node, request an exact-head merge and verify its ancestry."""

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from task_manager.adapters.github import PreflightError, Target, read
from task_manager.adapters.github.pulls import Drift
from task_manager.application.execution import Run

QUERY = """query MergeSnapshot($id:ID!, $target:String!) {
 node(id:$id) { ... on PullRequest {
   id number state isDraft mergeStateStatus headRefOid headRefName baseRefName
   headRepository { id }
   repository { id databaseId nameWithOwner ref(qualifiedName:$target) { target { oid } } }
   commits(last:1) { nodes { commit { oid statusCheckRollup { state } } } }
   mergeCommit { oid parents(first:3) { nodes { oid } } }
 } }
}"""


@dataclass(frozen=True)
class Snapshot:
    state: str
    green: bool = False
    commit: str | None = None


class _RefMismatch(Drift):
    """The target ref and PR may have been read at different times."""


class GitHubMerge:
    def __init__(self, client: httpx.AsyncClient, owner: str, repository: str):
        Target(owner, repository, "develop", 1).validate()
        self.client = client
        self.slug = f"{owner}/{repository}"

    async def protected(self, r: Run) -> bool:
        try:
            policy = await read(
                self.client,
                f"/repos/{self.slug}/branches/{quote(r.target, safe='')}/protection",
                "branch_policy",
            )
        except PreflightError as error:
            if str(error) in (
                "branch_policy_permission_denied",
                "branch_policy_missing_or_inaccessible",
            ):
                return False
            raise
        checks = policy.get("required_status_checks") or {}
        return (
            checks.get("strict") is True
            and bool(checks.get("checks") or checks.get("contexts"))
            and (policy.get("enforce_admins") or {}).get("enabled") is True
            and not (policy.get("allow_force_pushes") or {}).get("enabled")
        )

    async def inspect(self, r: Run, node: str, branch: str) -> Snapshot:
        # After a merge, GitHub can expose the new ref before the PR state
        # (or vice versa). Retry reads only, never the merge mutation.
        if r.state == "confirming":
            for delay in (0.25, 1.0, 2.0):
                try:
                    return await self._inspect_once(r, node, branch)
                except _RefMismatch:
                    await asyncio.sleep(delay)
        return await self._inspect_once(r, node, branch)

    async def _inspect_once(self, r: Run, node: str, branch: str) -> Snapshot:
        result = await read(
            self.client,
            "/graphql",
            "merge",
            query={
                "query": QUERY,
                "variables": {"id": node, "target": "refs/heads/" + r.target},
            },
        )
        pr = result["data"]["node"]
        repo = pr["repository"]
        if (
            pr["id"] != node
            or pr["number"] != r.pr
            or repo["databaseId"] != r.repository
            or repo["nameWithOwner"].casefold() != self.slug.casefold()
            or pr["baseRefName"] != r.target
            or pr["headRefName"] != branch
            or pr["headRefOid"] != r.head
            or not repo["ref"]
        ):
            raise Drift
        tip = repo["ref"]["target"]["oid"]
        if pr["state"] == "MERGED":
            commit = pr["mergeCommit"]
            sha = commit["oid"]
            if not re.fullmatch("[0-9a-f]{40}", sha) or not re.fullmatch(
                "[0-9a-f]{40}", tip
            ):
                raise Drift
            if [p["oid"] for p in commit["parents"]["nodes"]] != [r.base, r.head]:
                raise Drift
            if tip == r.base:
                raise _RefMismatch
            if tip != sha:
                comparison = await read(
                    self.client, f"/repos/{self.slug}/compare/{sha}...{tip}", "ancestry"
                )
                if (
                    comparison["status"] != "ahead"
                    or comparison["merge_base_commit"]["sha"] != sha
                ):
                    raise Drift
            return Snapshot("merged", commit=sha)
        if pr["state"] != "OPEN":
            return Snapshot("closed")
        if (pr["headRepository"] or {}).get("id") != repo["id"]:
            raise Drift
        if tip != r.base:
            raise _RefMismatch
        commit = pr["commits"]["nodes"][0]["commit"]
        if commit["oid"] != r.head:
            raise Drift
        green = (
            pr["isDraft"] is False
            and pr["mergeStateStatus"] == "CLEAN"
            and (commit["statusCheckRollup"] or {}).get("state") == "SUCCESS"
        )
        return Snapshot("open", green)

    async def request(self, r: Run) -> None:
        # The response is never proof of merge. Even a timeout requires a fresh read.
        await self.client.put(
            f"/repos/{self.slug}/pulls/{r.pr}/merge",
            json={"sha": r.head, "merge_method": "merge"},
        )
