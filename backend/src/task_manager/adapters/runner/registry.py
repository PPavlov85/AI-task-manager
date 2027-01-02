"""Only controller-owned profiles select commands and images."""

import json
import re
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from task_manager.adapters.runner import web
from task_manager.adapters.runner.calculator import API, NODE, failure_codes
from task_manager.adapters.runner.docker import FIXTURE, IMAGE, Profile, execute
from task_manager.adapters.workspace.files import LIMIT, document, git, permitted
from task_manager.application.architecture import WEB_ENTRIES, WEB_PACKAGES
from task_manager.domain.checks import Evidence, Outcome
from task_manager.domain.fixture import ACCEPTANCE, MODULE, TEST

CALCULATOR_UI = """
from html.parser import HTMLParser
from pathlib import Path

class Calculator(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = 0
        self.button = False
        self.result = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'input' and values.get('type', 'text') in ('number', 'text'):
            self.fields += 1
        if tag == 'button' or (tag == 'input' and values.get('type') in ('button', 'submit')):
            self.button = True
        if tag == 'output' or any(key in (values.get('id') or '').lower() for key in ('sum', 'result', 'output')):
            self.result = True

page = Calculator()
page.feed(Path("index.html").read_text())
page.close()
assert page.fields >= 2 and page.button and page.result
"""

WEB_RUNNER = Profile(NODE, ("node", "/tools/build.cjs"), web_tools=True)

PROFILES = MappingProxyType(
    {
        "fixture.add": FIXTURE,
        "node.syntax": Profile(NODE, ("node", "-e", web.NODE_SYNTAX)),
        "node.test": Profile(NODE, ("node", "-e", web.NODE_TEST)),
        "node.manifest": Profile(IMAGE, ("python", "-IB", "-c", web.MANIFEST)),
        "web.install": WEB_RUNNER,
        "web.build": WEB_RUNNER,
        "web.static": Profile(IMAGE, ("python", "-IB", "-c", web.STATIC)),
        "calculator.api": Profile(NODE, ("node", "-e", API, "api")),
        "calculator.integration": Profile(NODE, ("node", "-e", API, "integration")),
        "calculator.ui": Profile(IMAGE, ("python", "-IB", "-c", CALCULATOR_UI)),
        "python.syntax": Profile(
            IMAGE,
            (
                "python",
                "-IB",
                "-c",
                "from pathlib import Path\nfor p in Path('.').rglob('*.py'): compile(p.read_bytes(), str(p), 'exec')",
            ),
        ),
        "python.unittest": Profile(
            IMAGE,
            (
                "python",
                "-IB",
                "-c",
                (
                    "import unittest\n"
                    "suite = unittest.defaultTestLoader.discover('/fixture')\n"
                    "result = unittest.TextTestRunner().run(suite)\n"
                    "raise SystemExit(0 if result.testsRun and result.wasSuccessful() else 1)"
                ),
            ),
        ),
    }
)


