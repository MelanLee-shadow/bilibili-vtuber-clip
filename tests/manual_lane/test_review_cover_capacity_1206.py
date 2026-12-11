"""A composition whose text area on the selected picture is empty, inverted or too small holds no punch line on that
picture: the review changes composition at once.  It never calls the capacity-0 box "too long" and never asks the
writer to shrink text into it (witness: semantictalk_1533470_1748520_12021200_m, review 12-06, side-left "上限 0").

Capacities come from the real title-cover renderer (as test_review_cover_reaches_package does), so the zones are the
renderer's own, inverted ones included."""
import json
from types import SimpleNamespace

import pytest
from test_review_cover_reaches_package import (COVER_TEXT_FIXES, NEW_LINES, SHORT_LINES, SHORTEST_LINES, _answer,
                                               _run, _small_title)

from src.autoslice import cover_layout_rotation
from src.autoslice.manual_lane import cover_layout_feedback as feedback
from src.autoslice.manual_lane import review_cover, step6_cover

# The witness picture: 1920x1080 frame, host face measured at the bottom centre of the crop (evidence spec.json).
WITNESS = [606, 694, 1214, 1079]
# Faces of other existing cover fixtures (test_cover_rotation_fallback_1203, test_cover_u608_rotation): none was used to
# design the repair, and each makes a different template's text area empty or inverted.
UNSEEN = {"centre": [600, 500, 1300, 1000], "wide": [300, 300, 1600, 650], "far-left": [100, 200, 700, 1000]}
FACES = {"witness": WITNESS, **UNSEEN}
EXPECTED_UNUSABLE = {  # template ids whose text area holds no 3-character punch line on that face
    "witness": {"side-left", "column-left", "side-right", "column-right", "diagonal", "bottom"},
    "centre": {"side-left", "column-left", "side-right", "column-right", "diagonal", "bottom"},
    "wide": {"side-left", "column-left", "side-right", "column-right"},
    "far-left": {"side-left", "column-left", "diagonal", "bottom"},
}
BASIC = ("side-left", "column-left", "side-right", "column-right", "top-two", "diagonal", "bottom")


def _spec(face):
    return {"face": face, "keep": [], "free_text_zones": True, "layout": "top"}


@pytest.fixture
def table():
    return cover_layout_rotation.load_table(step6_cover.cover_layout_table())


@pytest.mark.parametrize("name", FACES)
def test_capacity_that_holds_no_punch_line_is_unusable_for_every_kind_of_empty_zone(table, name):
    spec = _spec(FACES[name])
    unusable = set()
    for template in table["templates"]:
        if template["template_id"] not in BASIC:
            continue
        cap = feedback.capacity(template, table, spec)
        if why := feedback.unusable(cap):
            unusable.add(template["template_id"])
            assert template["template_id"] in why and "放不下笑点" in why
        else:
            assert cap["punch_max"] >= 3 and cap["zone_limits"]["rows"] >= 1
    assert unusable == EXPECTED_UNUSABLE[name]


def test_the_renderer_really_hands_back_inverted_zones_and_they_read_as_unusable(table):
    """Evidence for the capacity side: bottom [x0,x1,y0,y1] = [308,1612,1089,1032] has y0 > y1; a wide face gives
    side-left x0 > x1.  The capacity already reads both as nothing; the review has to act on it."""
    bottom = next(t for t in table["templates"] if t["template_id"] == "bottom")
    cap = feedback.capacity(bottom, table, _spec(WITNESS))
    assert cap["zones"] == [[308, 1612, 1089, 1032]] and cap["zones"][0][2] > cap["zones"][0][3]
    assert feedback.unusable(cap)
    side = next(t for t in table["templates"] if t["template_id"] == "side-left")
    cap = feedback.capacity(side, table, _spec(UNSEEN["wide"]))
    assert cap["zones"][0][0] > cap["zones"][0][1] and feedback.unusable(cap)


def test_capacity_measured_without_a_face_is_not_judged(table):
    """Before the frame is measured (step 6's writer) the table's nominal limits apply; unknown is not zero."""
    side = next(t for t in table["templates"] if t["template_id"] == "side-left")
    assert feedback.unusable(feedback.capacity(side, table)) == ""


