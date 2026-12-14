from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

import pytest

from src.autoslice import publication_reconciliation as reconciliation
from src.autoslice.surface_canon import CHANNEL_PROFILE
from src.autoslice.repository_asset_authority import (
    build_deployed_authority_manifest,
)


DATE = "2026-07-29"
CANDIDATE = "auto_225056_814_887"
BVID = "BV1FBGw6uE6i"
TITLE = f"{CHANNEL_PROFILE.talk_title_prefix}公开后状态必须收敛"
DESCRIPTION = "https://live.bilibili.com/\n测试简介"
TAGS = [CHANNEL_PROFILE.display_name, "虚拟主播", "直播切片"]


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _entry(path: Path) -> dict:
    return {
        "path": str(path.resolve()),
        "sha256": _sha(path),
        "bytes": path.stat().st_size,
    }


def _new_bv_fixture(
    tmp_path: Path,
    *,
    candidate: str = CANDIDATE,
    bvid: str = BVID,
    date: str = DATE,
    base: Path | None = None,
    write_state: bool = True,
    aid: int = 1001,
    published_cid: int = 2002,
    title: str = TITLE,
    publish_policy: dict | None = None,
) -> dict:
    from src.autoslice.title_policy import publish_title_lane

    lane = publish_title_lane(title)
    base = base or (tmp_path / "autoslice")
    package = base / "out" / date / candidate / "final"
    package.mkdir(parents=True)
    video = package / "clip.mp4"
    cover = package / "clip.cover.png"
    record = package / "clip.record.json"
    manifest_path = package / "clip.upload_manifest.json"
    public_path = package / "clip.public_verify.json"
    season_path = package / "clip.season_verify.json"
    uploaded_path = package / "clip.uploaded.json"
    registry_path = tmp_path / "publication_registry.v1.json"
    state_path = base / "state" / f"{date}.json"
    video.write_bytes(b"video")
    cover.write_bytes(b"cover")
    _write_json(
        record,
        {
            "story_contract": {"candidate_id": candidate},
            "delivery_candidate_id": candidate,
        },
    )
    manifest = {
        "manifest_version": 3,
        "title": title,
        "description": DESCRIPTION,
        "tags": TAGS,
        "video": {"path": str(video), "sha256": _sha(video)},
        "cover": {"path": str(cover), "sha256": _sha(cover)},
        "season": {"lane": lane, "season_title": "小主切片" if lane == "talk" else "小主歌唱"},
        "package_attestation": {
            "package_root": str(package.resolve()),
            "record": _entry(record),
        },
    }
    if publish_policy is not None:
        manifest["publish_policy"] = publish_policy
    _write_json(manifest_path, manifest)
    public = {
        "schema_version": "authorized-upload-public-verify.v2",
        "status": "VERIFIED_PUBLIC",
        "bvid": bvid,
        "manifest_title": title,
        "expected": {
            "title": title,
            "description": DESCRIPTION,
            "tags": TAGS,
            "tid": 21,
            "copyright": 2,
            "source": "https://live.bilibili.com/",
        },
        "public_view": {
            "code": 0,
            "state": 0,
            "aid": aid,
            "cid": published_cid,
            "title": title,
            "desc": DESCRIPTION,
            "tid": 21,
            "copyright": 2,
            "is_season_display": True,
        },
        "public_tags": TAGS,
        "member_archive": {
            "aid": aid,
            "bvid": bvid,
            "title": title,
            "desc": DESCRIPTION,
            "tag": ",".join(TAGS),
            "tid": 21,
            "copyright": 2,
            "source": "https://live.bilibili.com/",
        },
        "section_api": {
            "code": 0,
            "episode_match_count": 1,
            "episode_titles": [title],
        },
        "problems": [],
        "verified_at": "2026-07-29T12:00:00+00:00",
    }
    season = {
        "schema_version": "authorized-upload-season-verify.v1",
        "status": "IN_SEASON_PUBLIC",
        "bvid": bvid,
        "title": title,
        "aid": aid,
        "cid": published_cid,
        "verified_at": "2026-07-29T12:00:00+00:00",
    }
    _write_json(public_path, public)
    _write_json(season_path, season)
    uploaded = {
        "schema_version": "authorized-upload-result.v3",
        "status": "VERIFIED_PUBLIC",
        "bvid": bvid,
        "aid": aid,
        "cid": published_cid,
        "title": title,
        "video_sha256": manifest["video"]["sha256"],
        "cover_sha256": manifest["cover"]["sha256"],
        "manifest": str(manifest_path.resolve()),
        "manifest_sha256": _sha(manifest_path),
        "public_verify": str(public_path.resolve()),
        "public_verify_sha256": _sha(public_path),
        "uploaded_at": "2026-07-29T12:01:00+00:00",
    }
    _write_json(uploaded_path, uploaded)
    _write_json(
        registry_path,
        {"schema_version": "publication-registry.v1", "entries": []},
    )
    if write_state:
        _write_json(
            state_path,
            {
                "status": "review_ready_with_failures",
                "picks": [
                    {
                        "candidate_id": candidate,
                        "cid": candidate,
                        "status": "candidate_rejected",
                        "rc": 1,
                        "failure_kind": "subtitle_authority",
                    }
                ],
                "songs": [],
            },
        )
    return {
        "base": base,
        "candidate": candidate,
        "bvid": bvid,
        "date": date,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "public": public,
        "public_path": public_path,
        "season": season,
        "season_path": season_path,
        "uploaded": uploaded,
        "uploaded_path": uploaded_path,
        "registry_path": registry_path,
        "state_path": state_path,
    }


