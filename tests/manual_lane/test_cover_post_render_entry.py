"""Every drawn cover passes one post-render check, a judge's "X is written as Y" is a glyph doubt the one glyph definition settles, and a
changed cover text chooses its layout again (70-cover; src/autoslice/manual_lane/cover_thumb.py post_render / write_cover,
cover_blocks.py, step6_cover_round.rechoose_layout, review_cover._choose_and_check).

2010-06-11 witnesses: W1 clip 426670 (the multi-block candidate was refused three readings out of three for 「“狗”被写成了“拘”」 while the
rendered string had 狗), W2 clip 676820 (an O and a 0 drawn as one rounded square under a green glyph check), W3 clip 426670 again (step 9
changed the cover words and drew them on the old layout, never choosing it again)."""
from __future__ import annotations

import ast
import hashlib
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))
import test_cover_blocks_prod as blocks_prod

from src.autoslice.manual_lane import cover_blocks as lane
from src.autoslice.manual_lane import cover_thumb, review_cover, review_cover_layout

SRC = REPO / "src/autoslice/manual_lane"
TEXT = "kmx大声狂吠请停止狗塑自己"
# the three readings the judge gave the multi-block cover of clip 426670 (screenshot-blocks.thumb.result.json), reasons verbatim
READINGS = [
    "虽然粉色大字整体清晰醒目、“请停止”和“塑自己”都读得出，但关键的“狗”字明显被写成了“拘”（左侧为提手旁而非反犬旁），无法正确读出“请停止狗塑自己”。",
    "粉白描边大字整体清晰，但“狗塑自己”中的“狗”字变成了提手旁的“拘”，读作“请停止拘塑自己”，并非笑点原句的字。",
    "笑点文字虽然字号较大、笔画未糊且无遮挡，但“狗塑自己”中的“狗”字偏旁错误，写成了提手旁的“拘”，实际读作“请停止拘塑自己”。",
]


def reading(reason, ok=False):
    return {"answer": "", "verdict": {"face_recognizable": {"pass": True, "reason": "脸清楚"}, "punch_legible": {"pass": ok, "reason": reason}}}


def doubted():
    return {"result": {"readings": [reading(r) for r in READINGS]}}


# ----- reading the judge's words --------------------------------------------------------------------------------------------
def test_the_judges_words_name_the_pair_it_doubts_in_all_three_readings_of_clip_426670():
    for reason in READINGS:
        assert cover_thumb.doubts_of(reason, TEXT) == [("狗", "拘")]
    assert cover_thumb.reading_doubts([reading(r) for r in READINGS], ["kmx大声狂吠", "请停止狗塑自己"]) == [["狗", "拘"]]


def test_a_failing_reading_for_another_cause_leaves_the_fail_alone():
    other = "字被小狗的头像挡住了一半，读不出“请停止”"                      # no pair: the picture is at fault
    mixed = [reading(READINGS[0]), reading(other)]
    assert cover_thumb.reading_doubts(mixed, [TEXT]) == []
    assert cover_thumb.reading_doubts([reading(other)] * 3, [TEXT]) == []
    assert cover_thumb.doubts_of("“拘”写成了“狗”", "拘留所里的狗") == []              # both are on the cover: not a misreading of the text
    assert cover_thumb.reading_doubts([reading("读得清", ok=True)], [TEXT]) == []


# ----- the post-render entry --------------------------------------------------------------------------------------------------
class FakeCtx:
    def __init__(self, tmp_path):
        self.clip_dir, self.remote_dir = tmp_path, "/r"


@pytest.fixture
def entry(monkeypatch, tmp_path):
    """post_render with the media host's judge replaced by the three recorded readings; the image is a real file."""
    image = tmp_path / "cover.png"
    image.write_bytes(b"\x89PNG the picture the judge reads")
    seen = {"check": 0}

    def check_thumb(ctx, cid, *, width, lines, identity, out=None):
        seen["check"] += 1
        verdict = cover_thumb.read_thumb({"verdict": {"face_recognizable": {"pass": True, "reason": "脸清楚"},
                                                       "punch_legible": {"pass": False, "reason": READINGS[0]}}}, 0, width)
        verdict["doubts"] = cover_thumb.reading_doubts(seen.get("readings") or doubted()["result"]["readings"], lines)
        return verdict, []
    monkeypatch.setattr(cover_thumb, "check_thumb", check_thumb)
    return image, seen


