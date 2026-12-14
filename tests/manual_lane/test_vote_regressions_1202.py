"""Regression witnesses for post-agent voting; no model or external services."""

import copy
import json

import pytest

from src.autoslice.manual_lane import doubt_policy, playbook_step3 as pb, playbook_vote as vote, step3_subtitles
from test_playbook_vote import _clip
from agent_fakes import AgentCpa


def row(number, text, **extra):
    return {"id": f"d{number:03d}", "final_text": text, "drop": False, "state": "ADOPT", "reason": "已核对", **extra}


def recurring(name):
    return [row(1, f"今天{name}来了"), row(2, f"刚才{name}说话"),
            row(4, f"再说一次{name}"), row(5, f"{name}刚出场"), row(6, f"{name}已经到了")]


def uncounted(rows):
    """The rows without the two-run agreement count (`runs_same`), to compare wording with a run's own rows."""
    return [{k: v for k, v in r.items() if k != "runs_same"} for r in rows]


def three_with_lead(first, second):
    lead = [row(1, first), row(2, "他们刚才走到了院子"), row(3, "那我们就在这里等着吧")]
    other1 = [row(1, second), row(2, "他们刚才走到了院子"), row(3, "那我们就去门口等着呀")]
    other2 = [row(1, second), row(2, "他们昨天跑去了楼下"), row(3, "那我们就在这里等着吧")]
    return [lead, other1, other2]


@pytest.mark.parametrize(("lead", "alternative"), [
    ("那“小”可以是小，也可以是小李呀，", "那其实“小”可以是小，也可以是小李呀，"),
    ("这本《灯塔》很好看", "这本新买的《灯塔》很好看"),
    ("这本'灯塔'很好看", "这本新买的'灯塔'很好看"),
])
def test_majority_never_moves_a_paired_fragment(lead, alternative):
    rows, record = vote.merge(three_with_lead(lead, alternative))
    assert record["lead"] == 0
    # Either the original lead survives and the rejected patch is explained, or an authentic complete wording wins.
    assert rows[0]["final_text"] in (lead, alternative)
    if rows[0]["final_text"] == lead:
        assert record["unapplied"] and record["unapplied"][0]["why"]


@pytest.mark.parametrize(("name", "other"), [("幽默小轴", "幽默小丑"), ("茉莉", "魔力")])
def test_repeated_clip_name_disagreement_is_held_for_audio(name, other):
    def sample(spelling, a, b):
        support = recurring(name)
        return [*support[:2], row(3, f"我们能成为{spelling}吗", confidence="高", affects_meaning=False),
                *support[2:], row(7, a), row(8, b)]

    lead = sample(name, "他们刚才走到了院子", "那我们就在这里等着吧")
    other1 = sample(other, "他们刚才走到了院子", "那我们就去门口等着呀")
    other2 = sample(other, "他们昨天跑去了楼下", "那我们就在这里等着吧")
    rows, record = vote.merge([lead, other1, other2])
    assert record["lead"] == 0
    assert rows[2]["final_text"] == lead[2]["final_text"]
    assert rows[2]["vote_conflicts"]
    candidates = {c for conflict in rows[2]["vote_conflicts"] for c in conflict["candidates"]}
    assert any(c in name for c in candidates) and any(c in other for c in candidates)
    assert record["unapplied"]


def test_ordinary_typo_still_votes_and_two_runs_do_not_change():
    runs = three_with_lead("我们明天去公圆玩", "我们明天去公园玩")
    rows, record = vote.merge(runs)
    assert record["lead"] == 0 and rows[0]["final_text"] == "我们明天去公园玩"
    assert record["applied"]
    two, record = vote.merge(copy.deepcopy(runs[:2]))                # two runs: no majority patch, agreement counted
    assert uncounted(two) == runs[0] and not record["applied"]
    assert [r["runs_same"] for r in two] == [1, 2, 1]


def test_paired_part_cannot_be_partially_mutated():
    source = row(1, "先看（新灯塔）再出发", parts=[{"text": "先看（新灯塔）"}, {"text": "再出发"}])
    before = copy.deepcopy(source)
    assert "paired" in vote._patch(source, 3, 4, "旧")
    assert source == before


