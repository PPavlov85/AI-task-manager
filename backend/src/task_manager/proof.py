"""Scripted and opt-in live roles share one local approval and verification flow."""

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from pydantic_ai import models
from pydantic_ai.models.test import TestModel as Script

from task_manager.adapters.agents.openrouter import Trial, TrialError
from task_manager.adapters.agents.roles import (
    architect,
    manager,
    proof_developer,
    proof_qa,
)
from task_manager.adapters.runner.docker import run
from task_manager.adapters.workspace.fixture import (
    ACCEPTANCE,
    MODULE,
    TEST,
    apply_patch,
    capture,
)
from task_manager.adapters.workspace.local_git import git
from task_manager.application.contracts import (
    Brief,
    CheckedChange,
    PlanRevision,
    ProposedChange,
    Review,
    Ticket,
)


def draft() -> PlanRevision:
    brief = manager(
        Script(
            custom_output_args={
                "goal": "Fix addition and document it",
                "requirements": ["Keep the acceptance test unchanged"],
            }
        )
    )("Fix the calculator and document addition.")
    return architect(
        Script(
            custom_output_args={
                "revision": 1,
                "tickets": [
                    {
                        "ticket_id": "A",
                        "description": "Fix addition",
                        "acceptance_criteria": [
                            "add(2, 3) returns 5",
                            "Use addition for arbitrary operands",
                        ],
                        "dependencies": [],
                    },
                    {
                        "ticket_id": "B",
                        "description": "Document addition",
                        "acceptance_criteria": ["add has a docstring"],
                        "dependencies": ["A"],
                    },
                ],
            }
        )
    )(brief)


def propose(ticket: Ticket, scenario: str, attempt: int) -> str:
    # A constant passes the example but violates the general requirement.
    expression = "a + b"
    if scenario == "block":
        expression = "a * b" if attempt == 1 else "a / b"
    elif scenario == "correct" and attempt == 1:
        expression = "5"
    change = proof_developer(
        Script(
            custom_output_args={
                "ticket_id": ticket.ticket_id,
                "changed_paths": [MODULE],
                "summary": f"Return {expression}",
                "replacement": f"def add(a, b):\n    return {expression}",
            }
        )
    )(ticket)
    if change.changed_paths != [MODULE]:
        raise ValueError("unexpected patch target")
    return change.replacement + "\n"


def review(change: CheckedChange) -> bool:
    general = "return 5" not in change.source
    verdict = proof_qa(
        Script(
            custom_output_args={
                "ticket_id": change.ticket_id,
                "verdict": "accept" if general else "reject",
                "findings": [] if general else ["Remove hardcoded result"],
                "evidence_ids": [change.candidate_id],
            }
        )
    )(change)
    return verdict.verdict == "accept" and verdict.evidence_ids == [change.candidate_id]


def prove(checkout: Path, scenario: str, ask: Callable[[str], str] = input) -> str:
    with models.override_allow_model_requests(False):
        state = _execute(checkout, scenario, ask)
    return _summary(state)


def _summary(state: str) -> str:
    print(
        f"Manager summary: A {state}, B {'READY' if state == 'MERGED' else 'WAITING'}"
    )
    return state


def prove_live(checkout: Path, trial: Trial, ask: Callable[[str], str] = input) -> str:
    return _summary(_execute(checkout, "live", ask, trial))


def _live_draft(trial: Trial) -> PlanRevision:
    brief = trial.call(
        "manager",
        Brief,
        "In calculator.py, add(a,b) must return a + b for arbitrary numbers. Require add(2,3) == 5. Keep test_acceptance.py unchanged. Document add in a second ticket.",
    )
    plan = trial.call(
        "architect",
        PlanRevision,
        "Plan exactly two tickets: A implements add(a,b) as a + b with no dependencies and must pass add(2,3) == 5, B documents add and depends on A. Revision 1. Brief: "
        + brief.model_dump_json(),
    )
    if [(t.ticket_id, t.dependencies) for t in plan.tickets] != [
        ("A", []),
        ("B", ["A"]),
    ]:
        raise TrialError("Plan outside synthetic proof scope")
    return plan


def _execute(
    checkout: Path, scenario: str, ask: Callable[[str], str], trial: Trial | None = None
) -> str:
    original = capture(checkout)
    base = git(checkout, "rev-parse", "HEAD").strip()
    if trial is not None and original.module != b"def add(a, b):\n    return a - b\n":
        raise TrialError("Live proof requires the unmodified synthetic fixture")
    plan = draft() if trial is None else _live_draft(trial)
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
        if trial is None:
            source = propose(ticket, scenario, attempt)
        else:
            change = trial.call(
                "developer",
                ProposedChange,
                "Return only the full calculator.py replacement as plain Python, no fences. Original: def add(a,b): return a-b. "
                + ticket.model_dump_json()
                + feedback,
            )
            if change.ticket_id != ticket.ticket_id or change.changed_paths != [MODULE]:
                return "BLOCKED"
            source = change.replacement + "\n"
        candidate = apply_patch(checkout, MODULE, expected, source)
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
        if trial is None:
            accepted = review(checked)
        else:
            verdict = trial.call(
                "qa",
                Review,
                "Verify general addition and Docker test exit 0. Cite exactly the candidate_id in evidence_ids. "
                + ticket.model_dump_json()
                + checked.model_dump_json(),
            )
            if verdict.ticket_id != ticket.ticket_id or verdict.evidence_ids != [
                expected
            ]:
                return "BLOCKED"
            accepted = verdict.verdict == "accept"
            feedback = (
                " Prior attempt and QA: "
                + checked.model_dump_json()
                + verdict.model_dump_json()
            )
            print("QA evidence", expected, verdict.verdict, "exit", check.exit_code)
        print(
            f"A attempt {attempt} {expected[:12]} exit={check.exit_code} QA={'accept' if accepted else 'reject'}"
        )
        if accepted and check.exit_code == 0 and not check.timed_out:
            break
    else:
        return "BLOCKED"

    if (
        capture(checkout) != candidate
        or git(checkout, "rev-parse", "HEAD").strip() != base
    ):
        return "BLOCKED"
    git(checkout, "commit", "-m", "Fix addition", "--", MODULE)
    head = git(checkout, "rev-parse", "HEAD").decode().strip()
    remote = checkout.parent / "origin.git"
    if (
        git(checkout, "show", f"{head}:{MODULE}") != candidate.module
        or git(checkout, "show", f"{head}:{TEST}") != ACCEPTANCE
    ):
        return "BLOCKED"
    token = f"merge {head}"
    if ask(f"Type {token} to simulate local merge: ").strip() != token:
        return "AWAITING_MERGE"
    if (
        git(remote, "rev-parse", "refs/heads/develop").strip() != base
        or git(checkout, "rev-parse", "HEAD").decode().strip() != head
        or capture(checkout) != candidate
    ):
        return "BLOCKED"
    git(checkout, "push", "-q", str(remote), f"{head}:refs/heads/develop")
    if git(remote, "rev-parse", "refs/heads/develop").decode().strip() != head:
        return "BLOCKED"
    return "MERGED"
