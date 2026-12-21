"""Scripted and opt-in live roles share one local approval and verification flow."""

from collections.abc import Callable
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
from task_manager.adapters.runner.docker import run as docker_run
from task_manager.adapters.workspace.fixture import (
    MODULE,
)
from task_manager.adapters.workspace.local_git import LocalWorkspace
from task_manager.application.contracts import (
    Brief,
    CheckedChange,
    PlanRevision,
    ProposedChange,
    Review,
    Ticket,
)
from task_manager.application.workflow import Roles, execute
from task_manager.domain.fixture import Candidate, Check
from task_manager.settings import load_settings


def run(candidate: Candidate) -> Check:
    return docker_run(candidate, timeout=load_settings().check_timeout)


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
        roles = Roles(
            draft,
            lambda ticket, attempt, feedback: propose(ticket, scenario, attempt),
            lambda ticket, checked: (review(checked), ""),
        )
        state = execute(LocalWorkspace(checkout), roles, run, ask)
    return _summary(state)


def _summary(state: str) -> str:
    print(
        f"Manager summary: A {state}, B {'READY' if state == 'MERGED' else 'WAITING'}"
    )
    return state


def prove_live(checkout: Path, trial: Trial, ask: Callable[[str], str] = input) -> str:
    def develop(ticket: Ticket, attempt: int, feedback: str) -> str:
        change = trial.call(
            "developer",
            ProposedChange,
            "Return only the full calculator.py replacement as plain Python, no fences. Original: def add(a,b): return a-b. "
            + ticket.model_dump_json()
            + feedback,
        )
        if change.ticket_id != ticket.ticket_id or change.changed_paths != [MODULE]:
            raise TrialError("Unexpected patch target")
        return change.replacement + "\n"

    def assess(ticket: Ticket, checked: CheckedChange) -> tuple[bool, str]:
        expected = checked.candidate_id
        verdict = trial.call(
            "qa",
            Review,
            "Verify general addition and Docker test exit 0. Cite exactly the candidate_id in evidence_ids. "
            + ticket.model_dump_json()
            + checked.model_dump_json(),
        )
        if verdict.ticket_id != ticket.ticket_id or verdict.evidence_ids != [expected]:
            raise TrialError("Review does not match candidate")
        accepted = verdict.verdict == "accept"
        feedback = (
            " Prior attempt and QA: "
            + checked.model_dump_json()
            + verdict.model_dump_json()
        )
        print("QA evidence", expected, verdict.verdict, "exit", checked.exit_code)
        return accepted, feedback

    roles = Roles(lambda: _live_draft(trial), develop, assess)
    return _summary(execute(LocalWorkspace(checkout), roles, run, ask))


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
