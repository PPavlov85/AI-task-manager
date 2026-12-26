from dataclasses import replace

import pytest

from task_manager.application.context import (
    MAX_BYTES,
    Request,
    Snapshot,
    build,
    safe,
    selected,
    versions,
)


def snapshot() -> Snapshot:
    prompt, policy = versions()
    return Snapshot(
        models={"developer": "vendor/model"},
        policy={"developer": ["patch", "read", "write"], "files": ["file.py"]},
        ticket_id="A",
        description="work",
        criteria=["ok"],
        files={"file.py": "α" * 9000},
        decisions=["approved decision"],
        prompt_version=prompt,
        policy_version=policy,
    )


def test_limits_and_denials() -> None:
    s = snapshot()
    r = Request(1, 1, 1, "developer")
    ctx = build(
        r, s, s.policy, ["unrelated"], ["prior finding"], ["other"], remote=False
    )
    assert "unrelated" not in ctx.payload and "other" not in ctx.payload
    assert "prior finding" in ctx.payload and "approved decision" in ctx.payload
    assert ctx.payload.count("α") == 512 and len(ctx.payload.encode()) < MAX_BYTES
    ctx.authorize("patch")
    with pytest.raises(PermissionError):
        ctx.authorize("write")
    with pytest.raises(PermissionError):
        build(r, s, s.policy, [], [], [], remote=True)
    with pytest.raises(ValueError, match="message"):
        build(replace(r, message="unrelated"), s, s.policy, [], [], [], remote=False)
    with pytest.raises(ValueError, match="model"):
        build(replace(r, role="qa"), s, s.policy, [], [], [], remote=False)
    s.files = {f"{i}.py": "x" * 1024 for i in range(20)}
    s.policy["files"] = list(s.files)
    with pytest.raises(ValueError, match="budget"):
        build(r, s, s.policy, [], [], [], remote=False)


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        "../escape",
        "docs/.git/config",
        "openrouter.env",
        "private.pem",
        "credentials.json",
        "key.secret",
        "/absolute",
    ],
)
def test_sensitive_paths(name: str) -> None:
    assert not selected(name)


@pytest.mark.parametrize(
    "value",
    [
        "api_key=example",
        "Authorization: Bearer synthetic",
        "Authorization: Basic placeholder",
        "Basic dXNlcjpwYXNz",
        "basic YTpiYw==",
        "BASIC YTpiYw",
        "Bearer synthetic",
        "key is sk-or-synthetic",
        "prefixsk-or-synthetic",
        "postgres://user:pass@localhost",
        "-----BEGIN PRIVATE KEY-----",
        "password: fake",
    ],
)
def test_sensitive_content(value: str) -> None:
    with pytest.raises(ValueError, match="sensitive") as error:
        safe(value)
    assert value not in str(error.value)


@pytest.mark.parametrize(
    "message",
    [
        "yes, thats it",
        "Build a basic calculator.",
        "Basic input validation",
        "ai-task-manager",
    ],
)
def test_ordinary_manager_language(message: str) -> None:
    assert safe(message) == message


def test_access_only_narrows_and_version_drift_stops() -> None:
    s = snapshot()
    r = Request(1, 1, 1, "developer")
    current = {**s.policy, "remote_models": ["vendor/model"]}
    with pytest.raises(PermissionError):
        build(r, s, current, [], [], [], remote=True)
    s.policy["remote_models"] = ["vendor/model"]
    assert build(r, s, current, [], [], [], remote=True).model == "vendor/model"
    with pytest.raises(PermissionError):
        build(r, s, {"developer": "read"}, [], [], [], remote=False)  # type: ignore[dict-item]
    s.prompt_version = "old"
    with pytest.raises(ValueError, match="version"):
        build(r, s, current, [], [], [], remote=False)
