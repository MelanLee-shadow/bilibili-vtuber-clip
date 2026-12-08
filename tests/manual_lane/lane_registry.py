"""A publication registry for tests of the one "published" definition of a lane clip (title_history.lane_published).

The registry names a lane clip's package `fm-<YYYYMMDD>-<slug>`; the lane reads it as production does (the channel's registry
asset, `publication_registry.DEFAULT_REGISTRY_PATH`, with `AUTOSLICE_BASE`'s runtime overlay) and runtime_gc is given the same file.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from src.autoslice import publication_registry


def package(cid: str, date: str) -> str:
    return f"fm-{date.replace('-', '')}-{cid.lower().replace('_', '-')}"


def register(monkeypatch, tmp_path: Path, rows: list[dict], *, runtime: bool = False) -> tuple[Path, Path]:
    """(the autoslice base, the registry file) holding a published row for each of `rows` ({cid, date, verified=True,
    reconciled_at}); an unverified row carries no reconciliation proof (what the loader accepts and the GC refuses to trust).  With
    `runtime` the rows are the host's runtime overlay under the base (the loader validates each row's receipt, and a process of
    its own that is given AUTOSLICE_BASE reads them too) and the static registry is empty."""
    base = tmp_path / "autoslice-base"
    entries = []
    for row in rows:
        candidate = package(row["cid"], row["date"])
        body = json.dumps({"schema_version": "new-bv-publication-reconciliation-authority.v1", "status": "VERIFIED_PUBLIC", "candidate_id": candidate,
                           "recording_date": row["date"], "bvid": "BV1x", "aid": 1, "cid": 2}).encode() if runtime else b"{}"
        receipt = base / "state" / "publication-authority" / f"{candidate}.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_bytes(body)
        proof = {"schema_version": "publication-reconciliation.v1", "status": "VERIFIED_PUBLIC", "candidate_id": candidate,
                 "recording_date": row["date"], "bvid": "BV1x", "aid": 1, "cid": 2, "authority": {"path": str(receipt), "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)},
                 "reconciled_at": row.get("reconciled_at", "2010-05-02T00:00:00+00:00")}
        entries.append({"candidate_id": candidate, "recording_date": row["date"], "status": "published", "bvid": "BV1x",
                        **({"publication_reconciliation": proof} if row.get("verified", True) else {})})
    registry = tmp_path / "committed-registry.json"
    registry.write_text(json.dumps({"schema_version": "publication-registry.v1", "entries": [] if runtime else entries}), encoding="utf-8")
    if runtime:
        overlay = base / "state" / "publication_registry.runtime.v1.json"
        overlay.write_text(json.dumps({"schema_version": "publication-reconciliation-registry.v1", "entries": entries}), encoding="utf-8")
    monkeypatch.setenv("AUTOSLICE_BASE", str(base))
    monkeypatch.setattr(publication_registry, "DEFAULT_REGISTRY_PATH", registry)
    return base, registry
