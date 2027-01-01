"""Explicit Playwright target. Requires the built SPA, Chromium and pinned Docker images."""

import asyncio
import json
import secrets
import shutil
import socket
import subprocess
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import ZipFile

import httpx
import pytest
import uvicorn
from playwright.async_api import BrowserContext, Page, async_playwright, expect
from pydantic import SecretStr
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from test_postgres import commit_file, isolated_database, migrate

from task_manager import api
from task_manager.adapters.github import PreflightError, Report, Target, pulls
from task_manager.adapters.postgres import engine
from task_manager.adapters.workspace import files
from task_manager.application.context import Context, Usage
from task_manager.application.contracts import Contract
from task_manager.domain.fixture import MODULE
from task_manager.settings import Settings
from task_manager.worker import autorun, candidate
from task_manager.worker.roles import Assessment, Edit

NAMES = ("alpha", "beta", "gamma", "delta")
JSON = dict[str, Any]
IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")


class World:
    """Only external boundaries are replaced. Git actually transfers and merges commits."""

    def __init__(self, root: Path):
        self.root = root
        self.strict = False
        self.green = False
        self.policy_reads = 0
        self.publication: list[tuple[str, str]] = []
        self.issues: dict[str, list[JSON]] = {n: [] for n in NAMES}
        self.cards: dict[str, list[JSON]] = {n: [] for n in NAMES}
        self.prs: dict[str, JSON] = {}
        self.merges: list[str] = []
        self.calls: Counter[tuple[str, str, str]] = Counter()
        self.tokens: list[str] = []
        self.trace: list[str] = []
        self.actions: list[str] = []
        for n in NAMES:
            path = root / n
            path.mkdir()
            files.git(path, "init", "--template=")
            files.git(path, "symbolic-ref", "HEAD", "refs/heads/develop")
            commit_file(path, MODULE, f"# {n}\ndef add(a,b): return a-b\n")

    def tip(self, n: str, ref: str = "HEAD") -> str:
        return files.git(self.root / n, "rev-parse", ref).decode().strip()

    async def preflight(self, target: Target, token: SecretStr) -> Report:
        if token.get_secret_value() != "synthetic-transport-only":
            raise PreflightError("credential_invalid")
        n = target.repository
        return Report(
            NAMES.index(n) + 1,
            "repo_" + n,
            "ref",
            self.tip(n),
            "PVT_" + n,
            "status",
            {},
            "personal",
            (),
        )

    def transfer(self, path: Path, token: SecretStr, command: str, *args: str) -> None:
        assert token.get_secret_value() == "synthetic-transport-only"
        url = args[-2]
        n = url.rsplit("/", 1)[1].removesuffix(".git")
        assert n in NAMES and command in ("fetch", "push")
        files.git(path, command, *args[:-2], str(self.root / n), args[-1])

    async def generate(self, ctx: Context) -> tuple[Usage, Contract]:
        data = json.loads(ctx.payload)
        if ctx.role == "architect":
            from task_manager.worker.roles import Direction

            assert len(data["attempts"]) == 4
            self.calls["gamma", "T1", "architect"] += 1
            return Usage(
                ctx.role, "script-architect", 1, 1, Decimal(".01"), 1, 0, None
            ), Direction(
                decision="ask_owner", guidance="Which input types should be supported?"
            )
        ticket = json.loads(data["ticket"])
        n = ticket["description"].split()[0]
        assert n in NAMES and all(
            other not in ctx.payload for other in NAMES if other != n
        )
        ticket_id = ticket["ticket_id"]
        key = (n, ticket_id, ctx.role)
        self.trace.append(n + "-" + ctx.role)
        self.calls[key] += 1
        attempt = self.calls[key]
        output: Contract
        if ctx.role == "developer":
            assert f"# {n}" in data["workspace"]["files"][MODULE]
            if attempt == 2:
                assert data["workspace"]["feedback"] == "Use readable spacing"
            source = (
                "def add(a,b): return a+b"
                if attempt == 1
                else "def add(a, b): return a + b"
            )
            if n == "gamma" and attempt == 5:
                assert "Support decimal inputs" in data["workspace"]["feedback"]
            if n == "gamma" and attempt > 2:
                source += f" # revision {attempt}"
            if ticket_id == "T2":
                source = 'def add(a, b):\n    """Sum two numbers."""\n    return a + b'
            output = Edit(path=MODULE, replacement=f"# {n}\n{source}\n")
        else:
            assert ctx.role == "qa" and ticket["checks"]
            head = data["workspace"]["candidate"]
            evidence = json.loads(ticket["checks"][0])
            assert evidence["candidate"] == head and evidence["outcome"] == "passed"
            assert "+def add" in data["workspace"]["diff"][MODULE]
            reject = n == "gamma" or (
                n == "alpha" and ticket_id == "T1" and attempt == 1
            )
            output = Assessment(
                candidate=head,
                verdict="reject" if reject else "accept",
                findings="Use readable spacing" if reject else "Verified",
            )
        return Usage(
            ctx.role, "script-" + ctx.role, 1, 1, Decimal(".01"), 1, 0, None
        ), output

    def github(self, req: httpx.Request) -> JSON:
        assert (
            req.url.host == "api.github.com"
            and req.headers["authorization"] == "Bearer synthetic-transport-only"
        )
        if req.method == "GET":
            assert req.url.path == "/repos/octo/beta/branches/develop/protection"
            self.policy_reads += 1
            return {
                "required_status_checks": {
                    "strict": self.strict,
                    "contexts": ["quality"],
                },
                "enforce_admins": {"enabled": True},
            }
        if req.method == "PUT":
            n = req.url.path.split("/")[3]
            pr = self.prs[n]
            assert (
                n not in self.merges
                and json.loads(req.content)["sha"] == pr["headRefOid"]
            )
            assert n == "alpha" or (n == "beta" and self.strict and self.green)
            files.git(
                self.root / n,
                *IDENTITY,
                "merge",
                "--no-ff",
                "-m",
                "fixture merge",
                pr["headRefOid"],
            )
            self.merges.append(n)
            pr.update(
                state="MERGED",
                mergeCommit={
                    "oid": self.tip(n),
                    "parents": {
                        "nodes": [{"oid": pr["baseRefOid"]}, {"oid": pr["headRefOid"]}]
                    },
                },
            )
            return {"merged": True}
        body = json.loads(req.content)
        v = body["variables"]
        query = body["query"].split("(")[0]
        payload = v.get("input", {})
        node = (
            v.get("repo")
            or v.get("id")
            or payload.get("repositoryId")
            or payload["projectId"]
        )
        n = node.split("_")[-1]
        assert n in NAMES
        self.trace.append(n + "-" + query)
        data: JSON = {}
        if query in ("query Issues", "query Items"):
            issues = query == "query Issues"
            rows = self.issues[n] if issues else self.cards[n]
            data = {
                "node": {
                    "issues" if issues else "items": {
                        "nodes": rows,
                        "pageInfo": {"hasNextPage": False},
                    }
                }
            }
        elif query == "mutation Issue":
            number = len(self.issues[n]) + 1
            assert n in payload["title"]
            issue = {
                "id": f"I{number}_{n}",
                "number": number,
                "fullDatabaseId": str(100 * (NAMES.index(n) + 1) + number),
                "body": payload["body"],
            }
            self.issues[n].append(issue)
            self.publication.append((n, f"issue{number}"))
            data = {
                "createIssue": {
                    "clientMutationId": payload["clientMutationId"],
                    "issue": issue,
                }
            }
        elif query == "mutation Card":
            num = len(self.cards[n]) + 1
            assert payload["contentId"] == f"I{num}_{n}"
            card = {
                "id": f"C{num}_{n}",
                "content": {"id": payload["contentId"]},
                "fieldValues": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            }
            self.cards[n].append(card)
            self.publication.append((n, f"card{num}"))
            data = {
                "addProjectV2ItemById": {
                    "clientMutationId": payload["clientMutationId"],
                    "item": card,
                }
            }
        elif query == "query Review":
            tip = (
                files.git(
                    self.root / n,
                    "branch",
                    "--list",
                    v["branch"],
                    "--format=%(objectname)",
                )
                .decode()
                .strip()
            )
            rows = [p for p in self.prs.values() if p["headRefName"] == v["branch"]]
            data = {
                "node": {
                    "id": node,
                    "nameWithOwner": "octo/" + n,
                    "base": {"target": {"oid": self.tip(n)}},
                    "head": {"target": {"oid": tip}} if tip else None,
                    "pullRequests": {"nodes": rows},
                }
            }
        elif query == "mutation OpenReview":
            assert n not in self.prs or self.prs[n]["state"] == "MERGED"
            self.prs[n] = {
                **payload,
                "id": "PR_" + n,
                "number": 9,
                "headRepository": {"id": node},
                "headRefOid": self.tip(n, payload["headRefName"]),
                "baseRefOid": self.tip(n),
                "isDraft": False,
                "state": "OPEN",
                "mergeStateStatus": "CLEAN",
            }
        elif query == "query MergeSnapshot":
            pr = self.prs[n]
            status = "SUCCESS" if n == "alpha" or self.green else "FAILURE"
            data = {
                "node": {
                    **pr,
                    "repository": {
                        "id": "repo_" + n,
                        "databaseId": NAMES.index(n) + 1,
                        "nameWithOwner": "octo/" + n,
                        "ref": {"target": {"oid": self.tip(n)}},
                    },
                    "commits": {
                        "nodes": [
                            {
                                "commit": {
                                    "oid": pr["headRefOid"],
                                    "statusCheckRollup": {"state": status},
                                }
                            }
                        ]
                    },
                }
            }
        else:
            raise AssertionError("Unexpected external operation")
        return {"data": data}

    def install(self, patch: pytest.MonkeyPatch) -> None:
        async def respond(
            transport: httpx.AsyncHTTPTransport, req: httpx.Request
        ) -> httpx.Response:
            return httpx.Response(200, json=self.github(req))

        from task_manager.adapters.runner.registry import check as original

        def checked(
            path: Path,
            sha: str,
            names: frozenset[str],
            profile: str,
            timeout: float,
            token: str,
        ) -> Any:
            self.tokens.append(token)
            return original(path, sha, names, profile, timeout, token)

        patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
        patch.setattr(api, "preflight", self.preflight)
        patch.setattr(autorun, "preflight", self.preflight)
        patch.setattr(candidate, "generate", self.generate)
        patch.setattr(candidate, "check", checked)
        patch.setattr(candidate, "transfer", self.transfer)
        patch.setattr(pulls, "transfer", self.transfer)
        patch.setenv("OPENROUTER_API_KEY", "synthetic-transport-only")
        patch.delenv("TASK_MANAGER_GITHUB_USER_TOKEN", raising=False)


