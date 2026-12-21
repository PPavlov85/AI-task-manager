from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from task_manager.application.contracts import CheckedChange, PlanRevision, Ticket
from task_manager.domain.fixture import MODULE, Candidate, Check


class Workspace(Protocol):
    def snapshot(self) -> tuple[Candidate, bytes]: ...
    def patch(self, expected: str, source: str) -> Candidate: ...
    def commit(self, candidate: Candidate, base: bytes) -> str | None: ...
    def merge(self, candidate: Candidate, base: bytes, head: str) -> bool: ...


@dataclass(frozen=True)
class Roles:
    draft: Callable[[], PlanRevision]
    develop: Callable[[Ticket, int, str], str]
    assess: Callable[[Ticket, CheckedChange], tuple[bool, str]]


def execute(
    workspace: Workspace,
    roles: Roles,
    run: Callable[[Candidate], Check],
    ask: Callable[[str], str],
) -> str:
    original, base = workspace.snapshot()
    if original.module != b"def add(a, b):\n    return a - b\n":
        raise ValueError("Proof requires the unmodified synthetic fixture")
    plan = roles.draft()
    displayed = plan.model_dump_json(indent=2)
    print(displayed)
    token = f"approve {plan.revision} {sha256(displayed.encode()).hexdigest()[:12]}"
    if ask(f"Type {token} to approve the complete plan: ").strip() != token:
        return "REFUSED"
    if plan.model_dump_json(indent=2) != displayed:
        return "BLOCKED"
    ticket = plan.tickets[0]
    print("B WAITING")
    expected = original.identity
    feedback = ""
    for attempt in (1, 2):
        source = roles.develop(ticket, attempt, feedback)
        candidate = workspace.patch(expected, source)
        expected = candidate.identity
        check = run(candidate)
        if check.candidate_id != expected or check.exit_code in (125, 126, 127):
            return "BLOCKED"
        checked = CheckedChange(
            ticket_id=ticket.ticket_id,
            summary="Update addition",
            changed_paths=[MODULE],
            candidate_id=expected,
            source=source,
            exit_code=check.exit_code,
        )
        accepted, feedback = roles.assess(ticket, checked)
        print(
            f"A attempt {attempt} {expected[:12]} exit={check.exit_code} QA={'accept' if accepted else 'reject'}"
        )
        if accepted and check.exit_code == 0 and not check.timed_out:
            break
    else:
        return "BLOCKED"

    head = workspace.commit(candidate, base)
    if head is None:
        return "BLOCKED"
    token = f"merge {head}"
    if ask(f"Type {token} to simulate local merge: ").strip() != token:
        return "AWAITING_MERGE"
    return "MERGED" if workspace.merge(candidate, base, head) else "BLOCKED"
