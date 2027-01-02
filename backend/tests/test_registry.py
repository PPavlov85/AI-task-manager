import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from task_manager.adapters.runner import registry
from task_manager.adapters.runner.docker import IMAGE, Profile
from task_manager.adapters.workspace.files import git
from task_manager.cli import create_fixture
from task_manager.domain.checks import Outcome


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return create_fixture(tmp_path)


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").decode().strip()


def commit(repo: Path, source: str) -> str:
    (repo / "calculator.py").write_text(source)
    git(repo, "commit", "-am", "test candidate")
    return head(repo)


FILES = frozenset({"calculator.py"})


def test_refuse_untrusted_inputs(repo: Path) -> None:
    with pytest.raises(ValueError, match="unknown"):
        registry.check(repo, head(repo), FILES, "python -c pass", 5)
    with pytest.raises(ValueError, match="digest"):
        Profile("python:latest", ("python",))
    with pytest.raises(ValueError, match="SHA"):
        registry.check(repo, "HEAD", FILES, "fixture.add", 5)
    for name in (".git/config", ".env", "../outside"):
        with pytest.raises(ValueError, match="access denied"):
            registry.check(repo, head(repo), FILES | {name}, "fixture.add", 5)
    sha = commit(repo, "password = 'sentinel'")
    with pytest.raises(ValueError, match="sensitive"):
        registry.check(repo, sha, FILES, "fixture.add", 5)
    (repo / "calculator.py").unlink()
    (repo / "calculator.py").symlink_to("/etc/hosts")
    git(repo, "commit", "-am", "link")
    with pytest.raises(ValueError, match="regular"):
        registry.check(repo, head(repo), FILES, "fixture.add", 5)


@pytest.mark.docker
def test_frozen_isolation(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOST_SENTINEL", "private")
    red = head(repo)
    (repo / "private.txt").write_text("never mount")
    git(repo, "add", "private.txt")
    green = commit(
        repo,
        """
import os
from pathlib import Path
assert os.getuid()==65534
assert set(os.listdir('/sys/class/net'))=={'lo'}
assert not Path('/var/run/docker.sock').exists()
assert 'HOST_SENTINEL' not in os.environ
assert set(os.listdir('.'))=={'calculator.py','test_acceptance.py'}
assert int(Path('/proc/self/status').read_text().split('CapEff:')[1].split()[0],16)==0
try:
    Path('calculator.py').write_text('overwrite')
except OSError:
    pass
else:
    raise AssertionError
def add(a,b): return a+b
""",
    )
    (repo / "calculator.py").write_text("raise AssertionError")
    failed = registry.check(repo, red, FILES, "fixture.add", 10)
    assert failed.outcome == Outcome.FAILED and failed.exit_code == 1
    passed = registry.check(repo, green, FILES, "fixture.add", 10)
    assert passed.outcome == Outcome.PASSED and passed.exit_code == 0
    assert passed.candidate_sha == green and passed.check_id == "fixture.add"
    assert passed.image_digest == IMAGE.split("@")[1]
    assert passed.output_digest == sha256(b"").hexdigest()
    with pytest.raises(ValueError, match="another commit"):
        passed.require_candidate(red)


@pytest.mark.docker
def test_infrastructure_and_cleanup(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def containers() -> set[str]:
        return set(
            subprocess.check_output(
                ["docker", "ps", "-aq", "--filter", "name=fixture-"], text=True
            ).split()
        )

    before = containers()
    missing = Profile("python@sha256:" + "0" * 64, ("python", "-V"))
    monkeypatch.setattr(registry, "PROFILES", {**registry.PROFILES, "missing": missing})
    result = registry.check(repo, head(repo), FILES, "missing", 5)
    assert result.outcome == Outcome.INFRASTRUCTURE and result.exit_code == 125
    sha = commit(repo, "print('x'*20000,flush=True)\nwhile True: pass")
    timed = registry.check(repo, sha, FILES, "fixture.add", 3)
    assert timed.outcome == Outcome.TIMEOUT and timed.exit_code == 124
    assert timed.output_digest == sha256(b"x" * 8192).hexdigest()
    assert containers() <= before


@pytest.mark.docker
def test_discovery_requires_tests(repo: Path) -> None:
    empty = registry.check(repo, head(repo), FILES, "python.unittest", 10)
    assert empty.outcome == Outcome.FAILED
    (repo / "test_case.py").write_text(
        "import unittest\nclass Case(unittest.TestCase):\n    def test_one(self): self.assertEqual(1,1)\n"
    )
    git(repo, "add", "test_case.py")
    git(repo, "commit", "-m", "add test")
    actual = registry.check(
        repo, head(repo), FILES | {"test_case.py"}, "python.unittest", 10
    )
    assert actual.outcome == Outcome.PASSED


@pytest.mark.docker
def test_retire_owned_container() -> None:
    from uuid import uuid4

    from task_manager.adapters.runner.docker import retire

    for owned in (True, False):
        token = uuid4().hex
        name = "fixture-" + token
        cid = subprocess.check_output(
            [
                "docker",
                "create",
                "--pull=never",
                "--name",
                name,
                "--label",
                "task-manager.runner=" + (token if owned else "foreign"),
                IMAGE,
                "python",
                "-V",
            ],
            text=True,
        ).strip()
        try:
            if owned:
                retire(token)
                retire(token)
                assert not subprocess.check_output(
                    ["docker", "ps", "-aq", "--filter", "id=" + cid]
                )
            else:
                with pytest.raises(PermissionError):
                    retire(token)
                assert subprocess.check_output(
                    ["docker", "ps", "-aq", "--filter", "id=" + cid]
                )
        finally:
            subprocess.run(
                ["docker", "rm", "-f", cid], capture_output=True, check=False
            )


@pytest.mark.docker
def test_modular_server(repo: Path) -> None:
    from test_architecture import SERVER

    (repo / "src").mkdir()
    (repo / "src/app.js").write_bytes(SERVER)
    (repo / "server.js").write_text("require('./src/app.js')")
    git(repo, "add", "server.js", "src/app.js")
    git(repo, "commit", "-m", "modular service")
    names = frozenset({"server.js", "src/app.js"})
    assert (
        registry.check(repo, head(repo), names, "calculator.api", 10).outcome
        == Outcome.PASSED
    )
    with pytest.raises(ValueError, match="scope mismatch"):
        registry.check(
            repo, head(repo), names | {"calculator.py"}, "calculator.api", 10
        )


@pytest.mark.docker
def test_node_static_inputs(repo: Path) -> None:
    (repo / "index.html").write_text("<p>Test</p>")
    (repo / "styles.css").write_text("p{color:red}")
    (repo / "assets.test.js").write_text(
        "require('node:test')('assets',()=>{ for (const name of ['index.html','styles.css']) require('node:fs').readFileSync(name) })"
    )
    git(repo, "add", "index.html", "styles.css", "assets.test.js")
    git(repo, "commit", "-m", "test assets")
    names = frozenset({"index.html", "styles.css", "assets.test.js"})
    assert (
        registry.check(repo, head(repo), names, "node.test", 10).outcome
        == Outcome.PASSED
    )
