import os
import selectors
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from task_manager.adapters.workspace.fixture import ACCEPTANCE, MODULE, TEST, Candidate

IMAGE = "python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7"
OUTPUT_LIMIT = 8192
COMMAND = "import sys; sys.path.insert(0, '/fixture'); import test_acceptance; test_acceptance.test_add()"


@dataclass(frozen=True)
class Check:
    candidate_id: str
    exit_code: int
    output: bytes
    timed_out: bool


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


def run(candidate: Candidate, *, timeout: float = 10) -> Check:
    if not 0 < timeout <= 30:
        raise ValueError("timeout must be in (0, 30]")
    if not os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock").startswith(
        "unix://"
    ):
        raise ValueError("fixture checks require a local Docker socket")
    name = f"fixture-{uuid.uuid4().hex}"
    output = bytearray()
    with TemporaryDirectory(dir="/tmp") as root:
        snapshot = Path(root) / "snapshot"
        snapshot.mkdir()
        snapshot.chmod(0o755)
        for filename, contents in ((MODULE, candidate.module), (TEST, ACCEPTANCE)):
            file = snapshot / filename
            file.write_bytes(contents)
            file.chmod(0o444)

        # Empty client config prevents automatic injection of host proxy credentials.
        docker = ["docker", "--config", root]
        args = [
            *docker,
            "run",
            "--rm",
            "--name",
            name,
            "--pull=never",
            "--network=none",
            "--user=65534:65534",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=128m",
            "--cpus=1",
            "--pids-limit=32",
            "--log-driver=none",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
            "--mount",
            f"type=bind,src={snapshot},dst=/fixture,readonly",
            "--workdir=/fixture",
            IMAGE,
            "python",
            "-IB",
            "-c",
            COMMAND,
        ]
        with subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as process:
            try:
                status = _collect(process, output, timeout)
            except subprocess.TimeoutExpired:
                return Check(candidate.identity, 124, bytes(output), True)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                    subprocess.run(
                        [*docker, "rm", "-f", name],
                        check=True,
                        timeout=10,
                        stdout=subprocess.DEVNULL,
                    )
    return Check(candidate.identity, status, bytes(output), False)
