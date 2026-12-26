"""Read the number of issues on a verified GitHub Projects board."""

from typing import Any

import httpx

QUERY = """
query BoardIssues($id: ID!, $after: String) {
  node(id: $id) {
    ... on ProjectV2 {
      items(first: 100, after: $after) {
        nodes { type }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


async def count_issues(client: httpx.AsyncClient, board: str) -> int:
    cursor = None
    seen: set[str] = set()
    count = 0
    while True:
        response = await client.post(
            "/graphql",
            json={"query": QUERY, "variables": {"id": board, "after": cursor}},
        )
        result: dict[str, Any] = response.raise_for_status().json()
        if result.get("errors") or not result.get("data", {}).get("node"):
            raise ValueError("Board inaccessible")
        items = result["data"]["node"]["items"]
        for node in items["nodes"]:
            kind = node["type"]
            if kind not in {"ISSUE", "PULL_REQUEST", "DRAFT_ISSUE"}:
                raise ValueError("Incomplete board access")
            count += kind == "ISSUE"
        page = items["pageInfo"]
        if not page["hasNextPage"]:
            return count
        cursor = page["endCursor"]
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid board cursor")
        seen.add(cursor)
