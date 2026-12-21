from task_manager.settings import load_settings


def main() -> None:
    settings = load_settings()
    print(f"API configuration valid for 127.0.0.1:{settings.api_port}")
