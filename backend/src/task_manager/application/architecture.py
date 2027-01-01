"""Technical proposals are data. Only named controller checks may be selected."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from task_manager.application.contracts import Contract, Text, Ticket

# Only these controller-locked versions may be installed by an approved check.
WEB_PACKAGES = (
    "react@19.3.1",
    "react-dom@19.3.1",
    "vue@3.5.49",
    "typescript@5.9.3",
    "dayjs@1.11.23",
    "zod@4.6.7",
)
WEB_ENTRIES = (".tsx", ".jsx", ".ts", ".vue", ".js", ".mjs")
WEB_CHECKS = ("web.install", "web.build")


class UnsupportedBuild(ValueError):
    """The proposed build requires an unapproved package or missing source."""


ProjectFile = Annotated[
    Text,
    Field(
        max_length=256,
        pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*$",
    ),
]
Package = Annotated[
    Text,
    Field(
        max_length=128,
        pattern=r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*@[0-9]+\.[0-9]+\.[0-9]+$",
    ),
]


class TaskDesign(Contract):
    path: ProjectFile
    edit_files: list[ProjectFile] = Field(default_factory=list, max_length=3)
    read_files: list[ProjectFile] = Field(default_factory=list, max_length=64)

    packages: list[Package] = Field(default_factory=list, max_length=16)
    operation: Literal["create", "edit"]
    check: Literal[
        "calculator.ui",
        "calculator.api",
        "calculator.integration",
        "python.syntax",
        "python.unittest",
        "node.syntax",
        "node.test",
        "node.manifest",
        "web.static",
        "web.install",
        "web.build",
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
        if any(
            part.lower() == "node_modules" or len(part) > 96
            for name in self.writable | self.references
            for part in name.split("/")
        ):
            raise ValueError("Invalid project path")
        if self.check == "web.static" and not self.path.endswith((".html", ".css")):
            raise ValueError("HTML or CSS required")
        if self.check in WEB_CHECKS:
            if self.check == "web.install" and self.path != "package.json":
                raise ValueError("Root package.json required")
            if self.check == "web.build" and not self.path.endswith(WEB_ENTRIES):
                raise ValueError("Unsupported web entry")
            if len(set(self.packages)) != len(self.packages) or not set(
                self.packages
            ).issubset(WEB_PACKAGES):
                raise ValueError("Unsupported dependencies")
            if any(pkg.startswith("react-dom@") for pkg in self.packages) and not any(
                pkg.startswith("react@") for pkg in self.packages
            ):
                raise ValueError("React DOM requires React")
        elif self.check == "node.manifest":
            if self.path.split("/")[-1] != "package.json" or len(
                {p.rsplit("@", 1)[0] for p in self.packages}
            ) != len(self.packages):
                raise ValueError(
                    "Expected package.json and distinct pinned dependencies"
                )
        elif self.packages:
            raise ValueError("Declare packages only on a manifest ticket")
        if self.check == "node.test" and not self.path.endswith(
            (".test.js", ".test.mjs", ".test.cjs")
        ):
            raise ValueError("Node test file required")
        if self.check == "node.syntax" and not self.path.endswith(
            (".js", ".cjs", ".mjs")
        ):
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
