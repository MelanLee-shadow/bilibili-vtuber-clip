"""Small host faces prompt local recrops, then the composition tiers."""

from types import SimpleNamespace

import pytest
import test_cover_u608_order as fixtures

from src.autoslice.manual_lane import cover_layout_feedback as feedback
from src.autoslice.manual_lane.cover_redo import RetryBudget
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult


def _small_face_run(monkeypatch, heights, template="side-right", route="screenshot"):
    monkeypatch.syspath_prepend(str(fixtures.REMOTE_TOOLS))
    compose = fixtures._module("small_face_compose", fixtures.REMOTE_TOOLS / "cover_compose.py")
    run = SimpleNamespace(pack=[], guest_boxes=[], job={"layout_target": template},
                          lines=[{"text": "情境"}, {"text": "笑点"}], column=SimpleNamespace(rows=[], template=None),
                          table=fixtures.load_table(fixtures.cover_layout_table()), rules=fixtures.rules("cover"),
                          renderer=SimpleNamespace(MIN_PUNCH=120), failed=[], layouts={}, specs=[], rows=[])
    tries, judged = [], []

    def make():
        framing = run.column.template["framing"]
        tries.append((framing["face_frac"], bool(run.job.get("_recrop_cache_only"))))
        px = heights(framing["face_frac"])
        spec = {"face": [800, 100, 1200, 500], "main_face": [800, 100, 900, 100 + px]}
        run.specs.append((spec,))

    def judge(row, spec):
        judged.append(spec["main_face"][3] - spec["main_face"][1])
        assert spec is run.current_spec  # candidate row and the currently written image agree
        return row

    def draw(spec):
        run.current_spec = spec
        return {"status": "RENDERED", "punch_font_size": 180, "spec": spec}

    run.draw, run.judge_row = draw, judge
    compose.compose(run, route, make)
    return run, tries, judged


def test_small_host_face_recrops_before_the_only_judge(monkeypatch):
    run, tries, judged = _small_face_run(monkeypatch, {0.36: 65, 0.47: 290, 0.58: 330}.__getitem__)
    assert tries == [(0.36, False), (0.47, True)] and judged == [290]
    attempts = run.layouts["screenshot"]["recrop_attempts"]
    assert [a["face_px"] for a in attempts] == [65, 290]
    assert "face_below_floor: 65px" in attempts[0]["result"] and attempts[1]["result"] == "通过"


@pytest.mark.parametrize("template", ["top-two", "bottom", "diagonal"])
def test_non_side_template_has_an_enlarging_recrop(monkeypatch, template):
    run, tries, judged = _small_face_run(monkeypatch, lambda frac: 300 if frac == 0.47 else 65, template)
    assert tries[-1] == (0.47, True) and judged == [300]
    assert run.layouts["screenshot"]["recropped"]


def test_small_recrops_preserve_the_largest_render_and_record_every_outcome(monkeypatch):
    run, tries, judged = _small_face_run(monkeypatch, {0.36: 160, 0.47: 79, 0.58: 65}.__getitem__, route="cutout")
    assert tries == [(0.36, False), (0.47, True), (0.58, True), (0.36, True)]
    assert judged == [160] and not run.failed and not run.layouts["cutout"]["recropped"]
    attempts = run.layouts["cutout"]["recrop_attempts"]
    assert [a["face_px"] for a in attempts] == [160, 79, 65, 160]
    assert "保留" in attempts[-1]["result"]


def test_large_host_face_keeps_the_first_render(monkeypatch):
    run, tries, judged = _small_face_run(monkeypatch, lambda _: 270)
    assert tries == [(0.36, False)] and judged == [270]
    assert "recrop_attempts" not in run.layouts["screenshot"]


def test_actual_layout_mismatch_moves_to_the_next_template_without_a_rewrite(monkeypatch):
    compose, run, tries = fixtures._compose_run(monkeypatch, {})
    run.draw = lambda spec: {"status": "RENDER_FAILED", "spec": spec,
                             "failure": "RENDER_REFUSED: COVER_LAYOUT_MISMATCH: requested=right actual=top"}
    compose.compose(run, "screenshot", run.make)
    assert tries == [0.36]
    assert run.failed[0]["failure"].startswith("LAYOUT_INAPPLICABLE:")
    assert "COVER_LAYOUT_MISMATCH" in run.failed[0]["failure"]


def test_missing_renderer_receipt_stops_before_any_paid_generation(monkeypatch):
    compose, run, tries = fixtures._compose_run(monkeypatch, {})
    run.draw = lambda spec: {"status": "RENDER_FAILED", "spec": spec,
                             "failure": "COVER_RENDERER_OUTDATED: actual_layout missing"}
    compose.compose(run, "screenshot", run.make)
    assert tries == [0.36] and run.failed[0]["failure"].startswith("COVER_RENDERER_OUTDATED")
    cover = SimpleNamespace(process=[], calls=[], runs=[])
    assert feedback.free_failure(cover, run.failed).reason == "COVER_RENDERER_OUTDATED"