def test_an_english_apostrophe_is_not_treated_as_an_open_quote():
    source = row(1, "It's我的猫")
    assert vote._patch(source, 5, 6, "狗") == ""
    assert source["final_text"] == "It's我的狗"


def test_conflict_is_detected_when_the_lead_itself_has_the_nonrepeated_spelling():
    def sample(target, a, b):
        support = recurring("幽默小轴")
        return [*support[:2], row(3, f"我们能成为幽默小{target}吗"), *support[2:], row(7, a), row(8, b)]
    lead = sample("丑", "他们刚才走到了院子", "那我们就在这里等着吧")
    b = sample("轴", "他们刚才走到了院子", "那我们就在这里等着呀")
    c = sample("轴", "他们刚才走进了院子", "那我们就在这里等着吧")
    rows, record = vote.merge([lead, b, c])
    assert record["lead"] == 0 and rows[2]["final_text"] == lead[2]["final_text"]
    assert rows[2]["vote_conflicts"][0]["repeated"] in "幽默小轴"


def test_name_disagreement_is_held_even_when_the_lead_already_has_the_majority():
    def sample(spelling, a, b):
        support = recurring("茉莉")
        return [*support[:2], row(3, f"我们能成为{spelling}吗"), *support[2:], row(7, a), row(8, b)]
    lead = sample("茉莉", "他们刚才走到了院子", "那我们就在这里等着吧")
    b = sample("茉莉", "他们刚才走到了院子", "那我们就去门口等着呀")
    c = sample("魔力", "他们昨天跑去了楼下", "那我们就在这里等着吧")
    rows, record = vote.merge([lead, b, c])
    assert record["lead"] == 0 and rows[2]["final_text"] == lead[2]["final_text"]
    assert rows[2]["vote_conflicts"] and not record["applied"]
    two, _record = vote.merge([lead, c])
    assert uncounted(two) == lead and all("vote_conflicts" not in r for r in two)
    assert two[2]["runs_same"] == 1                                   # the two runs differ on the name: not settled by count


def test_name_repeated_by_other_majority_patches_is_also_protected():
    def sample(name, target, a, b):
        return [row(i, f"这句{i}说{name}") for i in range(1, 6)] + [row(6, f"我们能成为{target}吗"), row(7, a), row(8, b)]
    a, b = "甲乙丙丁戊己庚辛壬癸", "子丑寅卯辰巳午未申酉"
    lead = sample("茉里", "茉莉", a, b)
    b_run = sample("茉莉", "魔力", a, b[::-1])
    c_run = sample("茉莉", "魔力", a[::-1], b)
    rows, record = vote.merge([lead, b_run, c_run])
    assert record["lead"] == 0
    assert all("茉莉" in r["final_text"] for r in rows[:6])
    assert rows[5]["vote_conflicts"] and record["unapplied"]


def test_missing_pinyin_does_not_put_a_repeated_term_on_hold(monkeypatch):
    from src.autoslice.manual_lane import name_match

    monkeypatch.setattr(name_match, "raw_pinyin", lambda _text: None)
    def sample(spelling, a, b):
        support = recurring("茉莉")
        return [*support[:2], row(3, f"我们能成为{spelling}吗"), *support[2:], row(7, a), row(8, b)]
    lead = sample("茉莉", "他们刚才走到了院子", "那我们就在这里等着吧")
    b = sample("魔力", "他们刚才走到了院子", "那我们就去门口等着呀")
    c = sample("魔力", "他们昨天跑去了楼下", "那我们就在这里等着吧")
    rows, record = vote.merge([lead, b, c])
    assert rows[2]["final_text"] == "我们能成为魔力吗" and record["applied"]
    assert not any(r.get("vote_conflicts") for r in rows)


