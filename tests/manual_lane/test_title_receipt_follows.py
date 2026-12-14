"""The receipt of a title-only edit of a published manuscript follows the manuscript (title_receipt, revision_authority):
`record-title-receipt` checks it (title_history: status, title, BV, then the sealed old-format receipt of lane_publish.title_receipt)
against the first publication and registers it under the manuscript; step 8 of every successor hands it to the finished-media lane
next to the repair authority, and a cover-only revision of a manuscript whose title was edited, with no receipt registered, stops
before the package is made.  The first publication is the first-publication fixture (tests/first_publication_fixture.py); the
receipt is a hand-written file of the old format, sealed by monkeypatching the sealed set (a file nobody sealed is refused); the
lane's CLI is the recorder of test_fmr_calls; nothing reaches ssh, CPA or the network."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import RootOnlyRegistry, write_title
from test_fmr_calls import REVIEW_PASS
from test_intro_attestation import attest_online
from test_published_revision import _closure, _successor
from test_same_dir_media_host import cut_done, finished, stub_lane
from test_trim_run import TITLE as TITLE_OF_THE_LANE, make_x

from src.autoslice import publication_registry
from src.autoslice.lane_publish import authority as lane_authority
from src.autoslice.lane_publish import title_receipt as sealed_receipts
from src.autoslice.manual_lane import cover_import, revise_run, revision_authority, title_history, title_receipt
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.runner import run_clip
from src.autoslice.manual_lane.stages import STEPS
from src.autoslice.manual_lane.state import StateError
from tests.first_publication_fixture import TITLE as ORIGINAL, authority_sidecar_path, first_publication_registries  # noqa: F401  (the fixture)

MANUSCRIPT = "fm-20261024-clip"        # the lane's candidate id of cid "clip" (test_published_revision)
NOW = "【李豆沙】半分钟后她破防了"           # the title the edit gave: the one the lane's title step makes (test_trim_run.TITLE)
TITLE_FILE = "title/title.txt"
assert NOW != ORIGINAL


def _write_receipt(path: Path, authority: dict, **binding) -> Path:
    """A receipt of the retired title-repair tool, as data: the edit that took the BV from ORIGINAL to `final_title` (NOW)."""
    fields = {key: authority[key] for key in ("bvid", "aid", "cid", "candidate_id")}
    doc = {"schema_version": sealed_receipts.SCHEMA_VERSION, "status": "VERIFIED_TITLE_ONLY",
           "binding": {**fields, "original_title": ORIGINAL, "final_title": NOW, **binding}}
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _seal(monkeypatch, path: Path) -> Path:
    """Put the bytes of `path` into the sealed set (and nothing else): what a receipt sealed on production is."""
    monkeypatch.setattr(sealed_receipts, "SEALED_TITLE_RECEIPT_SHA256", frozenset({hashlib.sha256(path.read_bytes()).hexdigest()}))
    return path


def _authority(fixture: dict, *, title: str = NOW) -> dict:
    """The lane's own same-BV authority of the published manuscript for a successor titled `title`."""
    return lane_authority.build(authority_sidecar_path(fixture["manifest_path"]), candidate_id=MANUSCRIPT, title=title,
                                entries=publication_registry.load_publication_registry()["entries"])


def _retitled(tmp_path, monkeypatch):
    """A published manuscript whose title was edited afterwards (first title ORIGINAL, now NOW): the first-publication closure,
    the registry row, and the sealed title-only receipt of the edit (.receipt, a file under tmp_path/first)."""
    fixture = _closure(tmp_path, monkeypatch)
    authority = _authority(fixture)
    assert authority["observed_public_title"] == ORIGINAL and authority["title"] == NOW
    receipt = _seal(monkeypatch, _write_receipt(tmp_path / "first" / "title-receipt.json", authority))
    return SimpleNamespace(fixture=fixture, receipt=receipt, authority=authority)


def _task(ctx) -> Path:
    return ctx.clip_dir.parent.parent


def _adapters(ctx):
    return lambda _remote_dir: ctx.adapters


def _register(ctx, published, cid="clip"):
    return title_receipt.register(task=_task(ctx), cid=cid, receipt=published.receipt, adapters_for=_adapters(ctx))


