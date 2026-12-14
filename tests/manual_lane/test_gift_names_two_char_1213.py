"""A two-character gift name rewrites an ordinary thank-you object only on this stream's own gift records (SUB-12; h1213-context-decide 补记三).

Since 补记八 (h1213-gift-sound) a two-character name from the records is no sound-tier name either: it takes a record of this stream
sent within 360 s before the line, by its sender (tests for that: test_gift_names_sound_1213.py).

Witness (Fable, on adc7afc91): of 97 common two-character thank-you objects in 291 sentences the channel table rewrote 主机→足迹,
傻话→撒花, 铁铁→贴贴, 笔芯→比心, 退前→退钱.  Two syllables are too weak a sound: from the channel table alone a name of two
characters neither rewrites nor holds; the stream's gift rows carry it or it is an ordinary word.  Names of three or more are unchanged.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from src.autoslice.manual_lane import gift_names, name_consistency

SHORT = tuple(n for n in gift_names.table_names() if len(n) < 3)
OBJECTS = ("主机 傻话 铁铁 笔芯 退前 支持 关注 推荐 礼物 陪伴 鼓励 守护 弹幕 留言 评论 点赞 投币 收藏 转发 分享 订阅 打赏 陪聊 夜宵 "
           "红包 礼包 惊喜 祝福 问候 安慰 照顾 喜欢 信任 理解 帮助 提醒 关心 爱心 花花 星星 月亮 蛋糕 饮料 奶茶 咖啡 零食 水果 糖果 "
           "热度 人气 能量 力量 鲜花 掌声 笑声 歌声 声音 回复 提问 建议 反馈 纠错 翻译 字幕 剪辑 切片 房管 管理 舰长 提督 总督 粉丝 "
           "老板 大哥 大佬 前辈 朋友 家人 同学 老师 路人 观众 主机 笔记 铁牌 退票 退群 开场 开局 足球 比赛 撒娇 贴图").split()
TEMPLATES = ("谢谢你的{}", "谢谢小明送的{}", "感谢大家的{}")


def _clip(tmp_path, *gifts: str, sender: str = "甲"):
    (tmp_path / "danmaku").mkdir(exist_ok=True)
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(
        [{"t_s": 1.0, "type": "gift", "sender": sender, "text": "", "gift_name": g, "count": 1} for g in gifts], ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(clip_dir=tmp_path, state=SimpleNamespace(data={"clip": {"start_ms": 0, "end_ms": 10000, "hook": ""}}),
                           adapters=SimpleNamespace(cpa=None))


def _doubt(text: str, **extra):
    return {"id": "d001", "cue_id": 1, "current": text, "state": "ADOPT", "final_text": text, "readings": {}, "confidence": "高",
            "affects_meaning": False, "abs_start_ms": 31000, "abs_end_ms": 33000, **extra}


def test_the_real_table_has_these_two_character_names():
    # the table grows with each refresh from the platform's records (44 -> 80 names); these six were the ones of 补记三
    assert {"开球", "撒花", "比心", "贴贴", "足迹", "退钱"} <= set(SHORT)


def test_with_empty_gift_records_an_ordinary_thank_you_object_is_neither_rewritten_nor_held(tmp_path):
    ctx, doubts = _clip(tmp_path), [_doubt("谢谢你的主机")]
    assert name_consistency.resolve(ctx, doubts, [1])["changes"] == []
    assert gift_names.mark(ctx, doubts) == []
    assert doubts[0]["final_text"] == "谢谢你的主机" and "vote_conflicts" not in doubts[0] and "vote_pending" not in doubts[0]


def test_a_name_in_the_gift_records_rewrites_its_near_sound_for_its_sender_in_time(tmp_path):
    ctx, doubts = _clip(tmp_path, "比心", sender="小明"), [_doubt("谢谢小明的笔芯", state="KEEP")]          # the record: 30 s before, from 小明
    record = name_consistency.resolve(ctx, doubts, [1])
    assert doubts[0]["final_text"] == "谢谢小明的比心"
    assert [(c["from"], c["to"], c["spelling_source"]) for c in record["changes"]] == [("笔芯", "比心", "gift_record")]


def test_the_record_decides_only_for_the_names_it_carries(tmp_path):
    ctx, doubts = _clip(tmp_path, "比心", sender="小明"), [_doubt("谢谢小明的主机", state="KEEP")]          # 足迹 is in the table, not in the records
    assert name_consistency.resolve(ctx, doubts, [1])["changes"] == [] and gift_names.mark(ctx, doubts) == []


def test_a_misheard_short_table_name_is_no_evidence_either():
    evidence = [("gift_record", ()), ("gift_table", gift_names.table_names())]
    for heard in ("足记", "比芯", "贴帖", "开求", "退前"):
        found = gift_names.scan(f"谢谢你的{heard}", evidence)
        assert not found.fixes and not found.holds, heard


def test_a_short_record_name_is_rewritten_near_and_a_short_table_name_beside_it_does_not_veto():
    record = ("比心",)
    found = gift_names.scan("谢谢小明的笔芯", [("gift_record", record), ("gift_table", gift_names.table_names())], start_s=31.0,
                            recs=[gift_names.Record(1.0, "小明", "比心")])
    assert [(p.name, p.source) for p in found.fixes] == [("比心", "gift_record")] and not found.holds


def test_three_character_table_names_are_unchanged():
    found = gift_names.scan("谢谢小明的好运永夜", [("gift_record", ()), ("gift_table", gift_names.table_names())])
    assert [(p.name, p.source) for p in found.fixes] == [("好运柚叶", "gift_table")]


def test_a_two_character_table_name_written_right_is_left_alone_and_a_synthetic_table_obeys_the_same_floor():
    assert not gift_names.scan("谢谢小明的比心", [("gift_table", ("比心",))]).fixes
    assert not gift_names.scan("谢谢小明的笔芯", [("gift_table", ("比心",))]).fixes          # from a table, two characters are no evidence
    assert not gift_names.scan("谢谢小明的笔芯", [("gift_record", ("比心",))]).fixes          # nor from the names of the records alone: no record in time from the sender
    assert [p.name for p in gift_names.scan("谢谢小明的笔芯", [("gift_record", ("比心",))], start_s=31.0,
                                            recs=[gift_names.Record(1.0, "小明", "比心")]).fixes] == ["比心"]


def test_the_sweep_of_common_two_character_thank_you_objects_on_the_real_table_rewrites_and_holds_nothing():
    evidence = [("gift_record", ()), ("gift_table", gift_names.table_names())]
    sweep = [t.format(w) for w in dict.fromkeys(OBJECTS) for t in TEMPLATES]
    bad = [(s, f.fixes, f.holds) for s in sweep for f in [gift_names.scan(s, evidence)] if f.fixes or f.holds]
    assert len(sweep) >= 270 and not bad
