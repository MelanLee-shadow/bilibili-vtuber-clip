"""Accepted semantic groups -> display rows -> the actual side stack -> thumbnail comparison. Offline only."""
import importlib.util
import json
from types import SimpleNamespace

import pytest
from fakes import cover_verdict

from assets.manual_lane.remote import cover_readback
from src.autoslice.manual_lane import cover_fold, step6_cover, step6_cover_round
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult
from src.autoslice.manual_lane.step_io import _cpa_settings_of


LINES = ["出门之前买了一把雨伞，", "怎么还是淋湿了？"]
ROWS = ["出门之前", "买了一把雨伞，", "怎么还是", "淋湿了？"]
SIX = ["出门前我特意", "看了天气预报。", "还带了一把雨伞，", "明明没下雨。", "怎么回到家", "还是全身湿透了？"]


def test_fold_preserves_groups_punctuation_and_spaces():
    assert cover_fold.needed(LINES, owner=False) and not cover_fold.needed(["短句"], owner=False)
    assert cover_fold.needed(["短句"], owner=True)
    assert cover_fold.groups_of(["“今天下雨了！？”那就不去了。"], owner=True) == ["“今天下雨了！？”", "那就不去了。"]
    assert cover_fold.groups_of(LINES, owner=False) == LINES
    blocks = cover_fold.checked_blocks(LINES, {"rows": ROWS})
    assert blocks == [{"rows": ROWS[:2], "punch": False}, {"rows": ROWS[2:], "punch": True}]
    assert cover_fold.displayed(blocks) == (ROWS, LINES[-1])
    assert cover_fold.checked_blocks(["a b c 我也去"], {"rows": ["a b c", "我也去"]})


@pytest.mark.parametrize("groups,rows", [
    (LINES, [*ROWS[:-1], "淋湿了！"]), (LINES, [*ROWS[:-1], "淋湿了"]),
    (LINES, ["出门之前", "买了一把雨伞，怎么", "还是淋湿了？"]),
    (LINES, ["出门之前", "买了一把雨伞", "，怎么还是", "淋湿了？"]),
    (["弹幕：为什么呢"], ["弹幕：", "为什么呢"]),
    (["a b c 我也去"], ["abc", "我也去"]), (LINES, [*ROWS, "新内容"]),
    (["原来今天下雨了"], ["原来", "今天下雨了"]), (["ABC"] * 7, ["ABC"] * 7),
])
def test_rejects_nonverbatim_and_unreadable_folds(groups, rows):
    with pytest.raises(ValueError):
        cover_fold.checked_blocks(groups, {"rows": rows})


@pytest.mark.parametrize("owner", [False, True])
def test_only_one_refold_with_real_width_feedback(owner, monkeypatch):
    assert _cpa_settings_of("cover-fold")[:2] == ("gpt-6.3-astra", "medium")
    prompts, plan, calls, process = [], {}, [], []
    first = [LINES[0], *ROWS[2:]]
    feedback = {"rows": len(first), "room": {"width_px": 918}, "too_wide": [{"row": LINES[0], "px": 1198}]}

    def ask(ctx, ident, prompt, **kw):
        prompts.append(prompt)
        answer = {"rows": first if len(prompts) == 1 else ROWS}
        assert not kw["problem"](answer)
        return answer, ""

    def draw():
        shown, punch = cover_fold.displayed(plan["stack"]["blocks"])
        assert shown == (first if len(prompts) == 1 else ROWS) and punch == LINES[-1]
        assert plan["stack"]["owner_words"] is owner
        if owner:
            stack = {"status": "AWAITING_OWNER", "below_floor": [shown[0]], "refusal": feedback}
            row = {"id": "screenshot", "status": "RENDERED", "render": {"style_selection": {"stack": stack}}}
            cv = SimpleNamespace(log=SimpleNamespace(rows=[row]), calls=[], process=[], thumb=lambda *_: {"status": "FAIL"})
            return cover_fold.owner_review(cv, LINES, "")
        return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", capacity={"stack_refusal": feedback, "fits": True})

    monkeypatch.setattr(cover_fold, "ask_json", ask)
    fold = cover_fold.Fold(LINES, owner)
    result = fold.render(None, plan, calls, process, draw)
    assert not result.ok and len(prompts) == 2
    assert '"previous_rows": ' + json.dumps(first, ensure_ascii=False) in prompts[1]
    assert all(key in prompts[1] for key in ("918", "1198", LINES[0]))
    if owner:
        assert result.reason == "COVER_OWNER_REVIEW" and ROWS[0] in result.note
    fold.render(None, plan, calls, process, draw)
    assert len(prompts) == 2


