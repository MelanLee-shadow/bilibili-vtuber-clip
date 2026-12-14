"""A gift name replaces a thank-you line's words only when the name is near the whole window AND the source is as firm as the likeness is weak
(h1213-context-decide 补记八 and its 补充; branch h1213-gift-sound).

Witness: 「谢谢大家的真心陪伴」 was written 「暖心陪伴」 and 「谢谢你的开心时刻」 「心动时刻」: on a window as long as the name, `near_sound` also counts "a syllable left
out", which there means any first or last character.  Relation now (gift_names, name_sound.window_near):

- three characters or more, the whole window near the whole name syllable by syllable: the name is in this stream's gift records, or (only when the
  stream has no gift record at all) in the channel table;
- two characters near syllable by syllable, or four or more differing in one character: one of this stream's records within 360 s before the line, from
  its sender (a pronoun, a group word or a single character is no sender).

The generated counter-examples are computed here by pinyin (pypinyin) and the lane's blur table (name_match._blur), not by `window_near`.

Second round (补记九, branch h1213-gift-sound2): `window_near` is the one equal-length comparison and calls nothing else; a name with a letter or a
symbol is compared on its letters and digits (the symbol is no position), a letter position is the same character, the Han positions go by the one standard.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from types import SimpleNamespace

import pytest
from pypinyin import lazy_pinyin

from src.autoslice.manual_lane import gift_names, name_match, name_sound, shared_skeleton

TABLE = gift_names.table_names()
HAN = re.compile(r"[一-鿿]+")
THREE_PLUS = tuple(n for n in TABLE if len(n) >= 3 and HAN.fullmatch(n))
REPLACEMENTS = "的是我你他好大小不人来看说天心爱花水家新"          # the fixed 20
LINE_SENDER = "小明"
# Lock 1, second part (补记九 §一): the strings of the generated set that are rewritten to, or held for, ANOTHER name.  Each is the whole window near the other name
# syllable by syllable (checked below), a legitimate near sound of that name.  Pinned so the list can neither grow nor shrink.  (name, swapped window, rewritten to)
OTHER_NAME = {("嘻嘻哈哈", "嘻哈你", "喜欢你"), ("送花花", "心花花", "小花花"), ("送花花", "新花花", "小花花")}
_INITIAL = re.compile(r"^(zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw]?)(.*)$")


def _blurred(char: str) -> tuple[str, str]:
    """(initial, final) of a character's syllable AFTER the lane's blur table (n/l one sound, zh/z, ing/in, ü/i ...)."""
    return _INITIAL.match(name_match._blur(lazy_pinyin(char)[0])).groups()            # type: ignore[union-attr,return-value]


def _disjoint(a: str, b: str) -> bool:
    """After the blur table the initial differs and the finals share no vowel."""
    (ia, fa), (ib, fb) = _blurred(a), _blurred(b)
    return ia != ib and not set(fa) & set(fb) & set("aeiouü")


def _swaps(names=THREE_PLUS):
    for name in names:
        for k, old in enumerate(name):
            for new in REPLACEMENTS:
                if new != old:
                    yield name, name[:k] + new + name[k + 1:], k, old, new


def _evidence(source):
    return [("gift_record", TABLE), ("gift_table", ())] if source == "record" else [("gift_record", ()), ("gift_table", TABLE)]


def _outcomes(swapped, source):
    """{(written window, name or 'a|b')} of everything the scan rewrites or holds in 「谢谢小明的<swapped>」."""
    found = gift_names.scan("谢谢小明的" + swapped, _evidence(source))
    return {(p.written, p.name) for p in found.fixes} | {(w, "|".join(near)) for w, near in found.holds}


def _ctx(tmp_path, rows):
    (tmp_path / "danmaku").mkdir(exist_ok=True)
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(clip_dir=tmp_path)


def _gift(t_s: float, sender: str, name: str) -> dict:
    return {"t_s": t_s, "type": "gift", "sender": sender, "text": "", "gift_name": name, "count": 1}


def _scan(text: str, *, record=(), table=(), recs=(), start_s=None):
    return gift_names.scan(text, [("gift_record", tuple(record)), ("gift_table", tuple(table))], start_s=start_s, recs=recs)


# ---- lock 1: generated counter-examples -------------------------------------------------------------------------

def test_the_generated_counter_examples_are_a_real_set():
    swaps = list(_swaps())
    disjoint = [x for x in swaps if _disjoint(x[3], x[4])]
    assert len(THREE_PLUS) >= 55 and len(swaps) > 2000 and len(disjoint) > 1000
    assert {x[4] for x in disjoint} <= set(REPLACEMENTS) and len({x[4] for x in disjoint}) >= 18


@pytest.mark.parametrize("source", ["record", "table"])
def test_lock1_part_one_a_swap_that_differs_after_the_blur_table_is_never_rewritten_back_or_held(source):
    """Every pure-Han name of 3+ characters x every position x the fixed 20 characters, where the new syllable differs from the old in initial and shares no vowel of
    the final AFTER the lane's blur table: 0 rewrites back to the swapped name, 0 holds (a hold counts wherever the swapped name is among the names)."""
    for name, swapped, _k, old, new in _swaps():
        if not _disjoint(old, new):
            continue
        for written, to in _outcomes(swapped, source):
            assert name not in to.split("|"), (name, swapped, written, to)


