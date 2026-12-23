import argparse
import asyncio
import signal
import subprocess
from decimal import Decimal
from pathlib import Path

from task_manager.adapters.postgres import development_engine
from task_manager.adapters.postgres.limits import reconcile_charge
from task_manager.adapters.postgres.queue import PostgresQueue
from task_manager.adapters.workspace import files
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.worker import serve
from task_manager.settings import Settings, load_settings
from task_manager.worker import autorun, recovery


async def start(
    settings: Settings,
    *,
    live: bool = False,
    reconcile: list[str] | None = None,
    archive: int | None = None,
    publication: list[int] | None = None,
) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    tool = LocalTool(Path(__file__).resolve().parents[4] / ".local/worker")
    with tool.lock("host.lock"):
        db = development_engine()
        try:
            if publication:
                await recovery.resume_publication(db, publication[0], publication[1])
                return
            if reconcile:
                await reconcile_charge(db, int(reconcile[0]), Decimal(reconcile[1]))
                return
            root = Path.home() / ".local/share/task-manager/checkouts"
            if archive is not None:
                await recovery.archive(db, root, archive)
                return
            await recovery.expired_jobs(db, tool)
            if live:
                await autorun.serve(
                    db,
                    root,
                    settings,
                    stop,
                )
                return
            queue = PostgresQueue(db, settings.worker_lease_seconds)
            await serve(
                queue,
                tool,
                stop,
                concurrency=settings.worker_concurrency,
                poll=settings.worker_poll_seconds,
                lease=settings.worker_lease_seconds,
            )
        finally:
            await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check", action="store_true", help="Validate configuration and exit"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--autorun", action="store_true")
    mode.add_argument("--reconcile", nargs=2, metavar=("INVOCATION", "USD"))
    mode.add_argument("--archive", type=int, metavar="RUN_ID")
    mode.add_argument(
        "--resume-publication", type=int, nargs=2, metavar=("PROJECT", "REVISION")
    )
    args = parser.parse_args()
    settings = load_settings()
    if args.check:
        print(
            f"Worker configuration valid with {settings.worker_poll_seconds:g}s polling"
        )
        return
    try:
        asyncio.run(
            start(
                settings,
                live=args.autorun,
                reconcile=args.reconcile,
                archive=args.archive,
                publication=args.resume_publication,
            )
        )
    except BlockingIOError:
        raise SystemExit("Another worker owns the host lock") from None
    except (
        OSError,
        ValueError,
        ArithmeticError,
        files.Conflict,
        subprocess.SubprocessError,
    ):
        raise SystemExit(
            "Recovery refused. Verify ownership, local changes, evidence and pending operations."
        ) from None
