"""A published clip as the retired upload tool left it, written as data (test support).

Before the lane had its own upload tool, every first publication was recorded by ``scripts/authorized_upload.py``
through ``publication_reconciliation.reconcile_new_bv_publication``.  Those rows are still what the lane revises on
production, so the lane's tests need them; the tool that wrote them is gone.  ``_reconcile_new`` writes the same files
that writer wrote for the same fixture: the receipt beside the upload manifest (it binds the manifest and carries the
three verification files), the registry's durable copy of that receipt, the row in the static registry and the row in
the runtime overlay.  Frozen 2010-06-11 from the writer's own output: for the fixtures the tests build, these four
files were byte-identical to what the writer produced (the comparison ran before the writer was deleted).  What the
writer did for the retired runner is not done: the day's state file is not updated, and no recovery projection is
written when that file is missing; nothing that is left reads either.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from src.autoslice.publication_authority_store import with_durable_authority
from src.autoslice.surface_canon import CHANNEL_PROFILE

DATE = "2009-12-11"
CANDIDATE = "auto_194040_014_887"
BVID = "BV1095281763"
TITLE = f"{CHANNEL_PROFILE.talk_title_prefix}公开后状态必须收敛"
DESCRIPTION = "https://live.bilibili.com/\n测试简介"
TAGS = [CHANNEL_PROFILE.display_name, "虚拟主播", "直播切片"]
RECEIPT_SCHEMA = "new-bv-publication-reconciliation-authority.v1"
RUNTIME_REGISTRY = Path("state") / "publication_registry.runtime.v1.json"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _entry(path: Path) -> dict:
    return {"path": str(path.resolve()), "sha256": _sha(path), "bytes": path.stat().st_size}


def _new_bv_fixture(tmp_path: Path, *, candidate: str = CANDIDATE, bvid: str = BVID, date: str = DATE, base: Path | None = None,
                    write_state: bool = True, aid: int = 1001, published_cid: int = 2002, title: str = TITLE,
                    publish_policy: dict | None = None) -> dict:
    """The files a first upload left in its package directory, and an empty static registry: nothing is reconciled yet."""
    from src.autoslice.title_policy import publish_title_lane

    lane = publish_title_lane(title)
    base = base or (tmp_path / "autoslice")
    package = base / "out" / date / candidate / "final"
    package.mkdir(parents=True)
    video, cover, record = package / "clip.mp4", package / "clip.cover.png", package / "clip.record.json"
    manifest_path, public_path = package / "clip.upload_manifest.json", package / "clip.public_verify.json"
    season_path, uploaded_path = package / "clip.season_verify.json", package / "clip.uploaded.json"
    registry_path = tmp_path / "publication_registry.v1.json"
    state_path = base / "state" / f"{date}.json"
    video.write_bytes(b"video")
    cover.write_bytes(b"cover")
    _write_json(record, {"story_contract": {"candidate_id": candidate}, "delivery_candidate_id": candidate})
    manifest = {
        "manifest_version": 3, "title": title, "description": DESCRIPTION, "tags": TAGS,
        "video": {"path": str(video), "sha256": _sha(video)},
        "cover": {"path": str(cover), "sha256": _sha(cover)},
        "season": {"lane": lane, "season_title": "小主切片" if lane == "talk" else "小主歌唱"},
        "package_attestation": {"package_root": str(package.resolve()), "record": _entry(record)},
    }
    if publish_policy is not None:
        manifest["publish_policy"] = publish_policy
    _write_json(manifest_path, manifest)
    public = {
        "schema_version": "authorized-upload-public-verify.v2", "status": "VERIFIED_PUBLIC", "bvid": bvid, "manifest_title": title,
        "expected": {"title": title, "description": DESCRIPTION, "tags": TAGS, "tid": 21, "copyright": 2,
                     "source": "https://live.bilibili.com/"},
        "public_view": {"code": 0, "state": 0, "aid": aid, "cid": published_cid, "title": title, "desc": DESCRIPTION, "tid": 21,
                        "copyright": 2, "is_season_display": True},
        "public_tags": TAGS,
        "member_archive": {"aid": aid, "bvid": bvid, "title": title, "desc": DESCRIPTION, "tag": ",".join(TAGS), "tid": 21,
                           "copyright": 2, "source": "https://live.bilibili.com/"},
        "section_api": {"code": 0, "episode_match_count": 1, "episode_titles": [title]},
        "problems": [], "verified_at": "2009-12-11T12:00:00+00:00",
    }
    season = {"schema_version": "authorized-upload-season-verify.v1", "status": "IN_SEASON_PUBLIC", "bvid": bvid, "title": title,
              "aid": aid, "cid": published_cid, "verified_at": "2009-12-11T12:00:00+00:00"}
    _write_json(public_path, public)
    _write_json(season_path, season)
    uploaded = {
        "schema_version": "authorized-upload-result.v3", "status": "VERIFIED_PUBLIC", "bvid": bvid, "aid": aid, "cid": published_cid,
        "title": title, "video_sha256": manifest["video"]["sha256"], "cover_sha256": manifest["cover"]["sha256"],
        "manifest": str(manifest_path.resolve()), "manifest_sha256": _sha(manifest_path),
        "public_verify": str(public_path.resolve()), "public_verify_sha256": _sha(public_path),
        "uploaded_at": "2009-12-11T12:01:00+00:00",
    }
    _write_json(uploaded_path, uploaded)
    _write_json(registry_path, {"schema_version": "publication-registry.v1", "entries": []})
    if write_state:
        _write_json(state_path, {"status": "review_ready_with_failures", "songs": [], "picks": [
            {"candidate_id": candidate, "cid": candidate, "status": "candidate_rejected", "rc": 1, "failure_kind": "subtitle_authority"}]})
    return {"base": base, "candidate": candidate, "bvid": bvid, "date": date, "manifest": manifest, "manifest_path": manifest_path,
            "public": public, "public_path": public_path, "season": season, "season_path": season_path, "uploaded": uploaded,
            "uploaded_path": uploaded_path, "registry_path": registry_path, "state_path": state_path}


_RECONCILED_FIXTURES: list[dict] = []


def _registry_kw(fixture: dict) -> dict:
    """Explicit registry location for direct calls of the same-BV authority functions."""
    return {"registry_path": fixture["registry_path"], "runtime_path": fixture["base"] / RUNTIME_REGISTRY}


def merged_registry_loader(real, fixtures: list):
    """A ``load_publication_registry`` stand-in reading the tmp registries of these first-publication fixtures.

    Explicit ``path`` / ``runtime_path`` arguments pass through to ``real`` unchanged.
    """

    def load(path=None, *, runtime_path=None):
        if path is not None or runtime_path is not None or not fixtures:
            return real(path, runtime_path=runtime_path)
        views = [real(fx["registry_path"], runtime_path=fx["base"] / RUNTIME_REGISTRY) for fx in fixtures]
        merged = views[0]
        for view in views[1:]:
            merged["entries"].extend(view["entries"])
        return merged

    return load


@pytest.fixture
def first_publication_registries(monkeypatch):
    """Point the default registry read at this test's own tmp registries.

    Code that reads the registry through a deep call chain cannot be handed ``registry_path``; the first-publication
    fixtures write their registry under tmp, so the default (production) read is redirected to them for one test.
    """
    from src.autoslice import publication_registry

    _RECONCILED_FIXTURES.clear()
    monkeypatch.setattr(publication_registry, "load_publication_registry",
                        merged_registry_loader(publication_registry.load_publication_registry, _RECONCILED_FIXTURES))
    yield
    _RECONCILED_FIXTURES.clear()


def authority_sidecar_path(manifest_path: Path) -> Path:
    """Where the retired writer put the receipt of the upload whose manifest is `manifest_path`."""
    name = manifest_path.name
    stem = name[: -len(".upload_manifest.json")] if name.endswith(".upload_manifest.json") else name
    return manifest_path.with_name(f"{stem}.publication_reconciliation.json")


def _write_sorted(path: Path, payload: dict, mode: int) -> None:
    """The retired writer's JSON: sorted keys, two spaces, one trailing newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    os.chmod(path, mode)


