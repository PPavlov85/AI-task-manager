import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2 as http
import pytest
from pydantic import SecretStr
from pydantic_ai import models

from task_manager.adapters.agents.openrouter import ROLES, Role, Trial, TrialError
from task_manager.application.contracts import Brief
from task_manager.cli import create_fixture
from task_manager.proof import draft, prove_live

IDS: dict[Role, str] = {
    r: (
        "google/gemma-4-26b-a4b-it:free"
        if r in ("manager", "developer")
        else "z-ai/glm-5.3:free"
    )
    for r in ROLES
}
KEY = SecretStr("synthetic-private-value")


class Router:
    status = 200
    cost: float | None = 0
    price = "0"
    remaining = 1
    calls = 0

    def __init__(self) -> None:
        self.plan = draft().model_dump()

    def respond(self, request: http.Request) -> http.Response:
        assert request.url.host == "openrouter.ai"
        if request.url.path.endswith("/key"):
            if self.status == 401:
                return http.Response(401, text=KEY.get_secret_value())
            return http.Response(
                200, json={"data": {"limit": 1, "limit_remaining": self.remaining}}
            )
        if request.url.path.endswith("/models"):
            return http.Response(
                200,
                json={
                    "data": [
                        {
                            "id": name,
                            "supported_parameters": ["tools", "tool_choice"],
                            "pricing": {"prompt": self.price, "completion": "0"},
                        }
                        for name in set(IDS.values())
                    ]
                },
            )
        self.calls += 1
        if self.status == 429:
            return http.Response(429, text=KEY.get_secret_value())
        body = json.loads(request.content)
        assert body["provider"]["allow_fallbacks"] is False
        assert body["provider"]["require_parameters"] is True
        assert body["provider"]["max_price"]["completion"] == 0
        assert body["model"] == IDS[ROLES[self.calls - 1]]
        assert KEY.get_secret_value() not in str(body)
        args: dict[str, Any]
        if self.calls == 1:
            args = {"goal": "Addition", "requirements": ["Fix addition"]}
        elif self.calls == 2:
            args = self.plan
        elif self.calls == 3:
            args = {
                "ticket_id": "A",
                "summary": "Fix",
                "changed_paths": ["calculator.py"],
                "replacement": "def add(a,b): return a+b",
            }
        else:
            import re

            identity = re.search(r"[a-f0-9]{64}", str(body["messages"]))
            assert identity
            args = {
                "ticket_id": "A",
                "verdict": "accept",
                "findings": [],
                "evidence_ids": [identity.group()],
            }
        return http.Response(
            200,
            json={
                "id": f"gen-{self.calls}",
                "provider": "Mock",
                "model": body["model"],
                "created": 1,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": body["tools"][0]["function"]["name"],
                                        "arguments": json.dumps(args),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 12,
                    "total_tokens": 62,
                    "cost": self.cost,
                },
            },
        )

    def trial(self, cap: int = 0) -> Trial:
        return Trial(Decimal(cap), KEY, IDS, transport=http.MockTransport(self.respond))