@pytest.mark.parametrize("source", ["record", "table"])
def test_lock1_part_two_what_is_rewritten_to_or_held_for_another_name_is_this_exact_list(source):
    """Of the same swaps, the strings rewritten to or held for ANOTHER name: the 3 of OTHER_NAME (rewrites; no hold), each the whole window near that name syllable by
    syllable.  One more or one fewer fails."""
    found = set()
    for name, swapped, _k, old, new in _swaps():
        if not _disjoint(old, new):
            continue
        found |= {(name, written, to) for written, to in _outcomes(swapped, source)}
    assert found == OTHER_NAME
    for _name, written, to in found:
        assert "|" not in to and name_sound._chinese_near(written, to) and name_sound.window_near(written, to), (written, to)


# ---- window_near ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("window", "name"), [("真心陪伴", "暖心陪伴"), ("感动时刻", "心动时刻"), ("开心时刻", "心动时刻"), ("人间织梦", "云间织梦"),
                                              ("温柔听雪", "温炉听雪"), ("谢谢陪伴", "暖心陪伴")])
def test_a_first_or_last_syllable_of_another_sound_is_not_near(window, name):
    assert not name_sound.window_near(window, name)


@pytest.mark.parametrize(("window", "name"), [("好运永夜", "好运柚叶"), ("云间织们", "云间织梦"), ("了园星球", "乐园星球"), ("笔芯", "比心"), ("六六六", "666"),
                                              ("云间织梦", "云间织梦")])
def test_the_whole_window_syllable_by_syllable_near_stays_near(window, name):
    assert name_sound.window_near(window, name)


def test_exactly_one_swapped_syllable_in_the_lanes_confusion_table_stays_near_and_a_pair_outside_it_does_not():
    assert name_sound.window_near("乐安星球", "乐园星球") and name_sound.window_near("星安水晶球", "星愿水晶球")          # yuan heard as an: a learned pair
    assert not name_sound.window_near("乐花星球", "乐园星球") and not name_sound.window_near("乐安星花", "乐园星球")      # outside the table / two syllables off


def test_a_window_of_another_length_is_not_near():
    assert not name_sound.window_near("暖心陪", "暖心陪伴") and not name_sound.window_near("暖心陪伴们", "暖心陪伴")


@pytest.mark.parametrize(("window", "name"), [("BW全杖", "BW权杖"), ("bw全杖", "BW权杖"), ("搭call", "打call"), ("打CALL", "打call"), ("处女座烁", "处女座·烁"),
                                              ("花式夸夸闪光应援", "花式夸夸（闪光应援）"), ("xyz", "XYZ")])
