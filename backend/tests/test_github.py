"""Synthetic GitHub recordings. No network or local credential lookup."""

import asyncio
import json
from dataclasses import replace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from task_manager.adapters.github import PreflightError, Report, Target, preflight

TARGET = Target(
    "octo", "private", "release/next", 3, repository_id=17, project_id="PVT_demo"
)
TOKEN = SecretStr("synthetic-private-marker")


def recordings(org: bool = False) -> list[dict[str, Any]]:
    repo = {
        "id": 17,
        "node_id": "R_repo",
        "name": "private",
        "private": True,
        "has_issues": True,
        "owner": {
            "login": "octo",
            "type": "Organization" if org else "User",
            "node_id": "O_demo",
        },
        "permissions": {"push": True},
    }
    ref = {
        "ref": "refs/heads/release/next",
        "node_id": "REF_1",
        "object": {"type": "commit", "sha": "a" * 40},
    }

    def page(field: dict[str, Any], more: bool) -> dict[str, Any]:
        return {
            "data": {
                "account": {
                    "id": "O_demo",
                    "login": "octo",
                    "projectV2": {
                        "number": 3,
                        "id": "PVT_demo",
                        "closed": False,
                        "viewerCanUpdate": True,
                        "fields": {
                            "nodes": [field],
                            "pageInfo": {
                                "hasNextPage": more,
                                "endCursor": "cursor-1" if more else None,
                            },
                        },
                    },
                }
            }
        }

    return [
        repo,
        ref,
        page({"id": "F_title", "name": "Title"}, True),
        page(
            {
                "name": "Status",
                "id": "F_status",
                "options": [
                    {"id": f"opt{i}", "name": name}
                    for i, name in enumerate(TARGET.options)
                ],
            },
            False,
        ),
        {
            "required_status_checks": {"strict": True, "contexts": ["quality"]},
            "enforce_admins": {"enabled": True},
        },
    ]


def run(
    responses: list[dict[str, Any]],
    target: Target = TARGET,
    *,
    scopes: str | None = None,
    failure: tuple[int, int, dict[str, str]] | None = None,
) -> Report:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        index = len(calls)
        calls.append(request.url.path)
        assert request.url.host == "api.github.com"
        assert request.headers["authorization"] == "Bearer " + TOKEN.get_secret_value()
        assert (
            TOKEN.get_secret_value() not in str(request.url)
            and TOKEN.get_secret_value().encode() not in request.content
        )
        if index in (2, 3):
            assert request.method == "POST" and request.url.path == "/graphql"
            body = json.loads(request.content)
            assert (
                body["query"].startswith("query ")
                and "mutation" not in body["query"].lower()
            )
            assert f"account: {target.owner_type}(" in body["query"]
            assert body["variables"] == {
                "login": "octo",
                "number": 3,
                "after": None if index == 2 else "cursor-1",
            }
        else:
            assert request.method == "GET"
            assert (
                request.url.path
                == "/repos/octo/private"
                + {
                    0: "",
                    1: "/git/ref/heads/release/next",
                    4: "/branches/release/next/protection",
                }[index]
            )
        if failure and index == failure[0]:
            return httpx.Response(
                failure[1], headers=failure[2], text=TOKEN.get_secret_value()
            )
        return httpx.Response(
            200,
            json=responses[index],
            headers={"X-OAuth-Scopes": scopes} if scopes is not None else {},
        )

    result = asyncio.run(
        preflight(target, TOKEN, transport=httpx.MockTransport(handler))
    )
    assert len(calls) == 5
    assert TOKEN.get_secret_value() not in repr(result)
    return result


def test_personal_private_repo() -> None:
    assert run(recordings()) == Report(
        17,
        "R_repo",
        "REF_1",
        "a" * 40,
        "PVT_demo",
        "F_status",
        {"Todo": "opt0", "In Progress": "opt1", "Done": "opt2"},
        "personal",
        (),
    )


def test_organization_permissions() -> None:
    data = recordings(True)
    data[0]["permissions"] = {}
    data[2]["data"]["account"]["projectV2"]["viewerCanUpdate"] = False
    data[4] = {}
    result = run(data, replace(TARGET, owner_type="organization"))
    assert result.credential_kind == "installation"
    assert result.gaps == (
        "app_contents_write_unverified",
        "organization_projects_write",
        "required_checks_missing",
        "up_to_date_not_required",
        "admin_bypass_possible",
    )


@pytest.mark.parametrize(
    ("code", "headers", "expected"),
    [
        (401, {}, "credential_invalid"),
        (403, {}, "repository_permission_denied"),
        (403, {"x-ratelimit-remaining": "0"}, "rate_limited"),
        (429, {}, "rate_limited"),
        (404, {}, "repository_missing_or_inaccessible"),
        (302, {"location": "https://example.org"}, "github_unavailable"),
    ],
)
def test_failure(code: int, headers: dict[str, str], expected: str) -> None:
    with pytest.raises(PreflightError, match=f"^{expected}$"):
        run(recordings(), failure=(0, code, headers))


def test_visibility() -> None:
    assert run(recordings(), failure=(4, 403, {})).gaps == (
        "branch_policy_permission_denied",
    )
    data = recordings()
    data[2]["data"]["account"]["projectV2"] = None
    with pytest.raises(PreflightError, match="project_missing"):
        run(data)
    data = recordings()
    data[3]["data"]["account"]["id"] = "other"
    with pytest.raises(PreflightError, match="owner_mismatch"):
        run(data)
    with pytest.raises(PreflightError, match="repository_mismatch"):
        run(recordings(), replace(TARGET, repository_id=18))
    with pytest.raises(PreflightError, match="project_mismatch"):
        run(recordings(), replace(TARGET, project_id="PVT_other"))


def test_ambiguity() -> None:
    data = recordings()
    last = data[3]["data"]["account"]["projectV2"]["fields"]
    last["nodes"][0]["options"].append({"name": "todo", "id": "other"})
    with pytest.raises(PreflightError, match="option_ambiguous"):
        run(data)
    data[2]["data"]["account"]["projectV2"]["fields"]["nodes"][0]["name"] = "Status"
    with pytest.raises(PreflightError, match="field_ambiguous"):
        run(data)
    last["pageInfo"] = {"hasNextPage": True, "endCursor": "cursor-1"}
    with pytest.raises(PreflightError, match="pagination_incomplete"):
        run(data)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("RATE_LIMITED", "rate_limited"),
        ("FORBIDDEN", "project_permission_denied"),
        ("NOT_FOUND", "project_missing_or_inaccessible"),
    ],
)
def test_partial_results(kind: str, expected: str) -> None:
    data = recordings()
    data[3]["errors"] = [{"type": kind, "message": TOKEN.get_secret_value()}]
    with pytest.raises(PreflightError, match=f"^{expected}$"):
        run(data)


def test_read_only_scopes() -> None:
    assert run(recordings(), scopes="read:project, public_repo").gaps == (
        "personal_project_write",
        "personal_repository_write",
    )
    with pytest.raises(PreflightError, match="installation_credential_required"):
        run(
            recordings(True),
            replace(TARGET, owner_type="organization"),
            scopes="repo, project",
        )


def test_reflected_credential() -> None:
    data = recordings()
    data[1]["node_id"] = TOKEN.get_secret_value()
    with pytest.raises(PreflightError, match="^invalid_response$"):
        run(data)


def test_invalid_target_before_request() -> None:
    with pytest.raises(PreflightError, match="invalid_target"):
        run([], replace(TARGET, branch="../admin"))
