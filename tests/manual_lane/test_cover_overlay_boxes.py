"""Picture overlays on the live frame are UI the cover window keeps out (U608 行政 2010-06-07, 192270: the frame's comic
panel 「叫我吗」 in the lower right and the hot-pot sticker in the upper left were never boxed, so the window computed
around the boxed UI took them in).  The box reading asked only for text UI; it now asks for the stream's picture
overlays too, and the judge's clean_layers names them as a defect."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _pick():
    spec = importlib.util.spec_from_file_location("overlay_pick_frame", ROOT / "assets/manual_lane/remote/pick_frame.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_frame_ui_reading_asks_for_picture_overlays_and_a_new_question_is_a_new_reading():
    pick = _pick()
    ui = pick.BOX_QUESTION.split("person：")[0]
    for kind in ("表情包", "漫画格", "贴纸", "装饰图", "图片小窗"):
        assert kind in ui, kind
    assert "有没有字都算" in ui and "整张图" in ui
    assert pick.LEGACY_BOX_QUESTION in pick.READING_KEY  # existing frame caches remain usable without new calls
    assert pick.BOX_QUESTION.startswith(pick.LEGACY_BOX_QUESTION) and "guest_faces" in pick.BOX_QUESTION


def test_the_cover_judge_counts_a_leftover_overlay_as_unclean():
    judge = (ROOT / "assets/manual_lane/prompts/cover_judge.md").read_text(encoding="utf-8")
    line = next(x for x in judge.splitlines() if x.startswith("- clean_layers"))
    assert "叠加的图片小窗或贴图" in line and "漫画格" in line and "判 false" in line
