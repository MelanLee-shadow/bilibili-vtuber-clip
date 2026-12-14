"""The intro a successor clip (`<cid>_trim`, `<cid>_r<N>`) burns is the one its manuscript's published version carries, and that is
said once: the upload manifest the version went online with (`package_attestation.intro`, written by lane_publish make-manifest from
the package's intro receipt), read back only through the registry row's receipt chain.  Nothing is taken from the original clip's
working directory (12-05: it was gone and the intro was guessed by id), and a manifest that does not say stops step 5."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fakes import RootOnlyRegistry
from test_lane_publish import PNG, TITLE, _first, _successor, host, package  # noqa: F401  (host: the fixture)
from test_successor_keeps_published import _burn

from src.autoslice.lane_publish import audit, manifest
from src.autoslice.manual_lane import intro_attestation as ia, receipt_chain, step5_burn as burn, title_history
from src.autoslice.manual_lane.step5_burn import step5_burn

HEX = "a" * 64
RECEIPT = {"status": "PREPENDED", "intro_id": "Z4", "intro_offset_ms": 1000}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ----- the generating end: make-manifest ---------------------------------------------------------------------------------------
def _make(tmp_path, name="fm-20261114-clip-a", *, receipt=RECEIPT, seal=None, final_human_review=None):
    pkg = package(tmp_path / f"pkg-{name}", name=name)
    receipt_file = pkg / f"{name}.intro-receipt.json"
    if receipt is None:
        receipt_file.unlink()
    else:
        receipt_file.write_text(json.dumps(receipt), encoding="utf-8")
    if seal:
        seal(pkg, name)
    out = tmp_path / f"upload-{name}"
    out.mkdir()
    (out / "a.json").write_text(json.dumps(audit.audit(pkg)))
    doc = manifest.make(video=pkg / f"{name}.mp4", cover=pkg / f"{name}.cover.png", package_audit=out / "a.json", title=TITLE,
                        tags="虚拟主播,切片", final_human_review=final_human_review, authorized_by="x", quote="y", out=out / "m.json")
    return pkg, doc


def test_make_manifest_writes_the_intro_of_the_packages_intro_receipt_with_that_files_sha256(host, tmp_path):
    pkg, doc = _make(tmp_path)
    assert doc["package_attestation"]["intro"] == {"intro_id": "Z4", "offset_ms": 1000, "sha256": _sha(pkg / f"{pkg.name}.intro-receipt.json")}
    assert json.loads((tmp_path / f"upload-{pkg.name}/m.json").read_text())["package_attestation"]["intro"] == doc["package_attestation"]["intro"]


def test_a_revision_manifest_carries_the_intro_too(host, tmp_path, capsys):
    _pkg, receipt = _first(host, tmp_path, capsys)
    from src.autoslice.lane_publish import first

    pkg, man = _successor(host, tmp_path, capsys, first_receipt=first.receipt_path(tmp_path / "upload1/authorized-upload-manifest.json"),
                          video=b"video-2", cover=PNG + b"2", n=2)
    assert json.loads(man.read_text())["package_attestation"]["intro"] == {
        "intro_id": "Z4", "offset_ms": 1000, "sha256": _sha(pkg / f"{pkg.name}.intro-receipt.json")}


def test_a_channel_whose_intro_is_off_attests_no_intro_not_a_missing_one(host, tmp_path):
    receipt = {"status": "NO_INTRO", "intro_offset_ms": 0, "reason": "intro disabled"}
    pkg, doc = _make(tmp_path, receipt=receipt)
    assert doc["package_attestation"]["intro"] == {"intro_id": None, "offset_ms": 0, "sha256": _sha(pkg / f"{pkg.name}.intro-receipt.json")}


def _drop_seal_entry(pkg, name):
    seal = json.loads((pkg / "review_manifest.json").read_text())
    del seal["items"][0]["intro_receipt"]
    (pkg / "review_manifest.json").write_text(json.dumps(seal))


@pytest.mark.parametrize("receipt, seal", [
    (None, None),                                                                  # the sealed receipt file is not in the package
    (RECEIPT, _drop_seal_entry),                                                   # the seal names no intro receipt
    ({"status": "PREPENDED", "intro_offset_ms": 1000}, None),                      # no intro_id
    ({"status": "PREPENDED", "intro_id": "Z4"}, None),                             # no offset
    ({"status": "PREPENDED", "intro_id": "Z4", "intro_offset_ms": 0}, None),       # an intro that is no length
    ({"status": "FAILED", "intro_id": "Z4", "intro_offset_ms": 1000}, None),       # not a prepended one
    ({"status": "NO_INTRO", "intro_id": "Z4", "intro_offset_ms": 0}, None),        # not the no-intro shape either
], ids=["no-file", "not-sealed", "no-id", "no-offset", "zero-offset", "not-prepended", "half-no-intro"])
def test_a_package_without_a_whole_intro_receipt_is_refused_and_no_half_manifest_is_written(host, tmp_path, receipt, seal):
    with pytest.raises(manifest.Refused, match="片头收据"):
        _make(tmp_path, receipt=receipt, seal=seal)
    assert not (tmp_path / "upload-fm-20261114-clip-a/m.json").exists()


# ----- the reading end: the receipt chain -------------------------------------------------------------------------------------
def _write(path: Path, value: dict) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return {"path": str(path), "sha256": _sha(path), "bytes": path.stat().st_size}


def _intro(intro_id: str | None, offset: int = 1000) -> dict:
    return {"intro_id": intro_id, "offset_ms": offset, "sha256": HEX}


def attest_online(manuscript: str, monkeypatch, base: Path, intro_id: str | None = "Z4") -> None:
    """The migration's file for the version of the published `manuscript` online now (a hand-made closure whose manifest predates the
    field), written where the reader looks (call it before any file is made unreadable)."""
    monkeypatch.setenv("AUTOSLICE_BASE", str(base))
    binding, _manifest = ia.online_manifest(title_history.bound_receipt(manuscript))
    path = ia.sidecar_path(binding["sha256"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": ia.SCHEMA, "manifest": binding, "intro": _intro(intro_id, 1000 if intro_id else 0)}), encoding="utf-8")


def closure_attested(tmp_path, monkeypatch, **kwargs) -> dict:
    """test_published_revision._closure (a first publication whose manifest predates the field) with its intro attested."""
    from test_published_revision import _closure

    fixture = _closure(tmp_path, monkeypatch, **kwargs)
    attest_online("clip", monkeypatch, tmp_path / "intro-base")
    return fixture


class Chain:
    """Receipts as the chain reads them: first publication F (manifest M0), a video repair V (M1, plan P1), a cover repair C
    planned after V (M2).  `bound` is what the registry row binds."""

    def __init__(self, tmp_path: Path, *, first=None, video=None, cover=None, repaired: str | None = None):
        self.dir = tmp_path / "receipts"
        attest = lambda root, intro: {"package_root": root, **({"intro": intro} if intro is not None else {})}
        self.m0 = _write(self.dir / "m0.json", {"package_attestation": attest("/p0", first)})
        self.f_path = self.dir / "first.json"
        self.f = _write(self.f_path, {"schema_version": receipt_chain.FIRST_SCHEMA, "evidence": {"manifest": self.m0}})
        source = {"recovery_publication_authority": {"source_publication": self.f}}
        self.m1 = _write(self.dir / "m1.json", {"package_attestation": attest("/p1", video), **source})
        self.p1 = _write(self.dir / "p1.json", {"recovery_publication_authority": {"bvid": "BV1"}, "target_metadata": {}})
        self.v_path = self.dir / "v.json"
        self.v = _write(self.v_path, {"schema_version": receipt_chain.VIDEO_COMPLETED, "status": "VERIFIED_FRESH_LIVE", "rc": 0,
                                      "new_cid": 5001, "replacement": {"video": {"sha256": HEX}, "cover": {"sha256": HEX}},
                                      "manifest": self.m1, "plan": self.p1})
        self.m2 = _write(self.dir / "m2.json", {"package_attestation": attest("/p2", cover), **source})
        self.p2 = _write(self.dir / "p2.json", {"predecessor_completion": {"completed": self.v}, "unchanged_metadata": {}})
        self.c = _write(self.dir / "c.json", {"schema_version": receipt_chain.COVER_COMPLETED, "status": "VERIFIED_FRESH_LIVE", "rc": 0,
                                              "new_cover": {"sha256": HEX}, "manifest": self.m2, "plan": self.p2})
        self.bound = {"first": self.f, "video": self.v, "cover": self.c}[repaired or "first"]


@pytest.fixture(autouse=True)
def runtime_base(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "base"))      # where the migration's files live


@pytest.fixture
def row(monkeypatch):
    """The registry row of the manuscript binds `row.bound` (a test sets it); `row.asked` the manuscripts it was asked for."""
    class Row:
        bound: object = None
        asked: list[str] = []
        published = True

    state = Row()
    state.asked = []
    monkeypatch.setattr(title_history, "bound_receipt", lambda manuscript: state.asked.append(manuscript) or state.bound)
    monkeypatch.setattr(title_history, "load_publication_registry", lambda *a, **k: {"entries": [
        {"candidate_id": "orig" if state.published else "other", "status": "published"},
        {"candidate_id": "clip", "status": "published"}]})
    return state


@pytest.mark.parametrize("repaired, expected", [("first", "Z-first"), ("video", "Z-video"), ("cover", "Z-video")],
                         ids=["first-publication", "video-repaired", "cover-repaired-after-the-video"])
def test_the_online_intro_is_the_one_the_manifest_of_the_version_online_attests(tmp_path, row, repaired, expected):
    # the cover repair's own manifest attests another package's intro: a cover repair changes no video, so the video completion's counts
    chain = Chain(tmp_path, first=_intro("Z-first"), video=_intro("Z-video"), cover=_intro("Z-cover-pack"), repaired=repaired)
    row.bound = chain.bound
    assert ia.online_intro("clip") == expected and row.asked == ["clip"]


def test_the_package_list_does_not_order_the_versions_so_it_is_not_what_decides(tmp_path, row):
    chain = Chain(tmp_path, first=_intro("Z-first"), video=_intro("Z-video"), cover=_intro("Z-cover-pack"), repaired="cover")
    resolved = receipt_chain.resolve(chain.bound)
    # first publication first, then the walk's order from the latest down: a cover completion sits among them
    assert [p["package_root"] for p in receipt_chain.used_packages(resolved)] == ["/p0", "/p2", "/p1"]
    assert resolved.predecessor_completed == chain.v_path


def test_a_version_that_attests_no_intro_is_told_apart_from_one_that_attests_nothing(tmp_path, row):
    row.bound = Chain(tmp_path, first=_intro(None, 0)).bound
    assert ia.online_intro("clip") is None


@pytest.mark.parametrize("intro", [None, {}, {"intro_id": "Z", "offset_ms": 1000}, {"intro_id": "", "offset_ms": 1000, "sha256": HEX},
                                   {"intro_id": None, "offset_ms": 5, "sha256": HEX}, {"intro_id": "Z", "offset_ms": "1000", "sha256": HEX},
                                   "Z"],
                         ids=["absent", "empty", "no-sha", "empty-id", "no-intro-with-length", "offset-not-int", "not-an-object"])
def test_a_manifest_without_a_whole_intro_record_is_not_guessed_around(tmp_path, row, intro):
    row.bound = Chain(tmp_path, first=intro).bound
    with pytest.raises(burn.IntroNotAttested, match="片头记录"):
        ia.online_intro("clip")


def test_a_broken_chain_or_registry_is_not_guessed_around(tmp_path, row, monkeypatch):
    chain = Chain(tmp_path, first=_intro("Z"))
    row.bound = chain.bound
    chain.dir.joinpath("m0.json").write_text("{}")                      # the manifest is no longer the bytes the receipt bound
    with pytest.raises(burn.IntroNotAttested, match="sha"):
        ia.online_intro("clip")
    row.bound = {"path": str(tmp_path / "gone.json"), "sha256": HEX}      # the receipt is gone
    with pytest.raises(burn.IntroNotAttested):
        ia.online_intro("clip")

    def no_row(_manuscript):
        raise ValueError("the registry holds 0 published rows")

    monkeypatch.setattr(title_history, "bound_receipt", no_row)
    with pytest.raises(burn.IntroNotAttested, match="registry"):
        ia.online_intro("clip")


# ----- step 5 ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cid", ["orig_r2", "orig_trim", "orig_trim_r2"])
def test_a_successor_gets_the_attested_intro_when_the_original_clips_working_directory_is_gone(tmp_path, row, cid):
    """12-05: the original clip's burn/ no longer existed and the intro was picked by the manuscript id."""
    row.bound = Chain(tmp_path / "chain", first=_intro("Z-first"), video=_intro("Z-video"), repaired="video").bound
    ctx = _burn(tmp_path, cid, manuscript_intro="Z-video")
    assert not (ctx.clip_dir.parent / "orig").exists()
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO=Z-video " in ctx.adapters.remote.scripts[-1][1]
    assert any("与「orig」线上那版相同（Z-video）" in line for line in out.process)
    assert row.asked == ["orig"]


