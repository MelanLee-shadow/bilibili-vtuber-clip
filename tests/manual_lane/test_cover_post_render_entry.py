"""Every drawn cover passes one post-render check, a judge's "X is written as Y" is a glyph doubt the one glyph definition settles, and a
changed cover text chooses its layout again (70-cover; src/autoslice/manual_lane/cover_thumb.py post_render / write_cover,
cover_blocks.py, step6_cover_round.rechoose_layout, review_cover._choose_and_check).

witnesses: W1 clip 426670 (the multi-block candidate was refused three readings out of three for 「“狗”被写成了“拘”」 while the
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
from src.autoslice.manual_lane import cover_thumb, review_cover

SRC = REPO / "src/autoslice/manual_lane"
TEXT = "kmx大声狂吠请停止狗塑自己"
# clip 426670's three readings of the multi-block cover found 「狗」 written as 「拘」 (screenshot-blocks.thumb.result.json); since 12-12 the
# reader copies the words blind (cover_readback.compare) and a reading carries the pairs it copied as others
READINGS = [["kmx大声狂吠", "请停止拘塑自己"]] * 3


def reading(copied, ok=False, doubts=(("狗", "拘"),), unread=()):
    return {"answer": "", "verdict": {"face_recognizable": {"pass": True, "reason": "脸清楚"},
                                      "punch_legible": {"pass": ok, "reason": f"不看封面字逐字抄出「{' / '.join(copied)}」",
                                                        "doubts": [list(d) for d in doubts], "unread": list(unread)}}}


def doubted():
    return {"result": {"readings": [reading(r) for r in READINGS]}}


# ----- reading the readers' copies -------------------------------------------------------------------------------------------
def test_every_failing_reading_names_the_pair_it_copied_as_another():
    assert cover_thumb.reading_doubts([reading(r) for r in READINGS], ["kmx大声狂吠", "请停止狗塑自己"]) == [["狗", "拘"]]


def test_a_failing_reading_for_another_cause_leaves_the_fail_alone():
    other = reading(["kmx大声狂吠", "请停止□塑自己"], doubts=(), unread=("狗",))   # a character not read: the picture is at fault
    mixed = [reading(READINGS[0]), other]
    assert cover_thumb.reading_doubts(mixed, [TEXT]) == []
    assert cover_thumb.reading_doubts([other] * 3, [TEXT]) == []
    both = reading(READINGS[0], unread=("塑",))                                   # a doubt and an unread character: the FAIL stands
    assert cover_thumb.reading_doubts([both] * 3, [TEXT]) == []
    assert cover_thumb.reading_doubts([reading(["读得清"], ok=True, doubts=())], [TEXT]) == []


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
        verdict = cover_thumb.read_thumb(doubted()["result"]["readings"][0], 0, width)
        verdict["doubts"] = cover_thumb.reading_doubts(seen.get("readings") or doubted()["result"]["readings"], lines)
        return verdict, []
    monkeypatch.setattr(cover_thumb, "check_thumb", check_thumb)
    return image, seen


def run(entry, measure, **more):
    image, _ = entry
    return cover_thumb.post_render(FakeCtx(image.parent), "screenshot-blocks", image=image, lines=["kmx大声狂吠", "请停止狗塑自己"],
                                   identity="李豆沙", width=180, measure=measure, **more)[0]


def test_a_latin_letter_measured_distinct_is_not_a_veto_the_candidate_stays(entry):
    # only a Latin letter or a digit can be measured DISTINCT: a Chinese character a reader copied as another is switched (12-12)
    verdict = run(entry, lambda pairs: [{"status": "DISTINCT", "shown": "k", "read_as": "x", "gap": 14, "side": 9}])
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
    seen["readings"] = [reading(["kmx大声狂吠", "请停止□塑自己"], doubts=(), unread=("狗",))] * 3   # a FAIL with no doubt: the measure is not asked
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

    def thumb(cid, _lines, punch_line=None):
        read.append(cid)
        if cid.endswith("-glyph"):
            return {"status": "PASS", "image_sha256": "b" * 64}
        return {"status": "FAIL", "reason": "“狗”抄成了“拘”", "image_sha256": "a" * 64,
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
                          ask=blocks_prod.fake_ask([blocks_prod.GOOD], []), thumb=lambda cid, _lines, punch_line=None: {"status": "FAIL", "reason": "笑点字读不清"}, **blocks_prod.KW)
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


# ----- the mechanical locks: no layout path writes a cover without the entry, no re-render path skips the layout choice ------------
def functions_of(path):
    src = path.read_text(encoding="utf-8")
    return src, [n for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def calls_in(src, fn, name):
    return [n for n in ast.walk(fn) if isinstance(n, ast.Call) and (ast.get_source_segment(src, n.func) or "").split(".")[-1] == name]


# the functions that put a file at cover/cover.png.  record_cover and review_cover._apply draw/choose a layout and go through write_cover;
# the others copy a finished picture (an imported cover, the package copy, the review's backup of the old one): they draw nothing.
COPIERS = {"cover_import.py": {"adopt"}, "stage_package.py": {"step8_package"}, "review_cover.py": {"_pending"}}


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
    for name, fn_name in (("step6_cover_round.py", "place_cover"),):
        src, fns = functions_of(SRC / name)
        fn = next(f for f in fns if f.name == fn_name)
        assert calls_in(src, fn, "write_cover"), f"{name}:{fn_name} writes the cover without cover_thumb.write_cover"
        assert not [c for c in calls_in(src, fn, "write_bytes") if "cover/cover.png" in (ast.get_source_segment(src, c) or "")]


def test_only_step_6_draws_a_cover_for_words():
    """Only step 6 writes the pair and draws its cover (60-title 13): the review sends the pair back (review_pair_objection),
    so no module but step 6's cover round reaches a renderer for words."""
    holders = set()
    for path in sorted((REPO / "src/autoslice").rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        if "review_cover_render.py" in src or "review_cover_recompose" in src or "rechoose_layout(" in src or "host._render(" in src:
            holders.add(str(path.relative_to(REPO / "src/autoslice")))
    assert holders <= {"manual_lane/step6_cover_round.py"}, holders
    assert not (SRC / "review_cover_layout.py").exists() and not (SRC / "review_cover_recompose.py").exists()


def test_retitle_revise_the_same_bv_repair_and_the_cover_text_settling_do_not_draw_a_cover():
    """Not members of B: they change the title or settle words BEFORE step 6 draws (which chooses its layout), or carry a picture."""
    for name in ("published_retitle.py", "revise_run.py", "cover_text_repair.py", "cover_redo.py", "review_pair_objection.py",
                 "review_cover.py"):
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


# ----- step 9 reviews the picture step 6 wrote (addendum 258250, 1060170, the first run of 426670 stopped at NOT_APPLIED) ----------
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
