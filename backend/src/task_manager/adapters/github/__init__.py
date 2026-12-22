"""Read-only GitHub target discovery. Credentials never enter the returned report."""

import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import SecretStr


@dataclass(frozen=True)
class Target:
    owner: str
    repository: str
    branch: str
    project_number: int
    owner_type: Literal["user", "organization"] = "user"
    field: str = "Status"
    options: tuple[str, ...] = ("Todo", "In Progress", "Done")
    repository_id: int | None = None
    project_id: str | None = None

    def validate(self) -> None:
        if (
            self.owner_type not in ("user", "organization")
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", self.owner)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", self.repository)
            or self.repository in (".", "..")
            or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,254}", self.branch)
            or ".." in self.branch
            or self.branch.endswith(".")
            or self.branch == "HEAD"
            or any(
                not part or part.startswith(".") or part.endswith(".lock")
                for part in self.branch.split("/")
            )
            or not 0 < self.project_number < 2**31
            or not self.field.strip()
            or not self.options
            or any(not name.strip() for name in self.options)
            or len({name.casefold() for name in self.options}) != len(self.options)
        ):
            raise PreflightError("invalid_target")


@dataclass(frozen=True)
class Report:
    repository_id: int
    repository_node: str
    branch_id: str
    head_sha: str
    project_id: str
    field_id: str
    option_ids: dict[str, str]
    credential_kind: str
    gaps: tuple[str, ...]


class PreflightError(Exception):
    """Only fixed diagnostic codes may cross the integration boundary."""


QUERY = """query Preflight($login: String!, $number: Int!, $after: String) {
    account: OWNER(login: $login) {
        id login
        projectV2(number: $number) {
            id number closed viewerCanUpdate
            fields(first: 100, after: $after) {
                nodes {
                    ... on ProjectV2FieldCommon { id name }
                    ... on ProjectV2SingleSelectField { options { id name } }
                }
                pageInfo { hasNextPage endCursor }
            }
        }
    }
}"""


def identifier(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_+=/-]{1,255}", value
    ):
        raise PreflightError("invalid_response")
    return value


def unique(items: list[dict[str, Any]], name: str, kind: str) -> dict[str, Any]:
    matches = [item for item in items if item["name"].casefold() == name.casefold()]
    if not matches:
        raise PreflightError(f"{kind}_missing")
    if len(matches) != 1:
        raise PreflightError(f"{kind}_ambiguous")
    return matches[0]


async def read(
    client: httpx.AsyncClient,
    path: str,
    resource: str,
    *,
    query: dict[str, Any] | None = None,
    scopes: set[str] | None = None,
) -> dict[str, Any]:
    response = await (
        client.get(path) if query is None else client.post("/graphql", json=query)
    )
    code = response.status_code
    if code == 401:
        raise PreflightError("credential_invalid")
    if code == 429 or (
        code == 403
        and (
            response.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in response.headers
            or "rate limit" in response.text.lower()
        )
    ):
        raise PreflightError("rate_limited")
    if code == 403:
        raise PreflightError(f"{resource}_permission_denied")
    if code == 404:
        raise PreflightError(f"{resource}_missing_or_inaccessible")
    if code != 200:
        raise PreflightError("github_unavailable")
    body = response.json()
    if not isinstance(body, dict):
        raise PreflightError("invalid_response")
    if scopes is not None and "x-oauth-scopes" in response.headers:
        scopes.update(s.strip() for s in response.headers["x-oauth-scopes"].split(","))
    if query is not None and body.get("errors"):
        kinds = {
            e.get("type") or e.get("extensions", {}).get("code") for e in body["errors"]
        }
        if kinds & {"RATE_LIMITED", "RATE_LIMIT"}:
            raise PreflightError("rate_limited")
        if "NOT_FOUND" in kinds:
            raise PreflightError("project_missing_or_inaccessible")
        if "FORBIDDEN" in kinds:
            raise PreflightError("project_permission_denied")
        raise PreflightError("graphql_error")
    if client.headers["authorization"].removeprefix("Bearer ") in json.dumps(body):
        raise PreflightError("invalid_response")
    return body


