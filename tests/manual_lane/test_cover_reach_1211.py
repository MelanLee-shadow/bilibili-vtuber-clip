"""What a later step adopts reaches the delivered cover unchanged, and the cover's crop shows the host's face (12-11 handover, h1211-cover-reach).

213850 and 1105260: the review adopted new cover lines; the blocks writer laid them out again in its own words and `choose.json` kept step 6's
blocks, so the image, the candidate lines and the package manifest were three different texts (review_reach refused both, correctly).
1587650: the frame behind the sticker was a 720x1280 phone frame cropped at full width from its top: the host's forehead and ears blown up, her face
below the canvas, and the cover still went through."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_cover_blocks_prod import KW, WINNER, Cv, fake_ask, fake_run, lane, lane_rules, rendered
from test_cover_u608_round2 import side

from src.autoslice.manual_lane import review_reach

ADOPTED = ["说是三人结婚照", "就是纯花童"]                       # 213850: what the review adopted
REWRITTEN = {"blocks": [{"rows": ["说是三人结婚照"], "zone": "head", "punch": False, "who": "李豆沙"},
                        {"rows": ["美胡在旁边", "就是纯花童"], "zone": "right", "punch": True, "who": "李豆沙"}]}
EXACT = {"blocks": [{"rows": ["说是三人结婚照"], "zone": "head", "punch": False, "who": "李豆沙"},
                    {"rows": ["就是纯花童"], "zone": "right", "punch": True, "who": "李豆沙"}]}
POOL = dict(KW, plain="说是三人结婚照 美胡在旁边 就是纯花童", title="三人婚纱立牌，美胡像个花童")


def _try(monkeypatch, answers, *, adopted, runs=None):
    lane_rules(monkeypatch)
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ADOPTED, run=fake_run(runs if runs is not None else [rendered()], ran), ask=fake_ask(answers, asked),
                          thumb=lambda cid: {"status": "PASS"}, adopted=adopted, **POOL)
    return out, asked, ran


def test_blocks_of_adopted_words_may_not_add_drop_or_reword_them(monkeypatch):
    """The writer's words are grounded in the subtitles, so the old check let 「美胡在旁边」 back in: that is the 213850 defect."""
    out, asked, _ = _try(monkeypatch, [REWRITTEN, REWRITTEN], adopted=True)
    assert not out.applied and out.writes == 2 and "必须正是复审定下的封面字" in out.reason and "美胡在旁边 就是纯花童" in out.reason
    assert "复审已经定下封面字" in asked[0][1] and json.dumps(ADOPTED, ensure_ascii=False) in asked[0][1]
    assert "上一次的回答不能用" in asked[1][1]                                       # the refusal went back to the writer


def test_the_old_producer_took_the_rewritten_blocks_and_the_new_one_takes_only_the_adopted_words(monkeypatch):
    old, _, _ = _try(monkeypatch, [REWRITTEN], adopted=False)
    assert old.applied                                                      # step 6's writer composes freely: unchanged
    new, _, ran = _try(monkeypatch, [REWRITTEN, EXACT], adopted=True)
    assert new.applied and new.writes == 2
    assert [b["rows"] for b in ran[1][1]["blocks"]] == [["说是三人结婚照"], ["就是纯花童"]]


def test_adopted_blocks_keep_the_adopted_order_and_a_split_line_joins_back_to_it(monkeypatch):
    swapped = {"blocks": [EXACT["blocks"][1], EXACT["blocks"][0]]}
    out, _, _ = _try(monkeypatch, [swapped, swapped], adopted=True)
    assert not out.applied
    assert lane.adopted_problem([{"rows": ["亲一口", "不行！"]}, {"rows": ["互打一拳"]}], ["亲一口 不行！", "互打一拳"]) == ""
    assert lane.adopted_problem([{"rows": ["亲一口", "不行"]}, {"rows": ["互打一拳"]}], ["亲一口 不行！", "互打一拳"])


def _clip(tmp_path, *, cover_lines, blocks, cover_sha, blocks_sha, applied=True):
    clip = tmp_path / "clip"
    (clip / "cover/cand").mkdir(parents=True)
    (clip / "pkg").mkdir()
    (clip / "cover/cand/choose.json").write_text(json.dumps(
        {"cover": {"image_sha256": cover_sha}, "cover_blocks": {"applied": applied, "result": {"image_sha256": blocks_sha, "blocks": blocks}}}), encoding="utf-8")
    return clip


def _member(clip, lines):
    (clip / "pkg/c1.member.json").write_text(json.dumps({"cover_claims": {"lines": lines}}), encoding="utf-8")
    return SimpleNamespace(clip_dir=clip, state=SimpleNamespace(data={"clip": {"cid": "c1"}}))


