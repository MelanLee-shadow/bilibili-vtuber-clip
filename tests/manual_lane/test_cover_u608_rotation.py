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


def test_review_includes_fresh_pack_compositions_and_freezes_history(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cover_layout_feedback, review_cover

    clip = tmp_path / "clip"
    (clip / "subs").mkdir(parents=True)
    (clip / "cover").mkdir()
    (clip / "subs/final.srt").write_text("原始字幕", encoding="utf-8")
    (clip / "cover/job.json").write_text(json.dumps({"guest_assets": ["one", "two"]}), encoding="utf-8")
    original = next(t for t in TABLE["templates"] if t["template_id"] == "collab-portraits")
    monkeypatch.setattr(cover_layout_feedback, "review_template", lambda _ctx: (TABLE, original, {}))
    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda _ctx, _names: {"history": [], "session_history": []})
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _ctx: (
        {"chosen": "screenshot"},
        {"route": "screenshot", "cover_layout": {"facts": {"people": "panels", "small_game_host": True}}}))
    ctx = SimpleNamespace(clip_dir=clip)
    _, options = cover_layout_feedback.review_order(ctx, ["李豆沙", "嘉宾"])
    assert options[0]["template_id"] == "collab-portraits"
    assert {"collab-stacked", "collab-bodies-top", "collab-bodies-bottom"} <= {x["template_id"] for x in options}
    assert ctx._review_history == ctx._review_session_history == []


def test_review_capacity_uses_individual_faces_not_a_body_or_merged_rectangle(monkeypatch):
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cover_layout_feedback, review_cover

    host, guest, body = [1300, 300, 1600, 650], [300, 400, 500, 650], [100, 250, 800, 1000]
    row = {"spec": {"face": [300, 300, 1600, 650], "keep": [body], "lines": [{"text": "旧字"}]},
           "face_measured": host, "guest_faces_measured": [guest], "verdict": {"keep": [guest]},
           "render": {"template_id": "side-left"}}
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _ctx: ({"chosen": "screenshot"}, row))
    _, template, spec = cover_layout_feedback.review_template(SimpleNamespace())
    assert template["template_id"] == "side-left" and spec["face"] == host
    assert spec["keep"] == [guest] and spec["free_text_zones"] is True
