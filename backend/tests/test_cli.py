import subprocess
import sys
from pathlib import Path

import pytest

from task_manager.cli import create_fixture


def test_independent_checkouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated"))
    runs = set()
    for _ in range(2):
        checkout = Path(subprocess.check_output(["task-manager"], text=True).strip())
        runs.add(checkout.parent)
        assert checkout.parent.parent == tmp_path
        remote = checkout.parent / "origin.git"
        monkeypatch.delenv("GIT_DIR", raising=False)

        def git(*args: str, cwd: Path = checkout) -> str:
            return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()

        assert git("remote", "get-url", "origin") == str(remote)
        assert git("-C", str(remote), "rev-parse", "--is-bare-repository") == "true"
        assert git("rev-parse", "HEAD") == git(
            "-C", str(remote), "rev-parse", "develop"
        )
        assert git("status", "--porcelain") == ""
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=checkout,
            text=True,
            check=False,
            capture_output=True,
        )
        assert result.returncode == 1
        assert "assert -1 == 5" in result.stdout
        assert "1 failed" in result.stdout
    assert len(runs) == 2


def test_refuse_nonempty_and_symlink(tmp_path: Path) -> None:
    sentinel = tmp_path / ".keep"
    sentinel.write_text("safe")
    with pytest.raises(ValueError, match="empty"):
        create_fixture(tmp_path)
    assert sentinel.read_text() == "safe"
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="symbolic"):
        create_fixture(link)


def test_failed_setup_only_removes_owned_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    neighbour = tmp_path / "neighbour"
    neighbour.mkdir()
    sentinel = neighbour / "keep"
    sentinel.write_text("safe")
    destination = tmp_path / "empty"
    destination.mkdir()
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        create_fixture(destination)
    assert list(destination.iterdir()) == []
    assert sentinel.read_text() == "safe"
