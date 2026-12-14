"""A gift name in a thank-you line is a member of a closed set, never decided by listening votes (SUB-12; h1213-gift-name-check).

Witness: 「谢谢小明的好运柚叶」, heard as 「永夜／用夜／用业／又叶」, was written 「好运永夜」 by step 3.  Every test here imports
`gift_names`, so all of them fail on main 0c790211e (the module does not exist there).  Synthetic names where the shipped
gift table is not the point; the four hearings and 「好运柚叶」 are the channel table's own (assets/lidousha/bilibili_gift_names).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice.manual_lane import doubt_policy, gift_names, name_consistency

TABLE = ("好运柚叶", "棉花糖", "喜欢你", "小花花", "热可可")


def _evidence(record: tuple[str, ...] = (), table: tuple[str, ...] = TABLE):
    return [("gift_record", record), ("gift_table", table)]


def _write(text: str, found: gift_names.Scan) -> str:
    for p in sorted(found.fixes, key=lambda p: -p.start):
        text = text[:p.start] + p.name + text[p.end:]
    return text


@pytest.mark.parametrize("heard", ["用夜", "用业", "又叶", "永夜"])
def test_the_four_hearings_of_one_gift_give_the_table_spelling(heard):
    text = f"谢谢小明的好运{heard}"
    found = gift_names.scan(text, _evidence())
    assert _write(text, found) == "谢谢小明的好运柚叶"
    assert [p.source for p in found.fixes] == ["gift_table"] and not found.holds


def test_the_shipped_channel_table_is_read_through_the_profile():
    assert {"好运柚叶", "薯条", "温炉听雪"} <= set(gift_names.table_names())  # the July names and the 12-13 recorder-xml names, one table
    found = gift_names.scan("谢谢小明的好运永夜", [("gift_table", gift_names.table_names())])
    assert [p.name for p in found.fixes] == ["好运柚叶"]


@pytest.mark.parametrize("text", [
    "我今天喝了热可可",                     # a gift the table does not have is an ordinary word outside a thank-you line
    "谢谢小明的热可可",                     # and a thank-you line that writes it right is not touched either
    "谢谢小明的好运柚叶",                   # right as written
    "谢谢小明的好运柚叶啊",                 # right, with a particle behind
    "谢谢蹦蹦的小花花，谢谢大家的棉花糖",     # two clauses, both right
    "今天吃的棉花糖好甜",                   # an ordinary sentence with a word that is also a gift name
    "棉花唐好吃",                          # a near sound, but no thank-you line: an ordinary word
    "我喜欢你们的留言",                     # no thanks word
    "谢谢大家的支持",                       # a slot that is no gift
    "谢谢大家来看直播",                     # a thanks word, no 的 / 送: no slot
], ids=["ordinary-hot-cocoa", "right-hot-cocoa", "right", "particle", "two-right", "ordinary", "near-no-thanks", "like-you", "no-gift", "no-slot"])
def test_nothing_is_changed_outside_a_gift_slot_or_where_it_is_right(text):
    found = gift_names.scan(text, _evidence())
    assert not found.fixes and not found.holds


def test_a_near_sound_in_the_sender_slot_is_not_a_gift():
    assert not gift_names.scan("谢谢棉花唐的小花花", _evidence()).fixes          # the sender's name sits before the 的


def test_a_slot_near_two_names_is_held_not_written():
    found = gift_names.scan("谢谢小明的欣动卡", _evidence(table=("心动卡", "新动卡")))
    assert not found.fixes and found.holds == [("欣动卡", ["心动卡", "新动卡"])]


def test_the_streams_gift_records_are_read_before_the_table():
    # 「棉花唐」 is near 棉花糖 (table), but this stream's recorder saw 「棉花堂」: the record decides
    found = gift_names.scan("谢谢小明的棉花唐", _evidence(record=("棉花堂",)))
    assert [(p.name, p.source) for p in found.fixes] == [("棉花堂", "gift_record")]


def test_a_name_written_right_is_never_moved_to_another_name():
    assert not gift_names.scan("谢谢小明的棉花糖", _evidence(record=("棉花堂",))).fixes


def test_the_record_names_come_from_the_danmaku_gift_rows(tmp_path):
    (tmp_path / "danmaku").mkdir()
    (tmp_path / "danmaku/lines.json").write_text(json.dumps([
        {"t_s": 1.0, "type": "gift", "sender": "甲", "text": "", "gift_name": "好运柚叶", "count": 1},
        {"t_s": 2.0, "type": "guard", "sender": "乙", "text": "", "gift_name": "舰长", "count": 1},
        {"t_s": 3.0, "type": "sc", "sender": "丙", "text": "谢谢", "gift_name": None},
        {"t_s": 4.0, "text": "柚叶好看"}], ensure_ascii=False), encoding="utf-8")
    assert gift_names.record_names(tmp_path) == ("好运柚叶",)
    assert gift_names.record_names(tmp_path / "none") == ()


# ----- the one path every step-3 variant runs: name_consistency.resolve ---------------------------------------------
def _ctx(tmp_path):
    return SimpleNamespace(clip_dir=tmp_path, state=SimpleNamespace(data={"clip": {"start_ms": 0, "end_ms": 10000, "hook": ""}}),
                           adapters=SimpleNamespace(cpa=None))


def _doubt(text: str, cue_id: int = 1, **extra):
    return {"id": f"d{cue_id:03d}", "cue_id": cue_id, "current": text, "state": "KEEP", "final_text": text, "readings": {}, **extra}


def test_resolve_writes_the_gift_name_before_the_name_pass_and_records_it(tmp_path):
    doubts = [_doubt("谢谢小明的好运永夜"), _doubt("今天也要加油", 2)]
    record = name_consistency.resolve(_ctx(tmp_path), doubts, [1, 2])
    assert doubts[0]["final_text"] == "谢谢小明的好运柚叶" and doubts[0]["state"] == "ADOPT"
    assert doubts[1]["final_text"] == "今天也要加油" and doubts[1]["state"] == "KEEP"
    assert [(c["from"], c["to"], c["spelling_source"]) for c in record["changes"]] == [("好运永夜", "好运柚叶", "gift_table")]
    saved = json.loads((tmp_path / gift_names.RECORD).read_text(encoding="utf-8"))
    assert [c["to"] for c in saved["changes"]] == ["好运柚叶"]
    assert "好运永夜" in name_consistency.summary_line(record) and "改 1 处" in name_consistency.summary_line(record)


def test_a_sentence_reviewer_listened_to_is_his_final_reading(tmp_path):
    from src.autoslice.manual_lane.step3_evidence import REVIEWER_SOURCE

    doubts = [_doubt("谢谢小明的好运永夜", source=REVIEWER_SOURCE)]
    assert not name_consistency.resolve(_ctx(tmp_path), doubts, [1])["changes"]
    assert doubts[0]["final_text"] == "谢谢小明的好运永夜"


def test_mark_holds_a_line_whose_gift_place_is_near_two_names_of_different_sound(tmp_path, monkeypatch):
    monkeypatch.setattr(gift_names, "table_names", lambda: ("好运柚叶", "好运勇叶"))
    doubts = [_doubt("谢谢小明的好运永夜", state="ADOPT", confidence="高", affects_meaning=False)]
    marked = gift_names.mark(_ctx(tmp_path), doubts)
    assert marked == [(1, "好运永夜", ["好运勇叶", "好运柚叶"])]
    assert doubts[0]["final_text"] == "谢谢小明的好运永夜" and doubts[0]["vote_pending"] is True      # the words stay
    assert doubt_policy.is_hold(doubts[0])


def test_two_homophone_names_are_the_lanes_spelling_doubt_not_an_audio_hold(tmp_path, monkeypatch):
    monkeypatch.setattr(gift_names, "table_names", lambda: ("心动卡", "新动卡"))
    doubts = [_doubt("谢谢小明的欣动卡", state="ADOPT", confidence="高", affects_meaning=False)]
    assert gift_names.mark(_ctx(tmp_path), doubts) == [(1, "欣动卡", ["心动卡", "新动卡"])]
    assert doubts[0]["final_text"] == "谢谢小明的欣动卡" and doubts[0]["vote_conflicts"]      # words stay, the conflict is on the doubt
    assert "vote_pending" not in doubts[0] and not doubt_policy.is_hold(doubts[0])           # doubt_policy.is_hold: one sound is no audio question


def test_mark_is_the_backstop_for_a_rewrite_that_did_not_stand(tmp_path):
    doubts = [_doubt("谢谢小明的好运永夜", state="ADOPT", confidence="高", affects_meaning=False)]
    assert gift_names.mark(_ctx(tmp_path), doubts) == [(1, "好运永夜", ["好运柚叶"])]
    assert doubts[0]["final_text"] == "谢谢小明的好运永夜" and doubt_policy.is_hold(doubts[0])


def test_mark_leaves_a_line_with_one_near_name_alone(tmp_path):
    doubts = [_doubt("谢谢小明的好运柚叶", state="ADOPT")]
    assert gift_names.mark(_ctx(tmp_path), doubts) == [] and "vote_conflicts" not in doubts[0]


# ----- the playbook path: rows are rewritten in the rows, then layout may refuse them -------------------------------
class _Agent:
    def __init__(self, ctx, texts, *, refuse=()):
        self.ctx, self.calls, self.refuse = ctx, [], set(refuse)
        self.bcut = [{"id": i, "start_s": 2.0 * i, "end_s": 2.0 * i + 2.0, "text": t} for i, t in enumerate(texts, 1)]
        self.texts = texts

    def decisions(self, rows):
        final = [{"id": r["id"], "cue_id": i, "current": self.texts[i - 1], "state": r["state"], "final_text": r["final_text"],
                  "readings": {}, "danmaku": []} for i, r in enumerate(rows, 1)]
        return {d["id"]: d for d in final}, final

    def unreleasable(self, _rows):
        return [{"id": d} for d in self.refuse]


def _rows(*texts):
    return [{"id": f"d{i:03d}", "state": "ADOPT", "final_text": t, "drop": False, "confidence": "高", "affects_meaning": False}
            for i, t in enumerate(texts, 1)]


def test_the_playbook_rows_get_the_gift_name_with_their_parts(tmp_path):
    ctx, text = _ctx(tmp_path), "谢谢小明的好运永夜"
    rows = _rows(text)
    rows[0]["parts"] = [{"text": "谢谢小明的"}, {"text": "好运永夜"}]
    out, note = name_consistency.settle_playbook_rows(_Agent(ctx, [text]), rows)
    assert rows[0]["final_text"] == text                                        # the caller's rows are not touched
    assert out[0]["final_text"] == "谢谢小明的好运柚叶" and out[0]["parts"][1]["text"] == "好运柚叶"
    assert "好运永夜" in note and "礼物表" in note
    assert [c["to"] for c in json.loads((tmp_path / gift_names.RECORD).read_text(encoding="utf-8"))["changes"]] == ["好运柚叶"]


def test_a_layout_refusal_restores_the_row_and_the_record_forgets_the_change(tmp_path):
    ctx, text = _ctx(tmp_path), "谢谢小明的好运永夜"
    out, _note = name_consistency.settle_playbook_rows(_Agent(ctx, [text], refuse=["d001"]), _rows(text))
    assert out[0]["final_text"] == text
    assert json.loads((tmp_path / gift_names.RECORD).read_text(encoding="utf-8"))["changes"] == []


# ----- step 9's review rewrites ----------------------------------------------------------------------------------------
def _cue(text: str) -> dict:
    return {"start_s": 0.0, "end_s": 1.0, "text": text}


def test_a_review_rewrite_gets_the_gift_name_and_an_untouched_cue_is_left_alone():
    track = [_cue("谢谢小明的好运柚叶"), _cue("别的话")]
    edited = {1: _cue("谢谢小明的好运永夜"), 2: _cue("别的话")}
    skipped: list[str] = []
    out = gift_names.settle_edits(SimpleNamespace(clip_dir=Path("/none")), edited, track, skipped)
    assert out[1]["text"] == "谢谢小明的好运柚叶" and out[2] == edited[2] and not skipped


def test_a_review_rewrite_that_would_be_held_is_not_applied(tmp_path, monkeypatch):
    monkeypatch.setattr(gift_names, "table_names", lambda: ("好运柚叶", "好运勇叶"))
    track = [_cue("谢谢小明的好运柚叶")]
    skipped: list[str] = []
    out = gift_names.settle_edits(_ctx(tmp_path), {1: _cue("谢谢小明的好运永夜")}, track, skipped)
    assert out == {} and len(skipped) == 1


def test_settle_review_runs_the_gift_pass_after_the_others(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import entity_lookup, entity_settle, knowledge_observe, settle_review, writing_canon

    monkeypatch.setattr(writing_canon, "settle_edits", lambda _c, e, *_a, **_k: e)
    monkeypatch.setattr(entity_settle, "settle_edits", lambda _c, e, *_a, **_k: e)
    monkeypatch.setattr(entity_lookup, "make", lambda _c: None)
    monkeypatch.setattr(knowledge_observe, "graph", lambda: None)
    out = settle_review.settle_edits(_ctx(tmp_path), {1: _cue("谢谢小明的好运永夜")}, [_cue("谢谢小明的好运柚叶")], {"skipped": []})
    assert out[1]["text"] == "谢谢小明的好运柚叶"


# ----- one clip through the real step 3 (variant C), final.srt read back -----------------------------------------------
@pytest.mark.usefixtures("legacy_linked_step3")
def test_the_clip_that_hears_the_gift_wrong_ships_the_gift_name(tmp_path, monkeypatch):
    from test_task36_name_consistency import StepCpa, final_text, run_clip

    monkeypatch.setenv("MANUAL_LANE_ADJUDICATE_MODE", "C")
    out, ctx, _cpa = run_clip(tmp_path, ["今天也辛苦了", "谢谢小明的好运永夜", "我们继续吧"], StepCpa(names=[]))
    assert out.ok, (out.reason, out.note)
    text = final_text(ctx)
    assert "好运柚叶" in text and "永夜" not in text and "我们继续吧" in text
    assert any(line.startswith("同名统一写法") and "礼物名" in line and "好运永夜" in line for line in out.process)
