"""Local vote regressions derived from the 75-clip replay; no provider calls."""

import pytest

from src.autoslice.manual_lane import playbook_vote as vote
from test_vote_regressions_1202 import row, three_with_lead


def samples(repeated, lead_word, other_word, occurrences=6):
    def sample(word, tail_a, tail_b):
        rows = [row(i, f"第{i}次说{repeated}吧") for i in range(1, occurrences + 1)]
        rows += [row(occurrences + 1, f"这次叫{word}吧"), row(occurrences + 2, tail_a), row(occurrences + 3, tail_b)]
        return rows
    return [sample(lead_word, "他们刚才走到了院子", "那我们就在这里等着吧"),
            sample(other_word, "他们刚才走到了院子", "那我们就去门口等着呀"),
            sample(other_word, "他们昨天跑去了楼下", "那我们就在这里等着吧")]


def test_replay_paired_punctuation_witness_still_records_the_refused_insertion():
    lead = "那“小”可以是小，也可以是小李呀，"
    rows, record = vote.merge(three_with_lead(lead, "那以是“小”可以是小，也可以是小李呀，"))
    assert rows[0]["final_text"] == lead
    assert any(u["from"] == "" and u["to"] == "以是" and "paired" in u["why"] for u in record["unapplied"])


@pytest.mark.parametrize(("repeated", "first", "second"), [
    ("一会儿", "一会儿", "一会"), ("了一个", "了一个", "了个"),
    ("我也不", "我也不", "我不"), ("直播间", "这直播间", "直播间"),
    ("他点进", "他点进", "他点进是"), ("听的歌", "听的歌", "听的"),
    ("蚂蟥", "蚂蟥", "蚂蝗"), ("蚂蟥吗", "蚂蟥吗", "蚂蝗吗"),
    ("对了", "对了", "对的"), ("的嘛", "的嘛", "的吗"),
    ("空心菜了", "空心菜了", "空心菜的"), ("他们", "她们", "他们"),
    ("旅大联盟", "旅大联盟", "女大联盟"), ("果照", "果照", "裸照"),
])
def test_replay_ordinary_words_and_insertions_do_not_hold(repeated, first, second):
    # The last two had only 4 and 2 occurrences in the recorded replay.
    occurrences = 4 if repeated == "旅大联盟" else 2 if repeated == "果照" else 6
    rows, record = vote.merge(samples(repeated, first, second, occurrences))
    assert record["lead"] == 0
    assert not any(r.get("vote_conflicts") for r in rows)
    assert rows[occurrences]["final_text"] == f"这次叫{second}吧" and record["applied"]


@pytest.mark.parametrize(("name", "other", "occurrences"), [
    ("幽默小轴", "幽默小丑", 6), ("礼豆沙", "李豆沙", 2),
])
def test_repeated_name_or_registered_cp_name_remains_held(name, other, occurrences):
    rows, record = vote.merge(samples(name, name, other, occurrences))
    target = rows[occurrences]
    assert record["lead"] == 0 and target["final_text"] == f"这次叫{name}吧"
    assert target["vote_conflicts"] and record["unapplied"]
    assert {name, other}.issubset(set(target["vote_conflicts"][0]["candidates"]))


@pytest.mark.parametrize(("occurrences", "held"), [(2, False), (4, False), (5, True)])
def test_unregistered_name_requires_five_other_mentions_in_three_cues(occurrences, held):
    rows, _record = vote.merge(samples("茉莉", "茉莉", "魔力", occurrences))
    assert bool(rows[occurrences].get("vote_conflicts")) is held


def test_many_mentions_in_only_two_other_cues_do_not_promote_a_new_name():
    def sample(word, a, b):
        return [row(1, "茉莉，茉莉，茉莉来了"), row(2, "茉莉，茉莉，茉莉说话"),
                row(3, f"我们能成为{word}吗"), row(4, a), row(5, b)]
    runs = [sample("茉莉", "他们刚才走到了院子", "那我们就在这里等着吧"),
            sample("魔力", "他们刚才走到了院子", "那我们就去门口等着呀"),
            sample("魔力", "他们昨天跑去了楼下", "那我们就在这里等着吧")]
    rows, record = vote.merge(runs)
    assert record["lead"] == 0 and not any(r.get("vote_conflicts") for r in rows)


def test_missing_phonetics_does_not_create_a_hold(monkeypatch):
    from src.autoslice.manual_lane import name_match

    monkeypatch.setattr(name_match, "raw_pinyin", lambda _text: None)
    rows, record = vote.merge(samples("幽默小轴", "幽默小轴", "幽默小丑"))
    assert record["lead"] == 0 and not any(r.get("vote_conflicts") for r in rows)
    assert "幽默小丑" in rows[6]["final_text"]
