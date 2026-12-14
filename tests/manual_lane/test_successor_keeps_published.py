"""A revision changes what it is for and nothing else.  A successor of a published manuscript (`<cid>_trim`, `<cid>_r<N>`) keeps
the tags online (step 7 reads them through the root boundary and asks no model), the intro its published version carries
(step 5 asks for it under the manuscript's id and pins it), and revision.json says conspicuously when a cover-only revision
differs from the version online anyway.  The registry and the receipts are really unreadable files here (fakes.RootOnlyRegistry),
the finished-media lane is the recorder of test_fmr_calls; nothing reaches ssh, CPA or the network."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, RootOnlyRegistry, make_ctx
from test_fmr_calls import REVIEW_PASS, RD
from test_published_revision import _closure, _successor
from test_receipt_chain import REPAIR_DESC, REPAIR_TAGS, _revision, _setup

from src.autoslice import branding_intro as bi
from src.autoslice.manual_lane import publication_id, revision_authority, step5_burn as burn, step7_tags
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step5_burn import step5_burn
from tests.first_publication_fixture import DESCRIPTION, TAGS, first_publication_registries  # noqa: F401  (the fixture)

ONLINE = {"first": TAGS, "video": REPAIR_TAGS, "cover": REPAIR_TAGS}


def _tool_forbidden(name, body, remote):
    """The scripts of a clip whose tags are online: only the root boundary may be asked; the tags tool must not run."""
    assert name != "s7-tags", "the tags tool ran for a successor of a published manuscript"
    return RemoteResult(0, "", "")


def _boundary_ctx(tmp_path, monkeypatch, which, *, cid="clip_r2", root_fails=None):
    fixture, repairs = _setup(tmp_path, monkeypatch, which)
    ctx, rec = _successor(tmp_path / "succ", monkeypatch, cid=cid, review=REVIEW_PASS)
    root = RootOnlyRegistry(monkeypatch, root_fails=root_fails, unreadable=[fixture["base"], fixture["registry_path"], repairs.dir])
    ctx.adapters.remote.on_script = lambda name, body, remote: (
        root.answer(name, body, lambda p: remote.files[p]) or _tool_forbidden(name, body, remote))
    return ctx, rec, root


# ----- tags -------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("which", ["first", "video", "cover"], ids=["first-receipt", "video-completed", "cover-completed"])
@pytest.mark.parametrize("cid", ["clip_r2", "clip_trim"])
def test_step_7_of_a_successor_keeps_the_tags_online_and_asks_neither_tool_nor_model(
        tmp_path, monkeypatch, first_publication_registries, which, cid):  # noqa: F811
    ctx, _rec, root = _boundary_ctx(tmp_path, monkeypatch, which, cid=cid)
    out = si.step7_tags(ctx)
    assert out.ok, out.note
    tags = json.loads((ctx.clip_dir / "tags/tags.json").read_text(encoding="utf-8"))
    assert tags["final_tags"] == ONLINE[which] and tags["status"] == "OK" and tags["source"] == step7_tags.ONLINE_SOURCE
    assert tags["final_tag_line"] == ",".join(ONLINE[which]) and out.cpa == []
    assert [name for name, _request in root.calls] == ["s8-published-status", "s7-online-tags"]
    assert "不调用标签工具与模型" in "\n".join(out.process)
    # the fmr tags check binds the file to the title and the subtitles it is packaged with
    assert tags["input_binding"]["title_sha256"] and tags["input_binding"]["srt_sha256"]


def test_a_review_cannot_change_the_tags_of_a_successor_of_a_published_manuscript(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    ctx, _rec, _root = _boundary_ctx(tmp_path, monkeypatch, "first")
    assert si.step7_tags(ctx).ok
    before = (ctx.clip_dir / "tags/tags.json").read_bytes()
    assert step7_tags.apply_review_tags(ctx, ["另一个标签"]) is False and step7_tags.apply_review_tags(ctx, None) is False
    assert (ctx.clip_dir / "tags/tags.json").read_bytes() == before and "reviewed_tags" not in ctx.state.data


def test_when_the_tags_online_cannot_be_read_step_7_stops_with_the_reason_and_generates_nothing(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    ctx, _rec, _root = _boundary_ctx(tmp_path, monkeypatch, "first", root_fails="sudo: a password is required")
    out = si.step7_tags(ctx)
    assert not out.ok and out.reason == "ONLINE_TAGS_UNREADABLE" and "sudo: a password is required" in out.note
    assert "clip_r2" in out.note and json.loads((ctx.clip_dir / "tags/tags.json").read_text(encoding="utf-8")) == {}       # untouched


def test_a_completion_whose_plan_records_no_final_tags_is_not_guessed_from_the_first_publication(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    fixture, repairs = _setup(tmp_path, monkeypatch, "video")
    from test_receipt_chain import _edit_completion, _sha_entry, _write
    plan = json.loads(repairs.plan1.read_text(encoding="utf-8"))
    del plan["target_metadata"]
    _write(repairs.plan1, plan)
    _edit_completion(fixture, repairs, plan={**_sha_entry(repairs.plan1), "plan_id": "plan-1"})
    ctx, _rec = _successor(tmp_path / "succ", monkeypatch, cid="clip_r2", review=REVIEW_PASS)
    out = si.step7_tags(ctx)
    assert not out.ok and out.reason == "ONLINE_TAGS_UNREADABLE" and "records no final tags" in out.note


def test_a_successor_of_an_unpublished_manuscript_and_a_plain_clip_still_get_generated_tags(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import title_history

    for cid in ("clip_trim", "clip"):
        ctx, _rec = _successor(tmp_path / cid, monkeypatch, cid=cid)
        rows = [{"candidate_id": "fm-20261024-clip", "status": "hold_pending_review", "bvid": ""}]
        monkeypatch.setattr(title_history, "load_publication_registry", lambda rows=rows: {"entries": rows})
        ran = []

        def tool(name, body, remote):
            ran.append(name)
            if name == "s7-tags":
                remote.files[f"{RD}/tags/tags.json"] = json.dumps({"status": "OK", "final_tags": ["生成标签"]}).encode()
            return RemoteResult(0, "", "")

        ctx.adapters.remote.on_script = tool
        out = si.step7_tags(ctx)
        assert out.ok and ran == ["s7-tags"], (cid, out.note)
        assert json.loads((ctx.clip_dir / "tags/tags.json").read_text(encoding="utf-8"))["final_tags"] == ["生成标签"]


def test_the_tags_tool_hands_everything_it_wrote_in_tags_back_to_the_lane_user(tmp_path, monkeypatch):
    """The tool runs as root and writes `tags/.normal-text-generations/` next to tags.json: the whole directory is handed back."""
    from src.autoslice.manual_lane.layout import layout

    ctx, _rec = _successor(tmp_path, monkeypatch, cid="clip")
    bodies = []

    def tool(name, body, remote):
        bodies.append(body)
        remote.files[f"{RD}/tags/tags.json"] = json.dumps({"status": "OK", "final_tags": ["生成标签"]}).encode()
        return RemoteResult(0, "", "")

    ctx.adapters.remote.on_script = tool
    assert si.step7_tags(ctx).ok
    user = layout().remote_user
    assert f"sudo -n chown -R {user}:{user} {RD}/tags 2>/dev/null || true" in bodies[0]
    assert f"chown {user}:{user} {RD}/tags/tags.json" not in bodies[0]


# ----- revision.json against the version online ---------------------------------------------------------------------------
def _staged_step8(tmp_path, monkeypatch, which, *, cover_only: bool, cid="clip_r2", video=b"video", tags=None, description=DESCRIPTION):
    ctx, rec, root = _boundary_ctx(tmp_path, monkeypatch, which, cid=cid)
    ctx.state.data["imported"] = {"source": "revise" if cover_only else "push", "decided_by": "owner"}
    ctx.state.data["imported_cover"] = {"png_sha256": "x"} if cover_only else None
    if ctx.state.data["imported_cover"] is None:
        del ctx.state.data["imported_cover"]
    ctx.adapters.remote.files[f"{RD}/burn/final.mp4"] = video
    (ctx.clip_dir / "tags/tags.json").write_text(json.dumps({"final_tags": ONLINE[which] if tags is None else tags}), encoding="utf-8")
    monkeypatch.setattr(sp, "description_text", lambda title, p=None: description)
    return ctx, root


def test_a_cover_only_revision_that_matches_the_version_online_carries_no_flag(tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    ctx, _root = _staged_step8(tmp_path, monkeypatch, "first", cover_only=True)
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    doc = _revision(ctx)
    assert doc["flags"] == [] and doc["metadata_changed"] == {"tags": False, "description": False} and doc["changed"]["video"] is False
    assert not any("【注意" in line for line in out.process)


def test_a_revision_of_a_repost_is_not_flagged_for_the_source_line_bilibili_keeps_ahead(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    """The version online was published as a repost: its description leads with the source line, which is Bilibili's and which
    the upload tool sends back on the edit.  The successor package carries the description without it (a new archive has none)."""
    assert DESCRIPTION.startswith("https://live.bilibili.com/\n")
    ctx, _root = _staged_step8(tmp_path, monkeypatch, "first", cover_only=True,
                               description=DESCRIPTION.removeprefix("https://live.bilibili.com/\n"))
    out = sp.step8_package(ctx)
    assert out.ok, out.note
    doc = _revision(ctx)
    assert doc["flags"] == [] and doc["metadata_changed"] == {"tags": False, "description": False}


@pytest.mark.parametrize("which", ["first", "video", "cover"])
def test_a_cover_only_revision_that_differs_from_the_version_online_is_flagged_loudly_and_does_not_stop(
        tmp_path, monkeypatch, first_publication_registries, which):  # noqa: F811
    ctx, _root = _staged_step8(tmp_path, monkeypatch, which, cover_only=True, video=b"another video", tags=["别的标签"],
                               description=DESCRIPTION + "x" if which == "first" else REPAIR_DESC + "x")
    out = sp.step8_package(ctx)
    assert out.ok, out.note                                                       # the upload step chooses the route, this step stops nothing
    doc = _revision(ctx)
    assert doc["changed"]["video"] is True and doc["metadata_changed"] == {"tags": True, "description": True}
    assert len(doc["flags"]) == 3 and all("只换封面的修订" in line for line in doc["flags"])
    loud = [line for line in out.process if line.startswith("【注意·不拦】")]
    assert [line[len("【注意·不拦】"):] for line in loud] == doc["flags"]
    assert any("视频变了" in line and "片头" in line for line in loud) and any("标签变了" in line for line in loud)
    assert any("简介变了" in line for line in loud)


def test_a_revision_that_also_changes_the_subtitles_or_the_cut_is_not_flagged_for_a_changed_video(
        tmp_path, monkeypatch, first_publication_registries):  # noqa: F811
    ctx, _root = _staged_step8(tmp_path, monkeypatch, "first", cover_only=False, video=b"another video")
    out = sp.step8_package(ctx)
    assert out.ok and _revision(ctx)["changed"]["video"] is True and _revision(ctx)["flags"] == []
    assert not any("【注意" in line for line in out.process)


# ----- the intro --------------------------------------------------------------------------------------------------------------
def _burn(tmp_path, cid, *, manuscript_intro):
    def run(name, body, remote):
        remote.files[f"/r/{cid}/burn/intro_result.json"] = json.dumps(
            {"status": "PREPENDED", "intro_id": manuscript_intro or "A", "intro_offset_ms": 1000}).encode()
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    ctx.state.data["clip"]["cid"] = cid
    ctx.state.data["clip"]["remote_dir"] = ctx.remote_dir = f"/r/{cid}"
    speaker = ctx.clip_dir / "speaker/speaker.srt"
    speaker.parent.mkdir(parents=True)
    speaker.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
    return ctx


@pytest.mark.parametrize("cid, manuscript", [("semantictalk_686120_762640_r2", "semantictalk_686120_762640"),
                                             ("semantictalk_686120_762640_trim", "semantictalk_686120_762640"),
                                             ("semantictalk_686120_762640_trim_r2", "semantictalk_686120_762640"),
                                             ("semantictalk_686120_762640", "semantictalk_686120_762640")])
def test_the_intro_is_asked_for_under_the_manuscripts_id_so_a_successor_meets_the_same_one_shot_binding(tmp_path, monkeypatch, cid, manuscript):
    monkeypatch.setattr(burn, "_manuscript_intro", lambda _ctx, _manuscript: ("A", True))      # what the chain attests: test_intro_attestation
    ctx = _burn(tmp_path, cid, manuscript_intro=None)
    assert step5_burn(ctx).ok
    script = ctx.adapters.remote.scripts[-1][1]
    assert f"2026-10-24 {manuscript} " in script or f"2026-10-24 {manuscript}\n" in script or f"2026-10-24 {manuscript} ||" in script
    assert cid == manuscript or cid not in script.replace(f"/r/{cid}", "").replace(f"{cid}/", "")


def _with_online_intro(tmp_path, monkeypatch, cid, manuscript, intro_id):
    """A successor whose manuscript's published version attests `intro_id` (what burn.online_intro reads through the receipt chain:
    tests/manual_lane/test_intro_attestation.py); the manuscript's own working directory does not exist."""
    asked = []
    monkeypatch.setattr(burn, "_manuscript_intro", lambda _ctx, m: (asked.append(m) or intro_id, True))
    ctx = _burn(tmp_path, cid, manuscript_intro="Z4")
    assert not (ctx.clip_dir.parent / manuscript).exists()
    return ctx, asked


