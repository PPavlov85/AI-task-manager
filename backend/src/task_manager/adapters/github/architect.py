"""Read only selected, non-sensitive text at one verified repository commit."""

import base64
import os
import re
from typing import Any
from urllib.parse import quote

import httpx

from task_manager.adapters.workspace.files import LIMIT, document, permitted
from task_manager.application.context import excerpt
from task_manager.application.planning import DiscussionDenied


async def sources(context: dict[str, Any]) -> dict[str, Any]:
    github = context.get("github")
    if not github:
        return {"files": {}}
    token = os.getenv(
        "TASK_MANAGER_GITHUB_INSTALLATION_TOKEN"
        if github["owner_type"] == "organization"
        else "TASK_MANAGER_GITHUB_USER_TOKEN"
    )
    if not token:
        raise DiscussionDenied("architect_source")
    repo = f"/repositories/{int(context['repository_id'])}"
    async with httpx.AsyncClient(
        base_url="https://api.github.com",
        headers={"Authorization": "Bearer " + token},
        timeout=10,
        trust_env=False,
    ) as client:
        try:
            branch = quote(context["target_branch"], safe="")
            ref = await client.get(f"{repo}/branches/{branch}")
            if ref.status_code == 404:
                info = (await client.get(repo)).raise_for_status().json()
                if info.get("size") == 0:
                    return {"files": {}, "empty": True}
            sha = ref.raise_for_status().json()["commit"]["sha"]
            if not re.fullmatch("[0-9a-f]{40}", sha):
                raise ValueError
            tree = (
                (await client.get(f"{repo}/git/trees/{sha}?recursive=1"))
                .raise_for_status()
                .json()
            )
            files: dict[str, str] = {}
            for item in tree["tree"]:
                name = item["path"]
                if (
                    len(files) >= 8
                    or name not in context["allowed_files"]
                    or not permitted(name)
                ):
                    continue
                if item["mode"] not in ("100644", "100755") or item["size"] > LIMIT:
                    continue
                blob = item["sha"]
                if not re.fullmatch("[0-9a-f]{40}", blob):
                    raise ValueError
                data = (
                    (await client.get(f"{repo}/git/blobs/{blob}"))
                    .raise_for_status()
                    .json()
                )
                raw = base64.b64decode(data["content"])
                files[name] = excerpt(document(raw).text, 3072)
            return {"commit": sha, "files": files}
        except (httpx.HTTPError, ValueError, TypeError, KeyError, PermissionError) as e:
            raise DiscussionDenied("architect_source") from e
