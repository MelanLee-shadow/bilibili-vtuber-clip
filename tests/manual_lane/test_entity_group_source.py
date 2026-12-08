"""A group's pronoun is rewritten by the group rule only where the group's kind has a source (ES2, 2010-06-09).

The first four tests are the model answers of the real-model acceptance run (pinned bc49bc562) that the old code turned
into a wrong glyph: 290040 (「每一家人」: a family is mixed by common sense, written 她们), 690400 (「两个电竞选手」: two men, a new
NAMED object that nobody looked up, written 她们).  The model's answer is replayed as recorded; no model is asked.
The rest are the controls (154540: parents are 他们 and colleagues stay 她们; a singular 她 is not touched) and members the
design never saw.  Texts are the recorded sentences; a sentence the run's rows do not show is rebuilt from the quote it verified.
"""

from __future__ import annotations

import json

from fakes import FakeRemote, make_ctx
from test_entity_settle import DEFAULTS, ScriptCpa

from src.autoslice.manual_lane import entity_lookup as el
from src.autoslice.manual_lane import entity_pronoun as ep
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import step_io

HOST = es.Obj("o1", "HOST", ["李豆沙"], class_ref="session:host")


def settle(tmp_path, rows, new, bindings, *, lookup=None):
    answer = {"objects": new, "bindings": [{"id": f"p{i:03d}", "object": o, "why": ""} for i, o in enumerate(bindings, 1)]}
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=ScriptCpa(answer))
    return es.settle(ctx, rows, [HOST], DEFAULTS, lookup=lookup)


def glyphs(res):
    return [(b["token"], b["state"], b.get("kept", "")) for b in res.record["bindings"]]


# ----- 290040: 「每一家人」, the model said unknown gender, its reason a quote that names a family ----------------------
FAMILY = [{"id": "n5", "class": "ANON", "names": ["每一家人"], "group": "unknown",
           "group_reason": {"kind": "clip", "cue": 1, "quote": "家人的那个锁"}}]
FAMILY_ROWS = ["每一家人的那个锁", "就是，对，就都塞了，都塞了一根空心菜根，塞到他们门那边。"]


def test_290040_a_family_called_unknown_by_a_reason_that_names_a_family_is_mixed_and_the_draft_他们_stays(tmp_path):
    res = settle(tmp_path, FAMILY_ROWS, FAMILY, ["n5"])
    obj = res.record["objects"][0]
    assert res.texts == FAMILY_ROWS and res.record["changes"] == []      # the old code wrote 她们 here
    assert obj["group"] == "mixed" and "常识类别「家人」" in obj["group_note"]
    assert "群体规则 MIXED" in res.record["bindings"][0]["source"] and "家人的那个锁" in res.record["bindings"][0]["source"]


def test_290040_even_a_draft_written_她们_becomes_他们_for_a_family(tmp_path):
    res = settle(tmp_path, ["每一家人的那个锁", "塞到她们门那边。"], FAMILY, ["n5"])
    assert res.texts[1] == "塞到他们门那边。" and res.record["changes"][0]["to"] == "他们"


# ----- 690400: 「两个电竞选手」, a new NAMED object the old code never looked up -----------------------------------------
PAIR = [{"id": "n1", "class": "NAMED", "names": ["纯稚"], "group": "unknown",
         "group_reason": {"kind": "clip", "cue": 1, "quote": "两个电竞选手"}}]
PAIR_ROWS = ["《后会友期》里的两个电竞选手", "他们打的好像是吃鸡", "是的，他们不是叫纯稚吗？"]


def looked(status, found=()):
    asked = []

    def lookup(obj, _masked):
        asked.append(obj.names)
        obj.looked_up = status
        return list(found)
    lookup.asked = asked
    return lookup


def test_690400_a_new_named_group_nobody_looked_up_is_not_called_unknown_the_draft_stays_and_is_open(tmp_path):
    res = settle(tmp_path, PAIR_ROWS, PAIR, ["n1", "n1"])
    assert res.texts == PAIR_ROWS and res.record["changes"] == []      # the old code wrote 她们 twice
    assert glyphs(res) == [("他们", "open", "no_source")] * 2
    assert "没有查证到" in res.record["objects"][0]["group_note"]


def test_690400_a_new_named_object_is_looked_up_whatever_the_model_said_about_needs_lookup(tmp_path):
    lookup = looked("found", [es.Evidence("search", "M", ref="https://x.test/p", quote="性别 男")])
    res = settle(tmp_path, PAIR_ROWS, PAIR, ["n1", "n1"], lookup=lookup)
    assert lookup.asked == [["纯稚"]] and res.texts == PAIR_ROWS      # the model's object has no needs_lookup at all
    assert res.record["objects"][0]["basis"] == "search" and glyphs(res)[0][1] == "settled"


def test_690400_a_look_up_that_found_nothing_is_the_channels_unknown_group_and_one_that_failed_is_not(tmp_path):
    nothing = settle(tmp_path / "a", PAIR_ROWS, PAIR, ["n1", "n1"], lookup=looked("not_found"))
    assert nothing.texts[1:] == ["她们打的好像是吃鸡", "是的，她们不是叫纯稚吗？"]
    failed = settle(tmp_path / "b", PAIR_ROWS, PAIR, ["n1", "n1"], lookup=looked("failed"))
    assert failed.texts == PAIR_ROWS and glyphs(failed)[0] == ("他们", "open", "no_source")


