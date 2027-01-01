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
        assert discussion.PROJECT_FILES in body["messages"][0]["content"]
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
        ("src/../../bad.js", "node.syntax"),
        ("src/.github/evil.js", "node.syntax"),
        ("node_modules/example/a.js", "node.syntax"),
        ("src/secret/key.js", "node.syntax"),
        ("src/main.js", "node.test"),
        ("package.json", "web.static"),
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
        files["index.html"] = ui or b"<h1>Test</h1>"
        result = execute("a" * 40, files, PROFILES[profile], 10)
        assert not result.timed_out
        return result.exit_code

    assert run("calculator.api", SERVER) == 0
    assert run("calculator.api", SERVER.replace(b"a+b", b"a-b")) == 1
    placeholder = SERVER.replace(b"require('fs').readFileSync('index.html')", b"'API'")
    assert run("calculator.api", placeholder) == 1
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


def test_diagnostics_never_replay_untrusted_output() -> None:
    from task_manager.adapters.runner.calculator import describe, failure_codes

    raw = b"failed:page\nfailed:request\nfailed:private-text\nprivate-text"
    codes = failure_codes(raw)
    assert codes == "page,request"
    detail = describe("calculator.integration", "failed", codes + ",private-text")
    assert detail and "GET /" in detail and "numeric fields a and b" in detail
    assert "private-text" not in detail
    assert describe("calculator.integration", "passed", codes) is None
    legacy = describe("calculator.integration", "failed", "")
    assert legacy and "No detailed assertion" in legacy and "POST /api/sum" in legacy


def test_extra_permissions_require_a_direct_dependency_and_a_matching_check() -> None:
    data: dict[str, Any] = {
        "tickets": [
            {
                "ticket_id": "T1",
                "description": "API",
                "acceptance_criteria": ["sum"],
                "dependencies": [],
            },
            {
                "ticket_id": "T2",
                "description": "UI",
                "acceptance_criteria": ["use API"],
                "dependencies": ["T1"],
            },
        ],
        "architecture": {
            "summary": "Calculator",
            "work": {
                "T1": {
                    "path": "server.js",
                    "operation": "edit",
                    "check": "calculator.api",
                    "instructions": "Serve API",
                },
                "T2": {
                    "path": "index.html",
                    "operation": "edit",
                    "check": "calculator.integration",
                    "instructions": "Use API",
                },
            },
        },
    }
    view = {
        "completed": [],
        "tickets": [],
        "version": 1,
        "files": ["server.js", "index.html", "other.js"],
    }
    design, _ = validate_proposal(data, view)
    assert design.work["T2"].read_files == ["server.js"]
    assert design.work["T2"].writable == {"index.html"}
    task = data["architecture"]["work"]["T2"]
    for names in [
        ["../server.js"],
        ["index.html"],
        ["other.js"],
        ["server.js", "server.js"],
    ]:
        task["edit_files"] = names
        with pytest.raises(ValueError):
            validate_proposal(data, view)
    task["edit_files"] = ["server.js"]
    design, _ = validate_proposal(data, view)
    assert design.work["T2"].writable == {"index.html", "server.js"}
    assert not design.work["T2"].references
    data["tickets"][1]["dependencies"] = []
    with pytest.raises(ValueError):
        validate_proposal(data, view)


def test_validate_all_replacements_before_writing() -> None:
    from task_manager.adapters.workspace.files import document
    from task_manager.worker.candidate import changes
    from task_manager.worker.roles import Edit, Replacement

    docs = {"index.html": document(UI)}
    for path in ["server.js", "index.html"]:
        with pytest.raises(PermissionError):
            changes(
                Edit(
                    path="index.html",
                    replacement="change",
                    additional=[Replacement(path=path, replacement="other")],
                ),
                docs,
            )
    assert not changes(Edit(path="index.html", replacement=UI.decode()), docs)


@pytest.mark.parametrize(
    "reply,reason",
    [
        (" ", "developer_format"),
        ("```html\n<p>page</p>\n```", "developer_format"),
        ("é" * 17000, "developer_size"),
        ("password = 'sentinel'", "developer_filtered"),
    ],
)
def test_rejected_replacement_is_safe(reply: str, reason: str) -> None:
    from task_manager.adapters.workspace.files import document
    from task_manager.worker.candidate import InvalidReplacement, changes
    from task_manager.worker.roles import Edit, Replacement

    edit = Edit(
        path="index.html",
        replacement="updated",
        additional=[Replacement(path="server.js", replacement=reply)],
    )
    with pytest.raises(InvalidReplacement) as exc:
        changes(edit, {"index.html": document(UI), "server.js": document(SERVER)})
    assert str(exc.value) == reason