@asynccontextmanager
async def worker(world: World, db: AsyncEngine) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(
        autorun.serve(db, world.root / "runs", Settings(worker_poll_seconds=0.15), stop)
    )
    try:
        yield
    finally:
        stop.set()
        await task
        async with db.connect() as c:
            for row in await c.execute(
                text(
                    "SELECT project_id,state,reason,corrections FROM ticket_runs ORDER BY id"
                )
            ):
                world.trace.append(
                    f"run-{row.project_id}-{row.state}-{row.reason}-{row.corrections}"
                )


async def register(p: Page, n: str, patch: pytest.MonkeyPatch, db: AsyncEngine) -> None:
    await p.get_by_role("button", name="New project").click()
    await p.get_by_label("Repository").fill("octo/" + n)
    await p.get_by_label("Project board number").fill(str(NAMES.index(n) + 1))
    if n == "alpha":
        await p.get_by_text("Verify access").click()
        await p.get_by_text("Check the GitHub credential", exact=False).wait_for()
        patch.setenv("TASK_MANAGER_GITHUB_USER_TOKEN", "synthetic-transport-only")
    await p.get_by_text("Verify access").click()
    await p.get_by_text("Board connected").wait_for()
    if n == "beta":
        await p.get_by_label("Merge mode").select_option("automatic")
    await p.get_by_label("Spending threshold").fill("0.01" if n == "delta" else "1")
    await p.get_by_text("Create project").click()
    await p.get_by_text("No plan yet").wait_for()
    msg = n + " fix addition"
    if n == "alpha":
        msg += "\nalpha document addition"
    await p.get_by_label("Message Manager").fill(msg)
    await p.get_by_role("button", name="Send message").click()
    await p.get_by_text("Revision 1", exact=True).wait_for()
    if n == "alpha":
        await p.get_by_text("Refuse revision").click()
        await p.get_by_text("refused", exact=True).wait_for()
        async with db.connect() as c:
            assert not await c.scalar(text("SELECT count(*) FROM publication_jobs"))
        await p.get_by_text("Edit tickets").click()
        await p.get_by_label("Description for T1").fill("alpha fix calculator.py")
        await p.get_by_role("checkbox", name="T1").check()
        await p.get_by_text("Save new revision").click()
        await p.get_by_text("Revision 2", exact=True).wait_for()
        await p.get_by_text("Depends on T1").wait_for()
    await p.get_by_role("checkbox").check()
    await p.get_by_text("Approve entire revision", exact=False).click()
    await p.get_by_text(
        "0 of 2 published" if n == "alpha" else "0 of 1 published"
    ).wait_for()


