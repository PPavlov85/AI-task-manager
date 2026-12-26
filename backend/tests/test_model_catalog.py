import asyncio

import httpx
from pydantic import SecretStr

from task_manager.adapters.agents.catalog import check_models


def test_catalog_by_role() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.url.path.endswith("/key"):
            return httpx.Response(200, json={"data": {"limit_remaining": 0.1}})
        assert request.url.path.endswith("/models/user")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "test/chat", "supported_parameters": ["response_format"]},
                    {
                        "id": "test/tool",
                        "supported_parameters": ["tools", "tool_choice"],
                    },
                ]
            },
        )

    models = {
        "manager": "test/chat",
        "qa": "test/gone",
        "developer": "test/tool",
        "architect": "test/chat",
    }
    assert asyncio.run(
        check_models(models, SecretStr("fake"), transport=httpx.MockTransport(respond))
    ) == {
        "manager": "available",
        "developer": "available",
        "architect": "missing_tools",
        "qa": "unavailable",
    }
    assert asyncio.run(
        check_models(
            models,
            SecretStr("fake"),
            transport=httpx.MockTransport(
                lambda req: httpx.Response(401, text="secret")
            ),
        )
    ) == dict.fromkeys(models, "invalid_key")
