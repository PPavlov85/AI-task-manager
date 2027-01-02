"""Build role inputs only from approved, project-scoped records."""

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Protocol

from task_manager.application.contracts import (
    Brief,
    ChangeReport,
    Contract,
    PlanRevision,
    Review,
)
from task_manager.application.generation import GenerationSettings

PROMPTS = {
    "manager": "Turn the owner's message into a goal and requirements.",
    "architect": "Draft an ordered plan with stable ticket IDs and dependencies from the brief.",
    "developer": "Report changes for the supplied ticket only. Preserve its ticket ID.",
    "qa": "Review the reported changes, citing evidence. Preserve the ticket ID.",
}
OUTPUTS: dict[str, type[Contract]] = {
    "manager": Brief,
    "architect": PlanRevision,
    "developer": ChangeReport,
    "qa": Review,
}
TOOLS = {
    "manager": (),
    "architect": ("read", "search"),
    "developer": ("read", "search", "patch", "check"),
    "qa": ("read", "diff", "check"),
}
MAX_BYTES = 16384
SECRET = re.compile(
    r"(?i)(?:sk-(?:or-|proj-)|(?<![a-z0-9])sk-)[\w-]{6,}|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}|-----BEGIN .*PRIVATE KEY|\bbearer\s+\S+|://[^/\s]+@|(?:password|passwd|secret|token|api[_-]?key|authorization|credential)[\"']?\s*[:=]|eyJ[\w-]+\.[\w-]+\."
)
BASIC_AUTH = re.compile(r"(?i)\bbasic\s+([a-z0-9+/\-_]+={0,2})")


def _basic_auth(value: str) -> bool:
    # HTTP Basic encodes user:password. Ordinary prose also uses "basic".
    for match in BASIC_AUTH.finditer(value):
        try:
            if b":" in base64.urlsafe_b64decode(match[1] + "==="):
                return True
        except binascii.Error:
            continue
    return False


def safe(value: str) -> str:
    if (
        SECRET.search(value.replace('\\"', '"'))
        or _basic_auth(value)
        or "\x00" in value
    ):
        raise ValueError("sensitive content excluded")
    return value


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def excerpt(value: str, size: int = 2048) -> str:
    return safe(value).encode()[:size].decode(errors="ignore")


def selected(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        bool(parts)
        and not path.startswith("/")
        and "\\" not in path
        and all(
            not part.startswith(".")
            and not re.search(
                r"(?i)secret|credential|password|token|(?:^|\.)env(?:\.|$)|\.(?:pem|key|p12|pfx)$|id_rsa|id_ed25519",
                part,
            )
            for part in parts
        )
    )


@dataclass(frozen=True)
class Request:
    project: int
    run: int
    attempt: int
    role: str
    message: str = ""


@dataclass(frozen=True)
class Context:
    role: str
    model: str
    instructions: str
    payload: str
    tools: tuple[str, ...]
    prompt_version: str
    policy_version: str
    edit_paths: tuple[str, ...] = ()
    generation: GenerationSettings = field(default_factory=GenerationSettings)

    def authorize(self, tool: str) -> None:
        if tool not in TOOLS[self.role] or tool not in self.tools:
            raise PermissionError("tool denied")


class Snapshot(Contract):
    models: dict[str, str]
    policy: dict[str, list[str]]
    ticket_id: str
    description: str
    criteria: list[str]
    files: dict[str, str]
    decisions: list[str]
    prompt_version: str
    policy_version: str


def versions() -> tuple[str, str]:
    return digest(encode(PROMPTS)), digest(encode(TOOLS))


def permits_remote(policy: dict[str, list[str]], role: str, model: str) -> bool:
    """Role grants replace legacy model grants only after explicit enrollment."""
    if role not in PROMPTS or not model:
        return False
    if "remote_roles" in policy:
        roles = policy["remote_roles"]
        return isinstance(roles, list) and role in roles
    return model in policy.get("remote_models", [])