async def execution(p: Page, n: str) -> None:
    await p.get_by_role("button", name=n, exact=True).click()
    await p.get_by_role("button", name="Execution", exact=True).click()
    await p.get_by_text("T1 · " + n, exact=False).wait_for()
    for other in NAMES:
        if other != n:
            await expect(p.locator(".monitor")).not_to_contain_text(other)


async def scenario(
    p: Page,
    world: World,
    db: AsyncEngine,
    patch: pytest.MonkeyPatch,
) -> None:
    for n in NAMES:
        world.trace.append("plan-" + n)
        await register(p, n, patch, db)
    # The same opt-in policy and limits an owner provisions outside the web UI.
    async with db.begin() as c:
        await c.execute(
            text("""
        UPDATE projects SET models=models||'{"architect":"script-architect"}'::jsonb;
        UPDATE projects SET role_policy=jsonb_build_object(
            'developer',jsonb_build_array('read','patch'),'qa',jsonb_build_array('read','diff','check'),
            'checks',jsonb_build_array('fixture.add'),'files',jsonb_build_array('calculator.py'),
            'remote_models',jsonb_build_array(models->>'developer',models->>'qa',models->>'architect'));
        INSERT INTO worker_limits(project_id,request_limit,tool_limit,seconds_limit)
            SELECT id,12,100,180 FROM projects
        """)
        )
    world.trace.append("publication-and-correction")
    async with worker(world, db):
        await execution(p, "alpha")
        await expect(p.locator(".monitor strong")).to_have_text(
            "awaiting merge", timeout=20000
        )
        await p.get_by_text("Pending owner approval").wait_for()
        await p.get_by_text("Attempt 2", exact=False).wait_for()
        current = p.get_by_role("group", name="Current candidate")
        previous = p.get_by_role("group", name="Previous candidate")
        await current.get_by_text("fixture.add · passed").wait_for()
        await current.get_by_text("QA · accept").wait_for()
        await previous.get_by_text("fixture.add · passed").wait_for()
        await previous.get_by_text("QA · reject").wait_for()
        assert [x for n, x in world.publication if n == "alpha"] == [
            "issue1",
            "card1",
            "issue2",
            "card2",
        ]
        assert "alpha fix calculator.py" in world.issues["alpha"][0]["body"]
        assert "Dependencies\n\nT1" in world.issues["alpha"][1]["body"]
        assert (
            world.calls["alpha", "T1", "developer"]
            == world.calls["alpha", "T1", "qa"]
            == 2
        )
        world.trace.append("negative-gates")
        await execution(p, "gamma")
        await p.get_by_text(
            "Which input types should be supported?", exact=False
        ).wait_for(timeout=40000)
        assert (
            world.calls["gamma", "T1", "architect"] == 1
            and world.calls["gamma", "T1", "developer"] == 4
        )
        await p.get_by_label("Instructions for the Developer").fill(
            "Support decimal inputs"
        )
        await p.get_by_role("button", name="Send feedback to Developer").click()
        await p.get_by_text("The directed repair did not pass", exact=False).wait_for(
            timeout=20000
        )
        assert (
            world.calls["gamma", "T1", "architect"] == 1
            and world.calls["gamma", "T1", "developer"] == 5
        )
        await execution(p, "delta")
        await p.get_by_text("Reason · budget").wait_for()
        assert (
            world.calls["delta", "T1", "developer"] == 1
            and not world.calls["delta", "T1", "qa"]
        )
        await execution(p, "beta")
        await p.locator(".monitor strong").get_by_text("awaiting merge").wait_for()
        assert not world.policy_reads and not world.merges
        world.green = True
        async with asyncio.timeout(12):
            while world.policy_reads < 2:
                await asyncio.sleep(0.1)
        assert not world.merges
        await execution(p, "alpha")
        await expect(p.get_by_text("Merge displayed head", exact=False)).to_be_enabled()
    world.trace.append("restart")
    # Drop the live stream by restarting the HTTP listener, retaining the app session.


