import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

from task_manager.domain.fixture import ACCEPTANCE, MAX_SOURCE, MODULE, TEST, Candidate

__all__ = ["ACCEPTANCE", "MODULE", "TEST", "Candidate", "apply_patch", "capture"]


def capture(checkout: Path) -> Candidate:
    if checkout.is_symlink():
        raise ValueError("unexpected checkout link")
    for name in (MODULE, TEST):
        info = (checkout / name).lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_SOURCE
        ):
            raise ValueError("expected a small regular fixture file without links")
    if (checkout / TEST).read_bytes() != ACCEPTANCE:
        raise ValueError("acceptance test changed")
    return Candidate((checkout / MODULE).read_bytes())


def apply_patch(
    checkout: Path, path: str, expected_id: str, replacement: str
) -> Candidate:
    if path != MODULE:
        raise ValueError("only calculator.py may change")
    candidate = Candidate(replacement.encode())
    if checkout.is_symlink():
        raise ValueError("unexpected checkout link")
    with TemporaryDirectory(dir=checkout) as staging:
        source = Path(staging) / MODULE
        source.write_bytes(candidate.module)
        if capture(checkout).identity != expected_id:
            raise ValueError("fixture preimage changed")
        os.replace(source, checkout / MODULE)
    return candidate
