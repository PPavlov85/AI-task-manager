"""Generate the frontend contract without a running API or credentials."""

import json
import secrets
from typing import cast

from sqlalchemy.ext.asyncio import AsyncEngine

from task_manager.api import create_app

print(
    json.dumps(create_app(cast(AsyncEngine, None), secrets.token_urlsafe()).openapi())
)
