"""Which sealed package is protected from `redo` and from step 8: the one that went online.  A successor clip (`<cid>_r<N>`,
`<cid>_trim`) builds a package of the manuscript's name in its own directory; it is protected only once a manifest of the
manuscript's receipt chain (the first publication, a completed video repair, a completed cover repair) attests it, by path
or by the sha256 of its review manifest.  A successor's package that was sealed but never used online is made again; the
published original's package stays protected; a registry or chain that cannot be read stops with "cannot tell" and the package
is left.  The registry and the receipts are tmp files; `real` runs the cases under the media host's conditions
(fakes.RealMediaHost: the clip's local directory is its remote one, and the registry and every receipt file are really
unreadable to this process, so they are read only through the root boundary)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import SESSION, FakeRemote
from test_published_revision import MANUSCRIPT, _closure, _successor
from test_receipt_chain import Repairs, _bind

from src.autoslice.manual_lane import redo
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState, StateError
from tests.first_publication_fixture import first_publication_registries  # noqa: F401  (the fixture)

SEALED_STARTS = ["package", "title_cover", "tags", "burn", "cut"]       # every one of them has the package in its closure


def _clip(world, cid: str, seal: str) -> tuple[ClipState, Path]:
    """The state of clip `cid` with a sealed package built in its directory (a marker file inside); returns it and the package."""
    remote_dir = world.host.remote_dir(cid) if world.real else f"/r/{cid}"
    clip = {"cid": cid, "recording_date": "2026-10-24", "source_name": "s.flv", "start_ms": 0, "end_ms": 1000, "remote_dir": remote_dir}
    state = ClipState.create(world.task / "state" / f"{cid}.json", clip=clip, session=SESSION)
    ctx = Ctx(state=state, session=state.data["session"], clip_dir=world.task / "clips" / cid, remote_dir=remote_dir, adapters=Adapters())
    package = sp.package_dir(ctx)
    package.mkdir(parents=True)
    (package / "marker").write_text("the package", encoding="utf-8")
    (package / "review_manifest.json").write_text(seal, encoding="utf-8")
    state.record("package", ok=True, reason="", products={"marker": str(package / "marker")}, cpa=[], note="n")
    state.save()
    return state, package


def _attestation(package: Path, mode: str) -> dict:
    """What a manifest of a publication attests about `package`: the same package (by path and sha256), a copy of it elsewhere
    (the sha256 only), the directory alone (the path only), or another package."""
    seal = package / "review_manifest.json"
    digest = hashlib.sha256(seal.read_bytes()).hexdigest()
    elsewhere = package.parent / "elsewhere"
    return {"full": {"package_root": str(package), "review_manifest": {"path": str(seal), "sha256": digest, "bytes": seal.stat().st_size}},
            "copy": {"package_root": str(elsewhere), "review_manifest": {"path": str(elsewhere / "review_manifest.json"), "sha256": digest}},
            "path": {"package_root": str(package)},
            "other": {"package_root": str(elsewhere), "review_manifest": {"path": str(elsewhere / "review_manifest.json"), "sha256": "0" * 64}}}[mode]


class World:
    def __init__(self, tmp_path, monkeypatch, host, real):
        self.tmp_path, self.monkeypatch, self.host, self.real = tmp_path, monkeypatch, host, real
        self.task = host.task if real else tmp_path / "task"
        self.fixture = _closure(tmp_path, monkeypatch)
        self.boundary = None

    def online(self, package: Path | None, *, link: str = "cover", mode: str = "full", after_video: bool = False, earlier: Path | None = None):
        """The registry row binds the completion of `link` ('cover': a completed cover swap, 'video': a completed video swap)
        whose manifest attests `package`; `earlier` (with after_video): the package the video swap before the cover swap attested."""
        attest = {}
        if package is not None:
            attest[link] = _attestation(package, mode)
        if earlier is not None:
            attest["video"] = _attestation(earlier, "full")
        self.repairs = Repairs(self.tmp_path, self.fixture, after_video=after_video, attest=attest)
        receipt, status = (self.repairs.cover, "VERIFIED_SAME_BV_COVER") if link == "cover" else (self.repairs.video, "VERIFIED_SAME_BV")
        _bind(self.fixture, receipt, status)

    def close(self, *, root_fails: str | None = None):
        """Everything of the chain is read only through the boundary from here on (`real`); returns adapters_for."""
        if self.real:
            files = [self.fixture["base"], self.fixture["registry_path"], *([self.repairs.dir] if hasattr(self, "repairs") else [])]
            self.boundary = self.host.root_only_registry(root_fails=root_fails, unreadable=files)
            return self.host.adapters_for(None)
        return lambda _remote_dir: Adapters(remote=FakeRemote())

    def calls(self) -> list[str]:
        return [name for name, _request in self.boundary.calls] if self.boundary else []


@pytest.fixture(params=[False, True], ids=["plain", "real-media-host"])
def world(request, tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    host = request.getfixturevalue("real_media_host") if request.param else None
    return World(tmp_path, monkeypatch, host, request.param)


@pytest.fixture
def plain(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    return World(tmp_path, monkeypatch, None, False)


def _redo(world, adapters_for, cid, start):
    return redo.redo_clip(task=world.task, cid=cid, start=start, adapters_for=adapters_for)


# ----- never used online: not protected ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("start", SEALED_STARTS)
def test_a_sealed_successor_that_never_went_online_can_be_redone_from_the_package_or_before_it(world, start):
    _state, package = _clip(world, "clip_r2", "r2 seal")
    adapters_for = world.close()
    out = _redo(world, adapters_for, "clip_r2", start)
    assert "package" in out["closure"] and not package.exists()                       # the package and its tree are made again
    if world.real:
        assert world.calls() == ["s8-published-status", "s8-used-packages"]           # asked through the boundary, nothing else


def test_a_sealed_successor_that_only_a_package_of_another_clip_went_online_for_is_not_protected(world):
    _state, package = _clip(world, "clip_r2", "r2 seal")
    world.online(package, mode="other")                                              # the swap used a different package
    out = _redo(world, world.close(), "clip_r2", "title_cover")
    assert out["start"] == "title_cover" and not package.exists()


def _step8_ctx(world, monkeypatch):
    """Step 8 of clip_r2 with a sealed package of its own in place; returns the context, the old package and the lane recorder."""
    ctx, rec = _successor(world.tmp_path / "step8", monkeypatch, cid="clip_r2")
    old = sp.package_dir(ctx)
    old.mkdir(parents=True)
    (old / "marker").write_text("old", encoding="utf-8")
    (old / "review_manifest.json").write_text("r2 seal", encoding="utf-8")
    return ctx, old, rec


def test_step_8_makes_a_sealed_successor_package_again(plain, monkeypatch):
    ctx, old, rec = _step8_ctx(plain, monkeypatch)
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    assert not (old / "marker").exists() and [c[0] for c in rec.calls] == ["init", "check"]


# ----- used online: protected -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("link", ["cover", "video"])
@pytest.mark.parametrize("mode", ["full", "copy", "path"])
@pytest.mark.parametrize("start", ["package", "cut"])
def test_a_successor_package_that_a_completed_swap_used_cannot_be_redone_from_the_package_or_before_it(world, link, mode, start):
    state, package = _clip(world, "clip_r2", "r2 seal")
    world.online(package, link=link, mode=mode)
    adapters_for = world.close()
    before = state.path.read_bytes()
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED.*线上版本.*revise"):
        _redo(world, adapters_for, "clip_r2", start)
    assert state.path.read_bytes() == before and (package / "marker").is_file()
    assert _redo(world, adapters_for, "clip_r2", "review")["closure"] == ["review", "upload"]      # after the package: allowed


def test_a_package_a_video_swap_used_before_a_later_cover_swap_is_still_protected(world):
    state, package = _clip(world, "clip_r2", "r2 seal")
    world.online(_clip(world, "clip_r3", "r3 seal")[1], link="cover", after_video=True, earlier=package)
    with pytest.raises(StateError, match="PUBLISHED_PACKAGE_PROTECTED"):
        _redo(world, world.close(), "clip_r2", "package")
    assert (package / "marker").is_file()


def test_step_8_refuses_a_successor_package_that_went_online_and_leaves_it(plain, monkeypatch):
    ctx, old, rec = _step8_ctx(plain, monkeypatch)
    plain.online(old)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "PUBLISHED_PACKAGE_PROTECTED" and "线上版本" in out.note and "`revise`" in out.note
    assert (old / "marker").is_file() and rec.calls == []


def test_the_original_clips_package_stays_protected_whatever_the_chain_attests(world):
    state, package = _clip(world, "clip", "original seal")
    world.online(None)                                                               # a chain that attests no package of this directory
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED.*已发布的包不许覆盖.*revise"):
        _redo(world, world.close(), "clip", "package")
    assert (package / "marker").is_file()


# ----- cannot tell: refused --------------------------------------------------------------------------------------------------
def test_a_chain_that_attests_no_package_is_cannot_tell_and_the_package_is_left(world):
    state, package = _clip(world, "clip_r2", "r2 seal")
    world.online(None)                                                               # the completion's manifest carries no package_attestation
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED.*无法判定" + ("" if world.real else r".*package_attestation")):
        _redo(world, world.close(), "clip_r2", "package")      # (under the host's conditions the reason is cut before the boundary's half)
    assert (package / "marker").is_file()


def test_a_chain_file_that_is_gone_is_cannot_tell_and_the_package_is_left(world):
    state, package = _clip(world, "clip_r2", "r2 seal")
    world.online(package)
    world.repairs.manifest2.unlink()
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED.*无法判定"):
        _redo(world, world.close(), "clip_r2", "package")
    assert (package / "marker").is_file()


def test_a_boundary_that_cannot_answer_is_cannot_tell_and_the_package_is_left(world):
    if not world.real:
        pytest.skip("the root boundary exists on the media host only")
    state, package = _clip(world, "clip_r2", "r2 seal")
    world.online(package)
    adapters_for = world.close(root_fails="sudo: a password is required")
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED"):
        _redo(world, adapters_for, "clip_r2", "package")
    assert (package / "marker").is_file() and world.calls() == ["s8-published-status"]


def test_a_registry_without_a_receipt_chain_is_cannot_tell(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import title_history

    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": [
        {"candidate_id": MANUSCRIPT, "status": "published", "bvid": "BV1"}]})
    state, package = _clip(SimpleNamespace(real=False, task=tmp_path / "task"), "clip_trim", "trim seal")
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED.*无法判定"):
        redo.redo_clip(task=tmp_path / "task", cid="clip_trim", start="package", adapters_for=lambda _rd: Adapters(remote=FakeRemote()))
    assert (package / "marker").is_file()


def test_a_registry_that_does_not_list_the_manuscript_as_published_protects_nothing(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import title_history

    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": [
        {"candidate_id": MANUSCRIPT, "status": "hold_pending_review", "bvid": ""}]})
    state, package = _clip(SimpleNamespace(real=False, task=tmp_path / "task"), "clip_r2", "r2 seal")
    redo.redo_clip(task=tmp_path / "task", cid="clip_r2", start="package", adapters_for=lambda _rd: Adapters(remote=FakeRemote()))
    assert not package.exists()


def test_the_projection_must_say_which_packages_went_online(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import title_history

    monkeypatch.setattr(title_history, "through_boundary", lambda ctx, request, call: {"packages": "none"})
    with pytest.raises(ValueError, match="USED_PACKAGES_PROJECTION_INVALID"):
        title_history.used_packages(None, MANUSCRIPT)