async def after_restart(
    p: Page, world: World, db: AsyncEngine, cursors: list[str]
) -> None:
    async with worker(world, db):
        merge = p.get_by_text("Merge displayed head", exact=False)
        await expect(merge).to_be_enabled(timeout=20000)
        assert any(c.isdigit() and int(c) > 0 for c in cursors)
        async with db.connect() as c:
            assert (
                await c.scalar(
                    text("SELECT count(*) FROM ticket_runs WHERE project_id=1")
                )
                == 1
            )
            count = await c.scalar(
                text("SELECT count(*) FROM events WHERE project_id=1")
            )
        await expect(p.locator(".monitor section").last.locator("li")).to_have_count(
            int(count or 0)
        )
        assert not world.merges
        world.trace.append("manual-merge")
        await merge.click()
        await p.get_by_text("T2 · alpha", exact=False).wait_for(timeout=15000)
        await expect(p.get_by_text("Project complete")).to_have_count(0)
        assert world.merges == ["alpha"]
        world.trace.append("automatic-merge")
        world.strict = True
        await execution(p, "beta")
        await expect(p.get_by_role("heading", name="Project complete")).to_be_visible(
            timeout=15000
        )
        await expect(p.locator(".finishedTickets li")).to_have_count(1)
        assert world.merges == ["alpha", "beta"]
    async with db.connect() as c:
        assert await c.scalar(
            text(
                """SELECT base_sha FROM ticket_runs WHERE project_id=1 AND ticket_id='T2'"""
            )
        ) == world.tip("alpha")
        assert list(
            await c.scalars(
                text(
                    "SELECT verdict FROM reviews JOIN attempts ON attempts.id=attempt_id JOIN ticket_runs r ON r.id=run_id WHERE project_id=1 AND ticket_id='T1' ORDER BY attempt"
                )
            )
        ) == ["reject", "accept"]
        assert (
            await c.scalar(
                text(
                    "SELECT count(*) FROM approvals WHERE run_id IS NOT NULL AND approved"
                )
            )
            == 1
        )
        assert (
            await c.scalar(
                text("SELECT count(*) FROM ticket_runs WHERE state='merged'")
            )
            == 2
        )
    assert len(world.tokens) >= 5