@pytest.mark.docker
def test_mocked_trial(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    router = Router()

    def approve(prompt: str) -> str:
        return prompt.removeprefix("Type ").split(" to ")[0]

    with models.override_allow_model_requests(True):
        assert prove_live(create_fixture(tmp_path), router.trial(), approve) == "MERGED"
    assert router.calls == 4
    output = capsys.readouterr().out
    assert "QA evidence" in output and "accept exit 0" in output
    assert '"request_id": "gen-4"' in output and '"cost_usd": 0' in output


@pytest.mark.parametrize("status", [401, 429])
def test_failure(status: int, capsys: pytest.CaptureFixture[str]) -> None:
    router = Router()
    router.status = status
    with models.override_allow_model_requests(True), pytest.raises(TrialError) as error:
        router.trial().call("manager", Brief, "test")
    output = capsys.readouterr().out
    assert str(status) in output
    assert KEY.get_secret_value() not in output + str(error.value)
    assert router.calls == (1 if status == 429 else 0)


def test_missing_cost(capsys: pytest.CaptureFixture[str]) -> None:
    router = Router()
    router.cost = None
    with (
        models.override_allow_model_requests(True),
        pytest.raises(TrialError, match="unknown"),
    ):
        router.trial().call("manager", Brief, "test")
    assert '"cost_usd": null' in capsys.readouterr().out


def test_exhausted() -> None:
    router = Router()
    router.remaining = 0
    with pytest.raises(TrialError, match="remaining"):
        router.trial(1).call("manager", Brief, "test")
    router.price = "0.01"
    with pytest.raises(TrialError, match="incompatible"):
        router.trial().call("manager", Brief, "test")
    assert router.calls == 0


def test_config(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(TrialError):
        Trial(Decimal("NaN"), KEY, IDS)
    with pytest.raises(TrialError):
        Trial(Decimal(0), KEY, {**IDS, "developer": "vendor/paid"})
    with pytest.raises(TrialError):
        Trial(Decimal(1), KEY, {r: "vendor/one" for r in ROLES})
    with pytest.raises(TrialError):
        Trial.from_env(False, "0")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(TrialError):
        Trial.from_env(True, "0")


@pytest.mark.parametrize("limit", ["time", "requests", "cost"])
def test_local_limit(limit: str) -> None:
    router = Router()
    trial = router.trial(1)
    if limit == "time":
        trial.seconds = 0
    elif limit == "requests":
        trial.requests = 6
    else:
        trial.spent = Decimal(1)
    with pytest.raises(TrialError, match="exhausted"):
        trial.call("manager", Brief, "test")
    assert router.calls == 0


def test_key_in_prompt() -> None:
    with pytest.raises(TrialError, match="Unsafe prompt"):
        Router().trial().call("manager", Brief, KEY.get_secret_value())


@pytest.mark.parametrize("price", [0, 0.012, None])
@pytest.mark.parametrize("case", ["single", "pair", "missing", "architect", "manager"])
def test_worker_inference(
    monkeypatch: pytest.MonkeyPatch, price: float | None, case: str
) -> None:
    import asyncio

    from pydantic_ai.exceptions import UnexpectedModelBehavior

    from task_manager.application.context import Context
    from task_manager.worker.roles import (
        Direction,
        Edit,
        InvalidEdit,
        Replacement,
        generate,
    )

    monkeypatch.setenv("OPENROUTER_API_KEY", KEY.get_secret_value())
    calls = []

    def respond(request: http.Request) -> http.Response:
        data = json.loads(request.content)
        calls.append(request.url.path)
        assert request.url.host == "openrouter.ai"
        assert data["provider"]["data_collection"] == "deny"
        assert data["provider"]["allow_fallbacks"] is False
        assert data["provider"]["require_parameters"] is True
        assert len(data["tools"]) == 1
        assert data.get("max_tokens", data.get("max_completion_tokens")) == {
            "architect": 16384,
            "manager": 2048,
        }.get(case, 12288)
        args = {"path": "a.py", "replacement": "a=1"}
        if case in ("architect", "manager"):
            assert set(data["tools"][0]["function"]["parameters"]["required"]) == {
                "decision",
                "guidance",
            }
            args = {"decision": "repair", "guidance": "Read the approved HTML file."}
        elif case != "single":
            schema = data["tools"][0]["function"]["parameters"]
            assert set(schema["required"]) == {"file_1", "file_2"}
            assert set(schema["properties"]) == {"file_1", "file_2"}
            args = {"file_1": "page"}
            if case == "pair":
                args["file_2"] = "server"
        return http.Response(
            200,
            json={
                "id": "gen-test",
                "provider": "Mock",
                "model": data["model"],
                "created": 1,
                "object": "chat.completion",
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 12,
                    "total_tokens": 62,
                    "cost": price,
                },
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": data["tools"][0]["function"]["name"],
                                        "arguments": json.dumps(args),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    role: Role = (
        "architect"
        if case == "architect"
        else "manager"
        if case == "manager"
        else "developer"
    )
    paths = ("index.html", "server.js") if case in ("pair", "missing") else ()
    with models.override_allow_model_requests(True):
        call = generate(
            Context(role, IDS[role], "edit", "{}", (), "p", "v", paths),
            transport=http.MockTransport(respond),
        )
        if case == "missing" and price is None:
            with pytest.raises(UnexpectedModelBehavior):
                asyncio.run(call)
            assert len(calls) == 1
            return
        usage, answer = asyncio.run(call)
    assert calls == ["/api/v1/chat/completions"]
    if case in ("architect", "manager"):
        assert answer == Direction(
            decision="repair", guidance="Read the approved HTML file."
        )
    elif case == "missing":
        assert isinstance(answer, InvalidEdit)
    elif case == "pair":
        assert answer == Edit(
            path="index.html",
            replacement="page",
            additional=[Replacement(path="server.js", replacement="server")],
        )
    else:
        assert answer == Edit(path="a.py", replacement="a=1")
    assert usage.cost_usd == (None if price is None else Decimal(str(price)))


@pytest.mark.parametrize(
    "case", ["success", "length", "wrong_head", "invalid", "unknown_charge", "tool"]
)
def test_bounded_review(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    import asyncio

    from task_manager.application.context import Context
    from task_manager.worker.roles import Assessment, InvalidReview, generate

    monkeypatch.setenv("OPENROUTER_API_KEY", KEY.get_secret_value())
    head = "a" * 40
    payload = json.dumps(
        {
            "ticket": json.dumps(
                {"files": {"server.js": "STALE"}, "checks": ["passed"]}
            ),
            "workspace": {"candidate": head, "diff": {"server.js": "current"}},
        }
    )
    ctx = Context("qa", "mock/qa", "Review", payload, (), "p", "v")

    def reply(request: http.Request) -> http.Response:
        if request.method == "GET":
            features = (
                ["tools", "tool_choice"]
                if case == "tool"
                else ["structured_outputs", "response_format", "reasoning"]
            )
            return http.Response(
                200,
                json={"data": [{"id": "mock/qa", "supported_parameters": features}]},
            )
        body = json.loads(request.content)
        assert body["stream"] is False and body["max_tokens"] == 4096
        assert (
            body["provider"]["data_collection"] == "deny"
            and not body["provider"]["allow_fallbacks"]
        )
        assert "STALE" not in body["messages"][1]["content"]
        answer = json.dumps(
            {
                "candidate": head if case != "wrong_head" else "b" * 40,
                "verdict": "accept",
                "findings": "All checks pass.",
            }
        )
        message: dict[str, Any] = {
            "content": answer if case != "invalid" else "bad json"
        }
        finish = "length" if case == "length" else "stop"
        if case == "tool":
            assert (
                "reasoning" not in body
                and body["tool_choice"]["function"]["name"] == "assessment"
            )
            message = {
                "tool_calls": [
                    {"function": {"name": "assessment", "arguments": answer}}
                ]
            }
            finish = "tool_calls"
        else:
            assert body["reasoning"] == {"effort": "low"}
            schema = body["response_format"]["json_schema"]
            assert schema["strict"] and schema["schema"]["properties"]["candidate"][
                "enum"
            ] == [head]
        return http.Response(
            200,
            json={
                "id": "gen-test",
                "usage": {
                    "cost": None if case == "unknown_charge" else 0.023,
                    "prompt_tokens": 50,
                    "completion_tokens": 120,
                    "completion_tokens_details": {"reasoning_tokens": 17},
                },
                "choices": [{"finish_reason": finish, "message": message}],
            },
        )

    usage, result = asyncio.run(generate(ctx, transport=http.MockTransport(reply)))
    assert usage.reasoning_tokens == 17 and usage.request_id == "gen-test"
    assert usage.cost_usd == (None if case == "unknown_charge" else Decimal(".023"))
    if case in ("length", "wrong_head", "invalid"):
        assert isinstance(result, InvalidReview)
        assert result.reason == ("qa_length" if case == "length" else "qa_format")
    else:
        assert isinstance(result, Assessment) and result.candidate == head
