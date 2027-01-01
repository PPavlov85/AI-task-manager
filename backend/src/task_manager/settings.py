import os

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
    api_port: int = Field(default=8000, ge=1, le=65535)
    worker_poll_seconds: float = Field(default=2, gt=0, le=3600)
    worker_concurrency: int = Field(default=2, ge=1, le=16)
    worker_lease_seconds: float = Field(default=30, ge=1, le=3600)
    web_check_timeout: float = Field(default=25, gt=0, le=30)
    check_timeout: float = Field(default=10, gt=0, le=30)


def load_settings() -> Settings:
    names = {field: f"TASK_MANAGER_{field.upper()}" for field in Settings.model_fields}
    try:
        return Settings.model_validate(
            {
                field: os.environ[key]
                for field, key in names.items()
                if key in os.environ
            }
        )
    except ValidationError as error:
        fields = ", ".join(
            names[str(issue["loc"][0])] for issue in error.errors(include_input=False)
        )
        raise SystemExit(
            f"Invalid configuration for {fields} (value redacted)"
        ) from None
