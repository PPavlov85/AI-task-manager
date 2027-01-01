"""Stage pinned npm archives as data. Only the offline Docker runner unpacks them."""

import base64
import hashlib
import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

TOOLS = Path(__file__).with_name("toolchain")
CACHE = Path.home() / ".cache/ai-task-manager/web-packages"
MAX_ARCHIVE = 24 * 1024 * 1024


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def archives() -> dict[str, str]:
    lock = json.loads((TOOLS / "package-lock.json").read_text())
    result = {}
    for path, entry in lock["packages"].items():
        if not path:
            continue
        url = entry["resolved"]
        if not re.fullmatch(
            r"https://registry[.]npmjs[.]org/(?:@[a-z0-9._-]+/)?[a-z0-9._-]+/-/[a-zA-Z0-9._-]+[.]tgz",
            url,
        ) or entry.get("hasInstallScript"):
            raise ValueError("Invalid toolchain source")
        algorithm, value = entry["integrity"].split("-", 1)
        digest = base64.b64decode(value, validate=True)
        if algorithm != "sha512" or len(digest) != 64:
            raise ValueError("Missing package integrity")
        result[digest.hex()] = url
    return result


def verified(data: bytes, digest: str) -> bool:
    return len(data) <= MAX_ARCHIVE and hashlib.sha512(data).hexdigest() == digest


def fetch(pair: tuple[str, str]) -> None:
    digest, url = pair
    path = CACHE / digest
    if path.is_file() and verified(path.read_bytes(), digest):
        return
    opener = build_opener(ProxyHandler({}), DirectOnly())
    with opener.open(Request(url), timeout=30) as response:
        data = response.read(MAX_ARCHIVE + 1)
    if not verified(data, digest):
        raise ValueError("Unexpected package content")
    with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as stream:
        stream.write(data)
    Path(stream.name).replace(path)


def stage(root: Path) -> None:
    root.mkdir()
    root.chmod(0o755)
    for name in ("package-lock.json", "build.cjs"):
        target = root / name
        target.write_bytes((TOOLS / name).read_bytes())
        target.chmod(0o444)
    for digest in archives():
        data = (CACHE / digest).read_bytes()
        if not verified(data, digest):
            raise OSError("Unverified web package cache")
        archive = root / (digest + ".tgz")
        archive.write_bytes(data)
        archive.chmod(0o444)


if __name__ == "__main__":
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(fetch, archives().items()))