def test_a_working_directory_receipt_is_not_a_second_source(tmp_path, row):
    row.bound = Chain(tmp_path / "chain", first=_intro("Z-online")).bound
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z-online")
    stale = ctx.clip_dir.parent / "orig/burn/intro_result.json"
    stale.parent.mkdir(parents=True)
    stale.write_text(json.dumps({"status": "PREPENDED", "intro_id": "Z-stale"}), encoding="utf-8")
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO=Z-online " in ctx.adapters.remote.scripts[-1][1]


def test_a_successor_of_a_manuscript_whose_manifest_has_no_intro_fails_step_5_with_a_code_and_burns_nothing(tmp_path, row):
    row.bound = Chain(tmp_path / "chain", first=None).bound               # a manifest made before the intro was attested
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z4")
    out = step5_burn(ctx)
    assert not out.ok and out.reason == "INTRO_NOT_ATTESTED" and "片头记录" in out.note and "不按稿件 id 猜" in out.note
    assert not ctx.adapters.remote.scripts


def test_a_successor_with_a_broken_chain_fails_step_5_with_the_same_code(tmp_path, row):
    chain = Chain(tmp_path / "chain", first=_intro("Z4"))
    row.bound = chain.bound
    chain.f_path.write_text("{}")
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z4")
    out = step5_burn(ctx)
    assert not out.ok and out.reason == "INTRO_NOT_ATTESTED" and "sha" in out.note and not ctx.adapters.remote.scripts