def run(entry, measure, **more):
    image, _ = entry
    return cover_thumb.post_render(FakeCtx(image.parent), "screenshot-blocks", image=image, lines=["kmx大声狂吠", "请停止狗塑自己"],
                                   identity="李豆沙", width=180, measure=measure, **more)[0]


def test_a_character_measured_distinct_is_not_a_veto_the_candidate_stays(entry):
    verdict = run(entry, lambda pairs: [{"status": "DISTINCT", "shown": "狗", "read_as": "拘", "gap": 11, "side": 9}])
    assert verdict["status"] == "PASS" and verdict["punch_legible"] is True and verdict["glyph_doubts"][0]["status"] == "DISTINCT"
    assert "不当作否决" in verdict["reason"]
    assert verdict["image_sha256"] == hashlib.sha256(entry[0].read_bytes()).hexdigest()


def test_a_character_measured_alike_is_returned_for_the_drawing_path_to_redraw_in_the_second_font(entry):
    verdict = run(entry, lambda pairs: [{"status": "COLLISION_SWITCH", "shown": "狗", "read_as": "拘", "gap": 7, "side": 9, "font": "/f2.ttf"}])
    assert verdict["status"] == "FAIL" and lane.switched_of(verdict) == ["狗"]
    assert lane.switched_of({"glyph_doubts": [{"status": "DISTINCT", "shown": "狗"}]}) == []


def test_a_pair_that_cannot_be_measured_or_has_no_font_to_go_to_stays_a_fail(entry):
    assert run(entry, lambda pairs: None)["status"] == "FAIL"
    assert run(entry, lambda pairs: [{"status": "UNMEASURED", "shown": "狗", "read_as": "拘"}])["status"] == "FAIL"
    assert run(entry, lambda pairs: [{"status": "COLLISION_NO_FONT", "shown": "狗", "read_as": "拘"}])["status"] == "FAIL"
    assert run(entry, None)["status"] == "FAIL"


def test_every_other_finding_is_not_relaxed(entry, monkeypatch):
    image, seen = entry
    seen["readings"] = [reading("字被遮住了，“狗”看不清")] * 3                      # a FAIL with no "written as": the glyph measure is not asked
    called = []
    verdict = run(entry, lambda pairs: called.append(pairs))
    assert verdict["status"] == "FAIL" and not called and "glyph_doubts" not in verdict


def test_a_picture_that_is_not_the_one_the_tool_reported_is_refused(entry):
    with pytest.raises(ValueError, match="COVER_IMAGE_MISMATCH"):
        run(entry, None, expect_sha="0" * 64)
    run(entry, None, expect_sha=hashlib.sha256(entry[0].read_bytes()).hexdigest())


def test_only_the_checked_picture_is_written_as_the_cover(tmp_path, entry):
    image, _ = entry
    verdict = run(entry, None)
    target = tmp_path / "out" / "cover.png"
    target.parent.mkdir()
    with pytest.raises(ValueError, match="COVER_IMAGE_MISMATCH"):
        cover_thumb.write_cover(target, b"another picture", verdict)
    with pytest.raises(ValueError, match="COVER_NOT_CHECKED"):
        cover_thumb.write_cover(target, image.read_bytes(), None)
    with pytest.raises(ValueError, match="COVER_NOT_CHECKED"):
        cover_thumb.write_cover(target, image.read_bytes(), {"status": "PASS"})
    cover_thumb.write_cover(target, image.read_bytes(), verdict)
    assert target.read_bytes() == image.read_bytes()