_RECONCILED_FIXTURES: list[dict] = []


def _registry_kw(fixture: dict) -> dict:
    """Explicit registry location for direct calls of the same-BV authority functions."""
    return {
        "registry_path": fixture["registry_path"],
        "runtime_path": fixture["base"] / "state" / "publication_registry.runtime.v1.json",
    }


def merged_registry_loader(real, fixtures: list):
    """A ``load_publication_registry`` stand-in reading the tmp registries of these first-publication fixtures.

    Explicit ``path`` / ``runtime_path`` arguments pass through to ``real`` unchanged.
    """

    def load(path=None, *, runtime_path=None):
        if path is not None or runtime_path is not None or not fixtures:
            return real(path, runtime_path=runtime_path)
        views = [
            real(fx["registry_path"],
                 runtime_path=fx["base"] / "state" / "publication_registry.runtime.v1.json")
            for fx in fixtures
        ]
        merged = views[0]
        for view in views[1:]:
            merged["entries"].extend(view["entries"])
        return merged

    return load


@pytest.fixture
def first_publication_registries(monkeypatch):
    """Point the same-BV authority witness's default registry read at this test's own tmp registries.

    Tests that go through ``validate_new_bv_repair_authority`` & co. via a deep call chain cannot pass
    ``registry_path`` down; the first-publication fixtures write their registry under tmp, so the
    default (production) read is redirected to them for the duration of one test.  Direct callers
    pass ``registry_path`` explicitly instead.
    """
    from src.autoslice import publication_registry

    _RECONCILED_FIXTURES.clear()
    monkeypatch.setattr(
        publication_registry, "load_publication_registry",
        merged_registry_loader(publication_registry.load_publication_registry, _RECONCILED_FIXTURES))
    yield
    _RECONCILED_FIXTURES.clear()


