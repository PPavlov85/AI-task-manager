"""Reconcile previously published issues without creating replacement cards."""

import re
from typing import Any

import httpx

from task_manager.application.contracts import Ticket


class IssueChanged(Exception):
    pass


def render(marker: str, ticket: Ticket) -> str:
    criteria = "\n".join(f"- [ ] {item}" for item in ticket.acceptance_criteria)
    deps = ", ".join(ticket.dependencies) or "None"
    return f"{marker}\n\n{ticket.description}\n\n## Acceptance criteria\n\n{criteria}\n\n## Dependencies\n\n{deps}"


async def sync_issues(
    client: httpx.AsyncClient,
    repository: int,
    changes: list[tuple[dict[str, Any], Ticket]],
) -> None:
    updates = []
    for original, proposed in changes:
        path = f"/repositories/{repository}/issues/{original['issue_number']}"
        response = (await client.get(path)).raise_for_status()
        issue = response.json()
        body = issue.get("body") or ""
        marker = body.split("\n", 1)[0]
        if (
            issue.get("node_id") != original["issue_node_id"]
            or "pull_request" in issue
            or not re.fullmatch(r"<!-- ai-task-manager:ticket:[0-9a-f]{64} -->", marker)
        ):
            raise IssueChanged
        expected = render(
            marker, Ticket(**{k: original[k] for k in Ticket.model_fields})
        )
        target = render(marker, proposed)
        if body == target:
            continue
        if body != expected:
            raise IssueChanged
        updates.append((path, expected, target))
    for path, expected, target in updates:
        current = (await client.get(path)).raise_for_status()
        if current.json().get("body") != expected:
            raise IssueChanged
        result = (await client.patch(path, json={"body": target})).raise_for_status()
        if result.json().get("body") != target:
            raise IssueChanged
