"""A registry row's receipt must outlive the directory its writer worked in (12-05: a cleaned-up repair directory made the
whole runtime registry unreadable).  The witness tests below use only the writers' own entry points and fail on code that binds
the receipt where the writer left it; the rest cover the shared store, the identity rule and the migration."""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from src.autoslice import publication_reconciliation as reconciliation
from src.autoslice.publication_registry import load_publication_registry
from tests.test_publication_reconciliation import BVID, CANDIDATE, DATE, _sha, _write_json

Error = reconciliation.PublicationReconciliationError


def _runtime(base: Path) -> Path:
    return reconciliation.runtime_registry_path(base)


def _rows(base: Path) -> list[dict]:
    return json.loads(_runtime(base).read_text(encoding="utf-8"))["entries"]


def _in_store(base: Path, binding: dict) -> bool:
    return Path(binding["path"]) == base.resolve() / "state" / "publication-authority" / f"{binding['sha256']}.json"


def _completed(fixture: dict, name: str = "completed.json", *, cid: int = 3003) -> Path:
    """A same-BV completion receipt as the repair tool leaves it in its own work directory."""
    path = fixture["manifest_path"].parent / name
    _write_json(path, {
        "schema_version": "same-bv-repair-completed.v1", "status": "VERIFIED_FRESH_LIVE", "rc": 0,
        "verified_at": "2026-07-29T13:00:00+00:00", "candidate_id": CANDIDATE, "bvid": BVID, "aid": 1001, "new_cid": cid,
        "manifest": {"path": str(fixture["manifest_path"].resolve()), "sha256": _sha(fixture["manifest_path"])},
        "live_snapshot": {
            "creator": {"available": True, "bvid": BVID, "aid": 1001, "videos": [{"cid": cid}]},
            "public": {"available": True, "bvid": BVID, "aid": 1001, "state": 0, "cid": cid},
            "section": {"available": True, "matches": [{"bvid": BVID, "aid": 1001, "cid": cid}]},
        }})
    return path


def _static_row(fixture: dict) -> None:
    _write_json(fixture["registry_path"], {"schema_version": "publication-registry.v1", "entries": [
        {"candidate_id": CANDIDATE, "recording_date": DATE, "status": "published", "bvid": BVID, "cid": 100}]})


# -- witness: the incident --------------------------------------------------------------------------------------------


def test_lane_writer_row_survives_the_removal_of_its_work_directory(tmp_path, monkeypatch):
    from src.autoslice.lane_publish import registry
    from src.autoslice.lane_publish.common import bind

    base = tmp_path / "base"
    (base / "state").mkdir(parents=True)
    monkeypatch.setenv("AUTOSLICE_BASE", str(base))
    work = tmp_path / "package" / "upload"
    work.mkdir(parents=True)
    receipt = work / "first.uploaded.json"
    _write_json(receipt, {"schema_version": "new-bv-publication-reconciliation-authority.v1", "status": "VERIFIED_PUBLIC",
                          "candidate_id": "lane-store-a", "recording_date": DATE, "bvid": "BV1LANESTORE1", "aid": 7, "cid": 8})
    registry.add_published(candidate_id="lane-store-a", recording_date=DATE, bvid="BV1LANESTORE1", aid=7, cid=8,
                           title="t", authority=bind(receipt))
    shutil.rmtree(work.parent)
    rows = registry.rows_for(registry.load()["entries"], bvid="BV1LANESTORE1")
    assert len(rows) == 1 and _in_store(base, rows[0]["publication_reconciliation"]["authority"])

    done = tmp_path / "package2" / "completed.json"                         # a repair of that BV rebinds the row
    _write_json(done, {"schema_version": "same-bv-repair-completed.v1", "status": "VERIFIED_FRESH_LIVE", "rc": 0,
                       "candidate_id": "lane-store-a", "bvid": "BV1LANESTORE1", "aid": 7, "new_cid": 9})
    registry.rebind("BV1LANESTORE1", status="VERIFIED_SAME_BV", receipt=bind(done), aid=7, cid=9, title="t2")
    shutil.rmtree(done.parent)
    row = registry.rows_for(registry.load()["entries"], bvid="BV1LANESTORE1")[0]
    assert row["publication_reconciliation"]["status"] == "VERIFIED_SAME_BV"
    assert _in_store(base, row["publication_reconciliation"]["authority"])


