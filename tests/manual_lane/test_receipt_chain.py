"""A manuscript that was repaired on the same BV before can be revised again: the registry row then binds the completion
receipt of the latest repair (`same-bv-repair-completed.v1`, or `same-bv-cover-repair-completed.v1` for a cover-only repair
that followed a video repair), not the first-publication receipt, and step 8 of the successor still builds its authority from
the first receipt by walking the chain back (receipt_chain), and compares against the version that is online now.  The
registry and every receipt are tmp files with the fields of the real ones that the chain reads."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest
from fakes import RootOnlyRegistry
from test_fmr_calls import REVIEW_PASS
from test_published_revision import MANUSCRIPT, _closure, _successor

from src.autoslice.manual_lane import receipt_chain, revision_authority
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice import publication_registry
from src.autoslice.lane_publish import authority as lane_authority
from src.autoslice.publication_reconciliation import _sha_entry
from tests.first_publication_fixture import TITLE, authority_sidecar_path, first_publication_registries  # noqa: F401  (the fixture)

OTHER_TITLE = TITLE + "（改）"
REPAIR_TAGS = ["修订后标签甲", "修订后标签乙"]       # the final tags a repair's plan records (what is online after it)
REPAIR_DESC = "修订后的简介"
NEW_CID = 5001


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _bind(fixture: dict, receipt: Path, status: str) -> None:
    """The registry row of the manuscript binds `receipt` as the latest publication (what reconciling a repair does)."""
    registry = json.loads(fixture["registry_path"].read_text(encoding="utf-8"))
    projection = registry["entries"][0]["publication_reconciliation"]
    projection.update(status=status, authority=_sha_entry(receipt), cid=NEW_CID)
    fixture["registry_path"].write_text(json.dumps(registry), encoding="utf-8")
    (fixture["base"] / "state" / "publication_registry.runtime.v1.json").unlink(missing_ok=True)      # it would merge the row back


class Repairs:
    """The files of the repairs a manuscript went through: the first receipt `first`, then `video` (a same-bv-repair-completed
    with its manifest and plan) and `cover` (a same-bv-cover-repair-completed whose plan follows `video` unless `after_video` is False).
    `attest` ({"video": package_attestation, "cover": package_attestation}): the package each repair's manifest attests."""

    def __init__(self, tmp_path: Path, fixture: dict, *, title: str = TITLE, after_video: bool = True, attest: dict | None = None):
        attest = attest or {}
        self.dir = tmp_path / "repairs"
        self.first = authority_sidecar_path(fixture["manifest_path"])
        authority = lane_authority.build(self.first, candidate_id=MANUSCRIPT, title=title,
                                         entries=publication_registry.load_publication_registry()["entries"])
        self.manifest1 = _write(self.dir / "manifest1.json", {"manifest_version": 3, "title": title, "recovery_publication_authority": authority,
                                                              **({"package_attestation": attest["video"]} if "video" in attest else {})})
        self.plan1 = _write(self.dir / "plan1.json", {"plan_id": "plan-1", "recovery_publication_authority": authority,
                                                      "target_metadata": {"title": title, "tags": REPAIR_TAGS, "desc": REPAIR_DESC}})
        self.video_sha, self.cover_sha, self.cover2_sha = _sha(b"repaired video"), _sha(b"repaired cover"), _sha(b"cover only")
        self.video = _write(self.dir / "completed1.json", {
            "schema_version": "same-bv-repair-completed.v1", "status": "VERIFIED_FRESH_LIVE", "rc": 0, "candidate_id": MANUSCRIPT,
            "bvid": fixture["bvid"], "aid": 1001, "new_cid": NEW_CID,
            "manifest": {"path": str(self.manifest1), "sha256": _sha(self.manifest1.read_bytes())},
            "plan": {**_sha_entry(self.plan1), "plan_id": "plan-1"},
            "replacement": {"video": {"bytes": 14, "path": "/x/v.mp4", "sha256": self.video_sha},
                            "cover": {"bytes": 14, "path": "/x/c.png", "sha256": self.cover_sha}},
            "verified_journal_row": {"seq": 3}})
        self.manifest2 = _write(self.dir / "manifest2.json", {"manifest_version": 3, "title": title, "recovery_publication_authority": authority,
                                                              **({"package_attestation": attest["cover"]} if "cover" in attest else {})})
        predecessor = {"predecessor_completion": {"completed": _sha_entry(self.video), "new_cid": NEW_CID}} if after_video else {}
        self.plan2 = _write(self.dir / "plan2.json", {"plan_id": "plan-2", **predecessor,
                                                      "unchanged_metadata": {"title": title, "tags": REPAIR_TAGS, "desc": REPAIR_DESC}})
        self.cover = _write(self.dir / "completed2.json", {
            "schema_version": "same-bv-cover-repair-completed.v1", "status": "VERIFIED_FRESH_LIVE", "rc": 0, "candidate_id": MANUSCRIPT,
            "bvid": fixture["bvid"], "aid": 1001, "unchanged_cid": NEW_CID if after_video else 2002,
            "manifest": {"path": str(self.manifest2), "sha256": _sha(self.manifest2.read_bytes())},
            "plan": {**_sha_entry(self.plan2), "plan_id": "plan-2"},
            "new_cover": {"bytes": 10, "path": "/x/c2.png", "sha256": self.cover2_sha}})


