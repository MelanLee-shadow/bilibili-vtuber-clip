"""A screenshot framed by the cover's composition template (assets/manual_lane/remote/cover_side.py).

Owner and the covers of one stream were the same picture, one line top left and one line lower
right, in one colour.  The screenshot route is framed by the template the run tries (a column or a close-up beside the
words on a colour panel, the words on top, diagonal, a bottom banner); the panel takes the lane's background colours in
turn, and a cover that repeats the covers before it ranks behind one that does not (it still passes the free stage
when nothing else does: U138)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src.autoslice import cover_layout_rotation
from src.autoslice.cover_style_rotation import REPO_TABLE
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step6_cover import cover_layout_table

COVER = {k: v for k, v in rules("cover").items() if not (k.startswith("_") or k.endswith("_source") or k == "source")}
TABLE = json.loads(Path(REPO_TABLE).read_text(encoding="utf-8"))
SKY = (100, 160, 225)
FACE, HEAD_TOP = [800, 440, 1190, 690], 0          # the stream of her head touches the top of the frame
ROWS = [{"text": "摄像头", "punch": False}, {"text": "认出kmx", "punch": False},
        {"text": "永远", "punch": True}, {"text": "看着你", "punch": True}]
LAYOUTS = cover_layout_rotation.load_table(cover_layout_table())
T = {t["template_id"]: t for t in LAYOUTS["templates"]}


def _load(name):
    sys.path.insert(0, str(si.REMOTE_TOOLS))          # the tool's sibling modules, as on the media host
    spec = importlib.util.spec_from_file_location(f"tested_{name}", Path(si.REMOTE_TOOLS) / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


side = _load("cover_side")
layout = _load("cover_layout")
@pytest.mark.parametrize("tid", ["column-left", "column-right", "side-left", "side-right"])
def test_the_window_puts_her_on_the_other_side_of_the_words(tid):
    words = T[tid]["text"]
    made, why = side.plan(FACE, HEAD_TOP, [], COVER, T[tid])
    assert why is None
    x0, y0, w = made["crop"]
    assert made["face"][0] >= 0 and made["face"][2] <= 1920 and made["face"][1] >= 0 and made["face"][3] <= 1080   # the face is on the cover
    centre = (made["face"][0] + made["face"][2]) / 2
    assert centre > 1920 * 0.6 if words == "left" else centre < 1920 * 0.4                  # she stands away from the words
    assert made["face_px"] >= COVER["face_floor_frac"] * 1080


def test_window_stays_inside_the_source_when_the_face_is_near_the_edge():
    face = [300, 300, 500, 500]
    made, why = side.plan(face, 200, [], COVER, T["column-left"])
    assert why is None and made["crop"][0] == 0
    assert 0 <= made["face"][0] < made["face"][2] <= 1920


@pytest.mark.parametrize("face, head_top, keep, why", [
    (FACE, None, [], "HEAD_TOP_UNMEASURED"),
    (FACE, HEAD_TOP, [[1700, 100, 2100, 300]], "KEEPS_OUTSIDE"),    # a kept box would leave the window
])
def test_a_frame_without_such_a_window_says_why(face, head_top, keep, why):
    assert side.plan(face, head_top, keep, COVER, T["column-left"]) == (None, why)


def _run(template, job_extra=None):
    job = {"column_rows": ROWS if template["rows"] == "column" else [], **(job_extra or {})}
    run = SimpleNamespace(job=job, rules=COVER, plans={}, column=layout.Composition(job, COVER))
    run.column.template = template
    run.text_ink = lambda spec: ({"style_id": "s"}, lambda i, size: (size * len(spec["lines"][i]["text"]), size))
    return run


def _spec(frame="frame.png"):
    return {"id": "screenshot", "frame": frame, "crop": [0, 0, 1920], "layout": "auto",
            "lines": [{"text": "摄像头认出kmx"}, {"text": "永远看着你"}], "keep": [], "blur": [[0, 300, 300, 800]]}


def test_a_column_template_takes_the_rows_and_the_panel_and_the_top_template_keeps_two_lines(monkeypatch, tmp_path):
    monkeypatch.setattr(side.text_fit, "need_face_top", lambda *a, **k: 500)
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), SKY).save(frame)
    run, spec = _run(T["column-right"]), _spec(str(frame))
    side.solo(run, spec, FACE, HEAD_TOP, SimpleNamespace(phase=lambda name: _Quiet()))
    assert spec["layout"] == "right" and [r["text"] for r in spec["lines"]] == [r["text"] for r in ROWS]
    assert "panel" not in spec and spec["frame"] == str(frame)
    assert run.plans["screenshot"]["template_id"] == "column-right"
    # the top template: the two lines on top, framed as tight as the head allows, no panel
    run, spec = _run(T["top-two"]), _spec(str(frame))
    side.solo(run, spec, FACE, HEAD_TOP, SimpleNamespace(phase=lambda name: _Quiet()))
    assert spec["layout"] == "top" and len(spec["lines"]) == 2 and "panel" not in spec
    assert "text_top_wanted" in run.plans["screenshot"]
    # the bottom banner: the words under her, on a band
    run, spec = _run(T["bottom"]), _spec(str(frame))
    side.solo(run, spec, FACE, HEAD_TOP, SimpleNamespace(phase=lambda name: _Quiet()))
    assert spec["layout"] == "bottom" and "banner" not in spec and len(spec["lines"]) == 2


def test_a_frame_without_the_templates_window_refuses_the_template(tmp_path):
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), SKY).save(frame)
    run, spec = _run(T["column-left"]), _spec(str(frame))
    with pytest.raises(ValueError, match="HEAD_TOP_UNMEASURED") as refused:   # the tool's own copy of the shared module
        side.solo(run, spec, FACE, None, SimpleNamespace(phase=lambda name: _Quiet()))
    assert type(refused.value).__name__ == "TemplateRefused"


class _Quiet:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_five_covers_of_one_stream_take_five_compositions(tmp_path):
    """Five screenshot covers of one stream in a row, each in the template the selector gives it after the ones before:
    five different compositions, never the same one twice in a row (owner every cover looked the same)."""
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), SKY).save(frame)
    facts = {"people": "solo", "lines": ["摄像头认出kmx", "永远看着你"], "column_rows": True, "route": "screenshot",
             "fans_emote": False, "watching": False}
    history: list[str] = []
    for n in range(5):
        def attempt(template):
            run, spec = _run(template), _spec(str(frame))
            side.solo(run, spec, FACE, HEAD_TOP, SimpleNamespace(phase=lambda name: _Quiet()))
            return {"punch": 202, "layout": spec["layout"]}
        result, selection = cover_layout_rotation.select(LAYOUTS, facts, attempt=attempt, history=history,
                                                         session_history=history, content_sha256=f"{n:064x}")
        assert selection["fallback"] is None and result["layout"] == result["template"]["text"]
        history.append(selection["template_id"])
    assert len(set(history)) == 5 and all(a != b for a, b in zip(history, history[1:]))


def test_the_tool_ships_the_module_and_the_judge_is_told_what_a_panel_is():
    from src.autoslice.manual_lane import step6_cover
    source6 = Path(step6_cover.__file__).read_text(encoding="utf-8")
    assert "cover_side.py" in source6
    # a clip about the audience offers the fans' sticker to the emote route; that must not take the
    # screenshot's column turn away (the emote collage keeps its own two lines)
    assert 'not plan.get("fans_emote") else None' not in source6
    judge = (Path(si.REMOTE_TOOLS).parent / "prompts" / "cover_judge.md").read_text(encoding="utf-8")
    assert "纯色渐变底板" not in judge
    # the thumbnail reader took "the last line" for the punchline and failed a column whose punchline
    # stood in two rows ("永远" / "看着你"), so a paid picture replaced the best free cover
    thumb = (Path(si.REMOTE_TOOLS).parent / "prompts" / "cover_thumb.md").read_text(encoding="utf-8")
    assert "最后一行" not in thumb and "拆成" in thumb
    source = (Path(si.REMOTE_TOOLS) / "cover_candidates.py").read_text(encoding="utf-8")
    assert "side_shot.solo(self, spec, hf, head_top, clock)" in source


def _row(route, total, *, repeat=False):
    return {"id": route, "route": route, "repeat": repeat, "face_status": "MEASURED", "face_px": 400,
            "score": {"status": "ELIGIBLE", "total": total, "C": 2}}


class _Cover:
    def __init__(self, rows, failing=()):
        self.log, self.thumbs, self.failing = SimpleNamespace(rows=rows), {}, set(failing)
        self.plan = {"brief": {}}

    def thumb(self, cid, lines, identity):
        self.thumbs[cid] = {"status": "FAIL" if cid in self.failing else "PASS"}
        return self.thumbs[cid]


def test_matching_emote_wins_when_the_frame_has_the_wrong_expression():
    from src.autoslice.manual_lane.step6_cover_round import pick_free

    frame, emote = _row("screenshot", 15), _row("emote", 11)
    frame["score"]["H"], emote["score"]["H"] = 0, 2
    assert pick_free(_Cover([frame, emote]), ["甲"], "id").chosen == "emote"
    frame["score"]["H"] = 2
    assert pick_free(_Cover([frame, emote]), ["甲"], "id").chosen == "screenshot"


def test_a_cover_that_repeats_the_covers_before_it_ranks_behind_but_never_asks_for_a_picture():
    from src.autoslice.manual_lane.step6_cover_round import pick_free

    # a fresh screenshot still goes before the sticker (owner 11-18)
    assert pick_free(_Cover([_row("emote", 15), _row("screenshot", 11)]), ["a", "b"], "id").chosen == "screenshot"
    # the screenshot repeats the covers before it: the sticker, which does not, is taken
    assert pick_free(_Cover([_row("emote", 12), _row("screenshot", 13, repeat=True)]), ["a", "b"], "id").chosen == "emote"
    # review: the fresh one's thumbnail fails; the repeat passed and is free, so it is taken and no picture
    # is generated (U138: 免费合格即选，都不合格才生 1 张; the repeat is recorded, not paid for)
    picked = pick_free(_Cover([_row("emote", 12), _row("screenshot", 13, repeat="构图样板 top-two 最近几张用过")],
                              failing={"emote"}), ["a", "b"], "id")
    assert picked is not None and picked.chosen == "screenshot" and "不为换样子出 AI 图" in picked.why


def test_a_revision_keeps_the_title_an_in_place_edit_gave_the_manuscript(tmp_path):
    """a cover revision carried the title the edit had just replaced, and the review rewrote it again."""
    from src.autoslice.manual_lane import revise_run
    from src.autoslice.manual_lane.state import ClipState

    task = tmp_path / "task"
    (task / "clips/x/upload").mkdir(parents=True)
    (task / "clips/x/upload/online.json").write_text(json.dumps({"title": "【李豆沙】旧标题"}), encoding="utf-8")
    (task / "clips/x_r2").mkdir(parents=True)
    state = SimpleNamespace(data={"revised_from": {"cid": "x"}, "clip": {"cid": "x_r2"}})
    assert revise_run.title_online(task / "clips/x_r2", state) == "【李豆沙】旧标题"                 # the lane's own record
    assert revise_run.title_online(task / "clips/x_r2", state, "【李豆沙】改过的标题") == "【李豆沙】改过的标题"
    first = SimpleNamespace(data={"clip": {"cid": "x"}})
    assert revise_run.title_online(task / "clips/x", first, "【李豆沙】改过的标题") is None             # not a revision
    assert revise_run.keeps_title(state) is True and revise_run.keeps_title(first) is False
    assert ClipState is not None


def test_the_registry_row_gives_the_edited_title_only_when_bound_to_an_edit(monkeypatch):
    from src.autoslice.manual_lane import title_history

    rows = iter([{"status": "published", "bvid": "BV1", "reconciliation_status": "VERIFIED_SAME_BV_METADATA",
                  "reconciliation_title": "【李豆沙】改过的标题"},
                 {"status": "published", "bvid": "BV1", "reconciliation_status": "VERIFIED_PUBLIC",
                  "reconciliation_title": "【李豆沙】首发标题"}, None])
    monkeypatch.setattr(title_history, "published_row", lambda ctx, manuscript: next(rows))
    assert title_history.edited_title(None, "x") == "【李豆沙】改过的标题"
    assert title_history.edited_title(None, "x") is None            # a first publication: the lane's own record stands
    assert title_history.edited_title(None, "x") is None            # not published


def test_the_review_does_not_retitle_a_revision_of_a_published_manuscript(tmp_path):
    from src.autoslice.manual_lane import stage_package

    clip = tmp_path / "clips/x_r2"
    (clip / "title").mkdir(parents=True)
    (clip / "title/title.txt").write_text("【李豆沙】线上的标题\n", encoding="utf-8")
    ctx = SimpleNamespace(clip_dir=clip, session={}, state=SimpleNamespace(data={"revised_from": {"cid": "x"}, "clip": {"cid": "x_r2"}}))
    skipped: list[str] = []
    assert stage_package._title_fix(ctx, "【李豆沙】复审想换的标题", skipped, []) is False
    assert (clip / "title/title.txt").read_text(encoding="utf-8").strip() == "【李豆沙】线上的标题"
    assert any("a revision keeps the published title" in line for line in skipped)


def test_missing_bar_uses_channel_layout_only_when_the_frame_matches(tmp_path):
    from src.autoslice.manual_lane.step6_cover import frame_ui_spec

    side = _load("cover_side")
    measured_chat = [70, 320, 400, 795]
    measured_banner = [52, 24, 588, 66]
    frames = frame_ui_spec({"danmaku": [measured_banner, measured_chat]}, [measured_banner, measured_chat])
    assert frames["room_bars_src"][0] == measured_banner
    assert frames["room_bars_src"][1] in frames["avoid_src"] and frames["blur_src"] == []
    missing = frame_ui_spec({}, [])
    room = missing["room_layout"]
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(missing))
    frame = tmp_path / "frame.png"
    job = {"screenshot_spec": str(path), "frame": str(frame)}
    image = Image.new("L", tuple(room["size"]))
    image.save(frame)
    assert side.read_frame_spec(job)["room_bars_src"] == []
    for x, y, _, _ in room["header_strokes"]:
        image.putpixel((x, y), 255)
    image.save(frame)
    spec = side.read_frame_spec(job)
    assert spec["avoid_src"] == spec["room_bars_src"] == room["bars"] and spec["blur_src"] == []


@pytest.mark.parametrize("clear, winner", [(True, "emote"), (False, "screenshot")])
def test_failed_mood_thumbnail_tries_one_restyle_then_keeps_the_screenshot(tmp_path, clear, winner):
    from src.autoslice.manual_lane.step6_cover_round import Cover, RetryBudget, pick_free
    plan = {"brief": {"mood": "孤单"}, "stack": {"owner_words": True, "blocks": [{"rows": ["别走"], "punch": True}]}}
    job = {"stack": plan["stack"], "emote": {"id": "01"}}
    (tmp_path / "cover/cand").mkdir(parents=True)
    (tmp_path / "cover/job-emote.json").write_text(json.dumps(job))
    cv = Cover(SimpleNamespace(clip_dir=tmp_path), job, {}, plan, ["emote", "screenshot"], [], RetryBudget(3), "")
    frame, emote = _row("screenshot", 10), _row("emote", 11)
    frame["status"] = emote["status"] = "RENDERED"
    frame["score"]["H"], emote["score"]["H"] = 1, 2
    emote["render"] = {"style_id": "pink"}
    cv.runs = [SimpleNamespace(routes=["emote"], rows=[emote], name="emote", note="")]
    cv.log.add_round(1, 5., cv.routes, [frame, emote], [])
    reads = []

    def make(next_job, routes, hooks, tag):
        assert next_job["emote"] == job["emote"] and routes == ["emote"] and tag == "-r2"
        assert next_job["stack"] == dict(plan["stack"], unreadable_styles=["pink"])
        return [], [dict(emote, render={"style_id": "dark"})], []

    def thumb(cid, *_):
        success = cid == "screenshot" or (bool(reads) and clear)
        reads.append(cid)
        cv.thumbs[cid] = {"status": "PASS" if success else "FAIL", "punch_legible": bool(success)}
        return cv.thumbs[cid]

    cv.thumb, cv.make, cv.score = thumb, make, lambda rows, t: rows
    result = pick_free(cv, ["别走"], "id")
    assert result.chosen == winner
    assert result.thumbs["emote-r1"]["status"] == "FAIL"
    assert cv.log.rounds[0]["candidates"][1]["id"] == "emote-r1"
    assert cv.log.rounds[1]["candidates"][0]["id"] == "emote"
    assert cv.budget.used == 1 and reads == ["emote", "emote"] + ([] if clear else ["screenshot"])
    assert cv.thumbs["emote-r1"]["status"] == "FAIL"