def test_thumbnail_checks_the_actual_rows_and_entire_punch_group(monkeypatch):
    def check(ctx, cid, width, lines, identity, calls, **kw):
        assert lines == ROWS and kw["punch_line"] == LINES[-1] and kw["expect_sha"] == "digest"
        return {"status": "PASS"}
    monkeypatch.setattr(step6_cover_round, "_thumb", check)
    blocks = cover_fold.checked_blocks(LINES, {"rows": ROWS})
    cv = step6_cover_round.Cover(None, {"stack": {"blocks": blocks}}, {}, {}, [], [], None, "")
    row = {"id": "shot", "spec": {"stack": {"owner_words": False}}, "image_sha256": "digest"}
    cv.log.rows.append(row)
    assert cv.thumb("shot", LINES, "")["status"] == "PASS"
    assert not step6_cover_round.blocks_cover(cv, row, LINES, title="定稿", identity="", names=[]).applied
    # The opening words also occur inside the punchline. They must not inflate its allowance.
    texts = ["第一次", "出门之前", "第一次", "碰到雨了"]
    verdict = cover_readback.compare(texts, "第一次碰到雨了", [*texts[:-1], "碰到雪了"])
    assert not verdict["pass"] and "笑点 7 字错 1 字" in verdict["reason"]


@pytest.mark.parametrize("case", ["fits", "forty", "writer_too_wide", "owner_too_wide"])
def test_candidates_render_and_audit_stack_without_line_template(tmp_path, monkeypatch, case):
    from PIL import Image
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    renderer = step6_cover.COVER_RENDERER
    if not renderer.is_file() or "render_stack" not in renderer.read_text():
        pytest.skip("stack renderer not installed")
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("stack_candidates", step6_cover.COVER_CANDIDATES_TOOL)
    cc = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(cc)
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "#456789").save(frame)
    face = [1300, 240, 1630, 620]
    lines = LINES if case == "fits" else ["我特意看过天气预报才决定" + LINES[0], LINES[1]]
    rows = ROWS if case == "fits" else lines
    if case == "forty":
        lines = ["".join(SIX[:5]), SIX[5]]
        rows = SIX
    source.write_text(json.dumps({"frame": str(frame), "crop": [0, 0, 1920], "face_src": [face],
                                  "lines": [{"text": t} for t in lines], "keep": []}))
    blocks = cover_fold.checked_blocks(lines, {"rows": rows})
    job = {"frame": str(frame), "screenshot_spec": str(source), "out": str(tmp_path / "out"), "lines": lines,
           "stack": {"owner_words": case == "owner_too_wide", "blocks": blocks}, "layout_target": "side-left",
           "font": str(REMOTE_TOOLS.parent / "fonts/ResourceHanRoundedCN-Heavy.ttf"),
           "styles": str(step6_cover.COVER_STYLES), "layouts": str(step6_cover.cover_layout_table()),
           "renderer": str(renderer), "redraw": str(step6_cover.COVER_REDRAW), "rules": rules("cover"),
           "host_box": [1130, 80, 1730, 1080], "routes": ["screenshot"], "brief": {},
           "judge_question": "{route}", "content_sha256": "0" * 64, "host_name": "李豆沙"}
    monkeypatch.setattr(cc, "vision", lambda _, name, *_args: (json.dumps(
        {"host_face": face, "host_head_top": 90} if name.startswith("locate") else cover_verdict(people=("李豆沙",))), False))
    monkeypatch.setattr(cc.Run, "text_ink", lambda *_: pytest.fail("line-template probe on the stack path"))
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job))
    rc = cc.main(["cover_candidates.py", str(path)], reframe_small_face=True)
    row, = json.loads((tmp_path / "out/result.json").read_text())["rows"]
    if case == "writer_too_wide":
        assert rc == 23 and row["status"] == "RENDER_FAILED"
        refusal = row["capacity"]["stack_refusal"]
        assert refusal["too_wide"][0]["px"] > refusal["room"]["width_px"]
        assert refusal["too_wide"][0]["row"] == lines[0]
        return
    assert rc == 0
    assert row["status"] == "RENDERED" and row["pixel_audit"]["status"] == "PASS"
    assert row["spec"]["blocks"] == blocks and row["cover_layout"]["actual_layout"]["rows"] == "stack"
    if case == "owner_too_wide":
        pending = cover_fold.awaiting_owner(row)
        assert lines[0] in pending["below_floor"] and pending["refusal"]["too_wide"]
        return
    assert [r["text"] for r in row["spec"]["lines"]] == rows
    assert row["render"]["style_selection"]["stack"]["status"] == "OK"


