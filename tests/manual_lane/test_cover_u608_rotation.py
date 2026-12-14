"""U608: plan a composition before its text, ranking recent layouts behind alternatives."""

from pathlib import Path

from src.autoslice import cover_layout_rotation as rotation


TABLE = rotation.load_table(Path(__file__).resolve().parents[2] / "assets/lidousha/cover_layout_templates.json")


def _table(*ids):
    return {**TABLE, "templates": [item for item in TABLE["templates"] if item["template_id"] in ids]}


def _facts(lines, **extra):
    return {"people": "solo", "lines": lines, "column_rows": False, "route": "screenshot",
            "fans_emote": False, "watching": False, **extra}


def test_recent_layout_after_side_refusal_is_still_available():
    table = _table("side-left", "top-two")

    def attempt(template):
        if template["template_id"] == "side-left":
            raise rotation.TemplateRefused("RENDER_REFUSED: 最多 58px（下限 120px）")
        return {"punch": 200}

    _, selection = rotation.select(table, _facts(["小李当小不可以吗"]), attempt=attempt, history=["top-two"])
    assert selection["template_id"] == "top-two" and selection["rotation_tier"] == 2


def test_planning_does_not_exclude_diagonal_or_column_for_unwritten_text():
    facts = _facts(["情境", "超过七个字的笑点啊"], before_cover_text=True)
    fresh, _, _ = rotation.order(_table("column-left", "diagonal"), facts)
    assert {item["template_id"] for item in fresh} == {"column-left", "diagonal"}


def test_fitting_text_keeps_the_existing_fresh_rotation_choice():
    table = _table("side-left", "diagonal", "top-two")
    facts = _facts(["情境", "笑点"])
    _, old_choice = rotation.select(table, facts, attempt=lambda _template: {"punch": 180}, history=["top-two"])
    fresh, _, _ = rotation.order(table, {**facts, "before_cover_text": True}, history=["top-two"])
    assert fresh[0]["template_id"] == old_choice["template_id"]


def test_small_face_is_advice_but_covering_it_or_illegible_text_still_fails():
    from fakes import cover_verdict
    from src.autoslice.title_cover_scoring import score_candidate

    verdict = cover_verdict(face=(1300, 300, 1400, 400))
    row = {"route": "screenshot", "verdict": verdict, "punch_font_size": 180,
           "render": {"measured_lines": [{"x": 300, "y": 30, "w": 600, "h": 120}]}}
    def score(candidate):
        return score_candidate(candidate, participants=["李豆沙", "雾深Girimi"], recent={}, host="李豆沙")
    result = score(row)
    assert result["status"] == "ELIGIBLE" and "MAIN_FACE_BELOW_25_PERCENT" in result["advice"]
    overlap = {**row, "render": {"measured_lines": [{"x": 1300, "y": 300, "w": 100, "h": 100}]}}
    assert "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY" in score(overlap)["vetoes"]
    assert "PUNCH_BELOW_120" in score({**row, "punch_font_size": 119})["vetoes"]


def test_frame_window_keeps_small_complete_face_instead_of_rejecting_its_size():
    template = next(row for row in TABLE["templates"] if row["template_id"] == "side-left")
    made, why = rotation.window([900, 400, 1000, 500], 0, [], template["framing"])
    assert why is None and made["face_px"] < 270 and made["limited_by"] == "FACE_BELOW_PREFERRED"