# ----- A in the blocks path: the glyph switch ---------------------------------------------------------------------------------
def test_the_blocks_are_drawn_again_with_the_doubted_character_in_the_second_font_and_read_again(monkeypatch):
    blocks_prod.lane_rules(monkeypatch)
    asked, ran, read = [], [], []

    def thumb(cid):
        read.append(cid)
        if cid.endswith("-glyph"):
            return {"status": "PASS", "image_sha256": "b" * 64}
        return {"status": "FAIL", "reason": READINGS[0], "image_sha256": "a" * 64,
                "glyph_doubts": [{"status": "COLLISION_SWITCH", "shown": "狗", "read_as": "拘", "font": "/f2.ttf"}]}
    out = lane.try_blocks(blocks_prod.Cv(), blocks_prod.WINNER, ["李豆沙再温和", "两边都有仇"],
                          run=blocks_prod.fake_run([blocks_prod.rendered(), blocks_prod.rendered()], ran),
                          ask=blocks_prod.fake_ask([blocks_prod.GOOD], asked), thumb=thumb, **blocks_prod.KW)
    assert out.applied and out.switched == ["狗"] and out.image.endswith("screenshot-blocks-glyph.png") and out.verdict["image_sha256"] == "b" * 64
    assert [k for k, _ in ran] == ["capacity", "render1", "render1-glyph"] and ran[2][1]["glyph_fonts"] == ["狗"] and ran[2][1]["id"].endswith("-glyph")
    assert ran[2][1]["blocks"] == ran[1][1]["blocks"]                                      # the same words and places: only the character's font changes
    assert read == ["screenshot-blocks", "screenshot-blocks-glyph"] and any("改用第二字体重画" in line for line in out.process)


def test_a_failed_read_without_a_measured_collision_keeps_the_current_layout_as_before(monkeypatch):
    blocks_prod.lane_rules(monkeypatch)
    ran = []
    out = lane.try_blocks(blocks_prod.Cv(), blocks_prod.WINNER, ["李豆沙再温和", "两边都有仇"], run=blocks_prod.fake_run([blocks_prod.rendered()], ran),
                          ask=blocks_prod.fake_ask([blocks_prod.GOOD], []), thumb=lambda cid: {"status": "FAIL", "reason": "笑点字读不清"}, **blocks_prod.KW)
    assert not out.applied and "缩略图" in out.reason and [k for k, _ in ran] == ["capacity", "render1"]


# ----- B: the layout is chosen again after step 9 changed the words ----------------------------------------------------------
@pytest.fixture
def review(monkeypatch, tmp_path):
    clip = tmp_path / "clip"
    for sub in ("cover/cand", "cover/review-render", "title"):
        (clip / sub).mkdir(parents=True)
    (clip / "cover/job.json").write_text(json.dumps({"renderer": "/r/render_cover.py", "rules": {"punch_floor_px": 120}}), encoding="utf-8")
    cand = clip / "cover/cand"
    for name, data in (("screenshot-blocks-review-x.png", b"BLOCKS PNG"), ("screenshot-blocks-review-x.jpg", b"jpg"),
                       ("screenshot-blocks-review-x.pre-overlay.png", b"pre"), ("screenshot-blocks-review-x.title-mask.png", b"mask")):
        (cand / name).write_bytes(data)
    pulled = []
    remote = SimpleNamespace(get=lambda src, dst: pulled.append(src), put=lambda src, dst: None)
    ctx = SimpleNamespace(clip_dir=clip, remote_dir="/r", adapters=SimpleNamespace(remote=remote), session={})
    row = {"spec": {"frame": "f"}, "face_measured": [1, 2, 3, 4], "image_sha256": "c" * 64, "route": "screenshot",
           "render": {"template_id": "top-two"}, "punch_floor_px": 120}
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _ctx: ({"chosen": "screenshot"}, row))
    monkeypatch.setattr(review_cover, "participant_names", lambda session: ["李豆沙"])
    monkeypatch.setattr(review_cover, "_protected_faces", lambda row, spec: [[1, 2, 3, 4]])
    return ctx, row, pulled


def blocks_outcome(checked):
    result = {"status": "RENDERED", "image_sha256": hashlib.sha256(b"BLOCKS PNG").hexdigest(), "pixel_audit": {"status": "PASS"}, "style_id": "s",
              "blocks": [{"size": 180, "layout": "blocks", "text": "流浪小狗"}], "punch_font_size": 180, "glyph": None}
    return SimpleNamespace(applied=True, image="/clip/cover/cand/screenshot-blocks-review-x.png", result=result, verdict=checked, process=["多块字：采用"],
                           reason="")


