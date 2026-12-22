from decimal import Decimal
from time import monotonic_ns

from pydantic_ai import Agent, UsageLimits
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from task_manager.application.context import OUTPUTS, Context, Usage
from task_manager.application.contracts import Contract


class RoleGateway:
    def __init__(
        self, models: dict[str, Model], outputs: dict[str, type[Contract]] | None = None
    ):
        self.outputs = outputs or OUTPUTS
        self.models = models.copy()

    @property
    def remote(self) -> bool:
        return any(not isinstance(model, TestModel) for model in self.models.values())

    async def generate(self, context: Context) -> tuple[Usage, Contract]:
        model = self.models.get(context.model)
        if model is None:
            raise ValueError("unavailable role model")
        agent = Agent(
            model,
            output_type=self.outputs[context.role],
            instructions=context.instructions,
            retries=0,
        )
        start = monotonic_ns()
        response = await agent.run(
            context.payload, usage_limits=UsageLimits(request_limit=1)
        )
        elapsed = (monotonic_ns() - start) // 1_000_000
        stats = response.usage
        details = response.response.provider_details or {}
        reported = details.get("cost")
        cost = None
        if (
            stats.requests == 1
            and not details.get("is_byok")
            and isinstance(reported, (int, float, Decimal))
            and not isinstance(reported, bool)
        ):
            amount = Decimal(str(reported))
            if amount.is_finite() and amount >= 0:
                cost = amount
        usage = Usage(
            context.role,
            response.response.model_name or context.model,
            stats.input_tokens if not stats.unmeasured_requests else None,
            stats.output_tokens if not stats.unmeasured_requests else None,
            cost,
            elapsed,
            max(stats.requests - 1, 0),
            response.response.provider_response_id,
        )
        return usage, response.output