def test_every_name_of_a_named_object_is_tried_until_one_gives_a_gender(tmp_path):
    from test_entity_lookup import ROWS, Web

    new = [{"id": "n1", "class": "NAMED", "names": ["两个选手", "某某"], "group": "single"}]
    says = {"about": True, "gender": "F", "source": 1, "quote": "某某是一位女性虚拟主播", "why": ""}
    cpa = ScriptCpa(lambda p: says if "查证：这个名字" in p else {"objects": new, "bindings": [{"id": "p001", "object": "n1", "why": ""}]})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = Web(ROWS)
    res = es.settle(ctx, ["某某来了，他笑了"], [], DEFAULTS, lookup=el.make(ctx))
    assert res.texts == ["某某来了，她笑了"] and res.record["objects"][0]["looked_up"] == "found"


# ----- controls ---------------------------------------------------------------------------------------------------------
def test_154540_parents_are_他们_colleagues_stay_她们_and_a_singular_她_is_not_touched(tmp_path):
    rows = ["我妈给我打电话了，我的同事们的家长", "那她们不会过来看吗", "都知道她们在直播", "她就问我在干嘛"]
    new = [{"id": "n1", "class": "FRIEND", "names": ["我的同事们的家长"], "group": "mixed", "group_reason": {"kind": "common", "text": "家长"}},
           {"id": "n2", "class": "COLLAB", "names": ["我的同事们"], "group": "unknown", "group_reason": {"kind": "clip", "cue": 1, "quote": "我的同事们"}},
           {"id": "n3", "class": "FRIEND", "names": ["我妈"], "group": "single", "gender_claim": {"value": "F", "cue": 1, "quote": "我妈"}}]
    res = settle(tmp_path, rows, new, ["n1", "n2", "n3"])
    assert res.texts == ["我妈给我打电话了，我的同事们的家长", "那他们不会过来看吗", "都知道她们在直播", "她就问我在干嘛"]
    assert glyphs(res) == [("他们", "default", ""), ("她们", "open", "guessed_class"), ("她", "settled", "")]


def test_199800_a_group_of_unknown_gender_with_a_quote_for_reason_is_still_她们(tmp_path):
    rows = ["拉拉给给死CP", "拉拉给给死CP，意思是他们都死了吗？"]
    new = [{"id": "n1", "class": "FICTIVE", "names": [], "group": "unknown", "group_reason": {"kind": "clip", "cue": 1, "quote": "拉拉给给死CP"}}]
    res = settle(tmp_path, rows, new, ["n1"])
    assert res.texts[1] == "拉拉给给死CP，意思是她们都死了吗？" and "群体规则 UNKNOWN" in res.record["bindings"][0]["source"]


def test_a_viewers_group_written_他们_stays(tmp_path):
    new = [{"id": "n1", "class": "VIEWERS", "names": ["观众"], "group": "mixed", "group_reason": {"kind": "common", "text": "观众"}}]
    res = settle(tmp_path, ["他们说你们想玩恐怖游戏"], new, ["n1"])
    assert res.texts == ["他们说你们想玩恐怖游戏"] and glyphs(res) == [("他们", "default", "")]


# ----- members the design did not see -------------------------------------------------------------------------------------
def test_unseen_a_couple_called_unknown_is_mixed_and_a_band_of_strangers_is_not(tmp_path):
    couple = [{"id": "n1", "class": "FICTIVE", "names": [], "group": "unknown", "group_reason": {"kind": "clip", "cue": 1, "quote": "那对夫妻"}}]
    assert settle(tmp_path / "a", ["那对夫妻吵架了，她们走了"], couple, ["n1"]).texts == ["那对夫妻吵架了，他们走了"]
    band = [{"id": "n1", "class": "FICTIVE", "names": [], "group": "unknown", "group_reason": {"kind": "clip", "cue": 1, "quote": "路过的人"}}]
    assert settle(tmp_path / "b", ["路过的人看了一眼，他们走了"], band, ["n1"]).texts == ["路过的人看了一眼，她们走了"]


def test_unseen_the_common_kinds_come_from_the_channel_section_not_from_the_code(tmp_path):
    kinds = ep.load_mixed_kinds(step_io.PKG_ROOT)
    assert {"家人", "家长", "观众"} <= set(kinds) and "同事" not in " ".join(kinds)
    assert ep.mixed_kind_in(kinds, "他们的家人") == "家人" and ep.mixed_kind_in(kinds, "同事们") == ""
    other = "- x〔THING=它 HOST=她 COLLAB=她 MIXED=她〕〔MIXEDOF=战友、队友〕\n- y〔NAMED=查证 VIEWERS=它 FRIEND=TA ANON=她 FICTIVE=他 UNKNOWN=TA〕\n"
    assert ep.mixed_kinds(other) == ("战友", "队友") and ep.class_defaults(other)["MIXED"] == "F"
    new = [{"id": "n1", "class": "ANON", "names": [], "group": "unknown", "group_reason": {"kind": "common", "text": "老战友"}}]
    answer = {"objects": new, "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=ScriptCpa(answer))
    res = es.settle(ctx, ["他们来了"], [HOST], {**DEFAULTS, "MIXED": "F"}, kinds=ep.mixed_kinds(other))
    assert res.texts == ["她们来了"]      # 战友 is mixed here and this channel writes mixed 她们


def test_the_group_note_and_open_question_reach_process_lines(tmp_path):
    res = settle(tmp_path, PAIR_ROWS, PAIR, ["n1", "n1"])
    lines = es.process_lines(res.record)
    assert any("群体无出处 1" in ln for ln in lines) and any("群体的性别构成没有能核对的出处" in ln for ln in lines)
    assert json.dumps(res.record, ensure_ascii=False)      # the record stays serialisable
