import subprocess
from pathlib import Path

import pytest

from task_manager.adapters.runner.docker import OUTPUT_LIMIT, run
from task_manager.adapters.workspace.fixture import (
    MODULE,
    TEST,
    Candidate,
    apply_patch,
    capture,
)
from task_manager.cli import create_fixture

FIX = "def add(a, b):\n    return a + b\n"


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    return create_fixture(tmp_path)


def test_refuse_edits(checkout: Path) -> None:
    original = capture(checkout)
    for path in (TEST, "../calculator.py", ".git/config", str(checkout / MODULE)):
        with pytest.raises(ValueError, match="only calculator"):
            apply_patch(checkout, path, original.identity, FIX)
    assert capture(checkout) == original
    module = checkout / MODULE
    module.write_text("# editor change")
    with pytest.raises(ValueError, match="preimage"):
        apply_patch(checkout, MODULE, original.identity, FIX)
    assert module.read_text() == "# editor change"
    (checkout / TEST).write_text("# bypass")
    with pytest.raises(ValueError, match="acceptance test"):
        capture(checkout)


@pytest.mark.parametrize("filename", [MODULE, TEST])
def test_refuse_links(checkout: Path, filename: str) -> None:
    target = checkout / filename
    outside = checkout.parent / "outside"
    target.rename(outside)
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="links"):
        capture(checkout)


@pytest.mark.docker
def test_red_green_and_frozen_qa(checkout: Path) -> None:
    baseline = capture(checkout)
    red = run(baseline)
    assert red.exit_code == 1 and b"AssertionError" in red.output, red
    candidate = apply_patch(checkout, MODULE, baseline.identity, FIX)
    assert candidate == capture(checkout)
    assert candidate.identity != red.candidate_id
    diff = subprocess.check_output(["git", "diff"], cwd=checkout)
    assert b"+    return a + b" in diff and TEST.encode() not in diff
    green = run(candidate)
    assert green.exit_code == 0 and not green.timed_out, green
    assert green.candidate_id == candidate.identity
    (checkout / MODULE).write_bytes(baseline.module)
    assert run(candidate) == green


@pytest.mark.docker
def test_isolation(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOST_SENTINEL", "private")
    (checkout / ".env").write_text("private")
    probe = """
import os
from pathlib import Path
assert os.getuid() == 65534
assert set(os.listdir('/fixture')) == {'calculator.py','test_acceptance.py'}
assert not Path('/var/run/docker.sock').exists()
assert 'HOST_SENTINEL' not in os.environ
assert set(os.listdir('/sys/class/net')) == {'lo'}
assert os.statvfs('/fixture').f_flag & os.ST_RDONLY
assert os.statvfs('/').f_flag & os.ST_RDONLY
Path('/tmp/result').write_text('ok')
"""
    result = run(apply_patch(checkout, MODULE, capture(checkout).identity, probe + FIX))
    assert result.exit_code == 0, result


@pytest.mark.docker
def test_timeout_and_output_limit() -> None:
    result = run(
        Candidate(b"print('x'*20000, flush=True)\nwhile True: pass\n"), timeout=3
    )
    assert result.timed_out and result.exit_code == 124, result
    assert result.output == b"x" * OUTPUT_LIMIT
