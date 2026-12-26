"""Technical proposals are data. Only named controller checks may be selected."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from task_manager.application.contracts import Contract, Text, Ticket


class TaskDesign(Contract):
    path: Annotated[Text, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")]
    operation: Literal["create", "edit"]
    check: Literal[
        "calculator.ui",
        "calculator.api",
        "calculator.integration",
        "python.syntax",
        "python.unittest",
        "node.syntax",
    ]
    instructions: Annotated[Text, Field(max_length=1024)]

    @model_validator(mode="after")
    def compatible(self) -> "TaskDesign":
        if self.check.startswith("python.") and not self.path.endswith(".py"):
            raise ValueError("Python file required")
        if self.check == "node.syntax" and not self.path.endswith(".js"):
            raise ValueError("JavaScript file required")
        if self.check.startswith("calculator.") and self.path != (
            "server.js" if self.check == "calculator.api" else "index.html"
        ):
            raise ValueError("wrong calculator target")
        return self


class Architecture(Contract):
    summary: Annotated[Text, Field(max_length=2048)]
    work: dict[str, TaskDesign] = Field(min_length=1, max_length=64)


class Proposal(Contract):
    architecture: Architecture
    tickets: list[Ticket] = Field(min_length=1, max_length=64)


class Clarification(Contract):
    question: Annotated[Text, Field(max_length=1000)]