def test_a_clip_that_is_its_own_manuscript_reads_no_chain(tmp_path, row):
    ctx = _burn(tmp_path, "clip", manuscript_intro="A")
    out = step5_burn(ctx)
    assert out.ok and row.asked == [] and "MANUAL_LANE_PIN_INTRO" not in ctx.adapters.remote.scripts[-1][1]


def test_the_attestation_is_read_through_the_root_boundary_when_the_receipts_are_root_only(tmp_path, row, monkeypatch):
    """The media host's conditions (fakes.RootOnlyRegistry): the receipts and manifests are really unreadable to this process; only
    the boundary call `s5-online-intro` (title_history.serve as root) gets the answer back."""
    chain = Chain(tmp_path / "chain", first=_intro("Z-first"), video=_intro("Z-video"), repaired="video")
    row.bound = chain.bound
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z-video")
    root = RootOnlyRegistry(monkeypatch, unreadable=[chain.dir])
    inner = ctx.adapters.remote.on_script
    ctx.adapters.remote.on_script = lambda name, body, remote: root.answer(name, body, lambda p: remote.files[p]) or inner(name, body, remote)
    with pytest.raises(OSError):
        chain.f_path.read_bytes()
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO=Z-video " in ctx.adapters.remote.scripts[-1][1]
    assert [name for name, request in root.calls if name == "s5-online-intro"] == ["s5-online-intro"]


