"""Technical proposals are data. Only named controller checks may be selected."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from task_manager.application.contracts import Contract, Text, Ticket

RootFile = Annotated[Text, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")]


class TaskDesign(Contract):
    path: RootFile
    edit_files: list[RootFile] = Field(default_factory=list, max_length=3)
    read_files: list[RootFile] = Field(default_factory=list, max_length=64)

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

    @property
    def writable(self) -> frozenset[str]:
        return frozenset([self.path, *self.edit_files])

    @property
    def references(self) -> frozenset[str]:
        # Older approved calculator designs already include this check input.
        required = {"server.js"} if self.check == "calculator.integration" else set()
        return frozenset(required.union(self.read_files) - self.writable)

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
        paths = [self.path, *self.edit_files, *self.read_files]
        if len(set(paths)) != len(paths):
            raise ValueError("duplicate or contradictory access")
        for extra in self.edit_files:
            if not (
                self.check == "calculator.integration"
                and extra == "server.js"
                or self.check.startswith("python.")
                and extra.endswith(".py")
            ):
                raise ValueError("extra edits must be covered by the check")
        return self


class Architecture(Contract):
    summary: Annotated[Text, Field(max_length=2048)]
    work: dict[str, TaskDesign] = Field(min_length=1, max_length=64)


class Proposal(Contract):
    architecture: Architecture
    tickets: list[Ticket] = Field(min_length=1, max_length=64)


class Clarification(Contract):
    question: Annotated[Text, Field(max_length=1000)]
