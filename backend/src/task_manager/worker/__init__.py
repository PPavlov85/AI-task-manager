from task_manager.settings import load_settings


def main() -> None:
    settings = load_settings()
    print(f"Worker configuration valid with {settings.worker_poll_seconds:g}s polling")
