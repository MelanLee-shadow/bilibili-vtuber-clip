"""搬自旧模块 autoslice.validation_memo：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/base.json)。"""

from __future__ import annotations
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import stat


@dataclass(frozen=True)
class Dependency:
    path: Path
    placement: tuple[int, ...]
    digest: str | None
    directory_membership: bool = True


_CAPTURE: ContextVar[dict[Path, Dependency] | None] = ContextVar('validation_dependencies', default=None)


def _placement(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _remember(capture: dict[Path, Dependency], current: Dependency) -> None:
    previous = capture.get(current.path)
    if previous is not None and previous != current:
        current = Dependency(current.path, (), current.digest)
    capture[current.path] = current


def note_hashed_file(path: Path, digest: str) -> None:
    """Called only after the original reader/hash owner accepted this file."""
    capture = _CAPTURE.get()
    if capture is None:
        return
    target = Path(path).absolute()
    try:
        for item in (target, *target.parents):
            placement = _placement(item)
            # Permitted source aliases are placement dependencies; the hash
            # owner's resolved regular target is captured independently.
            expected = digest if item == target and not stat.S_ISLNK(placement[2]) else None
            current = Dependency(item, placement, expected)
            # A mixed snapshot cannot be blessed by a later nested cache hit.
            _remember(capture, current)
    except OSError:
        # A publication race disables reuse, never replaces the original read.
        capture[target] = Dependency(target, (), digest)
