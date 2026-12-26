import asyncio
import json

import httpx
import pytest

from task_manager.adapters.github.ticket_updates import (
    IssueChanged,
    render,
    sync_issues,
)
from task_manager.application.contracts import Ticket


def test_preserve_edits_and_reconcile_partial_sync() -> None:
    marker = "<!-- ai-task-manager:ticket:" + "a" * 64 + " -->"
    old = Ticket(
        ticket_id="T1",
        description="UI",
        acceptance_criteria=["Visible"],
        dependencies=[],
    )
    new = old.model_copy(update={"description": "UI in index.html"})
    changes = [
        (dict(old.model_dump(), issue_number=n, issue_node_id=str(n)), new)
        for n in (4, 5)
    ]
    bodies = {"4": render(marker, old), "5": "Manual edit"}
    writes = []

    def respond(request: httpx.Request) -> httpx.Response:
        number = request.url.path.split("/")[-1]
        if request.method == "PATCH":
            bodies[number] = json.loads(request.content)["body"]
            writes.append(number)
        return httpx.Response(200, json={"body": bodies[number], "node_id": number})

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url="https://api.github.com", transport=httpx.MockTransport(respond)
        ) as client:
            with pytest.raises(IssueChanged):
                await sync_issues(client, 17, changes)
            assert not writes
            bodies.update({"4": render(marker, new), "5": render(marker, old)})
            await sync_issues(client, 17, changes)
            await sync_issues(client, 17, changes)
            assert writes == ["5"]

    asyncio.run(run())
