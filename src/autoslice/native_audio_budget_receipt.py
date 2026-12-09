"""Monotonic private receipt for one source-scoped native audio budget."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import threading
from typing import Mapping


class BudgetReceiptPersistenceError(OSError):
    """A native attempt cannot succeed without a current budget receipt."""

    reason_code = "LOCAL_AUDIO_BUDGET_RECEIPT_PERSIST_FAILED"


def _no_links(path: Path) -> None:
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("native audio budget receipt path contains a symlink")


class _ReceiptLockState:
    def __init__(self) -> None:
        self.mutex = threading.RLock()
        self.fd: int | None = None


_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: dict[tuple[int, str], _ReceiptLockState] = {}


def _forget_inherited_locks() -> None:
    # Close child duplicates, never LOCK_UN the parent's shared open description.
    global _PROCESS_LOCKS_GUARD, _PROCESS_LOCKS
    for state in _PROCESS_LOCKS.values():
        if state.fd is not None:
            os.close(state.fd)
    _PROCESS_LOCKS_GUARD = threading.Lock()
    _PROCESS_LOCKS = {}


os.register_at_fork(after_in_child=_forget_inherited_locks)


def _canonical_sha256(value: Mapping[str, object]) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def receipt_sha256(receipt: Mapping[str, object]) -> str:
    """Hash a receipt without its self-referential digest."""

    return _canonical_sha256(
        {
            str(key): value
            for key, value in receipt.items()
            if key != "receipt_sha256"
        }
    )


def _source_locator(path: Path, *, label: str) -> Path:
    """Return a strict, non-link source locator for a relocation check."""

    try:
        candidate = Path(path).expanduser().absolute()
        _no_links(candidate)
        resolved = candidate.resolve(strict=True)
        _no_links(resolved)
        info = resolved.lstat()
    except (OSError, RuntimeError, ValueError) as exc:
        raise BudgetReceiptPersistenceError(
            f"native audio budget {label} source locator is unavailable"
        ) from exc
    if not stat.S_ISREG(info.st_mode):
        raise BudgetReceiptPersistenceError(
            f"native audio budget {label} source is not a regular file"
        )
    return resolved


def _source_sha256_stable(path: Path, *, label: str) -> str:
    """Hash one ordinary source file and reject a stat identity change."""

    identity = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")

    try:
        _no_links(path)
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            raise BudgetReceiptPersistenceError(
                f"native audio budget {label} source is not a regular file"
            )
        with path.open("rb") as handle:
            opened_before = os.fstat(handle.fileno())
            if tuple(getattr(opened_before, key) for key in identity) != tuple(
                getattr(before, key) for key in identity
            ):
                raise BudgetReceiptPersistenceError(
                    f"native audio budget {label} source changed while hashing"
                )
            if not stat.S_ISREG(opened_before.st_mode):
                raise BudgetReceiptPersistenceError(
                    f"native audio budget {label} source is not a regular file"
                )
            from .evidence_identity import EvidenceFileChangedError, file_sha256
            try:
                digest = file_sha256(path)
            except EvidenceFileChangedError as exc:
                raise BudgetReceiptPersistenceError(
                    f"native audio budget {label} source changed while hashing") from exc
            opened_after = os.fstat(handle.fileno())
            if tuple(getattr(opened_after, key) for key in identity) != tuple(
                getattr(before, key) for key in identity
            ):
                raise BudgetReceiptPersistenceError(
                    f"native audio budget {label} source changed while hashing"
                )
        _no_links(path)
        after = path.stat()
    except BudgetReceiptPersistenceError:
        raise
    except (OSError, ValueError) as exc:
        raise BudgetReceiptPersistenceError(
            f"native audio budget {label} source could not be hashed"
        ) from exc
    if tuple(getattr(before, key) for key in identity) != tuple(
        getattr(after, key) for key in identity
    ):
        raise BudgetReceiptPersistenceError(
            f"native audio budget {label} source changed while hashing"
        )
    return digest


def _relocation_archive_path(receipt_path: Path, original_receipt_sha256: str) -> Path:
    digest = original_receipt_sha256.removeprefix("sha256:")
    return receipt_path.with_name(f"{receipt_path.name}.original-{digest}.json")


        # No pending==0 requirement: the existing exact cache is checked next;
        # a miss reserves another attempt under the unchanged soft targets or
        # an explicitly enforced source budget.


def _write_atomic(path: Path, payload: Mapping[str, object]) -> None:
    from src.autoslice.audio_cache_io import atomic_write

    try:
        _no_links(path)
        atomic_write(path, (json.dumps(payload, ensure_ascii=False, indent=2,
                                      sort_keys=True) + "\n").encode("utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise BudgetReceiptPersistenceError(
            "native audio budget receipt could not be persisted"
        ) from exc


__all__ = [
    "BudgetReceiptPersistenceError",
    "receipt_sha256",
]