def _small(px):
    return CoverRenderResult(False, reason="COVER_LAYOUT_INAPPLICABLE", note=f"face_below_floor: {px}px < 270px")


@pytest.mark.parametrize("ai_face", [300, 240, 100])
def test_free_tiers_then_ai_then_the_largest_face(tmp_path, ai_face):
    ctx, cpa = fixtures._ctx(tmp_path, [], "side-right", "bottom", "top-two")
    ids = ["side-right", "bottom", "top-two"]
    intent = ctx._cover_layout_intent
    intent.update(fresh_count=2, tiers=dict(zip(ids, [1, 1, 2])))
    seen, process = [], []

    def render(_lines):
        tid = feedback.current(intent)["template_id"]
        paid, soft = (bool(intent.get(k)) for k in ("allow_paid_after_refusal", "accept_small_face"))
        seen.append((tid, paid, soft))
        if soft:
            assert bool(intent.get("soft_paid")) is paid
            return CoverRenderResult(True)
        if paid:
            return CoverRenderResult(True) if ai_face >= 270 else _small(ai_face - (tid == "side-right"))
        return _small({"top-two": 190, "bottom": 70}[tid])

    result, lines = feedback.settle(ctx, _small(65), ["情境", "笑点"], render, [], process, RetryBudget(0), title="标题")
    expected = [("bottom", False, False), ("top-two", False, False), ("side-right", True, False)]
    if ai_face < 270:
        expected.extend([("bottom", True, False), ("bottom", True, True) if ai_face == 240 else ("top-two", False, True)])
    assert result.ok and seen == expected and lines == ["情境", "笑点"]
    assert cpa.calls == []
    assert any("第二档" in line and "190px" in line for line in process)
    assert any("第三档" in line for line in process)
    if ai_face < 270:
        assert any("脸最大" in line and f"{max(ai_face, 190)}px" in line for line in process)


def test_third_tier_does_not_hide_an_actual_provider_failure(tmp_path):
    ctx, _ = fixtures._ctx(tmp_path, [], "side-right")
    unavailable = CoverRenderResult(False, reason="CPA_CALL_FAILED", note="provider unavailable")
    process = []

    def render(_lines):
        if ctx._cover_layout_intent.get("accept_small_face"):
            return CoverRenderResult(True)
        assert ctx._cover_layout_intent.get("allow_paid_after_refusal")
        return unavailable

    result, _ = feedback.settle(ctx, _small(65), ["情境", "笑点"], render, [], process, RetryBudget(0), title="标题")
    assert result.ok
    assert any("第二档为空" in line for line in process)
    assert any("provider unavailable" in line for line in process)
    assert any("软候选" in line for line in process)


def test_provider_failure_is_returned_when_there_is_no_eligible_soft_candidate(tmp_path):
    ctx, _ = fixtures._ctx(tmp_path, [], "side-right")
    unavailable = CoverRenderResult(False, reason="CPA_CALL_FAILED", note="provider unavailable")
    failure = CoverRenderResult(False, reason="COVER_LAYOUT_INAPPLICABLE", note="no candidate")
    result, _ = feedback.settle(ctx, failure, ["情境", "笑点"], lambda _lines: unavailable, [], [], RetryBudget(0), title="标题")
    assert result is unavailable


def test_small_face_soft_choice_still_checks_text_readability():
    from test_cover_u608_round2 import _Cover, _row
    from src.autoslice.manual_lane.step6_cover_round import LayoutRetry, pick_free

    def check(legible):
        cv = _Cover([_row("screenshot", 15, 180), _row("emote", 9, 120)], {"accept_small_face": True})
        def thumb(cid, _lines, _identity):
            cv.thumbs[cid] = {"status": "PASS" if legible[cid] else "FAIL",
                              "face_recognizable": False, "punch_legible": legible[cid]}
            return cv.thumbs[cid]
        cv.thumb = thumb
        return cv

    readable = check({"screenshot": True, "emote": True})
    assert pick_free(readable, ["字"], "id").chosen == "screenshot"  # the small face itself does not stop it
    assert list(readable.thumbs) == ["screenshot"]
    alternate = check({"screenshot": False, "emote": True})
    assert pick_free(alternate, ["字"], "id").chosen == "emote"
    unreadable = check({"screenshot": False, "emote": False})
    with pytest.raises(LayoutRetry) as caught:
        pick_free(unreadable, ["字"], "id")
    assert caught.value.result.reason == "COVER_TEXT_UNREADABLE"
