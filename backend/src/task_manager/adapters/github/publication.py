"""GitHub GraphQL publication. Never patch an existing Issue or move a human's card."""

from dataclasses import dataclass
from typing import Any

import httpx

from task_manager.adapters.github import Report, identifier, read

ISSUES = """query Issues($id:ID!, $after:String) {
 node(id:$id) { ... on Repository {
 issues(first:100, after:$after, orderBy:{field:CREATED_AT,direction:ASC}) {
 nodes { id fullDatabaseId number body } pageInfo { hasNextPage endCursor }
 } } } }"""
ITEMS = """query Items($id:ID!, $after:String) {
 node(id:$id) { ... on ProjectV2 {
 items(first:100, after:$after) {
 nodes { id content { ... on Issue { id } }
 fieldValues(first:100) {
 nodes { ... on ProjectV2ItemFieldSingleSelectValue { optionId field { ... on ProjectV2SingleSelectField { id } } } }
 pageInfo { hasNextPage }
 } } pageInfo { hasNextPage endCursor }
 } } } }"""
CREATE = """mutation Issue($input:CreateIssueInput!) {
 createIssue(input:$input) { clientMutationId issue { id fullDatabaseId number body } }
}"""
ADD = """mutation Card($input:AddProjectV2ItemByIdInput!) {
 addProjectV2ItemById(input:$input) { clientMutationId item { id content { ... on Issue { id } }
 fieldValues(first:100) {
 nodes { ... on ProjectV2ItemFieldSingleSelectValue { optionId field { ... on ProjectV2SingleSelectField { id } } } }
 pageInfo { hasNextPage }
 } } }
}"""


class Unresolved(Exception):
    """No authoritative mapping. Never infer absence from an incomplete read."""


@dataclass(frozen=True)
class Issue:
    id: int
    number: int
    node: str


@dataclass(frozen=True)
class Card:
    id: str
    status: str | None


def issue(row: dict[str, Any]) -> Issue:
    number = row["number"]
    raw = row["fullDatabaseId"]
    if (
        not str(raw).isascii()
        or not str(raw).isdecimal()
        or not 0 < int(raw) < 2**63
        or type(number) is not int
        or number <= 0
    ):
        raise Unresolved
    return Issue(int(raw), number, identifier(row["id"]))


class Publication:
    def __init__(self, client: httpx.AsyncClient, report: Report):
        self.client = client
        self.report = report

    async def query(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        response = await read(
            self.client,
            "/graphql",
            "publication",
            query={"query": query, "variables": variables},
        )
        return dict(response["data"])

    async def collect(self, kind: str) -> list[dict[str, Any]]:
        query, node = (
            (ISSUES, self.report.repository_node)
            if kind == "issues"
            else (ITEMS, self.report.project_id)
        )
        after = None
        seen: set[str] = set()
        rows: list[dict[str, Any]] = []
        while True:
            data = await self.query(query, {"id": node, "after": after})
            conn = data["node"][kind]
            rows.extend(conn["nodes"])
            page = conn["pageInfo"]
            if page["hasNextPage"] is False:
                return rows
            after = page["endCursor"]
            if (
                page["hasNextPage"] is not True
                or not isinstance(after, str)
                or not after
                or after in seen
            ):
                raise Unresolved
            seen.add(after)

    async def find_issue(self, marker: str | None, known: str | None) -> Issue | None:
        matches = [
            issue(row)
            for row in await self.collect("issues")
            if row["id"] == known or (marker and marker in row["body"])
        ]
        if len(matches) > 1 or (known and (not matches or matches[0].node != known)):
            raise Unresolved
        return matches[0] if matches else None

    async def create(self, operation: str, title: str, body: str) -> Issue:
        data = await self.query(
            CREATE,
            {
                "input": {
                    "clientMutationId": operation,
                    "repositoryId": self.report.repository_node,
                    "title": title,
                    "body": body,
                }
            },
        )
        result = data["createIssue"]
        if result["clientMutationId"] != operation:
            raise Unresolved
        return issue(result["issue"])

    async def find_card(self, node: str) -> Card | None:
        matches = [
            row
            for row in await self.collect("items")
            if (row["content"] or {}).get("id") == node
        ]
        if not matches:
            return None
        if len(matches) != 1:
            raise Unresolved
        return self.card(matches[0])

    def card(self, row: dict[str, Any]) -> Card:
        values = row["fieldValues"]
        if values["pageInfo"]["hasNextPage"] is not False:
            raise Unresolved
        selected = [
            v["optionId"]
            for v in values["nodes"]
            if v.get("field", {}).get("id") == self.report.field_id
        ]
        if len(selected) > 1:
            raise Unresolved
        options = {v: k for k, v in self.report.option_ids.items()}
        return Card(
            identifier(row["id"]), options.get(selected[0]) if selected else None
        )

    async def add(self, operation: str, node: str) -> Card:
        data = await self.query(
            ADD,
            {
                "input": {
                    "clientMutationId": operation,
                    "projectId": self.report.project_id,
                    "contentId": node,
                }
            },
        )
        result = data["addProjectV2ItemById"]
        if (
            result["clientMutationId"] != operation
            or result["item"]["content"]["id"] != node
        ):
            raise Unresolved
        return self.card(result["item"])
