import hashlib
from dataclasses import dataclass

MODULE = "calculator.py"
TEST = "test_acceptance.py"
ACCEPTANCE = (
    b"from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
)
MAX_SOURCE = 65536


@dataclass(frozen=True)
class Candidate:
    module: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.module, bytes):
            raise TypeError("expected immutable module bytes")
        if len(self.module) > MAX_SOURCE:
            raise ValueError("fixture module too large")

    @property
    def identity(self) -> str:
        return hashlib.sha256(ACCEPTANCE + self.module).hexdigest()


@dataclass(frozen=True)
class Check:
    candidate_id: str
    exit_code: int
    output: bytes
    timed_out: bool
