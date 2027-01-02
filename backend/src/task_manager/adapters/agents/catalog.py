"""Read-only OpenRouter checks. Never send prompts or return provider payloads."""

import httpx
from pydantic import SecretStr


async def check_models(
    models: dict[str, str],
    key: SecretStr,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, str]:
    def failed(code: str) -> dict[str, str]:
        return dict.fromkeys(models, code)

    if not key.get_secret_value():
        return failed("missing_key")
    try:
        async with httpx.AsyncClient(
            base_url="https://openrouter.ai/api/v1/",
            headers={"Authorization": "Bearer " + key.get_secret_value()},
            trust_env=False,
            timeout=10,
            transport=transport,
        ) as client:
            info = (await client.get("key")).raise_for_status().json()["data"]
            if (
                info.get("limit_remaining") is not None
                and float(info["limit_remaining"]) <= 0
            ):
                return failed("exhausted")
            rows = (await client.get("models/user")).raise_for_status().json()["data"]
            if not isinstance(rows, list) or not rows:
                return failed("catalog_error")
            catalog = {m["id"]: set(m.get("supported_parameters") or []) for m in rows}
    except httpx.HTTPStatusError as exc:
        return failed(
            {401: "invalid_key", 403: "access_denied", 429: "rate_limit"}.get(
                exc.response.status_code, "catalog_error"
            )
        )
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return failed("catalog_error")
    results = {}
    for role, model in models.items():
        required = (
            {"response_format"}
            if role in ("manager", "architect")
            else {"tools", "tool_choice"}
        )
        if model not in catalog:
            results[role] = "unavailable"
        elif (
            role == "qa" and {"response_format", "structured_outputs"} <= catalog[model]
        ):
            results[role] = "available"
        elif not required <= catalog[model]:
            results[role] = (
                "missing_format"
                if role in ("manager", "architect")
                else "missing_tools"
            )
        else:
            results[role] = "available"
    return results