def test_project_key_budget() -> None:
    info = {"limit": 2, "limit_remaining": 1.98}
    discussion.check_key_budget(info, Decimal(200) / 100)
    discussion.check_key_budget(info, Decimal(3))
    with pytest.raises(DiscussionDenied, match="provider_over_cap"):
        discussion.check_key_budget(info, Decimal("0.10"))
    cases: list[tuple[dict[str, object], str]] = [
        ({"limit": None}, "provider_uncapped"),
        ({"limit_remaining": 0}, "provider_exhausted"),
        ({"limit_reset": "monthly"}, "provider_reset"),
        ({"limit_remaining": None}, "key_check"),
        ({"limit_remaining": "NaN"}, "key_check"),
        ({"limit_remaining": 3}, "key_check"),
    ]
    for override, reason in cases:
        with pytest.raises(DiscussionDenied, match=reason):
            discussion.check_key_budget({**info, **override}, Decimal(2))


def test_nested_plan_permissions() -> None:
    work: dict[str, dict[str, Any]] = {
        "T1": {
            "path": "package.json",
            "check": "node.manifest",
            "packages": ["react@19.2.0"],
        },
        "T2": {"path": "src/sum.mjs", "check": "node.syntax"},
        "T3": {"path": "tests/sum.test.mjs", "check": "node.test"},
        "T4": {"path": "public/style.css", "check": "web.static"},
    }
    proposal: dict[str, Any] = {
        "architecture": {
            "summary": "Layout",
            "work": {
                k: {**spec, "instructions": "build", "operation": "create"}
                for k, spec in work.items()
            },
        },
        "tickets": [
            {
                "ticket_id": k,
                "description": "build",
                "acceptance_criteria": ["passes"],
                "dependencies": ["T2"] if k == "T3" else [],
            }
            for k in work
        ],
    }
    view: dict[str, Any] = {
        "files": ["index.html", "server.js"],
        "completed": [],
        "tickets": [],
        "version": 1,
    }
    design, _ = validate_proposal(proposal, view)
    assert design.work["T3"].references == {"src/sum.mjs"}
    assert design.work["T3"].writable == {"tests/sum.test.mjs"}
    changes = proposal["architecture"]["work"]
    for bad in [
        {"operation": "edit"},
        {"path": "src/sum.mjs/nested.css"},
        {"path": "public/.env"},
    ]:
        with pytest.raises(ValueError):
            validate_proposal(
                {
                    **proposal,
                    "architecture": {
                        "summary": "Layout",
                        "work": {**changes, "T4": {**changes["T4"], **bad}},
                    },
                },
                view,
            )
    for packages in [["react@latest"], ["foo@1.2.3", "foo@2.0.0"], ["file:../folder"]]:
        changes["T1"]["packages"] = packages
        with pytest.raises(ValueError):
            validate_proposal(proposal, view)


@pytest.mark.docker
def test_web_checks() -> None:
    def run(profile: str, files: dict[str, bytes]) -> int:
        return execute("b" * 40, files, PROFILES[profile], 10).exit_code

    assert run("web.static", {"public/help.html": b"<main>Help</main>"}) == 0
    assert run("web.static", {"public/a.css": b"body {color: red}"}) == 0
    assert run("web.static", {"public/a.css": b"body {color: red"}) != 0
    tests = {
        "src/sum.mjs": b"export const add=(a,b)=>a+b",
        "tests/sum.test.mjs": b"import test from 'node:test'; import assert from 'node:assert';import {add} from '../src/sum.mjs';test('sum',()=>assert.equal(add(2,3),5))",
    }
    assert run("node.test", tests) == 0
    assert (
        run("node.test", {**tests, "src/sum.mjs": b"export const add=(a,b)=>a-b"}) != 0
    )
    assert run("node.test", {"tests/empty.test.js": b"// no tests"}) != 0
    manifest = {
        "package.json": b'{"dependencies":{"react":"19.2.0"}}',
        "approved.json": b'{"react":"19.2.0"}',
    }
    assert run("node.manifest", manifest) == 0
    assert run("node.manifest", {**manifest, "approved.json": b"{}"}) != 0
    assert (
        run(
            "node.manifest",
            {**manifest, "package.json": b'{"scripts":{"install":"x"}}'},
        )
        != 0
    )
