"""Linux checkout operations. Only the controller supplies a checkout root."""

import difflib
import os
import re
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from task_manager.application.context import digest, safe, selected

LIMIT = 32768
DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


class Conflict(Exception):
    """Keep the checkout intact for owner review."""


def git(root: Path, *args: str, timeout: float = 30) -> bytes:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "protocol.file.allow=always",
            *args,
        ],
        cwd=root,
        env={
            "PATH": os.defpath,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=timeout,
    ).stdout


def clone(source: Path, root: Path, base: str, branch: str) -> None:
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
        raise ValueError("full base SHA required")
    root.mkdir(mode=0o700)
    git(
        root,
        "clone",
        "--no-local",
        "--no-checkout",
        "--template=",
        "--config",
        "core.hooksPath=/dev/null",
        "--",
        str(source.resolve(strict=True)),
        ".",
    )
    git(root, "checkout", "-b", branch, base, "--")
    if git(root, "rev-parse", "HEAD").decode().strip() != base:
        raise Conflict("unexpected checkout base")


def permitted(name: str) -> bool:
    return (
        0 < len(name) <= 256
        and selected(name)
        and all(
            part not in ("", ".", "..") and part.isprintable()
            for part in name.split("/")
        )
        and not re.search(
            r"(?i)(?:^|/)(?:jenkinsfile|azure-pipelines\.ya?ml|bitbucket-pipelines\.ya?ml|kubeconfig|id_ecdsa|id_dsa|.*\.(?:p8|jks|keystore))$",
            name,
        )
    )


@dataclass(frozen=True)
class Document:
    text: str
    sha256: str


def document(raw: bytes) -> Document:
    if len(raw) > LIMIT:
        raise ValueError("file exceeds byte limit")
    value = safe(raw.decode())
    return Document(value, digest(value))


@contextmanager
def parent(
    root: Path, name: str, *, create_dirs: bool = False
) -> Iterator[tuple[int, str]]:
    if not permitted(name):
        raise PermissionError("path denied")
    *parts, leaf = name.split("/")
    fd = os.open(root, DIR)
    try:
        for part in parts:
            if create_dirs:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, leaf
    finally:
        os.close(fd)


def load(fd: int, leaf: str) -> tuple[Document, os.stat_result]:
    handle = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as stream:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("expected a regular file with one link")
        return document(stream.read(LIMIT + 1)), info


def read(root: Path, name: str) -> Document:
    with parent(root, name) as (fd, leaf):
        return load(fd, leaf)[0]


def create(root: Path, name: str, replacement: str) -> None:
    updated = document(replacement.encode())
    with parent(root, name, create_dirs=True) as (fd, leaf):
        handle = os.open(
            leaf, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
        with os.fdopen(handle, "wb") as stream:
            stream.write(updated.text.encode())


def patch(root: Path, name: str, expected: str, replacement: str) -> Document:
    if len(replacement) > LIMIT:
        raise ValueError("patch exceeds byte limit")
    updated = document(replacement.encode())
    with parent(root, name) as (fd, leaf):
        try:
            old, info = load(fd, leaf)
        except ValueError as error:
            raise Conflict("preimage no longer readable") from error
        if old.sha256 != expected:
            raise Conflict("preimage changed")
        staging = f".edit-{uuid4().hex}"
        handle = os.open(
            staging, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600, dir_fd=fd
        )
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(updated.text.encode())
                os.fchmod(handle, stat.S_IMODE(info.st_mode) & 0o777)
            try:
                current, now = load(fd, leaf)
            except ValueError as error:
                raise Conflict("preimage no longer readable") from error
            if (
                current != old
                or now.st_ino != info.st_ino
                or now.st_ctime_ns != info.st_ctime_ns
            ):
                raise Conflict("editor changed file during patch")
            os.replace(staging, leaf, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(staging, dir_fd=fd)
            except FileNotFoundError:
                pass
    return updated


def diff(root: Path, base: str, name: str) -> str:
    current = read(root, name)
    blob = f"{base}:{name}"
    if not git(root, "--literal-pathspecs", "ls-tree", "-z", base, "--", name):
        return "".join(
            difflib.unified_diff(
                [], current.text.splitlines(True), "/dev/null", "b/" + name
            )
        )
    if int(git(root, "cat-file", "-s", blob)) > LIMIT:
        raise ValueError("base file exceeds byte limit")
    original = document(git(root, "cat-file", "blob", blob))
    before, after = original.text.splitlines(True), current.text.splitlines(True)
    if max(len(before), len(after)) > 2048:
        raise ValueError("diff exceeds line limit")
    result = "".join(difflib.unified_diff(before, after, "a/" + name, "b/" + name))
    if len(result.encode()) > LIMIT:
        raise ValueError("diff exceeds byte limit")
    return result