def _step8(tmp_path, monkeypatch, *, boundary: bool = False, unreadable=None):
    """`unreadable`: the files of the closure this process really cannot read (fakes.RootOnlyRegistry), with `boundary`."""
    ctx, rec = _successor(tmp_path / "succ", monkeypatch, cid="clip_r3", review=REVIEW_PASS)
    root = None
    if boundary:
        root = RootOnlyRegistry(monkeypatch, unreadable=unreadable)
        ctx.adapters.remote.on_script = lambda name, body, remote: (
            root.answer(name, body, lambda p: remote.files[p]) or RemoteResult(0, "", ""))
    return ctx, rec, root


def _revision(ctx) -> dict:
    return json.loads((ctx.clip_dir / revision_authority.REVISION_FILE).read_text(encoding="utf-8"))


def _setup(tmp_path, monkeypatch, which, *, title=TITLE, after_video=True):
    fixture = _closure(tmp_path, monkeypatch)
    repairs = Repairs(tmp_path, fixture, title=title, after_video=after_video)
    if which == "video":
        _bind(fixture, repairs.video, "VERIFIED_SAME_BV")
    elif which == "cover":
        _bind(fixture, repairs.cover, "VERIFIED_SAME_BV_COVER")
    return fixture, repairs


CASES = [
    # which receipt the row binds, the title the earlier repair used, a cover repair planned after a video repair
    ("first", TITLE, True), ("video", TITLE, True), ("video", OTHER_TITLE, True), ("cover", TITLE, True), ("cover", TITLE, False)]


@pytest.mark.parametrize("which, earlier_title, after_video", CASES, ids=["first-receipt", "video-completed", "video-completed-other-title",
                                                                           "cover-completed-after-video", "cover-completed-on-first"])
def test_step_8_builds_the_authority_whatever_the_row_binds_and_revision_json_compares_with_the_version_online(
        tmp_path, monkeypatch, first_publication_registries, which, earlier_title, after_video):  # noqa: F811
    fixture, repairs = _setup(tmp_path, monkeypatch, which, title=earlier_title, after_video=after_video)
    ctx, rec, _ = _step8(tmp_path, monkeypatch)
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    authority = json.loads((ctx.clip_dir / revision_authority.AUTHORITY_FILE).read_text(encoding="utf-8"))
    # the receipt itself (the registry may hold it at its durable store path rather than where the writer left it)
    assert authority["source_publication"]["sha256"] == _sha(repairs.first.read_bytes()) and authority["candidate_id"] == MANUSCRIPT
    assert authority["bvid"] == fixture["bvid"] and authority["title"] == TITLE
    video, cover = {"first": (b"video", b"cover")}.get(which, (None, None))
    online = {"first": (_sha(b"video"), _sha(b"cover")),
              "video": (repairs.video_sha, repairs.cover_sha),
              "cover": (repairs.video_sha if after_video else _sha(b"video"), repairs.cover2_sha)}[which]
    doc = _revision(ctx)
    assert doc["published"] == {"video_sha256": online[0], "cover_sha256": online[1]}      # online now, not the first publication
    assert doc["revision"] == {"video_sha256": _sha(b"video"), "cover_sha256": _sha(b"cover")}
    assert doc["changed"] == {"video": _sha(b"video") != online[0], "cover": _sha(b"cover") != online[1]}
    if which == "first" or (which == "cover" and not after_video):
        assert doc["predecessor_completed"] is None
    else:      # the latest repair that changed the video, for repair-plan --predecessor-completed; and whether its authority is this one
        assert doc["predecessor_completed"] == {"path": str(repairs.video), "new_cid": NEW_CID, "authority_equal": earlier_title == TITLE}
    assert sp.step9_review(ctx).ok and [c[0] for c in rec.calls] == ["init", "check", "attest", "seal"]