def _upsert(path: Path, schema: str, row: dict) -> None:
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schema_version": schema, "entries": []}
    key = (row["candidate_id"], row["recording_date"])
    doc["entries"] = [r for r in doc["entries"] if (r.get("candidate_id"), r.get("recording_date")) != key] + [row]
    _write_sorted(path, doc, 0o644)


def _reconcile_new(fixture: dict, *, at: str = "2009-12-11T12:01:00+00:00") -> dict:
    """Record the first publication of `fixture` as the retired writer recorded it (see the module text)."""
    if not any(fx["registry_path"] == fixture["registry_path"] for fx in _RECONCILED_FIXTURES):
        _RECONCILED_FIXTURES.append(fixture)
    manifest_path = fixture["manifest_path"].resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    public = json.loads(fixture["public_path"].read_text(encoding="utf-8"))
    candidate, date, bvid = fixture["candidate"], fixture["date"], fixture.get("bvid", BVID)

    def carried(path: Path) -> dict:
        path = path.resolve()
        return {"path": str(path), "sha256": _sha(path), "bytes": path.stat().st_size, "payload": json.loads(path.read_text(encoding="utf-8"))}

    receipt = {
        "schema_version": RECEIPT_SCHEMA, "status": "VERIFIED_PUBLIC", "candidate_id": candidate, "recording_date": date, "bvid": bvid,
        "aid": public["public_view"]["aid"], "cid": public["public_view"]["cid"], "title": manifest["title"], "created_at": at,
        "evidence": {"manifest": _entry(manifest_path), "public_verify": carried(fixture["public_path"]),
                     "season_verify": carried(fixture["season_path"]), "uploaded": carried(fixture["uploaded_path"])},
    }
    sidecar = authority_sidecar_path(manifest_path)
    _write_sorted(sidecar, receipt, 0o600)
    base = Path(fixture["base"]).resolve()
    projection = with_durable_authority(base, {
        "schema_version": "publication-reconciliation.v1", "status": "VERIFIED_PUBLIC", "candidate_id": candidate, "recording_date": date,
        "bvid": bvid, "aid": receipt["aid"], "cid": receipt["cid"], "title": receipt["title"], "authority": _entry(sidecar),
        "reconciled_at": at})
    row = {"candidate_id": candidate, "recording_date": date, "bvid": bvid, "status": "published"}
    _upsert(base / RUNTIME_REGISTRY, "publication-reconciliation-registry.v1", {**row, "publication_reconciliation": projection})
    _upsert(Path(fixture["registry_path"]), "publication-registry.v1", {
        **row, "note": "post-publish reconciliation; public authority hash-bound",
        "publication_reconciliation": {key: projection[key] for key in ("schema_version", "status", "authority", "reconciled_at")}})
    return {"schema_version": "publication-reconciliation.v1", "status": "VERIFIED_PUBLIC", "candidate_id": candidate,
            "recording_date": date, "bvid": bvid, "registry_path": str(Path(fixture["registry_path"]).resolve()),
            "runtime_registry_paths": [str(base / RUNTIME_REGISTRY)]}
