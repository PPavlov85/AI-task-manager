import asyncio
import json

import httpx
import pytest

from task_manager.adapters.github.board_issues import count_issues


@pytest.mark.parametrize(
    "first,second,expected",
    [([], [], 0), (["ISSUE", "PULL_REQUEST"], ["DRAFT_ISSUE", "ISSUE"], 2)],
)
def test_count_board_issues(first: list[str], second: list[str], expected: int) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        assert variables["id"] == "board"
        more = variables["after"] is None
        return httpx.Response(
            200,
            json={
                "data": {
                    "node": {
                        "items": {
                            "nodes": [
                                {"type": kind} for kind in (first if more else second)
                            ],
                            "pageInfo": {
                                "hasNextPage": more,
                                "endCursor": "next" if more else None,
                            },
                        }
                    }
                }
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url="https://api.github.com", transport=httpx.MockTransport(respond)
        ) as client:
            assert await count_issues(client, "board") == expected

    asyncio.run(run())
