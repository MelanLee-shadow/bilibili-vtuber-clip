"""Durable home of the files the publication registry binds.

Every registry row binds one receipt (``publication_reconciliation.authority``:
``{path, sha256, bytes}``) and the loader re-reads that file on every load, so
a row is only as durable as the file it points at.  A row with ``content_coverage`` binds more: the receipt's manifest
and the manifest's record, subtitle and review manifest, each by ``{path, sha256, bytes}`` written inside hash-bound
bytes, so the path cannot be rewritten.  Those files are kept in the same store, and the loader finds a bound file by its
sha256 there first (``publication_content_coverage._bound_file``); what to keep is whatever the loader's own replay reads
(``publication_content_coverage.bound_files``).  12-06: the 0700 release directory of one same-BV repair made that row
unreadable to the pipeline user although its receipt was already stored.  A receipt left in the
writer's work directory is removed with it (12-05: a same-BV repair directory
was cleaned up and the whole runtime registry became unreadable, which refuses
every upload and every GC round).

The single rule here: a registry writer first stores the receipt by content
under ``<autoslice_base>/state/publication-authority/<sha256>.json`` and binds
that path.  ``state/`` is not one of the garbage collector's roots
(``runtime_gc.roots``), so no cleanup reaches it; the store is append-only and
content-addressed, so a rerun or a second writer of the same receipt is a
no-op.  Both runtime-overlay writers use :func:`persist_authority`:
``publication_reconciliation._commit_projection`` and
``lane_publish.registry._write_row``; the former also calls :func:`persist_bound_files` (the lane writer's rows never carry
``content_coverage``).  Entry names are ``<sha256>.json`` whatever the content (a subtitle too): the name is only the
content address.

A receipt is the same receipt when its sha256 and byte count agree; the path is
only where it is stored (:func:`same_binding`, :func:`authority_identity`).

Existing rows are moved by ``migrate_runtime_registry`` (dry run unless
``--apply``)::

    python3 -m src.autoslice.publication_authority_store migrate --base <autoslice_base> [--apply]
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Mapping
from pathlib import Path

from .publication_state_projection import PublicationReconciliationError

STORE = Path("state") / "publication-authority"
# The pipeline user (not root) re-reads every bound receipt on every projection, so modes are set explicitly, never left
# to the writer's umask or to root's defaults: readable by everyone, writable only by the owner.
DIR_MODE, FILE_MODE = 0o755, 0o644


def store_dir(base: Path) -> Path:
    return Path(base).resolve() / STORE


def authority_identity(value: object) -> object:
    """What makes a binding *this* receipt: its content, not where it is stored."""
    if isinstance(value, Mapping) and isinstance(value.get("sha256"), str):
        return {"sha256": value["sha256"], "bytes": value.get("bytes")}
    return value


def same_binding(left: object, right: object) -> bool:
    return (
        isinstance(left, Mapping)
        and isinstance(left.get("sha256"), str)
        and authority_identity(left) == authority_identity(right)
    )


def same_file(left: Path | None, right: Path | None) -> bool:
    """Two paths naming the same receipt: both absent, or the same bytes (not necessarily the same place)."""
    if left is None or right is None:
        return left is None and right is None
    left, right = Path(left), Path(right)
    return left.absolute() == right.absolute() or (
        left.is_file() and right.is_file() and left.read_bytes() == right.read_bytes()
    )


def _verified_bytes(binding: object) -> tuple[bytes, str]:
    if not isinstance(binding, Mapping):
        raise PublicationReconciliationError("publication authority binding is missing")
    source = Path(str(binding.get("path") or ""))
    if source.is_symlink() or not source.is_file():
        raise PublicationReconciliationError(f"publication authority missing: {source}")
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if binding.get("sha256") != digest or binding.get("bytes") != len(data):
        raise PublicationReconciliationError(
            f"publication authority hash/bytes drifted: {source}"
        )
    return data, digest


def _store_once(target: Path, data: bytes) -> None:
    if target.is_file():
        if target.read_bytes() != data:
            raise PublicationReconciliationError(
                f"publication authority store entry differs from its name: {target}"
            )
        if target.stat().st_mode & 0o777 != FILE_MODE:
            os.chmod(target, FILE_MODE)
        if target.parent.stat().st_mode & 0o777 != DIR_MODE:
            os.chmod(target.parent, DIR_MODE)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(target.parent, DIR_MODE)
    temporary = target.with_name(f".{target.name}.tmp-{os.getpid()}-{time.time_ns()}")
    try:
        with temporary.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, FILE_MODE)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    descriptor = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def persist_authority(base: Path, binding: object) -> dict[str, object]:
    """Store the receipt `binding` names in the durable store; return its binding there.

    Refuses when the file is missing or is not the bound bytes.  A binding that
    already points into the store is only verified.  The source is never removed.
    """
    data, digest = _verified_bytes(binding)
    target = store_dir(base) / f"{digest}.json"
    _store_once(target, data)       # also puts the modes right on an entry that is already there
    return {"path": str(target), "sha256": digest, "bytes": len(data)}


def with_durable_authority(base: Path, publication: Mapping[str, object]) -> dict[str, object]:
    """`publication` with its authority bound at the durable location (the writers' entry point)."""
    return {**publication, "authority": persist_authority(base, publication.get("authority"))}


