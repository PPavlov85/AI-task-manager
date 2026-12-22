import argparse
import asyncio
import signal
from decimal import Decimal
from pathlib import Path

from task_manager.adapters.postgres import development_engine
from task_manager.adapters.postgres.limits import reconcile_charge
from task_manager.adapters.postgres.queue import PostgresQueue
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.worker import serve
from task_manager.settings import Settings, load_settings
from task_manager.worker import autorun


async def start(
    settings: Settings, *, live: bool = False, reconcile: list[str] | None = None
) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    tool = LocalTool(Path(__file__).resolve().parents[4] / ".local/worker")
    with tool.lock("host.lock"):
        db = development_engine()
        try:
            if reconcile:
                await reconcile_charge(db, int(reconcile[0]), Decimal(reconcile[1]))
                return
            if live:
                await autorun.serve(
                    db,
                    Path.home() / ".local/share/task-manager/checkouts",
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
    args = parser.parse_args()
    settings = load_settings()
    if args.check:
        print(
            f"Worker configuration valid with {settings.worker_poll_seconds:g}s polling"
        )
        return
    try:
        asyncio.run(start(settings, live=args.autorun, reconcile=args.reconcile))
    except BlockingIOError:
        raise SystemExit("Another worker owns the host lock") from None
