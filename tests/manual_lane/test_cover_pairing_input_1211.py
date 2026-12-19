"""The prompts that write, mend or lay out the cover words carry the pairing the reading chose (the title prompt already does).

The skill's cover rules (section 五) and the cover prompts state rules that differ by pair type (互相解释 / 各自成立); without the
pairing in the prompt the writer cannot tell which applies.  Every one of those prompts shows the same line
(title_understanding.pairing_prompt_line, the line title_mainline.md uses), read from what the title chain recorded for the clip
(title/candidates.json `understanding.merged`); a clip with no recorded pairing shows the judge template's 「（未标明）」.  Fakes only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx, srt

from src.autoslice.manual_lane import cover_blocks, cover_layout_feedback, review_cover, step6_title, title_authority, title_understanding
from src.autoslice.manual_lane.cover_text_repair import accepted_cover_text

REPO = Path(__file__).resolve().parents[2]
TITLE = "【李豆沙】演绿茶约萱师傅？"
PASS = {"overall": "PASS", "fail_reasons": []}
MUTUAL, SELF = title_understanding.MUTUAL, title_understanding.SELF_STANDING
CASES = [(MUTUAL, [3, 4], [5]), (SELF, [1], [2, 6]), (None, None, None)]     # (pairing, topic cues, answer cues); None: nothing recorded


class _Stop(Exception):
    pass


def _ctx(tmp_path, pairing, topic, answer, *, absent_file=False):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    if pairing is not None:
        merged = {"pairing": pairing, "topic_cues": topic, "answer_cues": answer}
        (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "title/candidates.json").write_text(json.dumps({"understanding": {"merged": merged}}), encoding="utf-8")
    elif not absent_file:      # an older record: the title chain wrote candidates.json before the reading chose a pairing
        (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "title/candidates.json").write_text(json.dumps({"understanding": {"merged": {"main_line": "x"}}}), encoding="utf-8")
    return ctx


def _expected(pairing, topic, answer):
    rules = title_understanding.pair_rules_text()      # the one pair-rule text follows the pairing line everywhere
    if pairing is None:
        return f"题封配合（读片定的，标题和封面字是一对，两边各自完整自足）：{title_authority.UNMARKED_PAIRING}。" + rules
    return (f"题封配合（读片定的，标题和封面字是一对，两边各自完整自足）：{pairing}；情境/实例锚点在字幕第 "
            f"{'、'.join(map(str, topic))} 句，反差/笑点落点在第 {'、'.join(map(str, answer))} 句。" + rules)


def _capture_ask_json(monkeypatch, seen):
    def ask(ctx, call_id, prompt, **kw):
        seen.append(prompt)
        raise _Stop
    monkeypatch.setattr("src.autoslice.manual_lane.cover_text_repair.ask_json", ask)


@pytest.mark.parametrize(("pairing", "topic", "answer"), CASES)
def test_the_layout_mend_prompt_carries_the_pairing(tmp_path, monkeypatch, pairing, topic, answer):
    seen = []
    monkeypatch.setattr(review_cover, "_ask_mend", lambda ctx, call_id, prompt, *a, **kw: (seen.append(prompt), (None, ["x"], False))[1])
    monkeypatch.setattr(cover_layout_feedback, "_capacity_tool", lambda: type("T", (), {"describe": staticmethod(lambda cap: "容量")}))
    ctx = _ctx(tmp_path, pairing, topic, answer)
    cover_layout_feedback.mend(ctx, "mend-1", title=TITLE, base=["演绿茶约萱师傅"], context="1 字幕", reasons=["放不下"], template={},
                               table={}, cpa_calls=[], cap={"rows": "row", "first_max": 6, "punch_max": 8})
    assert len(seen) == 1 and "它的毛病" in seen[0] and "{pairing_line}" not in seen[0] and _expected(pairing, topic, answer) in seen[0]


@pytest.mark.parametrize(("pairing", "topic", "answer"), CASES)
def test_the_blocks_write_prompt_carries_the_pairing(tmp_path, monkeypatch, pairing, topic, answer):
    seen = []
    monkeypatch.setattr(cover_blocks, "rules", lambda name: {"blocks_enabled": True, "blocks_writes": 1})
    monkeypatch.setattr("src.autoslice.manual_lane.step6_cover.COVER_RENDERER", REPO / "assets/manual_lane/remote/cover_blocks_run.py")
    ctx = _ctx(tmp_path, pairing, topic, answer)

    class Cv:
        job = {"renderer": "/r/render_cover.py", "styles": "/r/styles.json", "font": "/f.ttf", "line_speakers": ["李豆沙"]}
    Cv.ctx, Cv.calls = ctx, []

    def ask(ctx, call_id, prompt, **kw):
        seen.append(prompt)
        raise _Stop
    winner = {"id": "screenshot", "punch_font_size": 160, "face_measured": [760, 330, 1160, 800], "guest_faces_measured": None,
              "spec": {"frame": "/r/f.png", "crop": [0, 0, 1920], "face": [100, 300, 1800, 900], "keep": [[760, 330, 1160, 800]],
                       "lines": [{"text": "x"}], "layout": "top"}}
    capacity = {"status": "CAPACITY", "zones": ["head"], "guests": [], "style_id": "s",
                "capacity": {"head": {"punch_160px_clear": {"rows": 1, "chars": 7}}}}
    with pytest.raises(_Stop):
        cover_blocks.try_blocks(Cv(), winner, ["演绿茶约萱师傅"], title=TITLE, identity="id", names=["李豆沙"], subtitles="1 [李豆沙] 字幕",
                                plain="演绿茶约萱师傅", text_problems=lambda rows: [], ask=ask,
                                run=lambda kind, payload: capacity)
    assert len(seen) == 1 and "{pairing_line}" not in seen[0] and _expected(pairing, topic, answer) in seen[0]


def test_a_clip_with_no_title_record_at_all_shows_the_unmarked_pairing(tmp_path):
    ctx = _ctx(tmp_path, None, None, None, absent_file=True)
    assert title_understanding.clip_pairing_line(ctx) == _expected(None, None, None)


def test_the_title_prompt_and_the_cover_prompts_show_one_line():
    merged = {"pairing": MUTUAL, "topic_cues": [3], "answer_cues": [4, 5]}
    assert title_understanding.pairing_prompt_line(merged) in title_understanding._render(
        "title_mainline.md", main_line="m", landings="l", selection="s", pairing_line=title_understanding.pairing_prompt_line(merged),
        who_is_who="w", side_topics="s", canonical_names="c")