def test_changed_words_choose_the_layout_again_and_the_blocks_come_first(monkeypatch, review):
    ctx, row, pulled = review
    asked = []
    checked = {"status": "PASS", "image_sha256": hashlib.sha256(b"BLOCKS PNG").hexdigest()}
    monkeypatch.setattr("src.autoslice.manual_lane.step6_cover_round.rechoose_layout",
                        lambda ctx_, winner, lines, **kw: asked.append((winner["id"], list(lines), kw["tag"])) or blocks_outcome(checked))
    monkeypatch.setattr(review_cover, "_render", lambda *a, **k: pytest.fail("the words were redrawn on the layout chosen before"))
    choice, rendered, image = review_cover._choose_and_check(ctx, ["流浪小狗"], title="标题", cpa_calls=[])
    assert asked and asked[0][0] == "screenshot" and asked[0][1] == ["流浪小狗"] and asked[0][2].startswith("-review-")
    assert rendered["layout"] == "blocks" and image == b"BLOCKS PNG" and rendered["_checked"]["image_sha256"] == hashlib.sha256(image).hexdigest()
    assert rendered["template_id"] == "top-two" and rendered["rendered"][0]["layout"] == "blocks" and rendered["punch_floor_px"] == 120
    assert any(src.endswith("screenshot-blocks-review-x.pre-overlay.png") for src in pulled)        # the pictures the review's receipt needs are fetched
    assert (ctx.clip_dir / "cover/review-render/cover.png").read_bytes() == image


def test_when_the_blocks_do_not_apply_the_picture_keeps_its_layout_and_is_checked_all_the_same(monkeypatch, review):
    ctx, row, _ = review
    monkeypatch.setattr("src.autoslice.manual_lane.step6_cover_round.rechoose_layout",
                        lambda *a, **k: SimpleNamespace(applied=False, process=[], reason="没有量到主播的脸"))
    inplace = ({"chosen": "screenshot"}, {"spec": {}, "layout": "top"}, b"IN PLACE PNG")
    monkeypatch.setattr(review_cover, "_render", lambda ctx_, lines, **k: inplace)
    seen = []
    monkeypatch.setattr(review_cover_layout, "post_render_of", lambda ctx_, image, lines, calls: seen.append(image) or {"status": "PASS", "image_sha256": "x"})
    choice, rendered, image = review_cover._choose_and_check(ctx, ["新字"], title="标题", cpa_calls=[])
    assert image == b"IN PLACE PNG" and seen == [b"IN PLACE PNG"]                      # the old layout's picture went through the same check entry
    assert ctx.__dict__["_review_blocks_notes"] == ["多块字：复审改字后留现行版式：没有量到主播的脸"]
    review_cover._choose_and_check(ctx, ["新字"], title="标题", cpa_calls=[])           # the same words are not asked of the writer twice
    assert len(ctx.__dict__["_review_blocks_notes"]) == 1


def test_a_thumbnail_the_words_cannot_be_read_in_sends_the_review_to_mend_them(monkeypatch, review):
    ctx, row, _ = review
    monkeypatch.setattr("src.autoslice.manual_lane.step6_cover_round.rechoose_layout", lambda *a, **k: SimpleNamespace(applied=False, process=[], reason="x"))
    monkeypatch.setattr(review_cover, "_render", lambda ctx_, lines, **k: ({"chosen": "s"}, {"spec": {}}, b"PNG"))
    monkeypatch.setattr(review_cover_layout, "post_render_of", lambda *a: {"status": "FAIL", "reason": "笑点字读不清"})
    with pytest.raises(review_cover.CoverTitleTooSmall, match="缩略图上字读不清"):
        review_cover._choose_and_check(ctx, ["新字"], title="标题", cpa_calls=[])


def test_the_in_place_redraw_puts_a_doubted_character_in_the_second_font_when_the_glyph_measure_says_alike(monkeypatch, review):
    ctx, row, _ = review
    monkeypatch.setattr("src.autoslice.manual_lane.step6_cover_round.rechoose_layout", lambda *a, **k: SimpleNamespace(applied=False, process=[], reason="x"))
    fonts = []
    monkeypatch.setattr(review_cover, "_render", lambda ctx_, lines, **k: fonts.append(getattr(ctx_, "_review_glyph_fonts", None)) or ({"chosen": "s"}, {"spec": {}}, b"PNG%d" % len(fonts)))
    answers = iter([{"status": "FAIL", "reason": READINGS[0], "image_sha256": "a",
                     "glyph_doubts": [{"status": "COLLISION_SWITCH", "shown": "狗", "read_as": "拘"}]}, {"status": "PASS", "image_sha256": "b"}])
    monkeypatch.setattr(review_cover_layout, "post_render_of", lambda *a: next(answers))
    _, rendered, image = review_cover._choose_and_check(ctx, ["请停止狗塑自己"], title="标题", cpa_calls=[])
    assert fonts == [None, ["狗"]] and image == b"PNG2" and rendered["_checked"]["glyph_switched"] == ["狗"] and ctx._review_glyph_fonts is None


