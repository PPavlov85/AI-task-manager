from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Items = Annotated[list[Text], Field(min_length=1)]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, revalidate_instances="always"
    )


class Brief(Contract):
    goal: Text
    requirements: Items


class Ticket(Contract):
    ticket_id: Text
    description: Text
    acceptance_criteria: Items
    dependencies: list[Text]


class PlanRevision(Contract):
    revision: int = Field(gt=0)
    tickets: list[Ticket] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_dependencies(self) -> Self:
        graph = {ticket.ticket_id: ticket.dependencies for ticket in self.tickets}
        if len(graph) != len(self.tickets):
            raise ValueError("duplicate ticket ID")
        for dependencies in graph.values():
            if missing := set(dependencies).difference(graph):
                raise ValueError(f"missing dependencies: {sorted(missing)}")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as error:
            raise ValueError("cyclic dependencies") from error
        return self


class ChangeReport(Contract):
    ticket_id: Text
    summary: Text
    changed_paths: list[Text]


class Review(Contract):
    ticket_id: Text
    verdict: Literal["accept", "reject"]
    findings: list[Text]
    evidence_ids: Items


class ProposedChange(ChangeReport):
    replacement: Text


class CheckedChange(ChangeReport):
    candidate_id: Text
    exit_code: int
    source: Text