def test_name_disagreement_crossing_lead_cues_holds_both_cues():
    def sample(first, second, a, b):
        return [row(1, "今天茉莉来了"), row(2, "刚才茉莉说话"), row(3, f"我们能成为{first}"), row(4, f"{second}吗"),
                row(5, "再说一次茉莉"), row(6, "茉莉刚出场"), row(7, "茉莉已经到了"), row(8, a), row(9, b)]
    lead = sample("茉", "莉", "他们刚才走到了院子", "那我们就在这里等着吧")
    b = sample("魔", "力", "他们刚才走到了院子", "那我们就去门口等着呀")
    c = sample("魔", "力", "他们昨天跑去了楼下", "那我们就在这里等着吧")
    rows, record = vote.merge([lead, b, c])
    assert record["lead"] == 0 and [r["final_text"] for r in rows[2:4]] == ["我们能成为茉", "莉吗"]
    assert all(r["vote_conflicts"] for r in rows[2:4]) and record["unapplied"]


@pytest.mark.parametrize(("lead_name", "other_name"), [("茉莉花", "茉花"), ("茉花", "茉莉花")])
def test_repeated_name_with_a_dropped_syllable_follows_majority(lead_name, other_name):
    def sample(target, a, b):
        return [row(1, "今天茉莉花来了"), row(2, "刚才茉莉花说话"), row(3, f"这次叫她{target}吗"), row(4, a), row(5, b)]
    lead = sample(lead_name, "他们刚才走到了院子", "那我们就在这里等着吧")
    b = sample(other_name, "他们刚才走到了院子", "那我们就去门口等着呀")
    c = sample(other_name, "他们昨天跑去了楼下", "那我们就在这里等着吧")
    rows, record = vote.merge([lead, b, c])
    assert record["lead"] == 0 and rows[2]["final_text"] == f"这次叫她{other_name}吗"
    assert not any(r.get("vote_conflicts") for r in rows) and record["applied"]


@pytest.mark.parametrize("fallback", [False, True])
def test_real_step3_carries_vote_candidates_into_the_doubt_table(tmp_path, monkeypatch, fallback):
    names = ["今天幽默小轴来了", "刚才幽默小轴说话", "我们能成为幽默小轴吗", "再说一次幽默小轴",
             "幽默小轴刚出场", "幽默小轴已经到了", "他们刚才走到了院子", "那我们就在这里等着吧"]
    def make_rows(texts):
        return [row(i, text, confidence="高", affects_meaning=False) for i, text in enumerate(texts, 1)]
    b = [*names[:2], "我们能成为幽默小丑吗", *names[3:7], "那我们就在这里等着呀"]
    c = [*names[:2], "我们能成为幽默小丑吗", *names[3:6], "他们刚才走进了院子", names[7]]
    samples = {"": make_rows(names), "b": make_rows(b), "c": make_rows(c)}
    ctx = _clip(tmp_path, monkeypatch, AgentCpa([]))
    srt = "\n".join(f"{i}\n00:00:{3 * (i - 1):02},000 --> 00:00:{3 * i:02},000\n{text}\n"
                    for i, text in enumerate(names, 1))
    for source in ("bcut", "jianying"):
        (ctx.clip_dir / f"asr/{source}.srt").write_text(srt, encoding="utf-8")

    def fake_execute(agent, finish=False):
        assert not finish
        agent.trace["events"].append({"event": "cpa_result", "call_id": "fake-final"})
        agent.trace["status"] = "COMPLETE"
        agent.trace["wall_seconds"] = 0
        return copy.deepcopy(samples[agent.tag])

    monkeypatch.setattr(pb._Agent, "execute", fake_execute)
    if fallback:
        monkeypatch.setattr(pb._Agent, "unreleasable", lambda _self, _rows: [{"why": "synthetic layout failure"}])
    monkeypatch.setattr(pb.parallel, "fixed_limit", lambda _provider: 2)
    outcome = step3_subtitles._step3_body(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    target = next(d for d in doubts if d["id"] == "d003")
    assert target["final_text"] == names[2] and target["confidence"] == "高" and target["affects_meaning"] is False
    assert doubt_policy.is_hold(target) and target["vote_pending"]
    assert {c["text"] for c in target["candidates"]}.issuperset({"幽默小轴", "幽默小丑"})
    record = json.loads((ctx.clip_dir / "subs/agent-vote.json").read_text(encoding="utf-8"))
    assert ("fallback_to_lead" in record) is fallback
