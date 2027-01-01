"""Approved package catalog and real offline Docker compiler checks."""

import json
from pathlib import Path
from typing import Any

import pytest

from task_manager.adapters.postgres.architecture import validate_proposal
from task_manager.adapters.runner import packages, registry
from task_manager.adapters.runner.docker import Profile, execute
from task_manager.adapters.workspace.files import git
from task_manager.application.architecture import (
    WEB_PACKAGES,
    TaskDesign,
    UnsupportedBuild,
)
from task_manager.cli import create_fixture
from task_manager.domain.checks import Outcome

REACT = ["react@19.3.1", "react-dom@19.3.1", "typescript@5.9.3"]
VUE = ["vue@3.5.49", "typescript@5.9.3"]
TS = ["typescript@5.9.3", "dayjs@1.11.23"]


def test_catalog_is_locked() -> None:
    manifest = json.loads((packages.TOOLS / "package.json").read_text())
    lock = json.loads((packages.TOOLS / "package-lock.json").read_text())
    assert manifest["dependencies"] == lock["packages"][""]["dependencies"]
    assert manifest["devDependencies"] == lock["packages"][""]["devDependencies"]
    assert {f"{name}@{v}" for name, v in manifest["dependencies"].items()} == set(
        WEB_PACKAGES
    )
    assert len(packages.archives()) == len(lock["packages"]) - 1
    assert all(path.count("node_modules/") == 1 for path in lock["packages"] if path)


def test_build_scope() -> None:
    proposal: dict[str, Any] = {
        "architecture": {
            "summary": "React app",
            "work": {
                "T1": {
                    "path": "package.json",
                    "operation": "create",
                    "check": "web.install",
                    "packages": REACT,
                    "instructions": "Prepare dependencies",
                },
                "T2": {
                    "path": "src/main.tsx",
                    "operation": "create",
                    "check": "web.build",
                    "instructions": "Show home page",
                },
            },
        },
        "tickets": [
            {
                "ticket_id": name,
                "description": name,
                "acceptance_criteria": ["passes"],
                "dependencies": deps,
            }
            for name, deps in [("T1", []), ("T2", ["T1"])]
        ],
    }
    view: dict[str, Any] = {"files": [], "tickets": [], "version": 1, "completed": []}
    plan, _ = validate_proposal(proposal, view)
    spec = plan.work["T2"]
    assert (
        spec.packages == REACT
        and spec.references == {"package.json"}
        and spec.writable == {"src/main.tsx"}
    )
    for pins in (
        ["bad@1.2.3"],
        ["react@latest"],
        ["react-dom@19.3.1"],
        ["file:/tmp/untrusted"],
        ["react@19.3.1"] * 2,
    ):
        with pytest.raises(ValueError):
            TaskDesign.model_validate(
                {**plan.work["T1"].model_dump(), "packages": pins}
            )
    proposal["tickets"][1]["dependencies"] = []
    inferred, draft = validate_proposal(proposal, view)
    assert draft.tickets[1].dependencies == ["T1"]
    assert inferred.work["T2"].references == {"package.json"}
    with pytest.raises(UnsupportedBuild):
        validate_proposal(proposal, {**view, "keep_tickets": True})


def build(
    root: Path,
    entry: str,
    pins: list[str],
    sources: dict[str, str],
    extra: dict[str, Any] | None = None,
) -> Outcome:
    repo = create_fixture(root / "repo")
    data = {
        "private": True,
        "dependencies": dict(p.rsplit("@", 1) for p in pins),
        **(extra or {}),
    }
    sources = {**sources, "package.json": json.dumps(data)}
    for name, value in sources.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    git(repo, "add", "--", *sources)
    git(repo, "commit", "-m", "example")
    sha = git(repo, "rev-parse", "HEAD").decode().strip()
    result = registry.check(
        repo,
        sha,
        frozenset(sources),
        "web.install" if entry == "package.json" else "web.build",
        30,
        packages=tuple(pins),
        entry=entry,
    )
    assert not (repo / "node_modules").exists() and not (repo / "dist").exists()
    assert not git(repo, "status", "--porcelain")
    return result.outcome


@pytest.mark.docker
@pytest.mark.parametrize(
    "entry,pins,sources",
    [
        ("package.json", REACT, {}),
        (
            "src/index.tsx",
            REACT,
            {
                "src/index.tsx": 'import {createRoot} from "react-dom/client"; import {Card} from "./Card"; createRoot(document.body).render(<Card name="Trial"/>);',
                "src/Card.tsx": "export const Card = (props:{name:string}) => <p>{props.name}</p>",
            },
        ),
        (
            "src/main.ts",
            VUE,
            {
                "src/main.ts": 'import {createApp} from "vue"; import App from "./App.vue"; createApp(App).mount("#app");',
                "src/App.vue": '<script setup lang="ts">const message:string="Hello"</script><template><p>{{ message }}</p></template><style scoped>p{color:red}</style>',
            },
        ),
        (
            "src/today.ts",
            TS,
            {
                "src/today.ts": 'import dayjs from "dayjs"; export const today:string=dayjs().format();'
            },
        ),
    ],
)
def test_isolated_build(
    tmp_path: Path, entry: str, pins: list[str], sources: dict[str, str]
) -> None:
    assert build(tmp_path, entry, pins, sources) == Outcome.PASSED


@pytest.mark.docker
@pytest.mark.parametrize(
    "entry,sources,extra",
    [
        ("package.json", {}, {"scripts": {"postinstall": "exit 0"}}),
        ("package.json", {}, {"dependencies": {"dayjs": "file:../folder"}}),
        (
            "src/bad.ts",
            {"src/bad.ts": "export const numberValue: number = 'text';"},
            {},
        ),
        ("src/undesignated.js", {"src/undesignated.js": 'import "esbuild-wasm";'}, {}),
        ("src/missing.js", {"src/missing.js": 'import "./not-approved";'}, {}),
    ],
)
def test_rejected_build(
    tmp_path: Path, entry: str, sources: dict[str, str], extra: dict[str, Any]
) -> None:
    assert build(tmp_path, entry, TS, sources, extra) == Outcome.FAILED


@pytest.mark.docker
def test_build_container_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOST_SENTINEL", "private")
    code = """
const fs=require('node:fs'), assert=require('node:assert/strict');
assert.equal(process.getuid(),65534);
assert.deepEqual(fs.readdirSync('/sys/class/net'),['lo']);
assert(!fs.existsSync('/var/run/docker.sock'));
assert(!process.env.HOST_SENTINEL);
for(const mount of ['/tools','/fixture','/']) assert.throws(()=>fs.writeFileSync(mount+'/bad','x'));
assert(fs.readFileSync('/proc/mounts','utf8').split('\\n').some(line=>line.includes(' /tmp ') && line.includes('noexec')));
"""
    probe = Profile(registry.WEB_RUNNER.image, ("node", "-e", code), web_tools=True)
    assert execute("c" * 40, {}, probe, 10).exit_code == 0


def test_tampered_archive_blocks_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(packages, "CACHE", tmp_path)
    (tmp_path / next(iter(packages.archives()))).write_bytes(b"corrupt")
    assert build(tmp_path, "package.json", TS, {}) == Outcome.INFRASTRUCTURE
