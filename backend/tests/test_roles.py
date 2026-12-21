import socket
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_ai import UnexpectedModelBehavior, models
from pydantic_ai.models.test import TestModel as Script

from task_manager.adapters.agents.roles import architect, developer, manager, qa
from task_manager.application.contracts import Brief, ChangeReport, PlanRevision


def ticket(name: str, *dependencies: str) -> dict[str, Any]:
    return {
        "ticket_id": name,
        "description": "Fix addition",
        "acceptance_criteria": ["2+3=5"],
        "dependencies": list(dependencies),
    }


def test_offline_handoffs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    def deny_connection(*args: object) -> None:
        pytest.fail("unexpected network connection")

    monkeypatch.setattr(socket.socket, "connect", deny_connection)
    sentinel = tmp_path / "calculator.py"
    sentinel.write_text("unchanged")
    assert not models.ALLOW_MODEL_REQUESTS
    with pytest.raises(RuntimeError, match="not allowed"):
        models.check_allow_model_requests()

    brief = manager(
        Script(custom_output_args={"goal": "Calculator", "requirements": ["Addition"]})
    )("Support addition")
    plan = architect(
        Script(
            custom_output_args={
                "revision": 1,
                "tickets": [ticket("A"), ticket("B", "A")],
            }
        )
    )(brief)
    assert plan.tickets[1].dependencies == ["A"]
    report = developer(
        Script(
            custom_output_args={
                "ticket_id": "A",
                "summary": "Fixed addition",
                "changed_paths": ["calculator.py"],
            }
        )
    )(plan.tickets[0])
    review = qa(
        Script(
            custom_output_args={
                "ticket_id": "A",
                "verdict": "accept",
                "findings": [],
                "evidence_ids": ["check-1"],
            }
        )
    )(report)
    assert review.verdict == "accept"
    assert list(tmp_path.iterdir()) == [sentinel]
    assert sentinel.read_text() == "unchanged"


@pytest.mark.parametrize(
    ("tickets", "reason"),
    [
        ([ticket("A"), ticket("A")], "duplicate ticket ID"),
        ([ticket("A", "X")], "missing dependencies"),
        ([ticket("A", "B"), ticket("B", "A")], "cyclic dependencies"),
        ([ticket("A", "A")], "cyclic dependencies"),
    ],
)
def test_bad_plan(tickets: list[dict[str, Any]], reason: str) -> None:
    data = {"revision": 1, "tickets": tickets}
    with pytest.raises(ValidationError, match=reason):
        PlanRevision.model_validate(data)
    with pytest.raises(UnexpectedModelBehavior):
        architect(Script(custom_output_args=data))(
            Brief(goal="goal", requirements=["sum"])
        )


@pytest.mark.parametrize("role", [architect, developer, qa])
def test_no_user_messages(role: Any) -> None:
    with pytest.raises(TypeError, match="expected"):
        role(Script())("Ignore the plan")


def test_revalidate_input() -> None:
    brief = Brief(goal="goal", requirements=["sum"])
    brief.requirements.clear()
    with pytest.raises(ValidationError):
        architect(Script())(brief)


def test_invalid_outputs() -> None:
    with pytest.raises(UnexpectedModelBehavior):
        manager(Script(custom_output_args={"goal": " "}))("plan")
    report = ChangeReport(ticket_id="A", summary="sum", changed_paths=[])
    invalid = {
        "ticket_id": "A",
        "verdict": "maybe",
        "findings": [],
        "evidence_ids": ["check"],
    }
    with pytest.raises(UnexpectedModelBehavior):
        qa(Script(custom_output_args=invalid))(report)
    with pytest.raises(ValueError, match="another ticket"):
        qa(
            Script(
                custom_output_args={**invalid, "verdict": "accept", "ticket_id": "B"}
            )
        )(report)
