"""U608 admin 12-02: free pictures first (recrop, then the next fresh composition), one generated picture last, and the
rewrite told the frame's real text capacity (witness 895910_m: side-right refused 58px, then 82px after a vague
rewrite, then an AI sticker before any other composition was tried)."""

from __future__ import annotations

import importlib.util
import json
from types import SimpleNamespace

from fakes import FakeCpa, FakeRemote, make_ctx, srt, write_title
from test_cover_u608_flow import _intent

from src.autoslice.cover_layout_rotation import load_table
from src.autoslice.manual_lane import cover_layout_feedback
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, cover_layout_table
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult
from src.autoslice.manual_lane.step_io import REMOTE_TOOLS


def _module(name, path):
    loader = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


def _compose_run(monkeypatch, punch_by_face_frac):
    """A screenshot run whose renderer answers by the window's face height (the crop the template asked for)."""
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    compose = _module("u608_order_compose", REMOTE_TOOLS / "cover_compose.py")
    renderer = _module("u608_order_renderer", COVER_RENDERER)
    run = SimpleNamespace(pack=[], guest_boxes=[], job={"layout_target": "side-right"}, lines=[{"text": "好嘛好嘛好嘛好吗？"}],
                          column=SimpleNamespace(rows=[], template=None), table=load_table(cover_layout_table()),
                          rules=rules("cover"), renderer=renderer, failed=[], layouts={}, specs=[], rows=[])
    run.fail = lambda route, failure: run.failed.append({"id": route, "route": route, "failure": failure})
    frames = []

    def make():
        frac = run.column.template["framing"]["face_frac"]
        frames.append(frac)
        # a tighter window moves her face further left, which widens the area right of it
        face_x1 = {0.36: 1226, 0.47: 900, 0.58: 662}[frac]
        run.specs.append(({"face": [face_x1 - 330, 300, face_x1, 700], "keep": []},))

    def draw(spec):
        punch = punch_by_face_frac[run.column.template["framing"]["face_frac"]]
        if punch < 120:
            return {"status": "RENDER_FAILED", "spec": spec,
                    "failure": f"RENDER_REFUSED: 「好嘛好嘛好嘛好吗？」最多只能放到 {punch}px（下限 120px）"}
        return {"status": "RENDERED", "spec": spec, "punch_font_size": punch}

    run.draw = draw
    run.make = make
    run.judge_row = lambda row, spec: row
    return compose, run, frames


def test_a_refused_sidebar_screenshot_is_recropped_before_anything_else(monkeypatch):
    compose, run, frames = _compose_run(monkeypatch, {0.36: 58, 0.47: 150, 0.58: 200})
    compose.compose(run, "screenshot", run.make)
    assert frames == [0.36, 0.47] and not run.failed
    chosen = run.layouts["screenshot"]
    assert chosen["template_id"] == "side-right" and chosen["recropped"] and chosen["framing"]["face_frac"] == 0.47
    assert run.rows and run.rows[0]["punch_font_size"] == 150


def test_every_recrop_refused_reports_the_widest_measured_capacity(monkeypatch):
    compose, run, frames = _compose_run(monkeypatch, {0.36: 58, 0.47: 82, 0.58: 100})
    compose.compose(run, "screenshot", run.make)
    assert frames == [0.36, 0.47, 0.58]
    failed = run.failed[0]
    assert failed["status"] == "RENDER_FAILED" and "试过裁切：脸高 0.36、0.47、0.58" in failed["failure"]
    limits = failed["capacity"]["zone_limits"]
    assert limits["punch_chars"] == 7 and failed["capacity"]["punch_max"] == 7    # the face at 662: 692..1612
    assert "笑点行在 120px 时最多约 7 字" in failed["failure"]


def test_a_text_area_too_narrow_for_any_punchline_is_not_worth_a_rewrite():
    table = load_table(cover_layout_table())
    template = next(t for t in table["templates"] if t["template_id"] == "side-right")
    cap = cover_layout_feedback.capacity(template, table, {"face": [896, 300, 1226, 700], "keep": []})
    assert cap["zones"] == [[1256, 1612, 70, 1060]]
    assert cap["zone_limits"]["punch_chars"] == 2 and cap["fits"] is False
    assert "不靠改短" in cover_layout_feedback._capacity_tool().describe(cap)


def _ctx(tmp_path, answers, *ids):
    cpa = FakeCpa(answers)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs" / "final.srt").write_text(srt(3), encoding="utf-8")
    ctx._cover_layout_intent = _intent(*ids)
    write_title(ctx.clip_dir, "【李豆沙】半分钟后她破防了")
    return ctx, cpa


def _measured(ctx, face_x1):
    intent = ctx._cover_layout_intent
    template = cover_layout_feedback.current(intent)
    return cover_layout_feedback.capacity(template, intent["table"], {"face": [face_x1 - 330, 300, face_x1, 700], "keep": []})


def _refused(capacity):
    return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", note="LAYOUT_TEXT_REFUSED: 放不下", capacity=capacity)


def test_the_next_fresh_composition_is_tried_with_the_live_frame_before_any_generated_picture(tmp_path):
    from src.autoslice.manual_lane import step6_title

    ctx, cpa = _ctx(tmp_path, [], "side-right", "bottom")
    seen = []

    def render(lines):
        intent = ctx._cover_layout_intent
        seen.append((cover_layout_feedback.current(intent)["template_id"], bool(intent.get("allow_paid_after_refusal"))))
        return CoverRenderResult(True)

    process: list[str] = []
    cover, _ = step6_title._shortened_cover(ctx, _refused(_measured(ctx, 1226)), ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"],
                                           render, [], process)
    assert cover.ok and seen == [("bottom", False)]
    assert not cpa.calls                       # 2 characters fit beside the face: no rewrite was paid for
    assert any("不花改写，换下一个构图" in line for line in process)