def build(
    request: Request,
    snapshot: Snapshot,
    current: dict[str, list[str]],
    history: list[str],
    findings: list[str],
    checks: list[str],
    *,
    remote: bool,
) -> Context:
    if not isinstance(current, dict) or any(
        not isinstance(items, list) or not all(isinstance(item, str) for item in items)
        for items in current.values()
    ):
        raise PermissionError("invalid project policy")
    role = request.role
    if role not in PROMPTS or (request.message and role != "manager"):
        raise ValueError("invalid role or message")
    if versions() != (snapshot.prompt_version, snapshot.policy_version):
        raise ValueError("role configuration version unavailable")
    model = snapshot.models.get(role, "")
    if not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,128}", safe(model)):
        raise ValueError("missing or invalid role model")

    # New restrictions apply immediately. Expanding access requires a new run.
    def permits(key: str, item: str) -> bool:
        return item in snapshot.policy.get(key, []) and item in current.get(key, [])

    if remote and not (
        permits_remote(snapshot.policy, role, model)
        and permits_remote(current, role, model)
    ):
        raise PermissionError("remote inference denied")
    tools = tuple(tool for tool in TOOLS[role] if permits(role, tool))
    data: dict[str, object] = {
        "ticket_id": safe(snapshot.ticket_id),
        "description": excerpt(snapshot.description),
        "criteria": [excerpt(c, 512) for c in snapshot.criteria[:8]],
        "decisions": [excerpt(c, 512) for c in snapshot.decisions[:6]],
    }
    if role == "manager":
        data.update(
            message=excerpt(request.message),
            thread=[excerpt(t, 512) for t in history[-8:]],
        )
    else:
        if "read" in tools:
            data["files"] = {
                safe(path): excerpt(snapshot.files[path], 1024)
                for path in sorted(snapshot.files)
                if selected(path) and permits("files", path) and len(path) <= 256
            }
        if role in ("developer", "qa"):
            data["findings"] = [excerpt(f, 512) for f in findings[:4]]
        if role == "qa":
            data["checks"] = [excerpt(c, 512) for c in checks[:4]]
    payload = encode(data)
    if len(payload.encode()) + len(PROMPTS[role].encode()) > MAX_BYTES:
        raise ValueError("role context exceeds byte budget")
    return Context(role, model, PROMPTS[role], payload, tools, *versions())


@dataclass(frozen=True)
class Usage:
    role: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None
    elapsed_ms: int
    retries: int
    request_id: str | None
    finish_reason: str | None = None
    reasoning_tokens: int | None = None


class Store(Protocol):
    async def prepare(
        self, request: Request, *, remote: bool
    ) -> tuple[int, Context]: ...
    async def complete(
        self, invocation: int, usage: Usage, turn: str | None
    ) -> None: ...


class Gateway(Protocol):
    @property
    def remote(self) -> bool: ...
    async def generate(self, context: Context) -> tuple[Usage, Contract]: ...


async def invoke(store: Store, gateway: Gateway, request: Request) -> Contract:
    invocation, context = await store.prepare(request, remote=gateway.remote)
    usage, answer = await gateway.generate(context)
    actual = safe(usage.model)
    if not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,128}", actual):
        raise ValueError("invalid provider model")
    turn = None
    try:
        safe(answer.model_dump_json())
    except ValueError:
        await store.complete(invocation, usage, None)
        raise
    if request.role == "manager" and isinstance(answer, Brief):
        turn = encode(
            [excerpt(request.message, 512), excerpt(answer.model_dump_json(), 512)]
        )
    await store.complete(invocation, usage, turn)
    if not isinstance(answer, OUTPUTS[request.role]):
        raise TypeError("wrong role output")
    if (
        isinstance(answer, (ChangeReport, Review))
        and answer.ticket_id != json.loads(context.payload)["ticket_id"]
    ):
        raise ValueError("wrong ticket")
    return answer
