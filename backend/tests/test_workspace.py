import os
from pathlib import Path

import pytest

from task_manager.adapters.workspace import files
from task_manager.application.context import digest
from task_manager.cli import create_fixture


@pytest.mark.parametrize(
    "name",
    [
        "../other",
        "/etc/passwd",
        "a/../b",
        "./foo",
        "dir//file",
        ".git/config",
        ".github/workflows/job.yml",
        "openrouter.env",
        "credentials.json",
        "id_rsa",
        "key.pem",
        "Jenkinsfile",
        "bad\\name",
    ],
)
def test_denied(tmp_path: Path, name: str) -> None:
    with pytest.raises(PermissionError):
        files.read(tmp_path, name)
    with pytest.raises(PermissionError):
        files.patch(tmp_path, name, "", "new")


def test_links_and_limits(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = tmp_path / "other"
    target.write_text("outside")
    (root / "link").symlink_to(target)
    (root / "dir").symlink_to(tmp_path)
    os.link(target, root / "hard")
    for path in ("dir/other", "link", "hard"):
        with pytest.raises(OSError):
            files.read(root, path)
        with pytest.raises(OSError):
            files.patch(root, path, digest("outside"), "modified")
    assert target.read_text() == "outside"
    for content in ("x" * (files.LIMIT + 1), "password=sentinel", "binary\x00"):
        (root / "data").write_text(content)
        with pytest.raises(ValueError):
            files.read(root, "data")


def test_clone_pinned_and_hook_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = create_fixture(tmp_path / "owner")
    base = files.git(source, "rev-parse", "HEAD").decode().strip()
    (source / "calculator.py").write_text("# editor")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "post-checkout"
    marker = tmp_path / "ran"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    hook.chmod(0o755)
    config = tmp_path / "config"
    config.write_text(f"[core]\n hooksPath = {hooks}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_DIR", str(source / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(source))
    root = tmp_path / "ticket"
    files.clone(source, root, base, "feature/isolated")
    assert files.git(root, "rev-parse", "HEAD").decode().strip() == base
    assert files.git(root, "symbolic-ref", "--short", "HEAD") == b"feature/isolated\n"
    old = files.read(root, "calculator.py")
    assert "a - b" in old.text
    files.patch(root, "calculator.py", old.sha256, "updated\n")
    assert "+updated" in files.diff(root, base, "calculator.py")
    assert (source / "calculator.py").read_text() == "# editor"
    assert not marker.exists()


def test_editor_save_during_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file"
    path.write_text("before")
    old = files.read(tmp_path, "file")
    chmod = os.fchmod

    def save(fd: int, mode: int) -> None:
        chmod(fd, mode)
        path.write_text("manual edit")

    monkeypatch.setattr(os, "fchmod", save)
    with pytest.raises(files.Conflict):
        files.patch(tmp_path, "file", old.sha256, "replacement")
    assert path.read_text() == "manual edit"
    assert list(tmp_path.iterdir()) == [path]


def test_create_first_file(tmp_path: Path) -> None:
    files.git(tmp_path, "init")
    files.git(
        tmp_path,
        "-c",
        "user.name=Tester",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--allow-empty",
        "-m",
        "Init",
    )
    files.create(tmp_path, "index.html", "<main>Calculator</main>")
    assert "+<main>Calculator</main>" in files.diff(tmp_path, "HEAD", "index.html")
    with pytest.raises(FileExistsError):
        files.create(tmp_path, "index.html", "overwrite")
    with pytest.raises(PermissionError):
        files.create(tmp_path, "../escape", "bad")


def test_create_nested_files_without_following_symlinks(tmp_path: Path) -> None:
    files.create(tmp_path, "src/components/button.js", "export default 1")
    assert files.read(tmp_path, "src/components/button.js").text == "export default 1"
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "src" / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        files.create(tmp_path, "src/linked/inner/write.js", "bad")
    assert not list(outside.iterdir())