def _install_deployed_registry_authority(fixture: dict) -> Path:
    """Move the fixture registry below a manifest-bound deployed repo tree."""

    repo = fixture["base"].parent / "repo"
    registry = repo / "assets" / "lidousha" / "publication_registry.v1.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_bytes(fixture["registry_path"].read_bytes())
    fixture["registry_path"].unlink()

    commit = "a" * 40
    (repo / "DEPLOYED_COMMIT").write_text(commit + "\n", encoding="utf-8")
    tree_entries = {
        "assets": {
            "type": "dir",
            "mode": stat.S_IMODE((repo / "assets").stat().st_mode),
        },
        "assets/lidousha": {
            "type": "dir",
            "mode": stat.S_IMODE(registry.parent.stat().st_mode),
        },
        "assets/lidousha/publication_registry.v1.json": {
            "type": "file",
            "mode": stat.S_IMODE(registry.stat().st_mode),
            "sha256": _sha(registry),
        },
    }
    tree_sha256 = hashlib.sha256(
        json.dumps(
            tree_entries,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    _write_json(
        repo / "DEPLOYED_MANIFEST.json",
        {
            "schema_version": "oci3-shadow-autoslice-repo-manifest.v1",
            "commit": commit,
            "entries": tree_entries,
            "tree_sha256": tree_sha256,
        },
    )
    authority = build_deployed_authority_manifest(
        repo_root=repo,
        deployed_commit=commit,
        relative_paths=[registry.relative_to(repo)],
    )
    _write_json(repo / "DEPLOYED_AUTHORITY_MANIFEST.json", authority)
    fixture["registry_path"] = registry
    return repo


def _c1_manifest_without_record() -> dict:
    title = "【李豆沙】经小李判断，薇欧拉对阿拉蕾就是铁暗恋！"
    tags = [
        "李豆沙", "虚拟主播", "虚拟UP主", "直播切片", "梦限大",
        "夢限大みゅーたいぷ", "BanG Dream", "邦多利", "磕CP", "上头",
    ]
    return {
        "manifest_version": 3,
        "schema_version": "authorized-upload-manifest.v3",
        "title": title,
        "tags": tags,
        "package_attestation": {
            "package_root": "/private/c1-formal-package",
            "review_manifest": {},
            "package_audit": {},
            "c1_technical_receipt": {},
        },
        "recovery_publication_authority": {
            "schema_version": "fastlane-c1-authorized-same-bv-projection.v1",
            "candidate_id": "auto_173005_934_1166",
            "recording_date": "2026-08-11",
            "bvid": "BV1os8q61Eya",
            "aid": 117132650155234,
            "cid": 41126267272,
            "title": title,
            "tags": tags,
            "same_bv_only": True,
        },
    }


def _cover_successor_projection_fixture(tmp_path: Path) -> tuple[dict, dict, Path]:
    manifest_path = tmp_path / "cover-successor-manifest.json"
    plan_path = tmp_path / "cover-successor.plan.json"
    completed_path = tmp_path / "cover-successor.completed.json"
    manifest = {"title": "封面 successor"}
    _write_json(manifest_path, manifest)
    manifest_binding = {"path": str(manifest_path), "sha256": _sha(manifest_path)}
    new_cover = {"path": str(tmp_path / "cover.png"), "sha256": "a" * 64, "bytes": 10}
    plan = {
        "schema_version": "same-bv-cover-repair-plan.v1",
        "plan_id": "cover-plan-1",
        "bvid": "BV1TEST000001",
        "manifest": manifest_binding,
        "replacement_cover": new_cover,
        "unchanged_cid": 7000001,
        "recovery_publication_authority": {
            "candidate_id": "fixture_cover_successor",
            "bvid": "BV1TEST000001",
            "aid": 6000001,
            # A cover-after-full-repair plan may retain the original
            # authority's CID; the plan's unchanged_cid and before snapshot
            # prove the actual predecessor CID.
            "cid": 6999999,
        },
        "before": {"identity": "before", "ok": True},
    }
    _write_json(plan_path, plan)
    completed = {
        "schema_version": "same-bv-cover-repair-completed.v1",
        "status": "VERIFIED_FRESH_LIVE",
        "rc": 0,
        "remote_mutation": False,
        "candidate_id": "fixture_cover_successor",
        "bvid": "BV1TEST000001",
        "aid": 6000001,
        "unchanged_cid": 7000001,
        "old_cover_url": "old-cover",
        "uploaded_cover_url": "new-cover",
        "new_cover": new_cover,
        "manifest": manifest_binding,
        "plan": {
            "path": str(plan_path),
            "sha256": _sha(plan_path),
            "plan_id": "cover-plan-1",
        },
        "live_snapshot": {"identity": "target", "ok": True},
    }
    _write_json(completed_path, completed)
    current = {
        "schema_version": reconciliation.RECONCILIATION_SCHEMA,
        "status": "VERIFIED_PUBLIC",
        "candidate_id": "fixture_cover_successor",
        "recording_date": "2099-01-02",
        "bvid": "BV1TEST000001",
        "aid": 6000001,
        "cid": 7000001,
        "title": "封面 successor",
        "authority": {"path": str(tmp_path / "old.json"), "sha256": "b" * 64},
    }
    incoming = dict(current)
    incoming.update(
        status="VERIFIED_SAME_BV_COVER",
        authority={
            "path": str(completed_path),
            "sha256": _sha(completed_path),
            "bytes": completed_path.stat().st_size,
        },
    )
    return current, incoming, completed_path


def _bind_historical_review_manifest(
    fixture: dict,
    path: Path,
    *,
    candidate: str = CANDIDATE,
    date: str = DATE,
) -> None:
    review = {
        "schema_version": "lidousha-manual-review-manifest.v1",
        "candidate_id": candidate,
        "date": date,
        "recording_date": date,
        "exact_candidate_ids": [candidate],
        "selection_contract": {"candidate_ids": [candidate]},
        "items": [{"candidate_id": candidate}],
    }
    _write_json(path, review)
    manifest = dict(fixture["manifest"])
    attestation = dict(manifest["package_attestation"])
    attestation["review_manifest"] = _entry(path)
    manifest["package_attestation"] = attestation
    _write_json(fixture["manifest_path"], manifest)
    fixture["manifest"] = manifest
    uploaded = dict(fixture["uploaded"])
    uploaded["manifest_sha256"] = _sha(fixture["manifest_path"])
    _write_json(fixture["uploaded_path"], uploaded)
    fixture["uploaded"] = uploaded


def test_every_publicly_verified_registry_entry_records_when_it_was_reconciled():
    """The pre-upload order check compares these times; an entry without one stops every collaboration upload."""
    repo = Path(__file__).resolve().parents[1]
    registry = json.loads((repo / "assets" / "lidousha" / "publication_registry.v1.json").read_text(encoding="utf-8"))
    missing = [entry.get("bvid") for entry in registry["entries"]
               if entry.get("status") == "published"
               and (entry.get("publication_reconciliation") or {}).get("status") == "VERIFIED_PUBLIC"
               and not (entry.get("publication_reconciliation") or {}).get("reconciled_at")]
    assert missing == []