# -- the store ---------------------------------------------------------------------------------------------------------

def test_the_store_is_content_addressed_idempotent_and_never_removes_the_source(tmp_path):
    from src.autoslice.publication_authority_store import persist_authority, store_dir

    source = tmp_path / "work" / "r.json"
    _write_json(source, {"a": 1})
    binding = reconciliation._sha_entry(source)
    first = persist_authority(tmp_path / "base", binding)
    assert first["sha256"] == binding["sha256"] and first["bytes"] == binding["bytes"]
    assert Path(first["path"]) == store_dir(tmp_path / "base") / f"{binding['sha256']}.json"
    assert persist_authority(tmp_path / "base", binding) == first          # a second writer of the same receipt: no-op
    assert persist_authority(tmp_path / "base", first) == first            # a binding already in the store is only verified
    assert source.is_file() and sorted(p.name for p in store_dir(tmp_path / "base").iterdir()) == [f"{binding['sha256']}.json"]


@pytest.mark.parametrize("damage", ["changed", "missing", "bytes"])
def test_the_store_refuses_a_receipt_that_is_not_the_bound_bytes(tmp_path, damage):
    from src.autoslice.publication_authority_store import persist_authority, store_dir

    source = tmp_path / "r.json"
    _write_json(source, {"a": 1})
    binding = reconciliation._sha_entry(source)
    if damage == "changed":
        _write_json(source, {"a": 2})
    elif damage == "missing":
        source.unlink()
    else:
        binding["bytes"] += 1
    with pytest.raises(Error):
        persist_authority(tmp_path / "base", binding)
    assert not store_dir(tmp_path / "base").exists()


def test_a_corrupt_store_entry_is_not_taken_for_the_receipt(tmp_path):
    from src.autoslice.publication_authority_store import persist_authority, store_dir

    source = tmp_path / "r.json"
    _write_json(source, {"a": 1})
    binding = reconciliation._sha_entry(source)
    target = store_dir(tmp_path / "base") / f"{binding['sha256']}.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    with pytest.raises(Error, match="differs from its name"):
        persist_authority(tmp_path / "base", binding)


def test_state_is_not_a_garbage_collection_root(tmp_path):
    from src.autoslice import runtime_gc
    from src.autoslice.publication_authority_store import store_dir

    base = tmp_path / "base"
    store_dir(base).mkdir(parents=True)
    for name in ("out", "private-runs", "reports", "candidates", ".prepared-deliveries", "lidousha", "repo/lidousha"):
        (base / name).mkdir(parents=True)
    roots = [path for path, _category in runtime_gc.roots(base, tmp_path / "home")]
    assert roots and not any(path == base / "state" or store_dir(base).is_relative_to(path) for path in roots)


# -- identity: the receipt is its content, the path is only where it is -------------------------------------------------


# -- unchanged rules ---------------------------------------------------------------------------------------------------


# -- migration of existing rows ----------------------------------------------------------------------------------------


# -- the pipeline user reads the store; some of the old receipts only root could ----------------------------------------------

pytestmark_root = pytest.mark.skipif(os.geteuid() == 0, reason="a root-only directory does not stop root")

_SCHEMAS = {
    "VERIFIED_PUBLIC": ("new-bv-publication-reconciliation-authority.v1", {}),
    "VERIFIED_SAME_BV": ("same-bv-repair-completed.v1", {"rc": 0}),
    "VERIFIED_SAME_BV_COVER": ("same-bv-cover-repair-completed.v1", {"rc": 0}),
    "VERIFIED_SAME_BV_METADATA": ("same-bv-metadata-edit-completed.v1", {"rc": 0}),
}


