"""Project defaults for each connected role, applied at request time."""

from typing import Literal

from pydantic import Field

from task_manager.application.contracts import Contract


class RoleOptions(Contract):
    max_tokens: int = Field(ge=256, le=65536)
    effort: Literal["auto", "low", "medium", "high"] = "auto"


class GenerationSettings(Contract):
    manager: RoleOptions = RoleOptions(max_tokens=2048)
    architect: RoleOptions = RoleOptions(max_tokens=16384)
    developer: RoleOptions = RoleOptions(max_tokens=12288)
    qa: RoleOptions = RoleOptions(max_tokens=4096, effort="low")
    retry_qa: bool = True

    def options(self, role: str) -> RoleOptions:
        return {
            "manager": self.manager,
            "architect": self.architect,
            "developer": self.developer,
            "qa": self.qa,
        }[role]