@pytest.mark.parametrize("owner,pending", [(False, False), (True, False), (True, True)])
def test_entry_keeps_all_forty_characters_and_checks_six_display_rows(tmp_path, monkeypatch, owner, pending):
    from test_cover_candidates import RD, _ctx
    from src.autoslice.manual_lane import step6_title

    rows = SIX
    groups = ["".join(rows[i:i + 2]) for i in (0, 2, 4)]
    assert len("".join(groups)) == 40
    words = ["".join(groups)] if owner else groups
    candidate = {"spec": {"stack": {"owner_words": owner}, "blocks": cover_fold.checked_blocks(groups, {"rows": rows})}}
    if pending:
        stack = {"status": "AWAITING_OWNER", "below_floor": [rows[0]], "refusal": {"room": {"width_px": 918}}}
        candidate["render"] = {"template_id": "side-left", "style_selection": {"stack": stack},
                               "layout": "left", "composition": "peers_equal", "measured_lines": []}
    ctx, remote = _ctx(tmp_path, rows=[("screenshot", cover_verdict())], extra={"screenshot": candidate})
    prompts = []
    cands = ctx.clip_dir / "title/candidates.json"
    cands.parent.mkdir(exist_ok=True)
    cands.write_text(json.dumps({"chosen": {"owner_pair": owner}, "cover_lines": words}))

    def ask(ctx, ident, prompt, **kw):
        prompts.append(prompt)
        assert not kw["problem"]({"rows": rows})
        return {"rows": rows}, ""

    monkeypatch.setattr(cover_fold, "ask_json", ask)
    monkeypatch.setattr(step6_title, "pick_title", lambda _: ("【李豆沙×雾深Girimi】下雨了", words, [], [], cands))
    out = step6_title.step6_title_cover(ctx)
    if pending:
        assert not out.ok and out.reason == "COVER_OWNER_REVIEW", (out.reason, out.note)
        assert len(prompts) == 2 and "918" in prompts[-1] and rows[0] in out.note
        assert f"{RD}/cover/cand/screenshot.png" in remote.files
        assert not (ctx.clip_dir / "cover/cover.png").exists()
        assert not any(c["call_id"].startswith("cover-image-") for c in out.cpa)
    else:
        assert out.ok, (out.reason, out.note)
        assert len(prompts) == 1
    job = json.loads(remote.files[f"{RD}/cover/job.json"])
    assert job["lines"] == words == json.loads(cands.read_text())["cover_lines"]
    assert job["stack"] == {"owner_words": owner, "blocks": cover_fold.checked_blocks(groups, {"rows": rows})}
    thumb = json.loads(remote.files[f"{RD}/cover/thumb-screenshot.job.json"])
    assert thumb["lines"] == rows and thumb["punch_line"] == groups[-1]