def _review_ctx(tmp_path, monkeypatch, face, *, history, target=None):
    clip = tmp_path / "clip"
    (clip / "subs").mkdir(parents=True)
    (clip / "cover").mkdir()
    (clip / "subs/final.srt").write_text("字幕", encoding="utf-8")
    (clip / "cover/job.json").write_text("{}", encoding="utf-8")
    row = {"route": "screenshot", "spec": _spec(face), "render": {"template_id": "top-two", "style_id": "s"}}
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _ctx: ({"chosen": "screenshot"}, row))
    monkeypatch.setattr(feedback, "prepare", lambda *_: {"history": history, "session_history": history[-1:]})
    ctx = SimpleNamespace(clip_dir=clip, state=SimpleNamespace(data={}))
    ctx._review_layout_target = target
    return ctx


@pytest.mark.parametrize("name", FACES)
def test_review_order_offers_only_compositions_that_hold_a_punch_line_on_this_picture(tmp_path, monkeypatch, name):
    ctx = _review_ctx(tmp_path, monkeypatch, FACES[name], history=["top-two"] * 6)
    _, options = feedback.review_order(ctx, ["李豆沙"])
    offered = {item["template_id"] for item in options}
    assert offered and not offered & EXPECTED_UNUSABLE[name]
    assert set(ctx._review_layout_unfit) >= EXPECTED_UNUSABLE[name]
    assert "top-two" in offered           # step 6's own composition stays reachable, after the fresh ones that fit


def test_review_order_with_no_usable_composition_says_so_instead_of_offering_empty_boxes(tmp_path, monkeypatch):
    ctx = _review_ctx(tmp_path, monkeypatch, [200, 40, 1700, 1070], history=["top-two"] * 6)   # a face filling the frame
    _, options = feedback.review_order(ctx, ["李豆沙"])
    assert options == [] and {"top-two", "side-left", "bottom"} <= set(ctx._review_layout_unfit)


@pytest.mark.parametrize("name", FACES)
def test_render_on_an_unusable_composition_is_not_a_too_long_verdict(tmp_path, monkeypatch, name):
    template = sorted(EXPECTED_UNUSABLE[name])[0]
    ctx = _review_ctx(tmp_path, monkeypatch, FACES[name], history=[], target=template)
    with pytest.raises(review_cover.CoverLayoutInapplicable) as refused:
        review_cover._render(ctx, NEW_LINES, title="标题", cpa_calls=[])
    assert not isinstance(refused.value, review_cover.CoverTitleTooSmall) and template in str(refused.value)


def test_control_a_composition_with_room_still_refuses_text_that_is_really_too_long(tmp_path, monkeypatch):
    ctx = _review_ctx(tmp_path, monkeypatch, WITNESS, history=[], target="top-two")
    with pytest.raises(review_cover.CoverTitleTooSmall, match="第 2 行 12 字 > 上限 9"):
        review_cover._render(ctx, ["被劝少说点话", "你让我现在说一下嘛真的呀"], title="标题", cpa_calls=[])


def test_mend_refuses_to_ask_a_writer_to_fit_text_into_a_box_holding_nothing(table):
    side = next(t for t in table["templates"] if t["template_id"] == "side-left")
    with pytest.raises(ValueError, match="放不下笑点"):
        feedback.mend(SimpleNamespace(), "x", title="t", base=NEW_LINES, context="", reasons=[], template=side,
                      table=table, cpa_calls=[], spec=_spec(WITNESS))


def _step_six_top_two_is_recent(monkeypatch, face):
    """The witness conditions: step 6 fell to the recent top-two; at review the history has it as recent again."""
    monkeypatch.setattr(review_cover, "_review_spec", lambda row: {**row["spec"], **_spec(face)})
    step_six_prepare = feedback.prepare

    def prepare(ctx, names):
        intent = step_six_prepare(ctx, names)
        if ctx.state.step("title_cover").get("status") == "DONE":
            intent.update(history=["top-two"] * 6, session_history=["top-two"])
        return intent

    monkeypatch.setattr(feedback, "prepare", prepare)


def _chosen_template(ctx):
    return json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text())["review_render"]["render"]["template_id"]


