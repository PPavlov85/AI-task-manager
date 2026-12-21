import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic_ai import models
from pydantic_ai.models import Model

from task_manager import proof
from task_manager.adapters.runner.docker import Check
from task_manager.adapters.workspace.fixture import Candidate, capture
from task_manager.adapters.workspace.local_git import git
from task_manager.application.contracts import CheckedChange, Review, Ticket
from task_manager.cli import create_fixture


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def deny(*args: object) -> None:
        pytest.fail("unexpected network connection")

    monkeypatch.setattr(socket.socket, "connect", deny)
    return create_fixture(tmp_path)


def approve(prompt: str) -> str:
    assert not models.ALLOW_MODEL_REQUESTS
    return prompt.removeprefix("Type ").split(" to ")[0]


def remote_head(checkout: Path) -> bytes:
    return git(checkout.parent / "origin.git", "rev-parse", "refs/heads/develop")


def test_refuse(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = capture(checkout)
    base = remote_head(checkout)
    assert proof.prove(checkout, "success", lambda _: "no") == "REFUSED"
    assert capture(checkout) == before
    assert git(checkout, "status", "--porcelain") == b""
    assert remote_head(checkout) == base == git(checkout, "rev-parse", "HEAD")
    output = capsys.readouterr().out
    assert '"ticket_id": "B"' in output and "attempt" not in output


def test_changed_draft(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = proof.draft()
    monkeypatch.setattr(proof, "draft", lambda: plan)

    def change(prompt: str) -> str:
        plan.tickets[1].description = "Different scope"
        return approve(prompt)

    assert proof.prove(checkout, "success", change) == "BLOCKED"
    assert not git(checkout, "status", "--porcelain")


@pytest.mark.docker
@pytest.mark.parametrize(
    ("scenario", "expected", "attempts"),
    [
        ("success", "MERGED", 1),
        ("correct", "MERGED", 2),
        ("block", "BLOCKED", 2),
        ("defer", "AWAITING_MERGE", 1),
    ],
)
def test_flow(
    checkout: Path,
    scenario: str,
    expected: str,
    attempts: int,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = remote_head(checkout)
    calls = []
    propose = proof.propose

    def track(ticket: Ticket, mode: str, attempt: int) -> str:
        calls.append(ticket.ticket_id)
        return propose(ticket, mode, attempt)

    monkeypatch.setattr(proof, "propose", track)

    def answer(prompt: str) -> str:
        assert remote_head(checkout) == base
        if "merge " in prompt:
            assert scenario != "block"
            if scenario == "defer":
                return "no"
        return approve(prompt)

    assert (
        proof.prove(checkout, "success" if scenario == "defer" else scenario, answer)
        == expected
    )
    assert calls == ["A"] * attempts
    output = capsys.readouterr().out
    if scenario == "correct":
        assert "exit=0 QA=reject" in output
    if scenario == "block":
        assert output.count("exit=1 QA=accept") == 2
    if expected == "MERGED":
        assert remote_head(checkout) != base
        assert remote_head(checkout) == git(checkout, "rev-parse", "HEAD")
        assert "B READY" in output
    else:
        assert remote_head(checkout) == base
        assert "B READY" not in output


def test_wrong_check_identity(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def stale(candidate: Candidate) -> Check:
        return Check("other", 0, b"", False)

    monkeypatch.setattr(proof, "run", stale)
    assert proof.prove(checkout, "success", approve) == "BLOCKED"


def test_stale_review(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def passing(candidate: Candidate) -> Check:
        return Check(candidate.identity, 0, b"", False)

    def wrong_review(model: Model) -> Callable[[CheckedChange], Review]:
        return lambda change: Review(
            ticket_id=change.ticket_id,
            verdict="accept",
            findings=[],
            evidence_ids=["different candidate"],
        )

    monkeypatch.setattr(proof, "run", passing)
    monkeypatch.setattr(proof, "proof_qa", wrong_review)
    assert proof.prove(checkout, "success", approve) == "BLOCKED"
    assert remote_head(checkout) == git(checkout, "rev-parse", "HEAD")


def test_merge_drift(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = remote_head(checkout)

    def passing(candidate: Candidate) -> Check:
        return Check(candidate.identity, 0, b"", False)

    def edit(prompt: str) -> str:
        if prompt.startswith("Type merge "):
            (checkout / "calculator.py").write_text("# editor change")
        return approve(prompt)

    monkeypatch.setattr(proof, "run", passing)
    assert proof.prove(checkout, "success", edit) == "BLOCKED"
    assert remote_head(checkout) == base