def test_a_name_with_a_letter_or_symbol_is_compared_on_its_letters_with_the_letters_the_same_and_the_han_by_syllable(window, name):
    assert name_sound.window_near(window, name)


@pytest.mark.parametrize(("window", "name"), [("个处女座烁", "处女座·烁"), ("处女座说烁", "处女座·烁"), ("两个花式夸夸闪光应援", "花式夸夸（闪光应援）"),
                                              ("BX全杖", "BW权杖"), ("BW全杖们", "BW权杖"), ("你W权杖", "BW权杖"), ("BW权你", "BW权杖"), ("打靠", "打call")])
def test_a_name_stripped_of_its_symbol_is_not_near_a_longer_window_a_letter_is_never_swapped_and_the_han_follow_the_standard(window, name):
    assert not name_sound.window_near(window, name)


def test_window_near_calls_nothing_else_not_near_sound_even_through_a_helper():
    tree = ast.parse(inspect.getsource(name_sound))
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    seen, todo = set(), ["window_near"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        called = {n.func.id if isinstance(n.func, ast.Name) else n.func.attr for n in ast.walk(functions[name]) if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Name | ast.Attribute)}
        assert not {"near_sound", "near_name_candidates", "cross_lingual_matches", "line_near"} & called, (name, called)
        todo += [c for c in called if c in functions]
    assert {"window_near", "_han_near", "_chinese_near", "_one_swapped"} <= seen


def test_near_sound_itself_is_unchanged_for_every_other_caller():
    # an arbitrary stretch of text: a syllable left out is still near (the recogniser's usual miss), and so is the swap on a stretch that is not a window
    assert name_sound.near_sound("星水晶球", "星愿水晶球") and name_sound.near_sound("谢谢你的真心陪伴", "暖心陪伴")
    assert name_sound.near_sound("真心陪伴", "暖心陪伴")          # kept as is: the callers other than gift_names pass spans, see RESULT


# ---- the gift relation -------------------------------------------------------------------------------------------------

def test_the_table_decides_only_for_a_stream_without_gift_records():
    found = _scan("谢谢小明的好运永夜", table=TABLE)
    assert [(p.written, p.name, p.source) for p in found.fixes] == [("好运永夜", "好运柚叶", "gift_table")]


def test_a_stream_with_gift_records_never_falls_through_to_the_table():
    # this stream's recorder saw 「暖心陪伴」 only: 「好运永夜」 is no gift here, however near the table's 「好运柚叶」
    found = _scan("谢谢小明的好运永夜", record=("暖心陪伴",), table=TABLE)
    assert not found.fixes and not found.holds
    recs = (gift_names.Record(0.0, LINE_SENDER, "暖心陪伴"),)
    found = _scan("谢谢小明的好运永夜", record=("暖心陪伴",), table=TABLE, recs=recs, start_s=10.0)
    assert not found.fixes and not found.holds


def test_the_record_decides_for_the_names_it_carries():
    found = _scan("谢谢小明的好运永夜", record=("好运柚叶",), table=TABLE)
    assert [(p.name, p.source) for p in found.fixes] == [("好运柚叶", "gift_record")]


def test_both_published_lines_of_1016460_take_the_records_name():
    for text, start, who in [("谢谢夏色新春，谢谢夏色新春的温柔听雪", 25.45, "夏色星川"), ("谢谢维维内托的温柔听雪", 28.93, "-维维内托-")]:
        recs = (gift_names.Record(start - 25.0, who, "温炉听雪"),)
        found = _scan(text, record=("温炉听雪",), table=TABLE, recs=recs, start_s=start)
        assert [(p.written, p.name) for p in found.fixes] == [("温柔听雪", "温炉听雪")] and not found.holds