def _cover_only(ctx) -> None:
    """The clip is a `revise` successor with a decided cover and the subtitles it was made with: a cover replacement alone."""
    ctx.state.data["imported"] = {"source": "revise"}
    ctx.state.data["imported_cover"] = {"png_sha256": "0" * 64}


def _arg(call, flag):
    return call[call.index(flag) + 1]


# ----- registering the receipt -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("successor", ["clip_r2", "clip_trim", "clip_trim_r2"])
def test_a_registered_receipt_is_the_manuscripts_and_any_successor_gets_it(tmp_path, monkeypatch, first_publication_registries, successor):  # noqa: F811
    published = _retitled(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    write_title(ctx.clip_dir, NOW)
    original = published.receipt

    doc = _register(ctx, published)

    copy_path = Path(doc["receipt"]["path"])
    assert copy_path == _task(ctx) / "title_receipts" / f"{MANUSCRIPT.removeprefix('fm-20261024-')}.title-receipt.json"
    assert copy_path.read_bytes() == original.read_bytes() and doc["receipt"]["sha256"] == hashlib.sha256(original.read_bytes()).hexdigest()
    assert doc["source"] == {"path": str(original.resolve()), "sha256": doc["receipt"]["sha256"]}
    assert doc["bvid"] == published.fixture["bvid"] and doc["final_title"] == NOW and doc["package"] == MANUSCRIPT
    assert doc["full_replay"]["via"] == "DIRECT" and doc["full_replay"]["at"]
    ctx.state.data["clip"]["cid"] = successor
    authority = published.authority
    assert revision_authority.applicable_title_receipt(ctx, authority) == doc == title_receipt.registered(_task(ctx), "clip")
    assert revision_authority.applicable_title_receipt(ctx, {**authority, "title": authority["observed_public_title"]}) is None


def _mutated(published, tmp_path, monkeypatch, mutate, *, sealed=True) -> Path:
    """A changed copy of the receipt; `sealed`: its bytes are in the sealed set (a receipt that was sealed that way), else the
    sealed set still holds the original's bytes (a sealed receipt edited afterwards)."""
    doc = copy.deepcopy(json.loads(published.receipt.read_text(encoding="utf-8")))
    mutate(doc)
    path = tmp_path / "MUTATED-RECEIPT.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return _seal(monkeypatch, path) if sealed else path


@pytest.mark.parametrize("name, mutate, sealed, words", [
    ("status", lambda d: d.update(status="EDIT_ACCEPTED"), True, "not VERIFIED_TITLE_ONLY"),
    ("another BV", lambda d: d["binding"].update(bvid="BV1ZZ9999999"), True, "BV 不符"),
    ("title after the edit differs", lambda d: d["binding"].update(final_title="【李豆沙】另一个标题"), True, "改后标题与稿件现标题不同"),
    ("not a receipt", lambda d: d.pop("binding"), True, "no title-repair receipt"),
    ("edited after it was sealed", lambda d: d["binding"].update(original_title="【李豆沙】被改过的旧标题"), False,
     "is not accepted as the verified title edit of clip: TITLE_RECEIPT_NOT_SEALED"),
    ("sealed, but for another package", lambda d: d["binding"].update(candidate_id="fm-20261024-other"), True,
     "is not accepted as the verified title edit of clip: TITLE_RECEIPT_IDENTITY_DRIFT"),
    ("sealed, but for another cid", lambda d: d["binding"].update(cid=d["binding"]["cid"] + 1), True,
     "is not accepted as the verified title edit of clip: TITLE_RECEIPT_IDENTITY_DRIFT"),
    ("sealed, but the edit changed no title", lambda d: d["binding"].update(original_title=NOW), True,
     "is not accepted as the verified title edit of clip: TITLE_RECEIPT_TITLE_CHAIN_INVALID"),
])
def test_a_receipt_that_is_not_the_verified_title_edit_of_this_manuscript_is_refused_and_nothing_is_registered(
        tmp_path, monkeypatch, first_publication_registries, name, mutate, sealed, words):  # noqa: F811
    published = _retitled(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    write_title(ctx.clip_dir, NOW)
    bad = _mutated(published, tmp_path, monkeypatch, mutate, sealed=sealed)
    with pytest.raises(StateError, match=words):
        title_receipt.register(task=_task(ctx), cid="clip", receipt=bad, adapters_for=_adapters(ctx))
    assert not (_task(ctx) / "title_receipts").exists()


def test_a_hand_written_receipt_nobody_sealed_is_refused_and_nothing_is_registered(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    published = _retitled(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    write_title(ctx.clip_dir, NOW)
    monkeypatch.setattr(sealed_receipts, "SEALED_TITLE_RECEIPT_SHA256", frozenset())      # the same bytes, but not on the sealed list
    with pytest.raises(StateError, match="TITLE_RECEIPT_NOT_SEALED") as err:
        _register(ctx, published)
    assert "metadata-verify-live" in str(err.value) and not (_task(ctx) / "title_receipts").exists()


def test_the_refusal_names_both_titles_when_the_clips_title_is_not_the_one_the_edit_gave(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    published = _retitled(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    write_title(ctx.clip_dir, "【李豆沙】还没改的标题")
    with pytest.raises(StateError) as err:
        _register(ctx, published)
    assert NOW in str(err.value) and "【李豆沙】还没改的标题" in str(err.value) and not (_task(ctx) / "title_receipts").exists()


def test_the_title_to_match_is_the_latest_successors_and_an_unpublished_manuscript_registers_nothing(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    published = _retitled(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    task = _task(ctx)
    write_title(ctx.clip_dir, "【李豆沙】原片上的旧标题")
    successor = task / "clips/clip_r2"
    (successor / "title").mkdir(parents=True)
    write_title(successor, NOW)
    from src.autoslice.manual_lane.state import ClipState
    state = ClipState.load(task / "state/clip.json")
    new = copy.deepcopy(state.data)
    new["clip"]["cid"] = "clip_r2"
    (task / "state/clip_r2.json").write_text(json.dumps(new), encoding="utf-8")
    state.data["clip"].update(status="SUPERSEDED", superseded_by="clip_r2")
    state.save()
    assert title_receipt.latest(task, "clip").data["clip"]["cid"] == "clip_r2"
    assert _register(ctx, published)["final_title"] == NOW                       # the original is superseded: its successor's title counts
    monkeypatch.setattr(title_history, "published_status", lambda *_a: False)
    with pytest.raises(StateError, match="no published row"):
        _register(ctx, published)


def test_a_damaged_registration_stops_instead_of_being_dropped(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    published = _retitled(tmp_path, monkeypatch)
    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    write_title(ctx.clip_dir, NOW)
    doc = _register(ctx, published)
    Path(doc["receipt"]["path"]).write_bytes(b"{}")
    with pytest.raises(StateError, match="differs from the sha256 recorded"):
        title_receipt.registered(_task(ctx), "clip")


# ----- step 8 ----------------------------------------------------------------------------------------------------------------
def _step8(tmp_path, monkeypatch, *, registered: bool, cover_only: bool, title: str = NOW, cid="clip_r2"):
    published = _retitled(tmp_path, monkeypatch)
    ctx, rec = _successor(tmp_path, monkeypatch, cid="clip", review=REVIEW_PASS)
    write_title(ctx.clip_dir, NOW)
    doc = _register(ctx, published) if registered else None
    ctx.state.data["clip"]["cid"] = cid
    write_title(ctx.clip_dir, title)
    if cover_only:
        _cover_only(ctx)
    return ctx, rec, doc, sp.step8_package(ctx)


@pytest.mark.parametrize("cover_only", [True, False], ids=["cover-only", "video"])
def test_step_8_passes_the_registered_receipt_to_check_and_seal_next_to_the_authority(
        tmp_path, monkeypatch, first_publication_registries, cover_only):  # noqa: F811
    ctx, rec, doc, out = _step8(tmp_path, monkeypatch, registered=True, cover_only=cover_only)
    assert out.ok, out.note
    assert sp.step9_review(ctx).ok and [c[0] for c in rec.calls] == ["init", "check", "attest", "seal"]
    check, attest, seal = rec.calls[1], rec.calls[2], rec.calls[3]
    for call in (check, seal):
        assert _arg(call, "--title-receipt") == doc["receipt"]["path"]
        assert _arg(call, "--repair-authority") == str(ctx.clip_dir / revision_authority.AUTHORITY_FILE)
        assert "--authority-shape-only" not in call          # the authority was built here, in this process: not shape-only
    assert "--title-receipt" not in attest
    revision = json.loads((ctx.clip_dir / revision_authority.REVISION_FILE).read_text(encoding="utf-8"))
    assert revision["title"] == {"changed_since_first_publication": True, "first_published": ORIGINAL, "now": NOW,
                                 "receipt": doc["receipt"]["path"]}
    assert any("标题修订回执" in line for line in out.process)


def test_a_cover_only_revision_of_a_retitled_manuscript_without_a_receipt_stops_before_the_package_and_names_the_command(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    ctx, rec, _doc, out = _step8(tmp_path, monkeypatch, registered=False, cover_only=True)
    assert not out.ok and out.reason == revision_authority.TITLE_RECEIPT_UNREGISTERED == "TITLE_RECEIPT_UNREGISTERED"
    assert ORIGINAL in out.note and NOW in out.note and "record-title-receipt" in out.note and f"--task-dir {_task(ctx)}" in out.note
    assert rec.calls == [] and not (ctx.clip_dir / revision_authority.AUTHORITY_FILE).exists()


def test_a_revision_that_replaces_the_video_needs_no_receipt_and_says_so_in_revision_json(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    ctx, rec, _doc, out = _step8(tmp_path, monkeypatch, registered=False, cover_only=False)
    assert out.ok, out.note
    assert sp.step9_review(ctx).ok
    for call in (rec.calls[1], rec.calls[3]):
        assert "--title-receipt" not in call and "--repair-authority" in call
    revision = json.loads((ctx.clip_dir / revision_authority.REVISION_FILE).read_text(encoding="utf-8"))
    assert revision["title"] == {"changed_since_first_publication": True, "first_published": ORIGINAL, "now": NOW, "receipt": None}


@pytest.mark.parametrize("cover_only", [True, False], ids=["cover-only", "video"])
def test_a_receipt_that_gave_another_title_than_this_clips_is_not_carried(tmp_path, monkeypatch, first_publication_registries, cover_only):  # noqa: F811
    """The revision carries a title of its own: the registered edit is not its chain.  A cover-only revision cannot (its title
    must be the one online), so it stops as when none is registered; a video revision replaces the title as well."""
    other = "【李豆沙】这次修订自己改的标题"
    ctx, rec, _doc, out = _step8(tmp_path, monkeypatch, registered=True, cover_only=cover_only, title=other)
    if cover_only:
        assert not out.ok and out.reason == revision_authority.TITLE_RECEIPT_UNREGISTERED and rec.calls == []
    else:
        assert out.ok, out.note
        assert "--title-receipt" not in rec.calls[1]


@pytest.mark.parametrize("cover_only", [True, False], ids=["cover-only", "video"])
def test_when_the_title_was_not_edited_step_8_is_what_it_was(tmp_path, monkeypatch, first_publication_registries, cover_only):  # noqa: F811
    """The first publication's title is the clip's: no receipt is asked for or passed (a registered one is not either)."""
    _closure(tmp_path, monkeypatch)                  # published, never retitled
    ctx, rec = _successor(tmp_path, monkeypatch, cid="clip_r2", review=REVIEW_PASS)
    write_title(ctx.clip_dir, ORIGINAL)
    if cover_only:
        _cover_only(ctx)
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    assert sp.step9_review(ctx).ok
    for call in (rec.calls[1], rec.calls[3]):
        assert "--title-receipt" not in call and _arg(call, "--repair-authority") == str(ctx.clip_dir / revision_authority.AUTHORITY_FILE)
    assert json.loads((ctx.clip_dir / revision_authority.REVISION_FILE).read_text(encoding="utf-8"))["title"] == {
        "changed_since_first_publication": False, "first_published": ORIGINAL, "now": ORIGINAL, "receipt": None}


# ----- the real media host: a root-only registry, receipt and first publication, the lane in the clip's own directory ----------
def test_register_then_revise_then_cover_then_step_9_on_the_media_host_with_root_only_files(
        tmp_path, monkeypatch, real_media_host, first_publication_registries):  # noqa: F811
    host = real_media_host
    published = _retitled(tmp_path, monkeypatch)
    attest_online(MANUSCRIPT, monkeypatch, tmp_path / "intro-base")
    boundary = host.root_only_registry(unreadable=[tmp_path / "first"])      # registry, first publication AND the receipt: unreadable here
    receipt = published.receipt
    with pytest.raises(OSError):
        receipt.read_bytes()
    rec = stub_lane(monkeypatch, tmp_path)
    from test_pipeline_fake_e2e import ScriptedCpa
    from test_published_revision import _cover_push
    from test_review_once import _review
    from test_trim_run import DOUBTS, _script

    cpa = ScriptedCpa({"title": [TITLE_OF_THE_LANE], "review": [_review(verdict="PASS")]})
    settled = [{**d, "affects_meaning": bool(d["affects_meaning"])} for d in DOUBTS]
    ctx = make_x(host.task, cpa, host=host, script=_script(y_rd=host.remote_dir("clip_r2")), doubts=settled)
    cut_done(ctx)
    (ctx.clip_dir / TITLE_FILE).parent.mkdir(parents=True, exist_ok=True)
    write_title(ctx.clip_dir, NOW)
    (ctx.clip_dir / "burn").mkdir(exist_ok=True)       # a published original ran step 5: its intro receipt is there
    (ctx.clip_dir / "burn/intro_result.json").write_text('{"intro_id": null}', encoding="utf-8")

    doc = title_receipt.register(task=host.task, cid="clip", receipt=receipt, adapters_for=host.adapters_for(cpa))
    assert doc["full_replay"]["via"] == "BOUNDARY"                              # replayed in full where the files can be read
    assert Path(doc["receipt"]["path"]).read_bytes() == boundary_bytes(receipt, boundary)      # ... and its copy is this process's
    assert ("s8-title-receipt" in [n for n, _r in boundary.calls])

    assert revise_run.revise_clip(task=host.task, cid="clip", reason="只换封面", adapters_for=host.adapters_for(cpa)) == "clip_r2"
    ctx_y = finished(host, ctx, "clip_r2")
    cover_import.import_cover(ctx_y.state, ctx_y.clip_dir, _cover_push(tmp_path / "push"), decided_by="owner", authority="U7")
    report = run_clip(ctx_y, STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert report.halted_before_upload is True and 9 in report.passed
    check = next(c for c in rec.calls if c[0] == "check")
    assert "--authority-shape-only" in check and _arg(check, "--title-receipt") == doc["receipt"]["path"]
    revision = json.loads((ctx_y.clip_dir / revision_authority.REVISION_FILE).read_text(encoding="utf-8"))
    assert revision["title"]["changed_since_first_publication"] is True and revision["title"]["receipt"] == doc["receipt"]["path"]


def boundary_bytes(receipt: Path, boundary: RootOnlyRegistry) -> bytes:
    """The receipt's bytes as the root boundary reads them (the file is unreadable to this process)."""
    boundary.as_root = True
    boundary._set_modes(True)
    try:
        return receipt.read_bytes()
    finally:
        boundary.as_root = False
        boundary._set_modes(False)


# ----- the command ------------------------------------------------------------------------------------------------------------
def test_record_title_receipt_command_registers_and_reports_the_reason_when_it_cannot(tmp_path, monkeypatch, capsys):
    from src.autoslice.manual_lane import cli

    seen = []
    monkeypatch.setattr(title_receipt, "register", lambda **kw: seen.append(kw) or {"manuscript": "clip", "final_title": NOW})
    assert cli.main(["record-title-receipt", "--task-dir", str(tmp_path), "--cid", "clip_r2", "--receipt", str(tmp_path / "R.json")]) == 0
    assert json.loads(capsys.readouterr().out) == {"manuscript": "clip", "final_title": NOW}
    assert [(kw["task"], kw["cid"], kw["receipt"]) for kw in seen] == [(tmp_path, "clip_r2", tmp_path / "R.json")]

    def refuse(**_kw):
        raise StateError("R.json: not registered for clip: the receipt's status is 'EDIT_ACCEPTED'")
    monkeypatch.setattr(title_receipt, "register", refuse)
    assert cli.main(["record-title-receipt", "--task-dir", str(tmp_path), "--cid", "clip", "--receipt", "R.json"]) == 2
    assert "not registered for clip" in capsys.readouterr().out
