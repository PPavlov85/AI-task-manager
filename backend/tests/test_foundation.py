import ast
import subprocess
import sys
from pathlib import Path

import pytest

import task_manager

ROOT = Path(task_manager.__file__).parent


def test_layer_dependencies() -> None:
    for layer in ("domain", "application"):
        for path in (ROOT / layer).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                elif isinstance(node, ast.ImportFrom):
                    assert node.level == 0, path
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    if name.split(".")[0] in sys.stdlib_module_names:
                        continue
                    assert layer == "application" and (
                        name == "pydantic"
                        or name.startswith(
                            (
                                "pydantic.",
                                "task_manager.domain.",
                                "task_manager.application.",
                            )
                        )
                    ), (path, name)


@pytest.mark.parametrize(
    ("command", "setting", "value"),
    [
        ("task-manager-api", "TASK_MANAGER_API_PORT", "8081"),
        ("task-manager-worker", "TASK_MANAGER_WORKER_POLL_SECONDS", "7"),
    ],
)
def test_startup(
    command: str, setting: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(setting, value)
    assert value in subprocess.check_output(
        [command, "--check"] if command == "task-manager-worker" else [command],
        text=True,
    )


@pytest.mark.parametrize(
    "command", ["task-manager", "task-manager-api", "task-manager-worker"]
)
def test_redacted_failure(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "invalid-secret-sentinel"
    monkeypatch.setenv("TASK_MANAGER_CHECK_TIMEOUT", secret)
    result = subprocess.run([command], text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "TASK_MANAGER_CHECK_TIMEOUT" in result.stderr
    assert "redacted" in result.stderr
    assert secret not in result.stdout + result.stderr
