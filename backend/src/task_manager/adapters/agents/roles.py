from collections.abc import Callable

from pydantic_ai import Agent
from pydantic_ai.models import Model

from task_manager.application.context import PROMPTS
from task_manager.application.contracts import (
    Brief,
    ChangeReport,
    CheckedChange,
    Contract,
    PlanRevision,
    ProposedChange,
    Review,
    Ticket,
)


def manager(model: Model) -> Callable[[str], Brief]:
    agent = Agent(
        model,
        output_type=Brief,
        retries=0,
        instructions=PROMPTS["manager"],
    )

    def respond(message: str) -> Brief:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("expected a nonempty user message")
        return agent.run_sync(message).output

    return respond


def _handoff[I: Contract, O: Contract](
    model: Model, source: type[I], target: type[O], instructions: str
) -> Callable[[I], O]:
    agent = Agent(model, output_type=target, instructions=instructions, retries=0)

    def respond(value: I) -> O:
        if not isinstance(value, source):
            raise TypeError(f"expected {source.__name__}")
        payload = source.model_validate(value)
        result = agent.run_sync(payload.model_dump_json()).output
        if (
            isinstance(payload, (Ticket, ChangeReport))
            and isinstance(result, (ChangeReport, Review))
            and result.ticket_id != payload.ticket_id
        ):
            raise ValueError("response belongs to another ticket")
        return result

    return respond


def architect(model: Model) -> Callable[[Brief], PlanRevision]:
    return _handoff(
        model,
        Brief,
        PlanRevision,
        PROMPTS["architect"],
    )


def developer(model: Model) -> Callable[[Ticket], ChangeReport]:
    return _handoff(
        model,
        Ticket,
        ChangeReport,
        PROMPTS["developer"],
    )


def qa(model: Model) -> Callable[[ChangeReport], Review]:
    return _handoff(
        model,
        ChangeReport,
        Review,
        PROMPTS["qa"],
    )


def proof_developer(model: Model) -> Callable[[Ticket], ProposedChange]:
    return _handoff(
        model, Ticket, ProposedChange, "Propose a replacement for calculator.py."
    )


def proof_qa(model: Model) -> Callable[[CheckedChange], Review]:
    return _handoff(
        model,
        CheckedChange,
        Review,
        "Review the checked source and cite its candidate ID.",
    )