def test_a_successor_pins_the_intro_its_manuscripts_published_version_attests_and_says_so(tmp_path, monkeypatch):
    ctx, asked = _with_online_intro(tmp_path, monkeypatch, "orig_r2", "orig", "Z4")
    out = step5_burn(ctx)
    assert asked == ["orig"]
    assert out.ok and "MANUAL_LANE_PIN_INTRO=Z4 " in ctx.adapters.remote.scripts[-1][1]
    assert any("与「orig」线上那版相同（Z4）" in line for line in out.process)


def test_a_successor_whose_pinned_intro_is_no_longer_offered_says_which_one_it_got_instead(tmp_path, monkeypatch):
    ctx, _asked = _with_online_intro(tmp_path, monkeypatch, "orig_r2", "orig", "Z0-retired")
    out = step5_burn(ctx)
    assert out.ok and any("Z0-retired" in line and "已不在当前可选" in line for line in out.process)


def test_a_successor_whose_online_version_attests_no_intro_says_so_and_pins_nothing(tmp_path, monkeypatch):
    ctx, _asked = _with_online_intro(tmp_path, monkeypatch, "orig_r2", "orig", None)
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO" not in ctx.adapters.remote.scripts[-1][1]
    assert any("线上那版的上传清单记的是没有片头" in line for line in out.process)