@asynccontextmanager
async def traced(ctx: BrowserContext, world: World) -> AsyncIterator[None]:
    # The raw trace contains cookies and inputs. Only fixed action names and
    # completion flags may leave the disposable fixture directory.
    await ctx.tracing.start(screenshots=False, snapshots=False, sources=False)
    try:
        yield
    except BaseException:
        raw = world.root / "browser.zip"
        await ctx.tracing.stop(path=raw)
        with ZipFile(raw) as z:
            for line in z.read("trace.trace").splitlines():
                event = json.loads(line)
                if event["type"] == "before" and event.get("method") in (
                    "click",
                    "fill",
                    "check",
                    "selectOption",
                    "expect",
                    "waitForSelector",
                    "goto",
                ):
                    world.actions.append(event["method"])
                elif event["type"] == "after" and event.get("error"):
                    world.actions.append("failed")
        raise
    else:
        await ctx.tracing.stop()


async def run(world: World, url: URL, patch: pytest.MonkeyPatch) -> None:
    db = engine(url)
    try:
        async with db.begin() as c:
            await c.run_sync(migrate, "head")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            origin = f"http://127.0.0.1:{port}"
            owner = secrets.token_urlsafe(36)
            app = api.create_app(db, owner, port)
            cursors: list[str] = []

            @app.middleware("http")
            async def cursor(
                request: Request, call_next: RequestResponseEndpoint
            ) -> Response:
                if request.url.path.endswith("/1/events"):
                    cursors.append(request.headers.get("last-event-id", ""))
                return await call_next(request)

            @asynccontextmanager
            async def listener() -> AsyncIterator[uvicorn.Server]:
                server = uvicorn.Server(
                    uvicorn.Config(
                        app,
                        log_level="critical",
                        access_log=False,
                        timeout_graceful_shutdown=1,
                    )
                )
                task = asyncio.create_task(server.serve(sockets=[sock.dup()]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started:
                            await asyncio.sleep(0.02)
                    yield server
                finally:
                    server.should_exit = True
                    await task

            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=shutil.which("google-chrome"),
                    args=[
                        "--disable-background-networking",
                        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                    ],
                )
                try:
                    ctx = await browser.new_context(service_workers="block")
                    p = await ctx.new_page()
                    p.set_default_timeout(12000)
                    p.on(
                        "response", lambda res: world.trace.append(f"http-{res.status}")
                    )
                    p.on("pageerror", lambda _: world.trace.append("page-error"))
                    async with traced(ctx, world):
                        async with listener():
                            await p.goto(origin)
                            await p.locator("#owner").fill(owner)
                            await p.get_by_role("button", name="Sign in").click()
                            await scenario(p, world, db, patch)
                        await expect(
                            p.get_by_text("Merge displayed head", exact=False)
                        ).to_be_disabled()
                        async with listener():
                            await after_restart(p, world, db, cursors)
                            assert "page-error" not in world.trace
                    await ctx.close()
                finally:
                    await browser.close()
    finally:
        await db.dispose()


def verify_cleanup(world: World, container: str) -> None:
    assert not world.root.exists()
    running = subprocess.check_output(
        [
            "docker",
            "ps",
            "-a",
            "--no-trunc",
            "--format",
            '{{.ID}} {{.Label "task-manager.runner"}}',
        ],
        text=True,
        timeout=10,
    )
    if container in running or any(t in running for t in world.tokens):
        raise AssertionError("A disposable test container remains")
    world.trace.append("cleanup-verified")


def test_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    out = Path("test-results/offline.json")
    out.unlink(missing_ok=True)
    container = ""
    world: World | None = None
    try:
        try:
            with TemporaryDirectory() as tmp:
                world = World(Path(tmp))
                world.install(monkeypatch)
                with closing(isolated_database(monkeypatch)) as fixture:
                    url, container = next(fixture)
                    asyncio.run(run(world, url, monkeypatch))
        finally:
            if world and container:
                verify_cleanup(world, container)
    except BaseException:
        out.parent.mkdir(exist_ok=True)
        out.write_text(
            json.dumps(
                {"events": world.trace, "actions": world.actions}
                if world
                else {"events": ["setup-failed"]}
            )
        )
        raise
