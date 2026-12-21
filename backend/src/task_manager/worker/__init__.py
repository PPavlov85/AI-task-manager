import argparse
import asyncio
import signal
from pathlib import Path

from task_manager.adapters.postgres import development_engine
from task_manager.adapters.postgres.queue import PostgresQueue
from task_manager.adapters.workspace.worker import LocalTool
from task_manager.application.worker import serve
from task_manager.settings import Settings, load_settings


async def start(settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    tool = LocalTool(Path(__file__).resolve().parents[4] / ".local/worker")
    with tool.lock("host.lock"):
        db = development_engine()
        try:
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
    args = parser.parse_args()
    settings = load_settings()
    if args.check:
        print(
            f"Worker configuration valid with {settings.worker_poll_seconds:g}s polling"
        )
        return
    try:
        asyncio.run(start(settings))
    except BlockingIOError:
        raise SystemExit("Another worker owns the host lock") from None
