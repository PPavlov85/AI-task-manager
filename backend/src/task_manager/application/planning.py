from typing import Self

from pydantic import Field, model_validator

from task_manager.application.context import (
    MAX_BYTES,
    PROMPTS,
    Context,
    Gateway,
    Usage,
    encode,
    excerpt,
    safe,
    versions,
)
from task_manager.application.contracts import (
    Brief,
    Contract,
    PlanRevision,
    Text,
    Ticket,
)


class DiscussionDenied(PermissionError):
    """A Manager request rejected before inference, with a public reason code."""


class Version(Contract):
    expected_version: int = Field(gt=0, lt=2**63)


class Generation(Version):
    keep_tickets: bool = False
    revise_requirements: bool = False


class Message(Version):
    message: Text = Field(max_length=2048)

    @model_validator(mode="after")
    def valid(self) -> Self:
        safe(self.message)
        return self


class Edit(Version):
    tickets: list[Ticket]

    @model_validator(mode="after")
    def valid(self) -> Self:
        validate(PlanRevision(revision=1, tickets=self.tickets))
        return self


def validate(plan: PlanRevision) -> None:
    safe(plan.model_dump_json())
    for item in plan.tickets:
        if len(set(item.dependencies)) != len(item.dependencies):
            raise ValueError("duplicate dependency")


async def propose(
    gateway: Gateway, models: dict[str, str], history: list[str], message: str
) -> tuple[str, PlanRevision, list[Usage]]:
    # Planning is offline until remote inference has explicit policy and spend controls.
    if gateway.remote:
        raise PermissionError

    def context(role: str, payload: str) -> Context:
        if len(safe(payload).encode()) > MAX_BYTES:
            raise ValueError
        return Context(role, models[role], PROMPTS[role], payload, (), *versions())

    manager, answer = await gateway.generate(
        context(
            "manager",
            encode(
                {
                    "message": safe(message),
                    "thread": [excerpt(t, 512) for t in history[-8:]],
                }
            ),
        )
    )
    brief = Brief.model_validate(answer)
    reply = safe(brief.model_dump_json())
    architect, output = await gateway.generate(context("architect", reply))
    plan = PlanRevision.model_validate(output)
    validate(plan)
    return encode([message, reply]), plan, [manager, architect]