def test_the_rewrite_is_told_the_measured_capacity_and_held_to_it(tmp_path):
    from src.autoslice.manual_lane import step6_title

    nine = json.dumps({"cover_lines": ["就说一会", "好嘛好嘛好嘛好吗？"]}, ensure_ascii=False)
    seven = json.dumps({"cover_lines": ["就说一会", "好嘛好嘛好吗？"]}, ensure_ascii=False)
    ctx, cpa = _ctx(tmp_path, [nine, seven], "side-right")
    cap = _measured(ctx, 662)
    assert cap["punch_max"] == 7 and cap["fits"]
    rendered = []

    def render(lines):
        rendered.append(list(lines))
        return CoverRenderResult(True)

    process: list[str] = []
    cover, lines = step6_title._shortened_cover(ctx, _refused(cap), ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"], render, [], process)
    assert "笑点行在 120px 时最多约 7 字" in cpa.prompts[0]
    assert any("超过所选构图的每行上限" in line for line in process)       # the 9-character answer was not rendered
    assert cover.ok and rendered == [lines] and len(lines[-1]) <= 7


def test_one_generated_picture_only_after_every_fresh_composition_failed_free(tmp_path):
    from src.autoslice.manual_lane import step6_title

    ctx, cpa = _ctx(tmp_path, [], "side-right", "side-left")
    narrow = _measured(ctx, 1226)
    seen = []

    def render(lines):
        intent = ctx._cover_layout_intent
        paid = bool(intent.get("allow_paid_after_refusal"))
        seen.append((cover_layout_feedback.current(intent)["template_id"], paid))
        return CoverRenderResult(True) if paid else _refused(narrow)

    process: list[str] = []
    cover, _ = step6_title._shortened_cover(ctx, _refused(narrow), ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"], render, [], process)
    assert cover.ok and seen == [("side-left", False), ("side-right", True)]
    assert not ctx._cover_layout_intent["allow_paid_after_refusal"]
    assert any("最后才出 1 张 AI 图" in line for line in process)


def test_a_generated_picture_that_also_fails_stops_the_clip(tmp_path):
    from src.autoslice.manual_lane import step6_title

    ctx, _ = _ctx(tmp_path, [], "side-right")
    narrow = _measured(ctx, 1226)
    cover, _ = step6_title._shortened_cover(ctx, _refused(narrow), ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"],
                                           lambda lines: _refused(narrow), [], [])
    assert not cover.ok and cover.reason == "COVER_LAYOUTS_EXHAUSTED" and "AI 图配 side-right" in cover.note


def test_a_rewrite_does_not_open_the_paid_route_while_a_fresh_composition_is_untried(tmp_path):
    """The witness itself: one rewrite used to allow the AI sticker for the same composition at once."""
    from src.autoslice.manual_lane import step6_title

    answer = json.dumps({"cover_lines": ["就说一会", "好嘛好嘛"]}, ensure_ascii=False)
    ctx, _ = _ctx(tmp_path, [answer] * 4, "side-right", "side-left")
    seen = []
    refused = CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", note="LAYOUT_TEXT_REFUSED: 82px")

    def render(lines):
        intent = ctx._cover_layout_intent
        paid = bool(intent.get("allow_paid_after_refusal"))
        seen.append((cover_layout_feedback.current(intent)["template_id"], paid))
        return CoverRenderResult(True) if paid else refused

    cover, _ = step6_title._shortened_cover(ctx, refused, ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"], render, [], [])
    first_paid = next(i for i, (_, paid) in enumerate(seen) if paid)
    assert cover.ok and {t for t, _ in seen[:first_paid]} == {"side-right", "side-left"}



def test_the_diagonal_capacity_counts_the_tilted_line_and_the_styles_still_left():
    """926880_m (sandbox 12-03): the rewrite was told 10 characters fit under the face, yet 7 drew at 102px and 5 at
    108px -- the diagonal plan rotates each line by its style's tilt, so the band under the face decides, and the
    renderer can only pick among the styles recent covers did not use."""
    table = load_table(cover_layout_table())
    template = next(t for t in table["templates"] if t["template_id"] == "diagonal")
    tool, renderer = cover_layout_feedback._capacity_tool(), cover_layout_feedback._renderer(styled=True)

    def punch(face_bottom, recent=()):
        spec = {"face": [800, 300, 1120, face_bottom], "keep": []}
        cap = tool.capacity(renderer, table, template, rules("cover"), spec, recent)
        assert cap["zones"][1][2:] == [face_bottom + 10, 1032]
        return cap["zone_limits"]["punch_chars"], cap["fits"]

    assert punch(842) == (9, True)                       # 180px band; the -2 white style is the best still left
    assert punch(842, ["s6-blue-purple-tm2-r55-white", "s3-blue-pink-t2-r85-double"]) == (6, True)   # 3-degree styles
    assert punch(862, ["s6-blue-purple-tm2-r55-white", "s3-blue-pink-t2-r85-double"]) == (3, True)
    assert punch(872, ["s6-blue-purple-tm2-r55-white", "s3-blue-pink-t2-r85-double"])[1] is False   # 150px: no rewrite
