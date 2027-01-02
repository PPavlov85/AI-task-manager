"""One constrained model request, with no executable tools or automatic retries."""

import json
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
from task_manager.application.context import Context, Usage, safe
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


class InvalidReview(Contract):
    reason: Literal["qa_length", "qa_format"]


async def review(client: http.AsyncClient, context: Context) -> tuple[Usage, Contract]:
    """Collect billing evidence before interpreting an untrusted verdict."""
    headers = {"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"]}
    options = context.generation.qa
    capabilities: set[str] = set()
    try:
        catalog = (
            (await client.get(BASE + "/models/user", headers=headers, timeout=10))
            .raise_for_status()
            .json()["data"]
        )
        capabilities = next(
            (
                set(m.get("supported_parameters") or [])
                for m in catalog
                if m["id"] == context.model
            ),
            set(),
        )
    except (http.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        # The existing connected worker protocol requires tools and tool_choice.
        pass
    payload = json.loads(context.payload)
    ticket = json.loads(payload["ticket"])
    ticket.pop("files", None)  # Original checkout excerpts predate the candidate.
    # Check evidence may include truncated diagnostics. Keep it as screened text.
    ticket.pop("findings", None)
    payload["ticket"] = ticket
    head = payload["workspace"]["candidate"]
    schema = Assessment.model_json_schema()
    schema["properties"]["candidate"]["enum"] = [head]
    body: dict[str, Any] = {
        "model": context.model,
        "max_tokens": options.max_tokens,
        "stream": False,
        "provider": {
            "data_collection": "deny",
            "require_parameters": True,
            "allow_fallbacks": False,
        },
        "usage": {"include": True},
        "messages": [
            {"role": "system", "content": context.instructions},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    if options.effort != "auto" and "reasoning" in capabilities:
        body["reasoning"] = {"effort": options.effort}
    native = {"response_format", "structured_outputs"} <= capabilities
    if native:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "assessment", "strict": True, "schema": schema},
        }
    else:
        body["tools"] = [
            {
                "type": "function",
                "function": {"name": "assessment", "parameters": schema},
            }
        ]
        body["tool_choice"] = {"type": "function", "function": {"name": "assessment"}}
    start = monotonic()
    response = await client.post(BASE + "/chat/completions", headers=headers, json=body)
    response.raise_for_status()
    data = response.json()
    stats = data.get("usage") or {}
    amount = stats.get("cost")
    cost = (
        Decimal(str(amount))
        if type(amount) in (float, int) and not stats.get("is_byok")
        else None
    )
    if cost is not None and (not cost.is_finite() or cost < 0):
        cost = None
    choices = data.get("choices")
    choice = (
        choices[0]
        if isinstance(choices, list)
        and len(choices) == 1
        and isinstance(choices[0], dict)
        else {}
    )
    finish = choice.get("finish_reason")
    details = stats.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    usage = Usage(
        "qa",
        context.model,
        stats.get("prompt_tokens"),
        stats.get("completion_tokens"),
        cost,
        int((monotonic() - start) * 1000),
        0,
        data.get("id"),
        finish
        if finish in ("length", "stop", "tool_calls", "content_filter", "error")
        else None,
        reasoning if type(reasoning) is int and reasoning >= 0 else None,
    )
    if finish == "length":
        return usage, InvalidReview(reason="qa_length")
    try:
        if finish not in ("stop", "tool_calls"):
            raise ValueError
        message = choice["message"]
        if native:
            raw = message["content"]
        else:
            (call,) = message["tool_calls"]
            if call["function"]["name"] != "assessment":
                raise ValueError
            raw = call["function"]["arguments"]
        result = Assessment.model_validate_json(raw)
        if (
            result.candidate != head
            or len(result.findings) > 1024
            or not safe(result.findings).strip()
        ):
            raise ValueError
        return usage, result
    except (KeyError, TypeError, ValueError):
        return usage, InvalidReview(reason="qa_format")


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
        event_hooks={"response": [capture]} if context.role != "qa" else {},
        trust_env=False,
        follow_redirects=False,
        timeout=45,
    ) as client:
        if context.role == "qa":
            return await review(client, context)
        options = context.generation.options(context.role)
        settings = OpenRouterModelSettings(
            max_tokens=options.max_tokens,
            openrouter_usage={"include": True},
            openrouter_provider={
                "require_parameters": True,
                "allow_fallbacks": False,
                "data_collection": "deny",
            },
        )
        if options.effort != "auto":
            settings["openrouter_reasoning"] = {"effort": options.effort}
        sdk = AsyncOpenAI(
            api_key=os.environ["OPENROUTER_API_KEY"],
            base_url=BASE,
            max_retries=0,
            http_client=client,
        )
        model = OpenRouterModel(
            context.model,
            provider=OpenRouterProvider(openai_client=sdk),
            settings=settings,
        )
        paths = context.edit_paths if context.role == "developer" else ()
        try:
            usage, output = await RoleGateway(
                {context.model: model},
                {
                    "developer": edit_schema(paths),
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
