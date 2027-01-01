import os
import re
import selectors
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from task_manager.adapters.runner import packages
from task_manager.domain.fixture import ACCEPTANCE, MODULE, TEST, Candidate, Check

__all__ = ["IMAGE", "OUTPUT_LIMIT", "Check", "run"]

IMAGE = "python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
OUTPUT_LIMIT = 8192
COMMAND = "import sys; sys.path.insert(0, '/fixture'); import test_acceptance; test_acceptance.test_add()"


def _collect(
    process: subprocess.Popen[bytes], output: bytearray, timeout: float
) -> int:
    # Drain even after the cap so a noisy candidate cannot block on stdout.
    deadline = time.monotonic() + timeout
    assert process.stdout is not None
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise subprocess.TimeoutExpired(process.args, timeout)
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                return process.wait(timeout=deadline - time.monotonic())
            output.extend(chunk[: OUTPUT_LIMIT - len(output)])


@dataclass(frozen=True)
class Profile:
    image: str
    command: tuple[str, ...]
    web_tools: bool = False

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z0-9._/-]+@sha256:[0-9a-f]{64}", self.image):
            raise ValueError("image digest required")


FIXTURE = Profile(IMAGE, ("python", "-IB", "-c", COMMAND))


def run(candidate: Candidate, *, timeout: float = 10) -> Check:
    return execute(
        candidate.identity,
        {MODULE: candidate.module, TEST: ACCEPTANCE},
        FIXTURE,
        timeout,
    )


def execute(
    identity: str,
    sources: dict[str, bytes],
    profile: Profile,
    timeout: float,
    token: str | None = None,
) -> Check:
    if not 0 < timeout <= 30:
        raise ValueError("timeout must be in (0, 30]")
    if not os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock").startswith(
        "unix://"
    ):
        raise ValueError("fixture checks require a local Docker socket")
    token = token or uuid.uuid4().hex
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("invalid runner identity")
    name = f"fixture-{token}"
    output = bytearray()
    with TemporaryDirectory(dir="/tmp") as root:
        snapshot = Path(root) / "snapshot"
        snapshot.mkdir()
        snapshot.chmod(0o755)
        for filename, contents in sources.items():
            if Path(filename).is_absolute() or ".." in Path(filename).parts:
                raise ValueError("invalid snapshot path")
            file = snapshot / filename
            file.parent.mkdir(parents=True, exist_ok=True)
            for directory in file.parents:
                if directory == snapshot:
                    break
                directory.chmod(0o755)
            file.write_bytes(contents)
            file.chmod(0o444)

        # Empty client config prevents automatic injection of host proxy credentials.
        docker = ["docker", "--config", root]
        mounts: list[str] = []
        if profile.web_tools:
            tools = Path(root) / "tools"
            packages.stage(tools)
            mounts = ["--mount", f"type=bind,src={tools},dst=/tools,readonly"]
        args = [
            *docker,
            "run",
            "--rm",
            "--name",
            name,
            "--label",
            f"task-manager.runner={token}",
            "--pull=never",
            "--network=none",
            "--user=65534:65534",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=768m" if profile.web_tools else "--memory=128m",
            "--cpus=1",
            "--pids-limit=32",
            "--log-driver=none",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=256m,mode=1777"
            if profile.web_tools
            else "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
            *mounts,
            "--mount",
            f"type=bind,src={snapshot},dst=/fixture,readonly",
            "--workdir=/fixture",
            profile.image,
            *profile.command,
        ]
        env = {"PATH": os.defpath}
        if "DOCKER_HOST" in os.environ:
            env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
        with subprocess.Popen(
            args,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as process:
            try:
                status = _collect(process, output, timeout)
            except subprocess.TimeoutExpired:
                return Check(identity, 124, bytes(output), True)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                    retire(token)
    return Check(identity, status, bytes(output), False)


def retire(token: str) -> None:
    """Match both the exact name and label, then remove by immutable ID."""
    host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    if not host.startswith("unix://") or not re.fullmatch("[a-f0-9]{32}", token):
        raise PermissionError
    with TemporaryDirectory() as config:

        def docker(*args: str) -> str:
            return subprocess.check_output(
                ["docker", "--config", config, *args],
                text=True,
                env={"PATH": os.defpath, "DOCKER_HOST": host},
                stderr=subprocess.DEVNULL,
                timeout=12,
            ).strip()

        name = f"fixture-{token}"
        rows = docker(
            "ps",
            "-a",
            "--no-trunc",
            "--filter",
            f"name=^/{name}$",
            "--format",
            '{{.ID}} {{.Names}} {{.Label "task-manager.runner"}}',
        )
        if not rows:
            return
        parts = rows.split()
        if (
            len(parts) != 3
            or parts[1:] != [name, token]
            or not re.fullmatch("[0-9a-f]{64}", parts[0])
        ):
            raise PermissionError
        docker("rm", "-f", parts[0])
