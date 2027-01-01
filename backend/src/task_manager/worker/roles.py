"""One constrained model request, with no executable tools or automatic retries."""

import os
from dataclasses import replace
from decimal import Decimal
from time import monotonic
from typing import Any, Literal

import httpx2 as http
from openai import AsyncOpenAI
from pydantic import Field, create_model
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
from pydantic_ai.providers.openrouter import OpenRouterProvider

from task_manager.adapters.agents.context import RoleGateway
from task_manager.adapters.agents.openrouter import BASE
from task_manager.application.context import Context, Usage
from task_manager.application.contracts import Contract


class Replacement(Contract):
    path: str
    replacement: str


class Edit(Replacement):
    additional: list[Replacement] = Field(default_factory=list, max_length=3)


class InvalidEdit(Contract):
    """A priced Developer reply that did not satisfy the response schema."""


def edit_schema(paths: tuple[str, ...]) -> type[Contract]:
    if not paths:
        return Edit
    fields: dict[str, Any] = {
        f"file_{i}": (str, Field(description=f"Full contents of {name}"))
        for i, name in enumerate(paths, 1)
    }
    return create_model("FileReplacements", __base__=Contract, **fields)


class Direction(Contract):
    decision: Literal["repair", "ask_owner"]
    guidance: str = Field(min_length=1, max_length=1024, pattern=r"\S")


class Assessment(Contract):
    candidate: str
    verdict: Literal["accept", "reject"]
    findings: str


async def generate(
    context: Context, *, transport: http.AsyncBaseTransport | None = None
) -> tuple[Usage, Contract]:
    # The SDK may omit a reported zero from provider_details.
    cost: Decimal | None = None

    reported: dict[str, Any] = {}
    start = monotonic()

    async def capture(response: http.Response) -> None:
        nonlocal cost
        if response.request.method == "POST" and response.is_success:
            await response.aread()
            usage = response.json().get("usage") or {}
            amount = usage.get("cost")
            if type(amount) in (float, int) and not usage.get("is_byok"):
                value = Decimal(str(amount))
                if value.is_finite() and value >= 0:
                    cost = value
                    reported.update(usage)

    async with http.AsyncClient(
        transport=transport,
        event_hooks={"response": [capture]},
        trust_env=False,
        follow_redirects=False,
        timeout=45,
    ) as client:
        sdk = AsyncOpenAI(
            api_key=os.environ["OPENROUTER_API_KEY"],
            base_url=BASE,
            max_retries=0,
            http_client=client,
        )
        model = OpenRouterModel(
            context.model,
            provider=OpenRouterProvider(openai_client=sdk),
            settings=OpenRouterModelSettings(
                max_tokens=4096,
                openrouter_usage={"include": True},
                openrouter_provider={
                    "require_parameters": True,
                    "allow_fallbacks": False,
                    "data_collection": "deny",
                },
            ),
        )
        paths = context.edit_paths if context.role == "developer" else ()
        try:
            usage, output = await RoleGateway(
                {context.model: model},
                {
                    "developer": edit_schema(paths),
                    "qa": Assessment,
                    "architect": Direction,
                    "manager": Direction,
                },
            ).generate(context)
        except UnexpectedModelBehavior:
            if cost is None or context.role != "developer":
                raise
            # A schema error does not erase the provider's confirmed charge.
            return Usage(
                context.role,
                context.model,
                reported.get("prompt_tokens"),
                reported.get("completion_tokens"),
                cost,
                int((monotonic() - start) * 1000),
                0,
                None,
            ), InvalidEdit()
        if paths:
            values = output.model_dump()
            output = Edit(
                path=paths[0],
                replacement=values["file_1"],
                additional=[
                    Replacement(path=name, replacement=values[f"file_{i}"])
                    for i, name in enumerate(paths[1:], 2)
                ],
            )
        return replace(usage, cost_usd=cost), output
