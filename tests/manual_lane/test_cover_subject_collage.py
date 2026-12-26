"""Step 6 cover makes the person-dominant collage itself (brief BRIEF-cover-subject-collage, 70-cover).

Pure parts (face-driven crop, text fit, ranking, thumbnail choice) are tested on plain numbers; the lane parts run
step6_title_cover on the fake remote of test_cover_candidates.  Concurrency is proved with an event barrier, never with
timing; every number comes from lane_rules `cover`."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
from pathlib import Path

import pytest

from fakes import FakeCpa, FakeRemote, cover_verdict, make_ctx
from test_cover_candidates import RD, _ctx
from test_cover_rotation_peers import TITLE as PEERS_TITLE
from test_cover_rotation_peers import FRAME_HOST_FACE, LocalRemote, _clip_ctx, _picture, needs_renderer
from test_published_revision import _step6

from src.autoslice.manual_lane import cover_emote_pick, cover_mood, cover_pick, step6_title
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.cover_thumb import read_thumb
from src.autoslice.manual_lane.lane_rules import rules

COVER = rules("cover")
TARGET = round(COVER["face_target_frac"] * 1080)
FLOOR = round(COVER["face_floor_frac"] * 1080)


def _load(name):
    path = Path(si.REMOTE_TOOLS) / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_collage_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _choose(ctx):
    return json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text(encoding="utf-8"))


# ----- the face-driven crop (cover_face_crop.py) ---------------------------------------------------------------------------
def test_the_target_comes_from_the_lane_rules_and_the_veto_floor_is_the_25_percent_the_pipeline_already_has():
    assert COVER["face_target_frac"] == 0.43 and COVER["face_floor_frac"] == 0.25
    assert "face_target_frac_source" in COVER and "face_floor_frac_source" in COVER      # every number carries its source
    assert (TARGET, FLOOR) == (464, 270) and si.COVER_FACE_FLOOR_PX == FLOOR


def test_the_crop_stops_where_the_head_would_be_cut_and_records_the_face_height_it_really_got():
    fc = _load("cover_face_crop")
    face = [900, 330, 1100, 540]                                  # 210 px: far below the 464 px target
    reached = fc.plan_crop(face, 250, [], COVER)
    assert reached["limited_by"] is None and reached["face_px"] >= TARGET - 1
    limited = fc.plan_crop(face, 10, [], COVER)                   # her head reaches the top of the frame
    assert limited["limited_by"] == "REGION" and 210 < limited["face_px"] < TARGET
    assert limited["face_px"] == fc.frame_face(face, limited["crop"])[3] - fc.frame_face(face, limited["crop"])[1]
    assert limited["crop"][1] <= 10                               # the head top stays inside what is kept


def test_the_head_top_is_read_from_the_vision_answer_and_a_nonsense_one_is_dropped():
    fc = _load("cover_face_crop")
    assert fc.read_head('{"host_face": [100, 200, 300, 400], "host_head_top": 120}', 1920, 1080) == ([100, 200, 300, 400], 120)
    assert fc.read_head('{"host_face": [100, 200, 300, 400], "host_head_top": 260}', 1920, 1080) == ([100, 200, 300, 400], None)
    assert fc.read_head('{"host_face": [100, 200, 3000, 400], "host_head_top": null}', 1920, 1080) == (None, None)
    assert fc.read_head("not json", 1920, 1080) == (None, None)


# ----- text yielding to the face (cover_text_fit.py) ------------------------------------------------------------------------
def _ink(widths):
    """ink(i, size) of a fake renderer: width = chars * size, height = 1.3 * size."""
    return lambda i, size: (widths[i] * size, round(size * 1.3))


STYLE = {"size_ratio": 0.8}


def test_the_face_top_a_punchline_of_the_floor_size_needs_is_computed_before_rendering():
    tf = _load("cover_text_fit")
    ink = _ink([4, 4])
    need = tf.need_face_top(ink, 2, COVER, COVER["punch_floor_px"])
    h = ink(1, 142)[1]                       # the renderer's sizes run 250, 244, ... 142, 136: a floor of 140 is reached by 142
    assert need == COVER["text_zone_top_px"] + COVER["text_zone_gap_px"] + -(-h // COVER["text_line_share"][-1])
    assert tf.need_face_top(_ink([9, 9]), 2, COVER, 200) is None      # too wide for the 1400 px safe zone at that size


def test_the_first_line_is_sized_before_rendering_and_a_hand_written_size_stays():
    tf = _load("cover_text_fit")
    plan = tf.plan_text(_ink([4, 4]), 2, 620, STYLE, COVER)
    assert plan["floor_met"] and plan["punch_px"] >= COVER["punch_floor_px"]
    assert COVER["first_line_min_px"] <= plan["first_px"] <= int(plan["punch_px"] * STYLE["size_ratio"])
    spec = tf.apply_plan({"layout": "top", "lines": [{"text": "甲"}, {"text": "乙"}]}, plan)
    assert spec["lines"][0]["size"] == plan["first_px"]
    own = tf.apply_plan({"layout": "top", "lines": [{"text": "甲", "size": 133}, {"text": "乙"}]}, plan)
    assert own["lines"][0]["size"] == 133


def test_text_room_wins_when_the_preferred_face_size_would_leave_it_unreadable():
    layout = _load("cover_layout")
    result = layout.solve(.15, .35, COVER, 800)
    assert result["met"]["punch_floor"] and not result["met"]["face_floor"]
    assert result["face_px"] > 0


def test_a_punchline_that_cannot_reach_the_floor_is_recorded_and_the_template_layout_stays():
    tf = _load("cover_text_fit")
    plan = tf.plan_text(_ink([4, 4]), 2, 200, STYLE, COVER)           # a face this high leaves a 160 px strip
    assert plan["floor_met"] is False and plan["punch_px"] < COVER["punch_floor_px"] and "layout" not in plan
    # the template's layout is kept (no 'auto': the renderer's auto took top almost always); the selector passes the
    # template over instead (cover_layout_rotation.select, punch_below_floor)
    assert tf.apply_plan({"layout": "top", "lines": [{"text": "甲"}, {"text": "乙"}]}, plan)["layout"] == "top"


# ----- the measured face, ranking and the thumbnail choice (cover_pick.py) -------------------------------------------------
def test_the_face_a_row_is_scored_by_is_the_measured_box_never_the_judges_own_number():
    row = {"face_measured": [1300, 300, 1500, 500], "verdict": cover_verdict(face=(1300, 300, 1600, 650))}
    view = cover_pick.face_view(row)
    assert (view["face_status"], view["face_source"], view["face_px"]) == ("MEASURED", "source_picture", 200)
    assert view["verdict"]["face"] == [1300, 300, 1500, 500] and view["verdict"]["face_judge"] == [1300, 300, 1600, 650]
    assert row["verdict"]["face"] == [1300, 300, 1600, 650]            # the input is not rewritten


def test_a_face_that_could_not_be_measured_is_degraded_with_the_judges_reading_and_never_a_default_box():
    degraded = cover_pick.face_view({"face_measured": None, "verdict": cover_verdict(face=(1300, 300, 1600, 650))})
    assert (degraded["face_status"], degraded["face_source"], degraded["face_px"]) == ("UNMEASURED", "judge", 350)
    nothing = cover_pick.face_view({"face_measured": [5, 5, 4, 4], "verdict": cover_verdict(face=(0, 0, 0, 0))})
    assert (nothing["face_status"], nothing["face_source"], nothing["face_px"]) == ("UNMEASURED", None, None)


def _row(cid, total, *, measured=True, repeat=False, c=1, px=300):
    return {"id": cid, "route": cid, "status": "RENDERED", "score": {"status": "ELIGIBLE", "total": total, "C": c},
            "face_status": "MEASURED" if measured else "UNMEASURED", "face_px": px, "repeat": repeat}


def test_ranking_prefers_a_new_look_then_the_score_and_leaves_out_a_candidate_without_a_measured_face():
    rows = [_row("repeat", 20, repeat=True), _row("blind", 15, measured=False), _row("low", 10), _row("high", 12),
            {"id": "out", "route": "out", "status": "RENDERED", "score": {"status": "VETO", "vetoes": ["X"]}}]
    ranked = cover_pick.rank(rows, repeats=lambda r: r["repeat"], target_px=TARGET)
    assert [r["id"] for r in ranked] == ["high", "low", "repeat"]       # "blind" (no measured face) is left out


def test_the_first_candidate_whose_thumbnail_does_not_fail_is_chosen():
    ranked = cover_pick.rank([_row("a", 14), _row("b", 13), _row("c", 12)], repeats=lambda r: False, target_px=TARGET)
    seen = []

    def check(cid):
        seen.append(cid)
        return {"status": "FAIL" if cid == "a" else "PASS"}
    chosen, why, tried = cover_pick.choose_checked(ranked, check)
    assert chosen == "b" and seen == ["a", "b"] and set(tried) == {"a", "b"} and "缩略图未过" in why


def test_when_every_thumbnail_fails_the_best_ranked_stays_and_the_verdicts_are_recorded_without_blocking():
    ranked = cover_pick.rank([_row("a", 14), _row("b", 13)], repeats=lambda r: False, target_px=TARGET)
    chosen, why, tried = cover_pick.choose_checked(ranked, lambda cid: {"status": "FAIL"})
    assert chosen == "a" and "非阻塞" in why and set(tried) == {"a", "b"}


def test_a_thumbnail_reading_needs_both_axes_to_be_booleans_else_it_is_unjudged_and_never_a_fail():
    ok = {"face_recognizable": {"pass": True, "reason": "认得出"}, "punch_legible": {"pass": False, "reason": "糊了"}}
    assert read_thumb({"verdict": ok}, 0, 180)["status"] == "FAIL"
    assert read_thumb({"verdict": dict(ok, punch_legible={"pass": True, "reason": "清楚"})}, 0, 180)["status"] == "PASS"
    assert read_thumb({"verdict": {"face_recognizable": {"pass": "yes"}}}, 0, 180)["status"] == "UNJUDGED"
    assert read_thumb(None, 1, 180)["status"] == "UNJUDGED"


# ----- every route at once (cover_run.py) ----------------------------------------------------------------------------------
def test_the_route_jobs_run_at_the_same_time_not_one_after_another(tmp_path, monkeypatch):
    barrier = threading.Barrier(2, timeout=20)         # the free stage's screenshot job and emote job must meet
    _asked(monkeypatch, json.dumps({"choices": [_emote_ids()[1]], "reason": "对得上"}, ensure_ascii=False))

    def hook(name, body, remote):
        if name.startswith("s6-cover-job"):
            barrier.wait()                              # a sequential run would time out here and break the barrier
        return None
    ctx, _ = _ctx(tmp_path, hook=hook, rows=[("screenshot", cover_verdict()), ("emote", cover_verdict())])
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    assert not barrier.broken


def test_a_route_that_cannot_be_made_is_recorded_with_its_reason_and_the_other_routes_go_on(tmp_path):
    def hook(name, body, remote):
        if name.startswith("s6-cover-job") and "job-screenshot.json" in body:
            return RemoteResult(1, "ffmpeg 崩了", "")
        return None
    ctx, _ = _ctx(tmp_path, hook=hook)
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    choose = _choose(ctx)
    infeasible = {i["route"]: i["reason"] for i in choose["infeasible_routes"]}
    assert "screenshot" not in infeasible and infeasible["emote"].startswith("没有主表情包")     # a tool failure is not "infeasible"
    failure = next(f for f in choose["tool_failures"] if f["routes"] == ["screenshot"])
    assert failure["reason"] == "TOOL_NO_RESULT_RC1" and failure["rc"] == 1 and "ffmpeg 崩了" in Path(failure["stdout"]).read_text()
    assert choose["chosen"] == "cutout"
    assert any("路线工具失败" in line and "TOOL_NO_RESULT_RC1" in line for line in out.process)


def test_the_step_fails_only_when_no_route_made_anything(tmp_path):
    ctx, _ = _ctx(tmp_path, hook=lambda name, body, remote: RemoteResult(9, "坏了", "") if name.startswith("s6-cover-job") else None)
    out = si.step6_title_cover(ctx)
    assert not out.ok and out.reason == "COVER_RENDER_FAILED_RC9"


# ----- the measured face decides the 25 % veto ------------------------------------------------------------------------------
def test_a_big_face_the_judge_claims_cannot_save_a_cutout_whose_measured_face_is_small(tmp_path):
    small = {"face_measured": [1300, 300, 1500, 500]}                  # 200 px measured; the judge says 350 px
    ctx, _ = _ctx(tmp_path, rows=[("screenshot", cover_verdict()), ("cutout", cover_verdict())], extra={"screenshot": small})
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    rows = {r["id"]: r for r in _choose(ctx)["rows"]}
    shot = rows["screenshot"]
    assert shot["score"]["status"] == "ELIGIBLE" and "MAIN_FACE_BELOW_25_PERCENT" in shot["score"]["advice"]
    assert (shot["face_status"], shot["face_px"], shot["face_frac"]) == ("MEASURED", 200, 0.185)
    assert _choose(ctx)["chosen"] == "screenshot"  # a passing free candidate does not generate an image


def test_an_unmeasured_face_is_degraded_and_recorded_and_ranks_behind_a_measured_one(tmp_path, monkeypatch):
    _asked(monkeypatch, json.dumps({"choices": [_emote_ids()[1]], "reason": "对得上"}, ensure_ascii=False))
    ctx, _ = _ctx(tmp_path, rows=[("screenshot", cover_verdict()), ("emote", cover_verdict())],
                  extra={"emote": {"face_measured": [1300, 300, 1600, 650]}})     # only the emote was measured
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    rows = {r["id"]: r for r in _choose(ctx)["rows"]}
    assert rows["screenshot"]["face_status"] == "UNMEASURED" and rows["screenshot"]["face_source"] == "judge"
    assert rows["screenshot"]["face_measured"] is None and rows["screenshot"]["score"]["status"] == "ELIGIBLE"
    assert _choose(ctx)["chosen"] == "emote"



def test_a_passing_screenshot_goes_before_an_emote_that_scores_higher(tmp_path, monkeypatch):
    # the channel's request: the stream's own picture first; the official emote stands in when no screenshot passes
    _asked(monkeypatch, json.dumps({"choices": [_emote_ids()[1]], "reason": "对得上"}, ensure_ascii=False))
    face = {"face_measured": [1300, 300, 1600, 650]}
    ctx, _ = _ctx(tmp_path, rows=[("screenshot", cover_verdict(hook=1)), ("emote", cover_verdict())],
                  extra={"screenshot": face, "emote": face})
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    rows = {r["id"]: r for r in _choose(ctx)["rows"]}
    assert rows["emote"]["score"]["total"] > rows["screenshot"]["score"]["total"]
    assert rows["emote"]["score"]["status"] == rows["screenshot"]["score"]["status"] == "ELIGIBLE"
    assert _choose(ctx)["chosen"] == "screenshot"


def test_the_judge_does_not_hold_an_official_emote_to_the_look_of_the_source_frame():
    # 36 emote candidates up to 11-20: 28 vetoed because the sticker's own outfit and props differ from the stream's frame
    text = (Path(si.REMOTE_TOOLS).parent / "prompts/cover_judge.md").read_text(encoding="utf-8")
    clause = next(line for line in text.splitlines() if "官方表情包" in line and "identity" in line)
    assert "source_faithful" in clause and "不算" in clause and "改坏" in clause and "名单外的人" in clause


# ----- the emote chosen by the sense of the line (cover_emote_pick.py) ------------------------------------------------------
def _emote_ids():
    from src.autoslice.cover_emote import load_emote_library

    return [e.id for e in load_emote_library().entries if e.use_when.strip()]


def _asked(monkeypatch, text, rc=0):
    calls = []

    def ask(ctx, call_id, prompt, *, purpose=None, **_):
        calls.append((call_id, purpose, prompt))
        return {"call_id": call_id, "rc": rc, "response_text": text, "elapsed_s": 0.1}
    monkeypatch.setattr(cover_emote_pick, "_ask_cpa", ask)
    return calls


def _plan(ctx, **recent):
    plan = si.cover_plan(ctx, ["她破防了", "怎么搞"], {"quotes": []}, ["李豆沙", "雾深Girimi"])
    plan["recent"].update(recent)
    return plan


def test_the_emote_is_the_one_the_text_model_picks_from_the_library_descriptions(tmp_path, monkeypatch):
    ids = _emote_ids()
    calls = _asked(monkeypatch, json.dumps({"choices": [ids[2], ids[0]], "reason": "意思对得上"}, ensure_ascii=False))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    emote, pick, made = cover_emote_pick.pick_emote(ctx, _plan(ctx), ["她破防了", "怎么搞"])
    assert emote["id"] == ids[2] and pick["source"] == "model" and pick["chosen"] == ids[2] and len(made) == 1
    assert calls[0][:2] == ("cover-emote", "cover-emote") and "适合" in calls[0][2] and "她破防了" in calls[0][2]


def test_a_sticker_with_a_caption_baked_into_its_art_is_offered_with_that_caption(tmp_path, monkeypatch):
    # the baked-in 「别走好吗」 is part of the sticker and can complement the cover line; so the model is
    # shown the caption and decides, instead of the sticker being dropped before it looks
    from src.autoslice.cover_emote import load_emote_library

    baked = {e.id: e.baked_text for e in load_emote_library().entries if e.baked_text}
    assert baked
    first = next(iter(baked))
    calls = _asked(monkeypatch, json.dumps({"choices": [first], "reason": "互补"}, ensure_ascii=False))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    emote, pick, _ = cover_emote_pick.pick_emote(ctx, _plan(ctx), ["她破防了", "怎么搞"])
    assert emote["id"] == first and not set(baked) & set(pick["excluded"])
    lines = {line.split(" ", 1)[0]: line for line in calls[0][2].splitlines() if line[:2].isdigit()}
    assert all(lines[i].endswith(f"；自带字：{text}") for i, text in baked.items())
    assert not any("自带字" in line for i, line in lines.items() if i not in baked)       # no caption, nothing added
    assert "自带的字" in calls[0][2]                                               # the prompt's rule for weighing them


def test_a_baked_caption_sticker_among_the_last_five_is_still_excluded(tmp_path, monkeypatch):
    from src.autoslice.cover_emote import load_emote_library

    first = next(e.id for e in load_emote_library().entries if e.baked_text)
    calls = _asked(monkeypatch, json.dumps({"choices": [first], "reason": "x"}))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    emote, pick, _ = cover_emote_pick.pick_emote(ctx, _plan(ctx, last_five_main_emotes=[first]), ["甲"])
    assert emote is None and first in pick["excluded"] and not any(line.startswith(f"{first} ") for line in calls[0][2].splitlines())


def test_an_excluded_choice_is_skipped_for_the_next_and_none_left_means_no_emote(tmp_path, monkeypatch):
    ids = _emote_ids()
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    _asked(monkeypatch, json.dumps({"choices": [ids[0], ids[1]], "reason": "x"}))
    emote, pick, _ = cover_emote_pick.pick_emote(ctx, _plan(ctx, last_five_main_emotes=[ids[0]]), ["甲"])
    assert emote["id"] == ids[1] and ids[0] in pick["excluded"]
    emote, pick, _ = cover_emote_pick.pick_emote(ctx, _plan(ctx, last_five_main_emotes=[ids[0]],
                                                            source_session_main_emotes=[ids[1]]), ["甲"])
    assert emote is None and pick["source"] == "model" and pick["chosen"] is None
    _asked(monkeypatch, json.dumps({"choices": [], "reason": "没有合适的"}))
    assert cover_emote_pick.pick_emote(ctx, _plan(ctx), ["甲"])[0] is None


def test_a_failed_call_or_an_unreadable_manifest_falls_back_to_the_keyword_rule_and_says_so(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    plan = _plan(ctx)
    keyword = {"id": "08", "label": "测试", "hd": "/e/hd", "mask": "/e/m"}
    plan["emote"] = keyword
    _asked(monkeypatch, "", rc=1)
    emote, pick, _ = cover_emote_pick.pick_emote(ctx, plan, ["甲"])
    assert emote == keyword and pick["source"] == "rule" and "沿用关键词规则" in pick["reason"]

    def never(*_a, **_k):
        raise AssertionError("no model call without a readable manifest")
    monkeypatch.setattr(cover_emote_pick, "_ask_cpa", never)
    monkeypatch.setattr("src.autoslice.cover_emote.load_emote_library", lambda: types.SimpleNamespace(entries=[], runtime_roots=[]))
    emote, pick, made = cover_emote_pick.pick_emote(ctx, plan, ["甲"])
    assert emote == keyword and pick["source"] == "rule" and made == []
    plan["recent"]["last_five_main_emotes"] = ["08"]
    monkeypatch.setattr("src.autoslice.cover_emote.load_emote_library", lambda: None)
    emote, pick, made = cover_emote_pick.pick_emote(ctx, plan, ["甲"])
    assert emote is None and pick["chosen"] is None and "08" in pick["excluded"] and not made


def test_the_chosen_emote_is_what_the_emote_job_is_given_and_the_pick_is_in_the_record(tmp_path, monkeypatch):
    ids = _emote_ids()
    _asked(monkeypatch, json.dumps({"choices": [ids[1]], "reason": "对得上"}, ensure_ascii=False))
    rows = [("screenshot", cover_verdict()), ("emote", cover_verdict()), ("cutout", cover_verdict()), ("ai_sticker", cover_verdict())]
    ctx, remote = _ctx(tmp_path, rows=rows)
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    assert json.loads(remote.files[f"{RD}/cover/job-emote.json"])["emote"]["id"] == ids[1]
    assert _choose(ctx)["emote_pick"]["chosen"] == ids[1] and _choose(ctx)["emote_pick"]["source"] == "model"
    assert {r["id"] for r in _choose(ctx)["rows"]} == {"screenshot", "emote"}      # a free one passed: nothing drawn



def _thumb_tool(monkeypatch, tmp_path, answers):
    """The media-host thumbnail tool run on a real picture, its vision client answering from `answers` in order
    (True = both axes pass, False = a punchline character copied as □, None = the call fails).  Returns (result, asked names)."""
    pytest.importorskip("PIL")
    from PIL import Image
    asked = []

    def vision(job, name, question, images, out_dir):
        asked.append(name)
        said = answers[len(asked) - 1]
        if said is None:
            raise ValueError("CPA vision answer not complete")
        return json.dumps({"face_recognizable": {"pass": True, "reason": "认得出"},
                           "text": ["李豆沙", "笑点字" if said else "笑□字"]}, ensure_ascii=False), False

    stub = types.ModuleType("cover_candidates")
    stub.CALLS, stub.vision = [], vision
    monkeypatch.setitem(sys.modules, "cover_candidates", stub)
    monkeypatch.setitem(sys.modules, "veto", _load("veto"))           # the siblings the tool imports on the media host
    monkeypatch.setitem(sys.modules, "cover_readback", _load("cover_readback"))
    Image.new("RGB", (640, 360), "white").save(tmp_path / "screenshot.png")
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"out": str(tmp_path), "id": "screenshot", "width": 180, "question": "q", "judge_model": "m",
                               "lines": ["李豆沙", "笑点字"], "punch_line": "笑点字"}))
    _load("cover_thumb").main(str(job))
    return json.loads((tmp_path / "screenshot.thumb.result.json").read_text(encoding="utf-8")), asked


@pytest.mark.parametrize(("answers", "asked", "status"), [
    ([True], 1, "PASS"),                    # a reading that accepts stands: nothing more is asked
    ([False, True, True], 3, "PASS"),       # one no among three: the free candidate stays (it was sent away before)
    ([False, False, True], 3, "FAIL"),      # most readings say no
    ([False, None, True], 3, "PASS"),       # one no, one yes: not a rejection
    ([False, None, None], 3, "UNJUDGED"),   # a single no with nothing to confirm it is no verdict
])
def test_one_thumbnail_reading_that_says_no_does_not_send_a_free_candidate_away(monkeypatch, tmp_path, answers, asked, status):
    result, names = _thumb_tool(monkeypatch, tmp_path, answers)
    assert names == ["screenshot.thumb", "screenshot.thumb.2", "screenshot.thumb.3"][:asked]   # each its own cache name
    assert len(result["readings"]) == asked and read_thumb(result, 0, 180)["status"] == status


# ----- the thumbnail in the lane, and the full record --------------------------------------------------------------------
def _thumb_hook(passing):
    """The media-host thumbnail run: `passing(cid)` says whether the 180 px picture is still readable."""
    def hook(name, body, remote):
        if not name.startswith("s6-cover-thumb"):
            return None
        cid = next(c for c in ("screenshot", "emote", "cutout", "ai_sticker") if f"thumb-{c}.job.json" in body)
        ok = passing(cid)
        axis = lambda good: {"pass": good, "reason": "测试"}
        remote.files[f"{RD}/cover/cand/{cid}.thumb.result.json"] = json.dumps({
            "verdict": {"face_recognizable": axis(True), "punch_legible": axis(ok)},
            "calls": [{"kind": "vision", "candidate": f"{cid}.thumb", "model": "gpt-6.1-sol", "rc": 0, "elapsed_s": 0.2}]}).encode()
        remote.files[f"{RD}/cover/cand/{cid}.thumb.png"] = b"thumb"
        return RemoteResult(0, "", "")
    return hook


def test_a_candidate_whose_thumbnail_fails_gives_way_to_the_next_one(tmp_path):
    # the free screenshot is eligible but unreadable at 180 px: it does not end the free stage, the one generated picture
    # is made, and its passing thumbnail wins
    ctx, _ = _ctx(tmp_path, rows=[("screenshot", cover_verdict()), ("cutout", cover_verdict())],
                  hook=_thumb_hook(lambda cid: cid != "screenshot"))
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    choose = _choose(ctx)
    assert choose["chosen"] == "cutout" and choose["selected"]["id"] == "cutout"
    assert choose["selected"]["thumb"] == "PASS" and choose["selected"]["thumb_all_failed"] is False   # a PASS beats a higher-ranked FAIL
    rows = {r["id"]: r for r in choose["rows"]}
    assert rows["screenshot"]["thumb"]["status"] == "FAIL" and rows["cutout"]["thumb"]["status"] == "PASS"
    assert rows["cutout"]["thumb"]["width_px"] == COVER["thumb_width_px"]
    assert choose["stages"] == [["screenshot", "emote"], ["cutout"]]


def test_when_every_thumbnail_is_unreadable_the_step_stops(tmp_path):
    ctx, _ = _ctx(tmp_path, hook=_thumb_hook(lambda cid: False))
    out = si.step6_title_cover(ctx)
    assert not out.ok and out.reason == "COVER_TEXT_UNREADABLE"
    assert any("无法读清" in line for line in out.process)


def test_choose_json_keeps_every_candidate_every_call_and_every_phase_and_the_sheet_marks_the_selected(tmp_path):
    bad = cover_verdict()
    bad["hook_fit"] = {"score": 3, "reason": "invalid"}
    ctx, _ = _ctx(tmp_path, rows=[("screenshot", bad), ("cutout", cover_verdict())], extra={"cutout": {"face_measured": [1300, 300, 1700, 770], "punch_ink_h": 180,
                                              "punch_floor_px": 200, "punch_below_floor": True, "render_s": 1.5}})
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    choose = _choose(ctx)
    assert {"rows", "chosen", "selected", "infeasible_routes", "emote_pick", "timing", "model_calls", "stages"} <= set(choose)
    cutout = next(r for r in choose["rows"] if r["id"] == "cutout")
    for key in ("route", "face_status", "face_measured", "face_px", "face_frac", "punch_px", "score", "thumb", "punch_ink_h",
                "punch_floor_px", "punch_below_floor", "render_s"):
        assert key in cutout, key
    assert cutout["face_px"] == 470 and cutout["face_frac"] == 0.435 and cutout["punch_below_floor"] is True
    assert {c["kind"] for c in choose["model_calls"]} >= {"image_edit", "vision"} and all("elapsed_s" in c for c in choose["model_calls"])
    assert "封面各阶段墙钟" in choose["timing"] and any(line.startswith("封面各阶段墙钟") for line in out.process)
    assert any("笑点字" in line and "cutout" in line and "低于" in line for line in out.process)
    route = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["cover_route"]
    assert Path(route["sheet"]).is_file() and Path(route["sheet"]).name == "candidates.jpg"


# ----- an imported finished cover is left as it is --------------------------------------------------------------------------
def test_an_imported_finished_cover_triggers_none_of_the_new_calls(tmp_path, monkeypatch):
    ctx, cpa, remote = _step6(tmp_path, monkeypatch)
    out = step6_title.step6_title_cover(ctx)
    assert out.ok, out.note
    assert not [c for c in cpa.calls if c.startswith("cover-")]
    assert not [name for name, _ in remote.scripts if name.startswith("s6-cover")]
    assert [f.name for f in (ctx.clip_dir / "cover/cand").iterdir()] == ["choose.json"]       # the import's own record only
    assert json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text(encoding="utf-8"))["chosen"] == "imported"



# ----- one definition of the face floor; the picture cache survives a rerun ---------------------------------------------------
def test_the_face_floor_has_one_definition_the_lane_rules_and_the_remote_tool_takes_it_from_the_job():
    cc = _load("cover_candidates")
    assert not hasattr(cc, "FACE_FLOOR_PX") and not hasattr(cc, "FACE_PX") and not hasattr(cc, "face_layer")


@needs_renderer
def test_a_rerun_of_step_6_reuses_the_pictures_already_paid_for_by_the_same_request(tmp_path, monkeypatch):
    import src.autoslice.cover_generation as cg

    paid = []

    def edit(*, output_path, **_kw):
        paid.append(Path(output_path).name)
        _picture(Path(output_path), alpha=True, sticker="sticker" in Path(output_path).name)
        return {"status": "AI_BACKGROUND_READY", "selected_model": "gpt-image-2.5", "attempted_models": ["gpt-image-2.5"]}
    monkeypatch.setattr(cg, "_call_cpa_image_edit", edit)

    class Caching(LocalRemote):             # the tool's own generate(), with its request cache, instead of the plain fake
        def _vision(self, job, name, question, images, out_dir):
            answer, reused = super()._vision(job, name, question, images, out_dir)
            if name.startswith("screenshot.judge"):
                verdict = json.loads(answer)
                verdict["hook_fit"] = {"score": 3, "reason": "invalid"}
                return json.dumps(verdict, ensure_ascii=False), reused
            return answer, reused

        @staticmethod
        def _generate(cc, kind, prompt, ref, out_path):
            return cc.real_generate({"repo": str(Path(si.__file__).resolve().parents[3])}, kind, prompt, ref, out_path)
    ctx = _clip_ctx(tmp_path, "again", Caching(), FakeCpa([PEERS_TITLE, PEERS_TITLE]), 20)
    out = si.step6_title_cover(ctx)
    assert out.ok
    first = list(paid)
    assert first, "the first run draws"
    rows = {r["id"]: r for r in _choose(ctx)["rows"]}             # every route says where its own seconds went
    assert rows and all(set(r["phases_s"]) <= {"locate", "generate", "layout", "measure", "render", "judge"} for r in rows.values())
    assert rows["cutout"]["face_source"] == "live_cutout" and rows["cutout"]["face_measured"] != FRAME_HOST_FACE
    assert any("各路线内部：" in line for line in out.process)
    assert any("render" in r["phases_s"] and "layout" in r["phases_s"] for r in rows.values())
    assert si.step6_title_cover(ctx).ok
    assert paid == first, "the same route, the same input: nothing is drawn (or paid for) again"


# ----- a cover that sells a mood (owner) --------------------------------------------------------------------------
MOOD = "孤单落寞"


def _with_mood(monkeypatch, mood):
    import fakes

    monkeypatch.setattr(fakes, "COVER_BRIEF", json.dumps({"quotes": [], "expression": "surprised", "action": "talking", "scene_needed": False,
                                                         "scene_reason": "", "setting": "", "on_fans": False, "mood": mood}, ensure_ascii=False))


def _chosen_of(tmp_path, monkeypatch, rows, *, mood, extra=None):
    _asked(monkeypatch, json.dumps({"choices": [_emote_ids()[1]], "reason": "对得上"}, ensure_ascii=False))
    _with_mood(monkeypatch, mood)
    face = {"face_measured": [1300, 300, 1600, 650]}
    ctx, _ = _ctx(tmp_path, rows=rows, extra={"screenshot": face, "emote": face, **(extra or {})})
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    return _choose(ctx)["chosen"], _choose(ctx)


def test_a_mood_cover_takes_the_sticker_that_shows_the_mood_when_no_screenshot_does(tmp_path, monkeypatch):
    rows = [("screenshot", cover_verdict(hook=1)), ("emote", cover_verdict())]
    assert _chosen_of(tmp_path / "a", monkeypatch, rows, mood=MOOD)[0] == "emote"
    assert _chosen_of(tmp_path / "b", monkeypatch, rows, mood="")[0] == "screenshot"      # the same data without a mood: as before


def test_mood_priority_does_not_mistake_layer_advice_for_a_veto_or_override_face_size(tmp_path, monkeypatch):
    shows = [("screenshot", cover_verdict(hook=2)), ("emote", cover_verdict())]
    assert _chosen_of(tmp_path / "a", monkeypatch, shows, mood=MOOD)[0] == "screenshot"
    dirty = [("screenshot", cover_verdict(hook=1, clean=False)), ("emote", cover_verdict(clean=False))]
    chosen, choose = _chosen_of(tmp_path / "b", monkeypatch, dirty, mood=MOOD)
    emote = next(r for r in choose["rows"] if r["id"] == "emote")
    assert "CPA_VETO:clean_layers" in emote["score"]["advice"] and chosen == "emote"
    small = {"emote": {"face_measured": [1300, 300, 1400, 400]}}                         # 100 px: under the 25 % line
    assert _chosen_of(tmp_path / "c", monkeypatch, [("screenshot", cover_verdict(hook=1)), ("emote", cover_verdict())],
                      mood=MOOD, extra=small)[0] == "screenshot"
    assert _chosen_of(tmp_path / "d", monkeypatch, [("screenshot", cover_verdict(hook=1)), ("emote", cover_verdict(hook=1))],
                      mood=MOOD)[0] == "screenshot"                                      # a sticker that does not show it either


def test_a_brief_without_a_mood_gets_none_and_never_a_default(tmp_path, monkeypatch):
    import fakes

    from src.autoslice.manual_lane import step6_cover

    for n, answer in enumerate(({"quotes": []}, {"quotes": [], "mood": ""}, {"quotes": [], "mood": None}, {"quotes": [], "mood": "  "},
                                {"quotes": [], "mood": f" {MOOD} "})):
        monkeypatch.setattr(fakes, "COVER_BRIEF", json.dumps(answer))                    # what the cover-brief call answers
        ctx = make_ctx(tmp_path / str(n), remote=FakeRemote(), cpa=FakeCpa([]))
        brief = step6_cover._cover_brief(ctx, [], "标题", ["封面字"], ["李豆沙"])
        assert "_failed" not in brief and brief["mood"] == (MOOD if n == 4 else "")


def test_without_a_mood_the_emote_prompt_and_the_judge_question_are_the_bytes_they_were(tmp_path, monkeypatch):
    import hashlib

    from src.autoslice.manual_lane.step_io import _render

    # the templates with their empty mood slot, rendered as they were without a mood field: sha256 of those renderings
    emote = _render("cover_emote.md", lines="甲 / 乙", quotes="原话一 / 原话二", expression="happy", action="waving", mood_block="",
                    entries="01 名：画面；适合：场景\n02 名二：画面二；适合：场景二；自带字：字")
    judge = _render("cover_judge.md", title="标题", lines="甲 / 乙", participants='["甲", "乙"]', identity="身份", mood_clause="")
    assert hashlib.sha256(emote.encode()).hexdigest() == "a6f2c4cae5faed3912fd4fd7044ba8d01facb6491445343ad7657013fc327a71"
    assert hashlib.sha256(judge.encode()).hexdigest() == "cd9c9799c49e91f3d4d9b5ea84b0f0a22fba484ee255412560737d9cab538ecc"
    # and the code fills the slots with nothing when the brief has no mood, with one line when it has
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    asked = []
    for mood in (None, "", MOOD):
        calls = _asked(monkeypatch, json.dumps({"choices": [], "reason": "x"}))
        plan = _plan(ctx)
        plan["brief"] = {"quotes": ["原话"], "expression": "e", "action": "a", **({} if mood is None else {"mood": mood})}
        cover_emote_pick.pick_emote(ctx, plan, ["甲"])
        asked.append((calls[0][2], cover_mood.mood_clause(plan)))
    (none, none_clause), (empty, empty_clause), (with_mood, clause) = asked
    assert none == empty and none_clause == empty_clause == "" and "这条题封要让人感受到的心情" not in none
    added = next(line for line in with_mood.splitlines() if MOOD in line)
    assert with_mood.replace("\n" + added, "") == none                                  # the mood adds that one line and nothing else
    assert MOOD in clause and "hook_fit" in clause and "李豆沙" in clause


def test_the_mood_reaches_the_judge_question_of_the_job_only_when_there_is_one(tmp_path, monkeypatch):
    questions = {}
    for mood in ("", MOOD):
        _asked(monkeypatch, json.dumps({"choices": [_emote_ids()[1]], "reason": "对得上"}, ensure_ascii=False))
        _with_mood(monkeypatch, mood)
        ctx, remote = _ctx(tmp_path / ("m" if mood else "n"), rows=[("screenshot", cover_verdict()), ("emote", cover_verdict())])
        assert si.step6_title_cover(ctx).ok
        assert json.loads(remote.files[f"{RD}/cover/avoid.json"]).get("mood", "") == mood
        questions[mood] = json.loads(remote.files[f"{RD}/cover/job.json"].decode("utf-8"))["judge_question"]
    clause = next(line for line in questions[MOOD].splitlines() if "hook_fit：" in line)
    assert MOOD in clause and MOOD not in questions[""]
    assert questions[MOOD].replace(clause, next(line for line in questions[""].splitlines() if "hook_fit：" in line)) == questions[""]


# ----- the order in pick_free: what a mood moves up, and what it does not -----------------------------------------------------
def _cand(cid, route, H, *, face=400, clean=True, repeat=None, look=False):
    return {"id": cid, "route": route, "face_status": "MEASURED", "face_source": "live_frame", "face_px": face, "host_face_px": face,
            "repeat": repeat, "look_repeat": look, "on_action": False,
            "score": {"status": "ELIGIBLE", "H": H, "total": 10 + H, "C": 2, "advice": [] if clean else ["CPA_VETO:clean_layers"]}}


def _free_order(rows, mood):
    """The ids pick_free tries, in the order it tries them (every thumbnail fails, so it walks the whole list), and the PROCESS."""
    import types

    from src.autoslice.manual_lane.step6_cover_round import pick_free

    thumbs = {}

    def thumb(cid, *_):
        thumbs[cid] = {"status": "FAIL", "face_recognizable": True}
        return thumbs[cid]
    cv = types.SimpleNamespace(log=types.SimpleNamespace(rows=[dict(r) for r in rows]), ctx=types.SimpleNamespace(_cover_layout_intent={}),
                               process=[], thumbs=thumbs, thumb=thumb, spec={}, plan={"brief": {"mood": mood}})
    assert pick_free(cv, ["甲"], "id") is None
    return list(thumbs), cv.process


def test_a_sticker_that_repeats_the_last_covers_is_not_moved_up_by_the_mood():
    for repeated in ({"repeat": "做法 emote 最近几张都用了"}, {"look": True}):
        rows = [_cand("s", "screenshot", 1), _cand("e", "emote", 2, **repeated)]
        order, process = _free_order(rows, MOOD)
        assert order == _free_order(rows, "")[0] == ["s", "e"] and not process       # "no same cover twice in a row" stays first
    assert _free_order([_cand("s", "screenshot", 1), _cand("e", "emote", 2)], MOOD)[0] == ["e", "s"]    # the same sticker, not a repeat


def test_a_screenshot_that_could_not_win_by_itself_does_not_count_as_showing_the_mood():
    from src.autoslice.manual_lane.step6_cover_round import floor_px

    sticker = _cand("e", "emote", 2)
    assert _free_order([_cand("s", "screenshot", 2, clean=False), sticker], MOOD)[0] == ["e", "s"]            # only screenshot flagged
    assert _free_order([_cand("s", "screenshot", 2, face=floor_px() - 50), sticker], MOOD)[0] == ["e", "s"]    # face under the line
    flagged = _cand("e", "emote", 2, clean=False)
    assert _free_order([_cand("s", "screenshot", 1), flagged], MOOD)[0] == ["s", "e"]
    assert _free_order([_cand("s", "screenshot", 2, clean=False), flagged], MOOD)[0] == ["s", "e"]
    assert _free_order([_cand("s", "screenshot", 2), sticker], MOOD)[0] == ["s", "e"]                         # one that could: it stays first


def test_two_stickers_that_both_qualify_keep_the_order_they_had_between_them():
    rows = [_cand("s", "screenshot", 1), _cand("a", "emote", 2, face=300), _cand("b", "emote", 2, face=500)]
    plain = _free_order(rows, "")[0]
    order, _ = _free_order(rows, MOOD)
    assert order[:2] == [i for i in plain if i != "s"] and order[2] == "s" and plain[0] == "s"


def test_a_mood_that_moved_a_sticker_up_says_so_in_the_process_and_one_that_changed_nothing_does_not():
    moved = _free_order([_cand("s", "screenshot", 1), _cand("e", "emote", 2)], MOOD)[1]
    assert len(moved) == 1 and MOOD in moved[0] and "e" in moved[0]
    assert _free_order([_cand("s", "screenshot", 2), _cand("e", "emote", 2)], MOOD)[1] == []
    assert _free_order([_cand("s", "screenshot", 1), _cand("e", "emote", 2)], "")[1] == []