async def board(
    client: httpx.AsyncClient, t: Target, owner_node: str, gaps: list[str]
) -> tuple[str, str, dict[str, str]]:
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor = None
    project_id = t.project_id
    while True:
        response = await read(
            client,
            "/graphql",
            "project",
            query={
                "query": QUERY.replace("OWNER", t.owner_type),
                "variables": {
                    "login": t.owner,
                    "number": t.project_number,
                    "after": cursor,
                },
            },
        )
        account = response["data"]["account"]
        if (
            not account
            or account["id"] != owner_node
            or account["login"].casefold() != t.owner.casefold()
        ):
            raise PreflightError("owner_mismatch")
        project = account["projectV2"]
        if not project:
            raise PreflightError("project_missing_or_inaccessible")
        if project["number"] != t.project_number or (
            project_id is not None and project["id"] != project_id
        ):
            raise PreflightError("project_mismatch")
        project_id = identifier(project["id"])
        if project["closed"] is not False:
            raise PreflightError("project_closed")
        if project["viewerCanUpdate"] is not True:
            gaps.append(
                "organization_projects_write"
                if t.owner_type == "organization"
                else "personal_project_write"
            )
        connection = project["fields"]
        fields.extend(connection["nodes"])
        page = connection["pageInfo"]
        if page["hasNextPage"] is False:
            break
        cursor = page["endCursor"]
        if (
            page["hasNextPage"] is not True
            or not isinstance(cursor, str)
            or not cursor
            or cursor in seen
        ):
            raise PreflightError("pagination_incomplete")
        seen.add(cursor)
    field = unique(fields, t.field, "field")
    options = {
        name: identifier(unique(field.get("options", []), name, "option")["id"])
        for name in t.options
    }
    if len(set(options.values())) != len(options):
        raise PreflightError("option_ambiguous")
    return project_id, identifier(field["id"]), options


async def inspect_target(client: httpx.AsyncClient, t: Target) -> Report:
    root = f"/repos/{t.owner}/{t.repository}"
    scopes: set[str] = set()
    repo = await read(client, root, "repository", scopes=scopes)
    owner = repo["owner"]
    if (
        owner["type"].lower() != t.owner_type
        or owner["login"].casefold() != t.owner.casefold()
    ):
        raise PreflightError("owner_mismatch")
    if (
        repo["name"].casefold() != t.repository.casefold()
        or type(repo["id"]) is not int
        or repo["id"] <= 0
        or (t.repository_id is not None and repo["id"] != t.repository_id)
    ):
        raise PreflightError("repository_mismatch")
    gaps = []
    if scopes:
        if t.owner_type == "organization":
            raise PreflightError("installation_credential_required")
        if "project" not in scopes:
            gaps.append("personal_project_write")
        if "repo" not in scopes and (
            repo.get("private") or "public_repo" not in scopes
        ):
            gaps.append("personal_repository_write")
    if repo.get("archived") or repo.get("disabled"):
        gaps.append("repository_read_only")
    if not repo.get("has_issues"):
        gaps.append("issues_disabled")
    permissions = repo.get("permissions") or {}
    if permissions.get("push") is not True:
        gaps.append(
            "app_contents_write_unverified"
            if t.owner_type == "organization"
            else "repository_push_unverified"
        )
    branch = quote(t.branch, safe="")
    ref = await read(client, root + "/git/ref/heads/" + branch, "branch")
    sha = ref["object"]["sha"]
    if (
        ref["ref"] != "refs/heads/" + t.branch
        or ref["object"]["type"] != "commit"
        or not re.fullmatch("[0-9a-f]{40}", sha)
    ):
        raise PreflightError("branch_mismatch")
    project, field, options = await board(client, t, identifier(owner["node_id"]), gaps)
    try:
        policy = await read(
            client, root + "/branches/" + branch + "/protection", "branch_policy"
        )
    except PreflightError as error:
        if str(error) not in (
            "branch_policy_permission_denied",
            "branch_policy_missing_or_inaccessible",
        ):
            raise
        gaps.append(str(error))
    else:
        checks = policy.get("required_status_checks") or {}
        if not (checks.get("checks") or checks.get("contexts")):
            gaps.append("required_checks_missing")
        if checks.get("strict") is not True:
            gaps.append("up_to_date_not_required")
        if (policy.get("enforce_admins") or {}).get("enabled") is not True:
            gaps.append("admin_bypass_possible")
        if (policy.get("allow_force_pushes") or {}).get("enabled"):
            gaps.append("force_pushes_allowed")
    return Report(
        repo["id"],
        identifier(repo["node_id"]),
        identifier(ref["node_id"]),
        sha,
        project,
        field,
        options,
        "installation" if t.owner_type == "organization" else "personal",
        tuple(dict.fromkeys(gaps)),
    )


async def preflight(
    target: Target,
    token: SecretStr,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Report:
    target.validate()
    secret = token.get_secret_value()
    if not secret or not re.fullmatch(r"[!-~]+", secret):
        raise PreflightError("credential_missing_or_invalid")
    try:
        async with httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={
                "Authorization": "Bearer " + secret,
                "Accept": "application/vnd.github+json",
            },
            follow_redirects=False,
            trust_env=False,
            timeout=10,
            transport=transport,
        ) as client:
            return await inspect_target(client, target)
    except httpx.HTTPError:
        failure = "github_unavailable"
    except (ValueError, TypeError, KeyError, AttributeError):
        failure = "invalid_response"
    raise PreflightError(failure)