def test_a_successor_whose_online_intro_is_not_attested_stops_before_any_remote_work_and_never_guesses(tmp_path, monkeypatch):
    def refuse(_ctx, _manuscript):
        raise burn.IntroNotAttested("没有片头记录")

    monkeypatch.setattr(burn, "_manuscript_intro", refuse)
    ctx = _burn(tmp_path, "orig_r2", manuscript_intro="Z4")
    out = step5_burn(ctx)
    assert not out.ok and out.reason == "INTRO_NOT_ATTESTED" and "没有片头记录" in out.note
    assert not ctx.adapters.remote.scripts


def test_a_clip_that_is_not_a_successor_is_burned_exactly_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(burn, "_manuscript_intro", lambda *_a: pytest.fail("a clip that is its own manuscript reads no chain"))
    ctx = _burn(tmp_path, "clip", manuscript_intro="Z4")
    out = step5_burn(ctx)
    assert out.ok and "MANUAL_LANE_PIN_INTRO" not in ctx.adapters.remote.scripts[-1][1] and not any("后继片" in line for line in out.process)


@pytest.mark.parametrize("pin, picked", [("B", "B"), ("gone", "A")], ids=["pinned-member", "retired-pin-left-to-the-rotation"])
def test_the_remote_helper_applies_the_pin_only_to_a_rotation_member(tmp_path, monkeypatch, pin, picked):
    helper = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote/prepend_intro.py"
    source, result = tmp_path / "main.mp4", tmp_path / "result.json"
    source.write_bytes(b"main")
    candidates = [{"intro_id": "A", "media_path": "a", "media_sha256": "0" * 64}, {"intro_id": "B", "media_path": "b", "media_sha256": "1" * 64}]
    context = {"candidates": candidates, "rotation_effective_weights": {"A": 1, "B": 1}, "rotation_mode": "main-sha256"}
    monkeypatch.setattr(bi, "require_branding_intro", lambda *a, **k: context)
    monkeypatch.setenv("MANUAL_LANE_REMOTE_REPO", str(helper.parents[3]))
    monkeypatch.setenv("MANUAL_LANE_INTRO_DIR", str(tmp_path))
    monkeypatch.setenv("MANUAL_LANE_PIN_INTRO", pin)
    # the helper sets this variable in this process: registering it here (empty = no pick) makes monkeypatch remove it again,
    # where delenv on an absent variable records nothing and left the pin in every later test of the worker
    monkeypatch.setenv(bi.BRANDING_INTRO_PICK_ENV, "")
    monkeypatch.setattr(sys, "argv", [str(helper), str(source), str(tmp_path / "out.mp4"), str(tmp_path / "work"), str(result),
                                     "2026-10-24", "clip"])
    seen = []

    def fake_prepend(*, context, main_path, work_dir):
        # sha 0: the rotation alone would pick the first member; the pin is what makes the difference
        pick, _receipt = bi._pick_intro(context, "0" * 64)
        seen.append(pick["intro_id"])
        return {"status": "PREPENDED", "intro_id": pick["intro_id"], "intro_offset_ms": 1}

    monkeypatch.setattr(bi, "prepend_branding_intro", fake_prepend)
    runpy.run_path(str(helper), run_name="__main__")
    assert seen == [picked]


