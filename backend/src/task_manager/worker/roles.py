"""One constrained model request, with no executable tools or automatic retries."""

import os
from dataclasses import replace
from decimal import Decimal
from typing import Literal

import httpx2 as http
from openai import AsyncOpenAI
from pydantic import Field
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


class Assessment(Contract):
    candidate: str
    verdict: Literal["accept", "reject"]
    findings: str


async def generate(
    context: Context, *, transport: http.AsyncBaseTransport | None = None
) -> tuple[Usage, Contract]:
    # The SDK may omit a reported zero from provider_details.
    cost: Decimal | None = None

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
        usage, output = await RoleGateway(
            {context.model: model}, {"developer": Edit, "qa": Assessment}
        ).generate(context)
        return replace(usage, cost_usd=cost), output
