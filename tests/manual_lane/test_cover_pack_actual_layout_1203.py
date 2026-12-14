"""Rotation uses the rendered people arrangement and also compares adjacent text positions."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from src.autoslice import cover_layout_rotation as rotation
from src.autoslice.manual_lane import cover_layout_feedback, cover_pick

ROOT = Path(__file__).resolve().parents[2]
TABLE = rotation.load_table(ROOT / "assets/lidousha/cover_layout_templates.json")
PANELS = {"people": "panels", "lines": ["他们说什么", "都听到了"], "route": "screenshot", "small_game_host": True}


@pytest.mark.parametrize(("history", "session", "reason", "remaining"), [
    (["panels-top"], [], "adjacent_channel_layout", {"bottom", "diagonal"}),
    (["bottom"], ["panels-top"], "adjacent_session_layout", {"diagonal"}),
])
def test_different_people_arrangement_with_adjacent_text_is_ranked_later(history, session, reason, remaining):
    fresh, recent, skipped = rotation.order(TABLE, PANELS, history, session)
    fresh_ids = {t["template_id"] for t in fresh}
    assert "panels-diagonal" in fresh_ids
    assert {t["text"] for t in fresh} == remaining
    assert {t["template_id"]: t["reason"] for t in skipped}["collab-bodies-top"] == reason
    covers = [{"recording_date": "current" if tid in session else "other", "template_id": tid}
              for tid in dict.fromkeys([*session, *history])]
    later = cover_layout_feedback.cross_stream_recent(TABLE, covers, "current", recent, fresh_ids)
    assert "collab-bodies-top" in {item["template_id"] for item in later}


@pytest.mark.parametrize(("composition", "text", "wanted_id", "family"), [
    ("split_panels", "top", "panels-top", "split-top-lines"),
    ("collab_bodies", "bottom", "collab-bodies-bottom", "bodies-bottom-lines"),
    ("collab_stacked", "top", "collab-stacked", "stacked-top-lines"),
    ("collab_portraits", "top", "collab-portraits", "portraits-top-lines"),
    ("picture", "top", "top-two", "top-lines"),
])
def test_history_keeps_the_actual_rendered_layout(composition, text, wanted_id, family):
    spec = importlib.util.spec_from_file_location("pack_actual_cover_compose", ROOT / "assets/manual_lane/remote/cover_compose.py")
    compose = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compose)
    geometry = {"text": text, "rows": "lines"}
    selection = {"template_id": "side-left", "text": "left", "rows": "lines"}
    row = {"render": {"composition": composition, "style_selection": {"actual_layout": geometry}}}
    compose.record_actual_layout(selection, row)
    assert selection["template_id"] == "side-left"
    assert selection["family"] == family
    assert row["render"]["actual_layout"] == selection["actual_layout"]
    assert rotation.text_layout_key(selection["actual_layout"]) == f"{text}-lines"
    assert cover_pick.actual_template({"cover_layout": selection}) == wanted_id
    assert next(t["family"] for t in TABLE["templates"] if t["template_id"] == wanted_id) == family


def test_four_actual_families_keep_a_same_stream_moving_without_a_usable_diagonal():
    facts = {**PANELS, "lines": ["他们说什么", "这句话超过了七个字"], "small_game_host": False}
    history = []
    by_id = {t["template_id"]: t for t in TABLE["templates"]}
    for _ in range(8):
        _, selection = rotation.select(TABLE, facts, attempt=lambda _: {"punch": 200},
                                       history=history, session_history=history)
        picked = selection["template_id"]
        if history:
            assert by_id[picked]["text"] != by_id[history[-1]]["text"]
        assert picked not in history[-3:]
        history.append(picked)
    assert set(history) == {"panels-top", "panels-bottom", "collab-bodies-top", "collab-bodies-bottom"}