# ----- the mechanical locks: no layout path writes a cover without the entry, no re-render path skips the layout choice ------------
def functions_of(path):
    src = path.read_text(encoding="utf-8")
    return src, [n for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def calls_in(src, fn, name):
    return [n for n in ast.walk(fn) if isinstance(n, ast.Call) and (ast.get_source_segment(src, n.func) or "").split(".")[-1] == name]


# the functions that put a file at cover/cover.png.  record_cover and review_cover._apply draw/choose a layout and go through write_cover;
# the others copy a finished picture (an imported cover, the package copy, the review's backup of the old one): they draw nothing.
COPIERS = {"cover_import.py": {"adopt"}, "stage_package.py": {"step8_package"}, "review_cover.py": {"_begin", "_apply", "_pending"}}


def test_no_function_writes_a_cover_image_except_the_ones_that_go_through_write_cover_or_copy_a_finished_picture():
    writers = {"write_bytes", "copyfile", "copy", "copy2", "move", "save"}
    found = {}
    for path in sorted(SRC.glob("*.py")):
        src, fns = functions_of(path)
        for fn in fns:
            body = ast.get_source_segment(src, fn) or ""
            if "cover/cover.png" in body and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in writers for n in ast.walk(fn)):
                found.setdefault(path.name, set()).add(fn.name)
    assert found == COPIERS, f"a function that writes cover/cover.png is not in the enumerated paths: {found}"
    src, fns = functions_of(SRC / "step6_cover_round.py")
    assert calls_in(src, next(f for f in fns if f.name == "record_cover"), "place_cover")
    for name, fn_name in (("step6_cover_round.py", "place_cover"), ("review_cover.py", "_apply")):
        src, fns = functions_of(SRC / name)
        fn = next(f for f in fns if f.name == fn_name)
        assert calls_in(src, fn, "write_cover"), f"{name}:{fn_name} writes the cover without cover_thumb.write_cover"
        assert not [c for c in calls_in(src, fn, "write_bytes") if "cover/cover.png" in (ast.get_source_segment(src, c) or "")]


