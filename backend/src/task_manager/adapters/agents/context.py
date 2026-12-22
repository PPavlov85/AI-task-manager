from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.test import TestModel

from task_manager.application.context import OUTPUTS, Context
from task_manager.application.contracts import Contract


class RoleGateway:
    def __init__(self, models: dict[str, Model]):
        self.models = models.copy()

    @property
    def remote(self) -> bool:
        return any(not isinstance(model, TestModel) for model in self.models.values())

    async def generate(self, context: Context) -> tuple[str, Contract]:
        model = self.models.get(context.model)
        if model is None:
            raise ValueError("unavailable role model")
        agent = Agent(
            model,
            output_type=OUTPUTS[context.role],
            instructions=context.instructions,
            retries=0,
        )
        response = await agent.run(context.payload)
        return response.response.model_name or "", response.output