def test_a_two_character_name_from_its_sender_in_time_is_written():
    recs = (gift_names.Record(1.0, "小明", "比心"),)
    found = _scan("谢谢小明的笔芯", record=("比心",), table=TABLE, recs=recs, start_s=31.0)
    assert [(p.name, p.source) for p in found.fixes] == [("比心", "gift_record")]


def test_a_two_character_name_whose_record_is_outside_360_seconds_is_not_written():
    recs = (gift_names.Record(1.0, "小明", "比心"),)
    assert not _scan("谢谢小明的笔芯", record=("比心",), table=TABLE, recs=recs, start_s=1.0 + 361.0).fixes
    assert _scan("谢谢小明的笔芯", record=("比心",), table=TABLE, recs=recs, start_s=1.0 + 360.0).fixes


def test_a_two_character_name_whose_record_in_time_is_from_another_sender_is_not_written():
    recs = (gift_names.Record(1.0, "小红", "比心"),)
    found = _scan("谢谢小明的笔芯", record=("比心",), table=TABLE, recs=recs, start_s=31.0)
    assert not found.fixes and not found.holds


@pytest.mark.parametrize(("text", "user", "gift", "real"), [
    ("谢谢你的主机", "爱你的猫", "足迹", "主机"),
    ("谢谢大家的真心陪伴", "大家好呀", "暖心陪伴", "真心陪伴"),
    ("谢谢大家的主机", "大家", "足迹", "主机"),
    ("谢谢各位的笔芯", "各位大佬", "比心", "笔芯"),
    ("谢谢你们的笔芯", "你们", "比心", "笔芯"),
    ("谢谢小的笔芯", "小", "比心", "笔芯"),
    ("谢谢小明的笔芯", "明", "比心", "笔芯"),
], ids=["you-in-a-name", "everyone-in-a-name", "everyone", "all-of-you", "you-plural", "one-char-line", "one-char-user"])
def test_a_pronoun_a_group_word_or_a_single_character_is_no_sender(text, user, gift, real):
    recs = (gift_names.Record(10.0, user, gift),)
    found = _scan(text, record=(gift,), table=TABLE, recs=recs, start_s=30.0)
    assert not found.fixes and not found.holds, real


def test_is_sender():
    assert [gift_names.is_sender(n) for n in ("你", "你们", "大家", "各位", "朋友们", "小", "-小-", "小明", "大家好呀", "夏色新春", "我们", "咱们", "老板们", "大伙儿")] == [
        False, False, False, False, False, False, False, True, True, True, False, False, False, False]


def test_the_no_sender_words_are_the_lane_rules_list_and_no_other_modules_private_one(monkeypatch):
    cfg = gift_names.rules("knowledge_observe")["viewer_thanks"]["no_sender"]
    assert cfg["pronouns"] == list("我你他她它您咱") and cfg["general_terms"] == [
        "大家", "各位", "诸位", "大伙", "大伙儿", "所有人", "朋友", "家人", "宝宝", "宝子", "兄弟", "姐妹", "观众", "粉丝", "老板"]
    assert "viewer nickname" not in cfg["_doc"] and "送礼人" in cfg["_doc"] and "叫的是在场任何一个人" in cfg["_doc"]          # the criterion stands beside the list
    assert not hasattr(gift_names, "shared_skeleton") and not hasattr(gift_names, "NO_SENDER")
    # viewer nicknames the shared skeleton lists (猫, 熊猫, 老婆 ...) stay senders, and another module's list changing changes nothing here
    assert gift_names.is_sender("熊猫") and gift_names.is_sender("老婆")
    monkeypatch.setattr(shared_skeleton, "_REFERENTIAL_TERMS", frozenset(shared_skeleton._REFERENTIAL_TERMS | {"小明", "爱你的猫"}))
    assert gift_names.is_sender("小明") and gift_names.is_sender("爱你的猫") and not gift_names.is_sender("大家")


