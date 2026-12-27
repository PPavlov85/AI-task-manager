from dataclasses import dataclass
from enum import StrEnum


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    INFRASTRUCTURE = "infrastructure"


@dataclass(frozen=True)
class Evidence:
    candidate_sha: str
    check_id: str
    image_digest: str
    exit_code: int
    output_digest: str
    outcome: Outcome
    diagnostics: str = ""

    def require_candidate(self, sha: str | None) -> None:
        if self.candidate_sha != sha:
            raise ValueError("check evidence belongs to another commit")