def test_the_manifest_lines_are_the_cover_of_records_not_an_earlier_pictures_blocks(tmp_path):
    step6 = [{"rows": ["温柔美女"]}, {"rows": ["亲一口", "不行！"]}, {"rows": ["互打一拳", "挺温柔"]}]
    adopted = ["别亲", "打一拳"]
    clip = _clip(tmp_path, cover_lines=adopted, blocks=step6, cover_sha="review-picture", blocks_sha="step6-picture")
    # before: step 6's blocks were the manifest's lines whatever the review drew (1105260): the guard refused it
    assert review_reach.missing(_member(clip, ["温柔美女", "亲一口 不行！", "互打一拳 挺温柔"]), {"cover_lines": adopted}) == ["封面字未到达成片包清单"]
    shown = lane.shown_cover_lines(clip, adopted)
    assert shown == adopted and review_reach.missing(_member(clip, shown), {"cover_lines": adopted}) == []
    # step 6's own picture is still read as its blocks
    clip6 = _clip(tmp_path / "s6", cover_lines=[], blocks=step6, cover_sha="same", blocks_sha="same")
    assert lane.shown_cover_lines(clip6, ["别亲", "打一拳"]) == ["温柔美女", "亲一口 不行！", "互打一拳 挺温柔"]


def test_a_review_that_draws_another_layout_unrecords_step_6_blocks_and_one_that_draws_blocks_records_them():
    choice = {"cover_blocks": {"applied": True, "result": {"blocks": [{"rows": ["旧"]}], "image_sha256": "old"}}}
    lane.record_review_layout(choice, {"layout": "top"})
    assert choice["cover_blocks"]["applied"] is False
    drawn = {"blocks": [{"rows": ["新"]}], "image_sha256": "new"}
    lane.record_review_layout(choice, {"layout": "blocks", "blocks_result": drawn})
    assert choice["cover_blocks"]["applied"] is True and choice["cover_blocks"]["result"] is drawn


# ----- the crop: her face is in the picture ---------------------------------------------------------------------------------
PHONE_FACE = [207, 340, 506, 608]                 # 1587650: a 720x1280 phone frame, her face in the upper middle


def _job(tmp_path, face, size, avoid=()):
    frame = tmp_path / "frame.png"
    Image.new("RGB", size).save(frame)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"avoid_src": [list(a) for a in avoid], "face_src": [face] if face else []}))
    return {"screenshot_spec": str(spec), "frame": str(frame)}, str(frame)


def test_the_window_behind_a_sticker_shows_the_face_of_a_phone_frame(tmp_path):
    job, frame = _job(tmp_path, PHONE_FACE, (720, 1280))
    x, y, w = side.background_window(job, frame)
    h = round(w * 9 / 16)
    assert (x, w) == (0, 720) and y <= PHONE_FACE[1] and PHONE_FACE[3] <= y + h <= 1280     # was None: the slice from the top, y=0


def test_the_window_of_a_16_9_frame_without_ui_stays_the_whole_frame(tmp_path):
    job, frame = _job(tmp_path, [840, 340, 1330, 785], (1920, 1080))
    assert side.background_window(job, frame) is None


def _protection(crop, face_src, scale):
    x, y, w = crop
    return {"state": "present", "crop": crop, "face": [round((face_src[0] - x) * scale), round((face_src[1] - y) * scale),
                                                       round((face_src[2] - x) * scale), round((face_src[3] - y) * scale)]}


def test_a_crop_that_leaves_her_face_off_the_canvas_is_not_a_candidate(tmp_path):
    job, frame = _job(tmp_path, PHONE_FACE, (720, 1280))
    scale = 1920 / 720
    faceless = {"frame": frame, "live_host_blur": _protection([0, 0, 720], PHONE_FACE, scale)}      # 1587650's crop: face below the canvas
    assert side.background_face_error(frame, faceless, "ai_sticker").startswith("BACKGROUND_HOST_FACE_CUT")
    seated = side.background_window(job, frame)
    shown = {"frame": frame, "live_host_blur": _protection(seated, PHONE_FACE, scale)}
    assert side.background_face_error(frame, shown, "ai_sticker") == ""
    sideways = {"frame": frame, "live_host_blur": _protection([400, 200, 720], PHONE_FACE, scale)}   # face partly left of the canvas
    assert side.background_face_error(frame, sideways, "ai_sticker").startswith("BACKGROUND_HOST_FACE_CUT")
    absent = {"frame": frame, "live_host_blur": {"state": "absent", "crop": [0, 0, 720]}}
    assert side.background_face_error(frame, absent, "ai_sticker") == ""                          # no host in the frame: nothing to cut


def test_a_second_review_pass_reads_a_record_that_holds_no_guest_face():
    """The first review's blocks render recorded `guest_faces_measured: [None]` for a solo cover; the next pass (or a re-run of step 9) crashed on it."""
    row = {"spec": {"keep": []}, "face_measured": [760, 330, 1160, 800], "guest_faces_measured": [None]}
    assert lane.faces_of(row) == ([760, 330, 1160, 800], [], [])