def test_the_chain_is_walked_inside_the_root_boundary_when_the_row_binds_a_completion(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    fixture, repairs = _setup(tmp_path, monkeypatch, "cover")
    ctx, rec, root = _step8(tmp_path, monkeypatch, boundary=True, unreadable=[fixture["base"], fixture["registry_path"], repairs.dir])
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    assert [n for n, _r in root.calls] == ["s8-published-status", "s8-first-publication", "s8-first-digests"]
    assert _revision(ctx)["predecessor_completed"]["path"] == str(repairs.video)
    assert "--authority-shape-only" in rec.calls[1]


@pytest.mark.parametrize("which", ["first", "video", "cover"], ids=["first-receipt", "video-completed", "cover-completed"])
def test_a_successor_of_a_published_clip_runs_step_8_and_9_when_every_file_of_the_chain_is_really_unreadable(
        tmp_path, monkeypatch, first_publication_registries, which):  # noqa: F811
    """The host's conditions: the registry, the receipts, their manifests and plans are 0600 root, so this process fails on
    each with the exception that reader raises (the registry loader's PermissionError, file_sha256's plain OSError), and
    revision.json is written from what the root boundary answered, for each receipt the registry row can bind."""
    fixture, repairs = _setup(tmp_path, monkeypatch, which)
    ctx, rec, root = _step8(tmp_path, monkeypatch, boundary=True, unreadable=[fixture["base"], fixture["registry_path"], repairs.dir])
    for path in (fixture["registry_path"], repairs.first):
        with pytest.raises(PermissionError):
            path.read_bytes()
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    assert [n for n, _r in root.calls] == ["s8-published-status", "s8-first-publication", "s8-first-digests"]
    doc = _revision(ctx)
    online = {"first": (_sha(b"video"), _sha(b"cover")), "video": (repairs.video_sha, repairs.cover_sha),
              "cover": (repairs.video_sha, repairs.cover2_sha)}[which]
    assert doc["published"] == {"video_sha256": online[0], "cover_sha256": online[1]}
    assert doc["revision"] == {"video_sha256": _sha(b"video"), "cover_sha256": _sha(b"cover")}
    assert (doc["predecessor_completed"] is None) == (which == "first")
    assert sp.step9_review(ctx).ok and "--authority-shape-only" in rec.calls[1]


def test_a_file_that_does_not_exist_is_not_found_through_the_boundary_either_and_the_reason_has_both_errors(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    fixture, repairs = _setup(tmp_path, monkeypatch, "video")
    _gone_plan(fixture, repairs)
    ctx, rec, root = _step8(tmp_path, monkeypatch, boundary=True, unreadable=[fixture["base"], fixture["registry_path"], repairs.dir])
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "REVISION_AUTHORITY_UNBUILT" and rec.calls == []
    assert "PermissionError" in out.note and "the plan of completed1.json: is missing" in out.note and not (ctx.clip_dir / revision_authority.AUTHORITY_FILE).exists()


def _edit_completion(fixture, r, **fields):
    """Change fields of the video completion the row binds, and rebind the row to the changed file (as the sha256 it records)."""
    value = json.loads(r.video.read_text(encoding="utf-8"))
    value.update(fields)
    _write(r.video, value)
    _bind(fixture, r.video, "VERIFIED_SAME_BV")


def _unknown_schema(fixture, r):
    _edit_completion(fixture, r, schema_version="same-bv-something-else.v9")


def _unverified(fixture, r):
    _edit_completion(fixture, r, status="PLANNED")


def _no_authority_in_manifest(fixture, r):
    _write(r.manifest1, {"manifest_version": 3})
    _edit_completion(fixture, r, manifest=_sha_entry(r.manifest1))


def _broken_manifest(fixture, r):
    r.manifest1.unlink()


def _changed_manifest(fixture, r):
    r.manifest1.write_text(r.manifest1.read_text(encoding="utf-8") + "\n", encoding="utf-8")


def _gone_first_receipt(fixture, r):
    r.first.unlink()


def _changed_first_receipt(fixture, r):
    r.first.write_text(r.first.read_text(encoding="utf-8") + "\n", encoding="utf-8")


def _gone_plan(fixture, r):
    r.plan1.unlink()


@pytest.mark.parametrize("damage, words", [
    (_broken_manifest, r"the manifest of completed1.json: is missing"),
    (_changed_manifest, r"the manifest of completed1.json: differs from the sha256"),
    (_no_authority_in_manifest, r"manifest carries no recovery_publication_authority"),
    (_gone_first_receipt, r"the receipt that the repair of completed1.json was built from: is missing"),
    (_changed_first_receipt, r"the receipt that the repair of completed1.json was built from: differs from the sha256"),
    (_gone_plan, r"the plan of completed1.json: is missing"),
    (_unverified, r"not a verified, successful completion"),
    (_unknown_schema, r"schema 'same-bv-something-else.v9' is not a receipt this lane knows"),
], ids=lambda value: getattr(value, "__name__", "").lstrip("_") or None)
def test_a_broken_link_stops_step_8_with_the_link_named(tmp_path, monkeypatch, first_publication_registries, damage, words):  # noqa: F811
    fixture, repairs = _setup(tmp_path, monkeypatch, "video")
    damage(fixture, repairs)
    ctx, rec, _ = _step8(tmp_path, monkeypatch)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "REVISION_AUTHORITY_UNBUILT" and rec.calls == []
    assert re.search(words, out.note), out.note
    assert not (ctx.clip_dir / revision_authority.AUTHORITY_FILE).exists()


def test_the_walk_refuses_a_cycle_and_a_chain_without_an_end(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    manifest_a, manifest_b = tmp_path / "ma.json", tmp_path / "mb.json"
    body = {"schema_version": receipt_chain.VIDEO_COMPLETED, "status": "VERIFIED_FRESH_LIVE", "rc": 0, "new_cid": 1,
            "replacement": {"video": {"sha256": "a" * 64}, "cover": {"sha256": "b" * 64}}}
    # a's manifest binds b as the receipt a was built from, b's manifest binds a: a cycle
    _write(manifest_a, {"recovery_publication_authority": {"source_publication": {"path": str(b), "sha256": "0" * 64}}})
    _write(manifest_b, {"recovery_publication_authority": {"source_publication": {"path": str(a), "sha256": "0" * 64}}})
    plan = _write(tmp_path / "plan.json", {"recovery_publication_authority": {}})
    _write(a, {**body, "manifest": _sha_entry(manifest_a), "plan": _sha_entry(plan)})
    _write(b, {**body, "manifest": _sha_entry(manifest_b), "plan": _sha_entry(plan)})
    # the bindings above carry placeholder hashes: rewrite them with the real ones in dependency order
    for manifest, target in ((manifest_a, b), (manifest_b, a)):
        _write(manifest, {"recovery_publication_authority": {"source_publication": _sha_entry(target)}})
    _write(a, {**body, "manifest": _sha_entry(manifest_a), "plan": _sha_entry(plan)})
    with pytest.raises(receipt_chain.ReceiptChainError, match="differs from the sha256|returns to"):
        receipt_chain.resolve(_sha_entry(a))
