"""Offline role routing and trusted calculator profiles."""

import asyncio
import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from task_manager.adapters.agents import discussion
from task_manager.adapters.postgres.architecture import validate_proposal
from task_manager.adapters.runner.docker import execute
from task_manager.adapters.runner.registry import PROFILES
from task_manager.application.planning import DiscussionDenied


def test_architect_route(monkeypatch: pytest.MonkeyPatch) -> None:
    client_type = httpx.AsyncClient
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            if request.url.path.endswith("/models/user"):
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "mock/architect",
                                "supported_parameters": ["response_format"],
                            }
                        ]
                    },
                )
            assert request.url.path.endswith("/key")
            return httpx.Response(
                200, json={"data": {"limit": 0.1, "limit_remaining": 0.07}}
            )
        body = json.loads(request.content)
        calls.append(body["model"])
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "usage": {"cost": 0.001},
                "choices": [{"message": {"content": "{}"}}],
            },
        )

    def client(**kw: Any) -> httpx.AsyncClient:
        return client_type(**kw, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    service = discussion.Manager(3, SecretStr("mock"), "unused", Decimal("0.1"))
    for role in ["manager", "architect"]:
        _, u = asyncio.run(
            service(
                3,
                json.dumps(
                    {
                        "generate_plan": role == "architect",
                        "planning_model": "mock/" + role,
                        "history": [],
                    }
                ),
            )
        )
        assert (u.role, u.model, u.cost_usd) == (role, "mock/" + role, Decimal("0.001"))
    with pytest.raises(DiscussionDenied):
        asyncio.run(service(4, "{}"))
    assert calls == ["mock/manager", "mock/architect"]


@pytest.mark.parametrize(
    "path,check",
    [
        ("../server.js", "node.syntax"),
        (".env", "node.syntax"),
        ("password.js", "node.syntax"),
        ("server.js", "shell"),
        ("index.html", "calculator.api"),
        ("server.js", "calculator.integration"),
    ],
)
def test_untrusted_design(path: str, check: str) -> None:
    with pytest.raises(ValueError):
        validate_proposal(
            {
                "tickets": [
                    {
                        "ticket_id": "T1",
                        "description": "A",
                        "acceptance_criteria": ["test"],
                        "dependencies": [],
                    }
                ],
                "architecture": {
                    "summary": "demo",
                    "work": {
                        "T1": {
                            "path": path,
                            "operation": "create",
                            "check": check,
                            "instructions": "do it",
                        }
                    },
                },
            },
            {"completed": [], "tickets": [], "version": 1, "files": []},
        )


SERVER = b"""
const http=require('node:http');
http.createServer((req,res)=>{
 if(req.method==='GET') return res.end(require('fs').readFileSync('index.html'));
 if(req.url!=='/api/sum')return res.writeHead(404).end();
 let data='';
 req.on('data',d=>data+=d);
 req.on('end',()=>{
  const {a,b}=JSON.parse(data);
  if(![a,b].every(Number.isFinite))return res.writeHead(400).end();
  res.end(JSON.stringify({sum:a+b}));
 });
}).listen(3000,'127.0.0.1');
"""
UI = b"""
<input id="number1"><input id="number2"><button id="calculate"></button><output id="result"></output>
<script>
const field=id=>document.getElementById(id);
field('calculate').addEventListener('click',async()=>{
 const result=await fetch('/api/sum',{method:'POST',body:JSON.stringify({a:field('number1').valueAsNumber,b:field('number2').valueAsNumber})});
 field('result').textContent=String((await result.json()).sum);
});
</script>"""


@pytest.mark.docker
def test_calculator_architecture() -> None:
    def run(profile: str, server: bytes, ui: bytes | None = None) -> int:
        files = {"server.js": server}
        if ui:
            files["index.html"] = ui
        result = execute("a" * 40, files, PROFILES[profile], 10)
        assert not result.timed_out
        return result.exit_code

    assert run("calculator.api", SERVER) == 0
    assert run("calculator.api", SERVER.replace(b"a+b", b"a-b")) == 1
    assert run("calculator.integration", SERVER, UI) == 0
    assert (
        run("calculator.integration", SERVER, UI.replace(b"/api/sum", b"/wrong")) == 1
    )


def test_existing_plan_does_not_request_new_tickets() -> None:
    fixed = discussion.architect_prompt({"keep_tickets": True})
    assert "design_template" in fixed and "T1" not in fixed
    assert "Use sequential" not in fixed
    assert "Use sequential" in discussion.architect_prompt({"keep_tickets": False})


def test_design_format_and_wrappers() -> None:
    from task_manager.adapters.postgres.discussion import parse_architect

    schema = discussion.design_format(["T5", "T6"])["json_schema"]["schema"]
    variants = schema["properties"]["result"]["anyOf"]
    work = variants[1]["properties"]["architecture"]["properties"]["work"]
    assert work["required"] == ["T5", "T6"] and not work["additionalProperties"]
    data = {"question": "Use Node?"}
    for reply in [
        json.dumps({"result": data}),
        "\ufeff```JSON\n" + json.dumps(data) + "\n```",
    ]:
        assert parse_architect(reply) == data
    for invalid in ['{"question":', "{}{}", "text {}"]:
        with pytest.raises(json.JSONDecodeError):
            parse_architect(invalid)