def test_the_ids_that_decide_what_a_successor_contains_all_follow_the_manuscript():
    for cid in ("a_r2", "a_trim", "a_trim_r3"):
        assert publication_id.publication_cid(cid) == "a"
    assert publication_id.lineage_ending("a") is None and publication_id.lineage_ending("a_trim") == "trim"
    assert publication_id.lineage_ending("a_trim_r2") == "revise" and publication_id.lineage_ending("a_r2") == "revise"
    assert revision_authority.REVISION_FILE == "revision.json"


@pytest.mark.parametrize("title_is_live,flagged", [(True, 3), (False, 2)])
def test_tags_that_differ_are_flagged_only_when_the_title_is_the_one_online(
        tmp_path, monkeypatch, first_publication_registries, title_is_live, flagged):  # noqa: F811
    """A title that was changed brings tags made from it, so differing tags are no anomaly then (the same class as published_retitle)."""
    ctx, _root = _staged_step8(tmp_path, monkeypatch, "first", cover_only=True, video=b"another video", tags=["别的标签"],
                               description=DESCRIPTION + "x")
    monkeypatch.setattr(revision_authority, "_title_is_live", lambda *_a: title_is_live)
    assert sp.step8_package(ctx).ok
    doc = _revision(ctx)
    assert doc["metadata_changed"]["tags"] is True and len(doc["flags"]) == flagged
    assert any("标签与线上不同" in line for line in doc["flags"]) is title_is_live