@pytest.mark.parametrize("text", ["谢谢大家的真心陪伴", "谢谢大家的感动时刻", "谢谢你的开心时刻"])
def test_the_ordinary_phrases_of_the_witness_are_untouched_with_both_sources_open(tmp_path, text):
    """Both sources through `tiers(clip_dir)` and the real table: this stream's recorder saw both names from other users, within the window."""
    ctx = _ctx(tmp_path, [_gift(20.0, "十麻乃orient", "暖心陪伴"), _gift(21.0, "辰夜晨风", "心动时刻")])
    for start in (None, 30.0):
        found = gift_names.scan(text, gift_names.tiers(ctx.clip_dir), start_s=start, recs=gift_names.records(ctx.clip_dir))
        assert not found.fixes and not found.holds
    # and the same with the stream's records empty: the real channel table alone
    found = gift_names.scan(text, [("gift_record", ()), ("gift_table", TABLE)])
    assert not found.fixes and not found.holds


def test_the_backstop_uses_the_same_relation(tmp_path):
    ctx = _ctx(tmp_path, [_gift(20.0, "十麻乃orient", "暖心陪伴")])
    doubt = {"id": "d1", "cue_id": 1, "current": "谢谢大家的真心陪伴", "final_text": "谢谢大家的真心陪伴", "state": "KEEP", "readings": {},
             "abs_start_ms": 30000, "abs_end_ms": 32000}
    assert gift_names.mark(SimpleNamespace(clip_dir=ctx.clip_dir, state=SimpleNamespace(data={"clip": {"start_ms": 0}})), [doubt]) == []


def test_two_names_near_one_place_are_still_held():
    found = _scan("谢谢小明的欣动卡", record=("心动卡", "新动卡"))
    assert not found.fixes and found.holds == [("欣动卡", ["心动卡", "新动卡"])]


def test_the_sender_is_compared_whole_against_whole_for_names_of_one_length():
    recs = (gift_names.Record(10.0, "李小明", "比心"),)
    assert not _scan("谢谢王小明的笔芯", record=("比心",), recs=recs, start_s=30.0).fixes          # a first character off is another viewer
    assert not _scan("谢谢小明同学的笔芯", record=("比心",), recs=(gift_names.Record(10.0, "小明同花", "比心"),), start_s=30.0).fixes
    for sender, user in [("夏色新春", "夏色星川"), ("维维内托", "-维维内托-")]:                      # the two real senders of 1016460 still match
        assert gift_names._same_sender(sender, user)


# ---- 补记九 §三: a name with a letter or a symbol ---------------------------------------------------------------------

LETTER_OR_SYMBOL = tuple(n for n in TABLE if not HAN.fullmatch(n) and not n.isdigit())
# What the 10 names with a letter or a symbol x every position x the fixed 20 characters still rewrite, from table and from records: only a HAN position swapped to a
# syllable the standard calls near (the same blurred sound, or the same initial with a shared vowel), rewritten back to its own name, each a legitimate near sound; a
# letter or a symbol position swapped to a character never rewrites.  Pinned, none to another name, no hold.
LETTER_EXCEPTIONS = {("BW蛋糕", "BW大糕", "BW大糕", "BW蛋糕"), ("打call", "大call", "大call", "打call"),
                     ("花式夸夸（闪光应援）", "好式夸夸（闪光应援）", "好式夸夸（闪光应援）", "花式夸夸（闪光应援）"),
                     ("花式夸夸（闪光应援）", "花式夸看（闪光应援）", "花式夸看（闪光应援）", "花式夸夸（闪光应援）"),
                     ("花式夸夸（闪光应援）", "花式看夸（闪光应援）", "花式看夸（闪光应援）", "花式夸夸（闪光应援）"),
                     ("花式夸夸（闪光应援）", "花是夸夸（闪光应援）", "花是夸夸（闪光应援）", "花式夸夸（闪光应援）"),
                     ("花式夸夸（闪光应援）", "花水夸夸（闪光应援）", "花水夸夸（闪光应援）", "花式夸夸（闪光应援）")}