def test_every_path_that_draws_a_cover_again_for_changed_words_chooses_the_layout_first():
    """The re-render paths: whatever calls the media host's review render or the review recomposition is reached only through
    review_cover_layout.choose_and_check, which chooses the layout again and runs the post-render check."""
    holders = {}
    for path in sorted((REPO / "src/autoslice").rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        if "review_cover_render.py" in src or "review_cover_recompose.render(" in src or "rechoose_layout(" in src or "host._render(" in src:
            holders[str(path.relative_to(REPO / "src/autoslice"))] = path
    assert set(holders) == {"manual_lane/review_cover.py", "manual_lane/step6_cover_round.py", "manual_lane/review_cover_layout.py"}, set(holders)
    src, fns = functions_of(holders["manual_lane/review_cover.py"])
    assert {fn.name for fn in fns if calls_in(src, fn, "_render")} == set(), "a review path draws the words again without choosing the layout"
    assert {fn.name for fn in fns if calls_in(src, fn, "_choose_and_check")} == {"_render_applicable", "_apply"}
    src, fns = functions_of(holders["manual_lane/review_cover_layout.py"])
    assert {fn.name for fn in fns if calls_in(src, fn, "_render")} == {"choose_and_check"}
    choose = next(f for f in fns if f.name == "choose_and_check")
    assert calls_in(src, choose, "rechoose") and calls_in(src, choose, "post_render_of")


def test_retitle_revise_the_same_bv_repair_and_the_cover_text_settling_do_not_draw_a_cover():
    """Not members of B: they change the title or settle words BEFORE step 6 draws (which chooses its layout), or carry a picture."""
    for name in ("published_retitle.py", "revise_run.py", "cover_text_repair.py", "cover_redo.py"):
        src = (SRC / name).read_text(encoding="utf-8")
        for needle in ("review_cover_render", "cover_blocks_run", "render_cover", "review_cover_recompose", "write_cover", "try_blocks"):
            assert needle not in src, f"{name} now draws a cover ({needle}): enumerate it in B"
    assert "same_bv" not in "".join(p.name for p in SRC.glob("*.py"))
    for name in ("same_bv_cover_reconciliation.py", "authorized_upload_title_repair.py", "same_bv_section_title_sync.py"):   # the big cut deleted these; if one returns it must not draw
        if (REPO / "src/autoslice" / name).exists():
            assert "render" not in (REPO / "src/autoslice" / name).read_text(encoding="utf-8").lower(), name


def test_the_step_6_candidate_check_reads_the_file_that_becomes_the_cover(monkeypatch, tmp_path):
    from src.autoslice.manual_lane import cover_thumb as thumb_module, step6_cover
    seen = []
    monkeypatch.setattr(thumb_module, "post_render", lambda ctx, cid, **k: seen.append((cid, k["image"], k["expect_sha"])) or ({"status": "PASS"}, []))
    ctx = SimpleNamespace(clip_dir=tmp_path)
    step6_cover._thumb(ctx, "screenshot", 180, ["字"], "id", [], job={"renderer": "r"}, expect_sha="e" * 64)
    assert seen == [("screenshot", tmp_path / "cover/cand/screenshot.png", "e" * 64)]


# ----- step 9 reviews the picture step 6 wrote (addendum 2010-06-11: 258250, 1060170, the first run of 426670 stopped at NOT_APPLIED) ----------
CLIP_PNG = b"\x89PNG the blocks picture step 6 wrote"


def step6_blocks_clip(tmp_path, monkeypatch, *, record_cover_key=True):
    """One clip directory: step 6's own blocks run (try_blocks with the real post-render entry and the real cover writer) leaves cover.png =
    cand/screenshot-blocks.png and choose.json naming `screenshot` as chosen, as in production."""
    from src.autoslice.manual_lane import step6_cover_round
    blocks_prod.lane_rules(monkeypatch)
    clip = tmp_path / "clip"
    (clip / "cover/cand").mkdir(parents=True)
    cand = clip / "cover/cand"
    (cand / "screenshot.png").write_bytes(b"\x89PNG the chosen free candidate")
    sha = hashlib.sha256(CLIP_PNG).hexdigest()

    def run(kind, payload):
        if kind == "capacity":
            return blocks_prod.CAPACITY
        (cand / f"{payload['id']}.png").write_bytes(CLIP_PNG)
        return {**blocks_prod.rendered(), "image_sha256": sha}
    monkeypatch.setattr(cover_thumb, "check_thumb", lambda ctx, cid, **k: (cover_thumb.read_thumb(
        {"verdict": {"face_recognizable": {"pass": True, "reason": "脸"}, "punch_legible": {"pass": True, "reason": "清楚"}}}, 0, 180), []))
    ctx = SimpleNamespace(clip_dir=clip, remote_dir="/r")
    check = lambda cid: cover_thumb.post_render(ctx, cid, image=cand / f"{cid}.png", lines=["两边都有仇"], identity="id", width=180)[0]
    cv = blocks_prod.Cv()
    cv.ctx = ctx
    out = lane.try_blocks(cv, blocks_prod.WINNER, ["李豆沙再温和", "两边都有仇"], run=run, ask=blocks_prod.fake_ask([blocks_prod.GOOD], []), thumb=check, **blocks_prod.KW)
    assert out.applied
    written = step6_cover_round.place_cover(clip / "cover/cover.png", cand, "screenshot", out, {})
    row = {"id": "screenshot", "route": "screenshot", "image_sha256": hashlib.sha256((cand / "screenshot.png").read_bytes()).hexdigest(), "spec": {"frame": "f"}, "pixel_audit": {"status": "PASS"}}
    choice = {"rows": [row], "chosen": "screenshot", "cover_blocks": {"applied": True, "result": out.result}, **({"cover": written} if record_cover_key else {})}
    (cand / "choose.json").write_text(json.dumps(choice), encoding="utf-8")
    (cand / "result-screenshot.json").write_text(json.dumps({"rows": [row]}), encoding="utf-8")
    return ctx, clip, row, written


def test_step_9_finds_the_picture_step_6_wrote_when_that_is_a_blocks_cover_in_the_same_directory(tmp_path, monkeypatch):
    ctx, clip, row, written = step6_blocks_clip(tmp_path, monkeypatch)
    assert (clip / "cover/cover.png").read_bytes() == CLIP_PNG != (clip / "cover/cand/screenshot.png").read_bytes()      # the 258250 shape
    assert {k: v for k, v in written.items() if k != "verdict"} == {"image_sha256": hashlib.sha256(CLIP_PNG).hexdigest(), "source": "blocks", "file": "screenshot-blocks.png"}
    assert written["verdict"]["image_sha256"] == written["image_sha256"]                  # the post-render entry's verdict on THIS picture is recorded with it
    choice, found = review_cover._chosen_input(ctx)
    assert choice["chosen"] == "screenshot" and found["id"] == "screenshot"              # the picture of record, not "selected candidate and cover.png differ"


def test_a_record_written_before_the_cover_key_existed_is_read_through_the_blocks_record(tmp_path, monkeypatch):
    ctx, clip, row, _ = step6_blocks_clip(tmp_path, monkeypatch, record_cover_key=False)         # what the live clips hold (cover_blocks only)
    assert review_cover._chosen_input(ctx)[1]["id"] == "screenshot"


def test_a_cover_png_that_step_6_did_not_write_is_still_refused(tmp_path, monkeypatch):
    ctx, clip, row, _ = step6_blocks_clip(tmp_path, monkeypatch)
    (clip / "cover/cover.png").write_bytes(b"\x89PNG someone else's picture")
    with pytest.raises(ValueError, match="differ"):
        review_cover._chosen_input(ctx)


def test_the_recomposition_also_takes_a_blocks_cover_as_the_picture_of_record(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import review_cover_recompose
    ctx, clip, row, _ = step6_blocks_clip(tmp_path, monkeypatch)
    choice, found = review_cover._chosen_input(ctx)
    with pytest.raises((review_cover_recompose.RecompositionError, FileNotFoundError)) as caught:    # it goes on to the job lookup, not the image check
        review_cover_recompose._source_result(ctx, choice, {**found, "image_sha256": found["image_sha256"]})
    assert "SELECTED_IMAGE_MISMATCH" not in str(caught.value)


def test_a_clip_stopped_at_not_applied_by_that_defect_is_tried_again_by_the_new_code(tmp_path, monkeypatch):
    """The stopped clips (258250 shape): review-cover-pending.json status failed with the old detail.  A new deployed version re-opens it
    (the existing version rule) and the picture lookup that stopped it now succeeds, so step 9 goes on."""
    ctx, clip, row, _ = step6_blocks_clip(tmp_path, monkeypatch)
    detail = "不能确定复审封面的新鲜构图：selected candidate and cover.png differ"
    pending = {"status": "failed", "detail": detail, "version": "old-deploy", "title_cover_at": "t", "image_sha256": hashlib.sha256(CLIP_PNG).hexdigest(),
               "proposal": ["流浪小狗", "请停止狗塑自己"], "title": "标题", "cpa": [], "prior_changes": {"subtitles": 0, "speakers": 0}}
    (clip / "cover/review-cover-pending.json").write_text(json.dumps(pending), encoding="utf-8")
    import contextlib
    state = SimpleNamespace(data={}, lock=contextlib.nullcontext(), step=lambda name: {"status": "DONE", "at": "t"}, save=lambda: None)
    ctx.state = state
    monkeypatch.setattr(review_cover, "_version", lambda: "old-deploy")
    assert review_cover._pending(ctx)["status"] == "failed"                               # same version: it stays stopped
    monkeypatch.setattr(review_cover, "_version", lambda: "new-deploy")
    reopened = review_cover._pending(ctx)
    assert reopened["status"] == "active" and reopened["detail"] == detail                # a new deploy reopens it
    assert review_cover._chosen_input(ctx)[0]["chosen"] == "screenshot"                   # and the step that stopped it no longer does