def test_a_boundary_that_cannot_answer_stops_step_5_with_the_same_code(tmp_path, row, monkeypatch):
    chain = Chain(tmp_path / "chain", first=_intro("Z-first"))
    row.bound = chain.bound
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z4")
    root = RootOnlyRegistry(monkeypatch, root_fails="boom", unreadable=[chain.dir])
    inner = ctx.adapters.remote.on_script
    ctx.adapters.remote.on_script = lambda name, body, remote: root.answer(name, body, lambda p: remote.files[p]) or inner(name, body, remote)
    out = step5_burn(ctx)
    assert not out.ok and out.reason == "INTRO_NOT_ATTESTED" and "boom" in out.note
    assert [name for name, _body in ctx.adapters.remote.scripts] == ["s5-online-intro"]      # only the boundary question: nothing was burned


def test_a_successor_of_an_unpublished_manuscript_has_no_version_online_and_keeps_its_own_burn_receipt(tmp_path, row):
    """Nothing is online yet, so there is no manifest to ask: the original clip's own burn receipt is all there is (as before)."""
    row.published = False
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="A")
    receipt = ctx.clip_dir.parent / "orig/burn/intro_result.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"status": "PREPENDED", "intro_id": "A"}), encoding="utf-8")
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO=A " in ctx.adapters.remote.scripts[-1][1] and row.asked == []


def test_a_real_first_publication_is_read_back_through_the_registry_and_the_receipt_chain(host, tmp_path, capsys, monkeypatch):
    """End to end on the lane's own tool: make-manifest (the intro written), upload, the registry row and its receipt, then the reader."""
    from src.autoslice import publication_registry
    from src.autoslice.lane_publish import registry

    monkeypatch.setattr(title_history, "load_publication_registry", lambda *a, **k: publication_registry.load_publication_registry(runtime_path=registry.path()))
    pkg, _receipt = _first(host, tmp_path, capsys)
    assert ia.online_intro(pkg.name) == "Z4"