def test_the_ten_names_with_a_letter_or_a_symbol_are_these():
    assert sorted(LETTER_OR_SYMBOL) == sorted(["BW权杖", "BW蛋糕", "双子座·辉", "处女座·烁", "天秤座·辉", "打call", "摩羯座·烁", "水瓶座·辉", "花式夸夸（闪光应援）", "金牛座·烁"])


@pytest.mark.parametrize("source", ["record", "table"])
def test_lock3_a_name_with_a_letter_or_symbol_with_any_position_swapped_rewrites_and_holds_only_these(source):
    found = set()
    for name, swapped, k, old, new in _swaps(LETTER_OR_SYMBOL):
        out = _outcomes(swapped, source)
        found |= {(name, swapped, written, to) for written, to in out}
        if out:
            assert HAN.fullmatch(old) and HAN.fullmatch(new) and not _disjoint(old, new), (name, swapped)       # a letter or a symbol position never; a Han one only when near
    assert found == LETTER_EXCEPTIONS


@pytest.mark.parametrize("text", ["谢谢小明送的两个花式夸夸闪光应援", "谢谢小明的一个处女座烁", "谢谢小明的处女座说烁", "谢谢小明的一个摩羯座烁", "谢谢小明的两个金牛座说烁"])
@pytest.mark.parametrize("source", ["record", "table"])
def test_lock3_the_witness_sentences_of_the_symbol_names_are_untouched_from_table_and_from_records(text, source):
    found = gift_names.scan(text, _evidence(source))
    assert not found.fixes and not found.holds
    recs = tuple(gift_names.Record(10.0, "小明", n) for n in LETTER_OR_SYMBOL)           # and by the window rule, from the sender in time
    found = gift_names.scan(text, _evidence("record"), start_s=30.0, recs=recs)
    assert not found.fixes and not found.holds


def test_a_letter_name_one_han_syllable_off_is_still_written_right():
    found = gift_names.scan("谢谢小明的BW全杖", _evidence("table"))
    assert [(p.written, p.name, p.source) for p in found.fixes] == [("BW全杖", "BW权杖", "gift_table")] and not found.holds
    assert not gift_names.scan("谢谢小明的BX全杖", _evidence("table")).fixes          # a letter never changes


@pytest.mark.parametrize(("sender", "user", "same"), [("夏色新春", "-夏色星川-", True), ("春色新春", "-夏色星川-", False), ("F常生", "F常胜", True),
                                                      ("F常生", "G常胜", False), ("夏色新春", "夏色新春们", True)])
def test_the_sender_is_compared_on_letters_after_the_symbols_are_cut(sender, user, same):
    assert gift_names._same_sender(sender, user) is same


def test_a_symbol_in_a_user_name_does_not_make_the_equal_length_names_unequal():
    recs = (gift_names.Record(10.0, "-夏色星川-", "比心"),)
    assert _scan("谢谢夏色新春的笔芯", record=("比心",), recs=recs, start_s=30.0).fixes
    assert not _scan("谢谢春色新春的笔芯", record=("比心",), recs=recs, start_s=30.0).fixes


def test_the_one_character_apart_relation_has_no_symbol_position_and_never_swaps_a_letter():
    recs = (gift_names.Record(10.0, "小明", "BW权杖"), gift_names.Record(10.0, "小明", "处女座·烁"))
    assert [(p.written, p.name) for p in _scan("谢谢小明的BW全杖", recs=recs, start_s=30.0).fixes] == [("BW全杖", "BW权杖")]          # one Han character off
    assert not _scan("谢谢小明的BX权杖", recs=recs, start_s=30.0).fixes                                                  # a letter off
    assert not _scan("谢谢小明的处女座说烁", recs=recs, start_s=30.0).fixes                                                # the symbol is no position
