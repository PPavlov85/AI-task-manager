"""Local scripted planning adapter. Never opens a provider connection."""

import json

from pydantic_ai.models.test import TestModel

from task_manager.adapters.agents.context import RoleGateway
from task_manager.application.context import Context, Usage
from task_manager.application.contracts import Brief, Contract, PlanRevision, Ticket


class OfflinePlanning:
    remote = False

    async def generate(self, context: Context) -> tuple[Usage, Contract]:
        output: Contract
        if context.role == "manager":
            message = json.loads(context.payload)["message"]
            output = Brief(
                goal=message,
                requirements=message.splitlines()
                if all(line.strip() for line in message.splitlines())
                else [message],
            )
        elif context.role == "architect":
            brief = Brief.model_validate_json(context.payload)
            output = PlanRevision(
                revision=1,
                tickets=[
                    Ticket(
                        ticket_id=f"T{i}",
                        description=req,
                        acceptance_criteria=[req],
                        dependencies=[],
                    )
                    for i, req in enumerate(brief.requirements, 1)
                ],
            )
        else:
            raise ValueError
        model = TestModel(custom_output_args=output.model_dump())
        return await RoleGateway({context.model: model}).generate(context)