def snapshot(
    root: Path, sha: str, names: frozenset[str], check_id: str, deadline: float
) -> dict[str, bytes]:
    def read_git(*args: str) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return git(root, *args, timeout=remaining)

    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha):
        raise ValueError("full candidate SHA required")
    if read_git("cat-file", "-t", sha).strip() != b"commit":
        raise ValueError("candidate must be a commit")
    if check_id in ("calculator.api", "calculator.integration"):
        expected = {"server.js"}
        if check_id == "calculator.integration":
            expected.add("index.html")
        if (
            not expected <= names
            or len(names) > len(expected) + 64
            or not all(n.endswith((".js", ".cjs", ".mjs")) for n in names - expected)
        ):
            raise ValueError("calculator service scope mismatch")
    elif check_id == "node.test":
        if (
            not 0 < len(names) <= 65
            or not any(
                n.endswith((".test.js", ".test.mjs", ".test.cjs")) for n in names
            )
            or not all(
                n.endswith((".js", ".cjs", ".mjs", ".css", ".html"))
                or Path(n).name == "package.json"
                for n in names
            )
        ):
            raise ValueError("Expected Node tests and approved dependencies")
    elif check_id == "web.install":
        if names != {"package.json"}:
            raise ValueError("Root package.json required")
    elif check_id == "web.build":
        if (
            not 2 <= len(names) <= 65
            or "package.json" not in names
            or not all(
                n == "package.json" or n.endswith((*WEB_ENTRIES, ".css", ".cjs"))
                for n in names
            )
        ):
            raise ValueError("Expected root manifest and approved web sources")
    elif check_id == "web.static":
        if len(names) != 1 or not next(iter(names)).endswith((".html", ".css")):
            raise ValueError("Expected a web asset")
    elif check_id == "node.manifest":
        if len(names) != 1 or Path(next(iter(names))).name != "package.json":
            raise ValueError("Expected a package manifest")
    elif check_id == "node.syntax":
        if len(names) != 1 or not next(iter(names)).endswith((".js", ".cjs", ".mjs")):
            raise ValueError("one JavaScript file required")
    elif check_id == "calculator.ui":
        if names != {"index.html"}:
            raise ValueError("calculator.ui requires index.html")
    elif not 0 < len(names) <= 64 or not any(name.endswith(".py") for name in names):
        raise ValueError("select 1-64 files including Python source")
    result = {}
    for name in sorted(names):
        if not permitted(name):
            raise PermissionError("restricted snapshot path")
        entry = read_git("--literal-pathspecs", "ls-tree", "-z", sha, "--", name)
        if not entry.startswith((b"100644 blob ", b"100755 blob ")):
            raise ValueError("expected regular committed file")
        blob = entry.split(b"\t", 1)[0].split()[2].decode()
        if int(read_git("cat-file", "-s", blob)) > LIMIT:
            raise ValueError("source exceeds check limit")
        contents = read_git("cat-file", "blob", blob)
        document(contents)
        result[name] = contents
    if check_id == "calculator.api":
        # Verify the static route before a dependent UI ticket runs.
        result["index.html"] = (
            b"<!doctype html><title>Calculator contract fixture</title>"
        )
    if check_id == "fixture.add":
        if MODULE not in result or result.get(TEST, ACCEPTANCE) != ACCEPTANCE:
            raise ValueError("expected the trusted fixture")
        result = {MODULE: result[MODULE], TEST: ACCEPTANCE}
    return result


def check(
    root: Path,
    sha: str,
    names: frozenset[str],
    check_id: str,
    timeout: float,
    token: str | None = None,
    packages: tuple[str, ...] = (),
    entry: str | None = None,
) -> Evidence:
    profile = PROFILES.get(check_id)
    if profile is None:
        raise ValueError("unknown check profile")
    if not 0 < timeout <= 30:
        raise ValueError("invalid check timeout")
    deadline = time.monotonic() + timeout
    try:
        try:
            sources = snapshot(root, sha, names, check_id, deadline)
        except PermissionError:
            raise ValueError("snapshot access denied") from None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if check_id == "node.manifest":
            sources["approved.json"] = json.dumps(
                dict(p.rsplit("@", 1) for p in packages)
            ).encode()
        if profile.web_tools:
            if (
                not entry
                or entry not in sources
                or (check_id == "web.build" and not entry.endswith(WEB_ENTRIES))
                or not set(packages).issubset(WEB_PACKAGES)
            ):
                raise ValueError("Unapproved build inputs")
            sources[".approval.json"] = json.dumps(
                {
                    "entry": entry,
                    "dependencies": dict(p.rsplit("@", 1) for p in packages),
                }
            ).encode()
        result = execute(sha, sources, profile, remaining, token)
    except (TimeoutError, subprocess.TimeoutExpired):
        return Evidence(
            sha,
            check_id,
            profile.image.split("@")[1],
            124,
            sha256(b"").hexdigest(),
            Outcome.TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return Evidence(
            sha,
            check_id,
            profile.image.split("@")[1],
            125,
            sha256(b"").hexdigest(),
            Outcome.INFRASTRUCTURE,
        )
    if result.timed_out:
        outcome = Outcome.TIMEOUT
    elif result.exit_code in (125, 126, 127) or result.exit_code < 0:
        outcome = Outcome.INFRASTRUCTURE
    else:
        outcome = Outcome.FAILED if result.exit_code else Outcome.PASSED
    return Evidence(
        sha,
        check_id,
        profile.image.split("@")[1],
        result.exit_code,
        sha256(result.output).hexdigest(),
        outcome,
        failure_codes(result.output)
        if outcome == Outcome.FAILED
        and check_id in ("calculator.api", "calculator.integration")
        else "",
    )