@pytest.mark.parametrize("name", FACES)
def test_review_keeps_step_six_composition_when_the_new_words_fit_it(tmp_path, monkeypatch, name):
    """(a) The words fit top-two: it is kept, no writer call, no change of composition, though fresh compositions
    with room exist on some of these pictures (wide, far-left) and a recent one is otherwise ranked behind them."""
    _step_six_top_two_is_recent(monkeypatch, FACES[name])
    jobs = []
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}), rewrites=[],
                               render_failure=lambda job: jobs.append(job))
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert cpa.rewrite_prompts == []
    assert len(jobs) == 1 and "target_layout" not in jobs[0]          # rendered once, on the picture's own layout
    assert _chosen_template(ctx) == "top-two"
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "改试" not in process.split("## 步骤 9")[1] and "COVER_TITLE_TOO_SMALL" not in process
    if name in ("witness", "centre"):                  # the fresh compositions with an empty text area are noted
        assert "这一帧上文字区放不下笑点的构图不试、不花改写" in process
    review_prompt = next(prompt for call_id, prompt in cpa._rows if call_id == "review")
    assert "复审封面预定构图：构图 top-two" in review_prompt and "最多 0 字" not in review_prompt


@pytest.mark.parametrize("name", ["wide", "far-left"])
def test_review_shortens_the_words_first_and_changes_composition_only_when_that_fails(tmp_path, monkeypatch, name):
    """(b) top-two refuses the words (renderer font floor): both rewrites are spent on top-two, and only then another
    composition is tried, with the reason (the composition, the actual line lengths) in PROCESS."""
    _step_six_top_two_is_recent(monkeypatch, FACES[name])
    jobs = []

    def top_two_refuses(job):
        jobs.append(job)
        return _small_title(job) if "target_layout" not in job else None

    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=top_two_refuses)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert all("构图 top-two" in prompt for prompt in cpa.rewrite_prompts)
    assert [job["lines"] for job in jobs[:3]] == [NEW_LINES, SHORT_LINES, SHORTEST_LINES]
    assert all("target_layout" not in job for job in jobs[:3]) and jobs[3]["target_layout"] != "top"
    assert _chosen_template(ctx) != "top-two"
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert f"top-two 上改短字仍放不下（实际各行字数 {[len(x) for x in SHORTEST_LINES]}" in process


@pytest.mark.parametrize("name", FACES)
def test_review_order_puts_step_six_composition_first_even_when_it_is_recent(tmp_path, monkeypatch, name):
    """(c) The witness (top-two chosen at step 6 as a recent composition) and the other pictures."""
    ctx = _review_ctx(tmp_path, monkeypatch, FACES[name], history=["top-two"] * 6)
    _, options = feedback.review_order(ctx, ["李豆沙"])
    assert options[0]["template_id"] == "top-two"


def test_step_six_composition_unusable_on_this_picture_is_dropped_not_forced_first(tmp_path, monkeypatch):
    ctx = _review_ctx(tmp_path, monkeypatch, WITNESS, history=[])
    row = {"route": "screenshot", "spec": _spec(WITNESS), "render": {"template_id": "side-left", "style_id": "s"}}
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _ctx: ({"chosen": "screenshot"}, row))
    _, options = feedback.review_order(ctx, ["李豆沙"])
    assert "side-left" not in {o["template_id"] for o in options} and options[0]["template_id"] == "top-two"
    assert "side-left" in ctx._review_layout_unfit


def test_a_composition_the_review_itself_rejected_is_not_forced_first(tmp_path, monkeypatch):
    ctx = _review_ctx(tmp_path, monkeypatch, WITNESS, history=["top-two"] * 6)
    ctx.state.data["cover_retry"] = {"rejected": ["top-two"]}
    _, options = feedback.review_order(ctx, ["李豆沙"])
    assert "top-two" not in {o["template_id"] for o in options}


def test_review_on_a_picture_where_no_composition_holds_a_punch_line_goes_back_to_step_six_without_a_writer(tmp_path, monkeypatch):
    face = [200, 40, 1700, 1070]                       # the face fills the frame: every text area is empty
    monkeypatch.setattr(review_cover, "_review_spec", lambda row: {**row["spec"], **_spec(face)})
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}), rewrites=[])
    assert cpa.rewrite_prompts == []
    assert "title_cover" in report.rewinds, (report.stopped_at, report.reason, report.rewinds)
    assert "放不下笑点" in ctx.state.data["cover_retry"]["detail"]
