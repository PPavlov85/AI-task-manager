"""One bounded, sequential OpenRouter trial. No provider payloads in diagnostics."""

import asyncio
import json
import os
import re
import time
from decimal import Decimal
from typing import Literal

import httpx2 as http
from openai import AsyncOpenAI
from pydantic import SecretStr
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.tools import ToolDefinition

from task_manager.application.contracts import Contract

BASE = "https://openrouter.ai/api/v1"
type Role = Literal["manager", "architect", "developer", "qa"]
ROLES: tuple[Role, ...] = ("manager", "architect", "developer", "qa")


def _zero_price(pricing: dict[str, str]) -> bool:
    return {"prompt", "completion"} <= pricing.keys() and all(
        Decimal(str(value)) == 0 for value in pricing.values()
    )


class TrialError(Exception):
    """Only fixed, non-sensitive messages may reach the CLI."""


class Trial:
    def __init__(
        self,
        budget: Decimal,
        key: SecretStr,
        models: dict[Role, str],
        *,
        transport: http.AsyncBaseTransport | None = None,
    ):
        if not budget.is_finite() or budget < 0:
            raise TrialError("A finite nonnegative USD cap is required")
        if not key.get_secret_value().strip():
            raise TrialError("Set OPENROUTER_API_KEY locally")
        if (
            set(models) != set(ROLES)
            or len(set(models.values())) < 2
            or any(
                not re.fullmatch(r"[a-z0-9._-]+/[A-Za-z0-9._-]+(?::free)?", name)
                or name.startswith("openrouter/")
                for name in models.values()
            )
        ):
            raise TrialError(
                "Configure four role IDs with at least two distinct vendor/model values"
            )
        if budget == 0 and not all(m.endswith(":free") for m in models.values()):
            raise TrialError("Zero budget requires explicit :free model IDs")
        self.models = models.copy()
        self.key = key
        self.budget = budget
        self.spent = Decimal(0)
        self.transport = transport
        self.requests = 0
        self.seconds = 120.0

    @classmethod
    def from_env(cls, live: bool, cap: str | None) -> "Trial":
        if not live or any(
            k in os.environ
            for k in (
                "CI",
                "GITHUB_ACTIONS",
                "GITLAB_CI",
                "BUILDKITE",
                "JENKINS_URL",
                "TF_BUILD",
            )
        ):
            raise TrialError("Live trials require --live outside CI")
        if not cap or not re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,6})?", cap):
            raise TrialError("Supply --budget-usd with a nonnegative decimal cap")
        return cls(
            Decimal(cap),
            SecretStr(os.environ.pop("OPENROUTER_API_KEY", "")),
            {role: os.getenv(f"OPENROUTER_{role.upper()}_MODEL", "") for role in ROLES},
        )

    async def _preflight(self, client: http.AsyncClient) -> None:
        response = await client.get(BASE + "/key")
        response.raise_for_status()
        data = response.json()["data"]
        if self.budget:
            limit = Decimal(str(data.get("limit")))
            remaining = Decimal(str(data.get("limit_remaining")))
            if (
                data.get("limit_reset") is not None
                or not limit.is_finite()
                or not remaining.is_finite()
                or not 0 < remaining <= limit <= self.budget
            ):
                raise TrialError(
                    "Require a non-resetting key with remaining credit capped at or below trial budget"
                )
        if self.requests == 0 or not self.budget:
            response = await client.get(BASE + "/models")
            response.raise_for_status()
            available = {
                m["id"]
                for m in response.json()["data"]
                if m["id"] in self.models.values()
                and {"tools", "tool_choice"} <= set(m.get("supported_parameters") or [])
                and (self.budget or _zero_price(m["pricing"]))
            }
            if not set(self.models.values()) <= available:
                raise TrialError("Unknown or incompatible OpenRouter model")

    def call[T: Contract](self, role: Role, target: type[T], prompt: str) -> T:
        if (
            self.requests >= 6
            or (self.budget and self.spent >= self.budget)
            or self.seconds <= 0
        ):
            raise TrialError("Trial limit exhausted")
        if self.key.get_secret_value() in prompt or "sk-or-" in prompt:
            raise TrialError("Unsafe prompt")
        start = time.monotonic()
        evidence: dict[str, object] = {
            "role": role,
            "model": self.models[role],
            "cost_usd": None,
            "request_id": None,
            "input_tokens": None,
            "output_tokens": None,
        }
        try:
            return asyncio.run(self._request(role, target, prompt, evidence))
        except TrialError:
            self.seconds = 0
            raise
        except Exception:  # noqa: BLE001 - prevent SDK errors leaking raw provider payloads
            self.seconds = 0
            raise TrialError(
                "Provider request or validation failed. Reconcile usage before retrying"
            ) from None
        finally:
            elapsed = time.monotonic() - start
            self.seconds = max(0, self.seconds - elapsed)
            evidence["elapsed_ms"] = round(elapsed * 1000)
            print(
                re.sub(
                    r"sk-or-[A-Za-z0-9_-]+",
                    "[redacted]",
                    json.dumps(evidence).replace(
                        self.key.get_secret_value(), "[redacted]"
                    ),
                )
            )

    async def _request[T: Contract](
        self, role: Role, target: type[T], prompt: str, evidence: dict[str, object]
    ) -> T:
        async def record(response: http.Response) -> None:
            evidence["status"] = response.status_code
            if response.request.method == "POST" and response.is_success:
                await response.aread()
                body = response.json()
                usage = body.get("usage") or {}
                evidence.update(
                    request_id=body.get("id"),
                    input_tokens=usage.get("prompt_tokens"),
                    output_tokens=usage.get("completion_tokens"),
                    cost_usd=usage.get("cost"),
                )
                if usage.get("is_byok"):
                    evidence["cost_usd"] = None
                    raise TrialError("BYOK cost unknown")

        key = self.key.get_secret_value()
        async with (
            asyncio.timeout(min(30, self.seconds)),
            http.AsyncClient(
                headers={"Authorization": f"Bearer {key}"},
                trust_env=False,
                follow_redirects=False,
                transport=self.transport,
                event_hooks={"response": [record]},
            ) as client,
        ):
            await self._preflight(client)
            sdk = AsyncOpenAI(
                api_key=key, base_url=BASE, max_retries=0, http_client=client
            )
            settings = OpenRouterModelSettings(
                max_tokens=1024,
                openrouter_usage={"include": True},
                openrouter_provider={
                    "require_parameters": True,
                    "allow_fallbacks": False,
                    "data_collection": "deny",
                },
            )
            if not self.budget:
                settings["openrouter_provider"]["max_price"] = {
                    "prompt": 0,
                    "completion": 0,
                    "request": 0,
                }
            model = OpenRouterModel(
                self.models[role],
                provider=OpenRouterProvider(openai_client=sdk),
                settings=settings,
            )
            # One request, one typed output and no executable model tools.
            self.requests += 1
            result = await model.request(
                [ModelRequest(parts=[UserPromptPart(prompt)])],
                settings,
                ModelRequestParameters(
                    output_mode="tool",
                    allow_text_output=False,
                    output_tools=[
                        ToolDefinition(
                            name="submit",
                            parameters_json_schema=target.model_json_schema(),
                            kind="output",
                        )
                    ],
                ),
            )
            if evidence["cost_usd"] is None:
                raise TrialError("Cost unknown. Stop and reconcile provider usage")
            cost = Decimal(str(evidence["cost_usd"]))
            if not cost.is_finite() or cost < 0:
                raise TrialError("Invalid cost")
            self.spent += cost
            if self.spent > self.budget:
                raise TrialError("Provider reported cost above cap")
            if (
                len(result.tool_calls) != 1
                or result.tool_calls[0].tool_name != "submit"
            ):
                raise TrialError("Expected one structured response")
            output = target.model_validate(result.tool_calls[0].args_as_dict())
            if key in output.model_dump_json() or "sk-or-" in output.model_dump_json():
                raise TrialError("Unsafe output")
            return output