def test_the_store_is_readable_by_everyone_and_writable_only_by_its_owner_whatever_the_umask(tmp_path):
    from src.autoslice.publication_authority_store import persist_authority, store_dir

    source = tmp_path / "r.json"
    _write_json(source, {"a": 1})
    old = os.umask(0o077)                                                         # a service umask that hides files from others
    try:
        stored = Path(persist_authority(tmp_path / "base", reconciliation._sha_entry(source))["path"])
    finally:
        os.umask(old)
    assert stat.S_IMODE(stored.stat().st_mode) == 0o644 and stat.S_IMODE(store_dir(tmp_path / "base").stat().st_mode) == 0o755
    stored.chmod(0o600)                                                           # a damaged entry is put right, not trusted
    store_dir(tmp_path / "base").chmod(0o700)
    persist_authority(tmp_path / "base", reconciliation._sha_entry(source))
    assert stat.S_IMODE(stored.stat().st_mode) == 0o644 and stat.S_IMODE(store_dir(tmp_path / "base").stat().st_mode) == 0o755


# -- the files a row binds besides its receipt (12-06: the release directory of a same-BV repair was root-only) -------------

_KINDS = {"completed manifest": 1, "record": 1, "attested subtitle": 1, "review manifest": 1}


def _load(base: Path) -> list[dict]:
    """The merged registry's runtime rows (the channel's committed rows are not what these tests are about)."""
    mine = {(r["candidate_id"], r["recording_date"]) for r in _rows(base)}
    return [e for e in load_publication_registry(runtime_path=_runtime(base))["entries"]
            if (e.get("candidate_id"), e.get("recording_date")) in mine]


def _writer_state(tmp_path: Path, fixture: dict) -> tuple[Path, Path]:
    from tests.test_publication_content_coverage import BVID as T06_BVID, CANDIDATE_ID, RECORDING_DATE, SECOND_CANDIDATE_ID

    base = tmp_path / "base"
    _write_json(base / "state" / f"{RECORDING_DATE}.json", {"status": "review_ready", "songs": [], "picks": [
        {"candidate_id": CANDIDATE_ID, "status": "review_ready", "bvid": T06_BVID},
        {"candidate_id": SECOND_CANDIDATE_ID, "status": "review_ready", "bvid": T06_BVID}]})
    registry = tmp_path / "publication_registry.v1.json"
    _write_json(registry, {"schema_version": "publication-registry.v1", "entries": []})
    return base, registry


# -- the registry file stays readable by the pipeline user ---------------------------------------------------------------


def test_the_lane_writer_leaves_the_registry_readable_whatever_the_umask(tmp_path, monkeypatch):
    from src.autoslice.lane_publish import registry
    from src.autoslice.lane_publish.common import bind

    base = tmp_path / "base"
    (base / "state").mkdir(parents=True)
    monkeypatch.setenv("AUTOSLICE_BASE", str(base))
    receipt = tmp_path / "receipt.json"
    _write_json(receipt, {"schema_version": "new-bv-publication-reconciliation-authority.v1", "status": "VERIFIED_PUBLIC",
                          "candidate_id": "lane-mode", "recording_date": DATE, "bvid": "BV1LANEMODE01", "aid": 7, "cid": 8})
    old = os.umask(0o077)
    try:
        registry.add_published(candidate_id="lane-mode", recording_date=DATE, bvid="BV1LANEMODE01", aid=7, cid=8,
                               title="t", authority=bind(receipt))
    finally:
        os.umask(old)
    assert stat.S_IMODE(registry.path().stat().st_mode) & 0o644 == 0o644


# -- the deploy check (L5, 12-06 cleanup order): a row bound anywhere but the store turns the deploy red --------------------
