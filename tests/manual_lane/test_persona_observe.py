"""A sealed clip is read once for what it shows of the host (persona_observe; owner,).
Fakes only: no model, no network."""

from __future__ import annotations

import json

from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import channel_facts, persona_observe as po
from src.autoslice.manual_lane import speaker_v8 as sv

H, G = sv.HOST, sv.GUEST_LABEL


class Cpa:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, max_output_tokens=None):
        self.prompts.append(prompt_text)
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0 if self.answer is not None else 1, "elapsed_s": 0.1,
                "response_text": json.dumps({"traits": self.answer}, ensure_ascii=False) if self.answer is not None else "",
                "stderr_tail": ""}


def _clip(tmp_path, cid, date, answer, lines, *, reviewed=True):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=Cpa(answer))
    ctx.session["recording_date"] = date
    (ctx.clip_dir / "speaker").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "speaker/speaker.srt").write_text("\n\n".join(
        f"{i}\n00:00:0{i},000 --> 00:00:0{i + 1},000\n[{who}] {text}" for i, (who, text) in enumerate(lines, 1)) + "\n", encoding="utf-8")
    if reviewed:
        seal = ctx.clip_dir / "pkg/review_manifest.json"
        seal.parent.mkdir(parents=True, exist_ok=True)
        seal.write_text("{}\n", encoding="utf-8")
        ctx.state.record("review", ok=True, reason="", products={"review_manifest": str(seal)}, cpa=[], note="")
    return ctx


TRAIT = {"statement": "她把自己叫作小熊。", "kind": "自称", "quotes": ["可以教教小熊吗"]}
LINES = [(H, "可以教教小熊吗"), (G, "视频里的人说小熊真可爱"), (H, "今天吃了火锅")]


def test_a_trait_is_kept_only_with_her_own_words_and_only_after_the_review(tmp_path):
    not_hers = {"statement": "她觉得小熊可爱。", "kind": "立场", "quotes": ["视频里的人说小熊真可爱"]}
    invented = {"statement": "她喜欢跑步。", "kind": "喜好", "quotes": ["我每天都跑步"]}
    ctx = _clip(tmp_path, "clip", "2026-11-01", [TRAIT, not_hers, invented], LINES)
    line = po.after_run(ctx)
    assert "她把自己叫作小熊。" in line and "跑步" not in line and "觉得小熊可爱" not in line
    rows = po.load(po.task_of(ctx))
    assert [r["statement"] for r in rows] == ["她把自己叫作小熊。"]
    assert rows[0]["witnesses"] == [{"cid": "clip", "recording_date": "2026-11-01", "quotes": ["可以教教小熊吗"],
                                     "checked_self_quote": True}]
    assert po.after_run(ctx) == "" and len(ctx.adapters.cpa.prompts) == 1          # a clip is read once
    unreviewed = _clip(tmp_path / "u", "clip", "2026-11-01", [TRAIT], LINES, reviewed=False)
    assert po.after_run(unreviewed) == "" and unreviewed.adapters.cpa.prompts == []


def test_what_the_persona_already_says_is_not_observed_again(tmp_path, monkeypatch):
    monkeypatch.setattr(channel_facts, "spoken", lambda text=None: "- 自称：她把自己叫作小熊")
    ctx = _clip(tmp_path, "clip", "2026-11-01", [TRAIT], LINES)
    assert "没有人设里还没有的稳定特点" in po.after_run(ctx) and po.load(po.task_of(ctx)) == []


def test_a_failed_call_is_said_and_the_clip_is_read_next_time(tmp_path):
    ctx = _clip(tmp_path, "clip", "2026-11-01", None, LINES)
    assert "模型没有回答" in po.after_run(ctx) and not (ctx.clip_dir / po.MARK).exists()


def test_a_trait_two_sessions_bear_out_reaches_the_readers_of_the_channel_facts(tmp_path):
    first = _clip(tmp_path, "clip", "2026-11-01", [TRAIT], LINES)
    po.after_run(first)
    task = po.task_of(first)
    assert po.lines(task) == [] and channel_facts.observed(task) == ""                       # one session is not enough
    again = dict(TRAIT, statement="她把自己叫做小熊")                                          # the same trait in other words
    first.session["recording_date"], first.state.data["clip"]["cid"] = "2026-11-02", "clip-b"     # another clip of another session
    first.adapters.cpa.answer = [again]
    (first.clip_dir / po.MARK).unlink()
    po.after_run(first)
    rows = po.load(task)
    assert len(rows) == 1 and [w["recording_date"] for w in rows[0]["witnesses"]] == ["2026-11-01", "2026-11-02"]
    assert po.lines(task) == ["- 她把自己叫作小熊。（2 场直播的切片里出现过，尚未审定）"]
    block = channel_facts.for_subtitles(task)
    assert channel_facts.OBSERVED_HEAD in block and "她把自己叫作小熊。" in block and block.startswith(channel_facts.SUBTITLE_NOTE)
    assert channel_facts.OBSERVED_HEAD not in channel_facts.for_subtitles()


def test_a_disputed_name_and_a_readout_cannot_create_a_self_name(tmp_path):
    other = {"statement": "她爱吃火锅。", "kind": "喜好", "quotes": ["今天吃了火锅"]}
    phrase = TRAIT["quotes"][0]
    for i, (who, text, extra) in enumerate([
        (H, phrase, {"confidence": "低", "runs_same": 3, "affects_meaning": False}),
        (H, phrase, {"noun_questions": [{"kind": "person", "text": "小熊"}]}),
        (H, phrase, {"state": "UNRESOLVED"}), (H, phrase, {"read_aloud": True}),
        (H, f"他刚刚说「{phrase}」", {}), ("同行者", phrase, {}),
    ]):
        ctx = _clip(tmp_path / str(i), "clip", "2026-11-01", [TRAIT, other], [(who, text), LINES[-1]])
        path = ctx.clip_dir / "subs/doubts.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps([{"id": "d001", "final_text": text, **extra}]))
        po.after_run(ctx)
        assert [r["statement"] for r in po.load(po.task_of(ctx))] == [other["statement"]]


def test_old_unchecked_self_names_cannot_feed_a_later_or_resumed_run(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, "clip", "2026-11-03", [], LINES)
    task = po.task_of(ctx)
    witnesses = [{"cid": str(i), "recording_date": f"2026-11-0{i}"} for i in (1, 2)]
    rows = [dict(TRAIT, witnesses=witnesses), {"statement": "她喜欢烤栗子。", "kind": "喜好", "witnesses": witnesses}]
    (task / po.FILE).parent.mkdir(exist_ok=True)
    (task / po.FILE).write_text(json.dumps(rows))
    monkeypatch.setattr(channel_facts, "spoken", lambda: "她也叫云豆。")
    frozen = "\n".join(f"- {r['statement']}（2 场直播的切片里出现过，尚未审定）" for r in rows)
    for seen in (None, frozen):
        block = channel_facts.for_subtitles(task, seen)
        assert TRAIT["statement"] not in block and "烤栗子" in block and "她也叫云豆。" in block
    po.after_run(ctx)
    assert TRAIT["statement"] not in ctx.adapters.cpa.prompts[0] and po.load(task) == rows


def test_similar_claims_about_different_names_cannot_corroborate_each_other(tmp_path):
    first = dict(TRAIT, statement="她也会把自己叫作「小熊」。")
    other = dict(TRAIT, statement="她也会把自己叫作「小雄」。")
    ctx = _clip(tmp_path, "clip", "2026-11-01", [first, other], LINES)
    po.after_run(ctx)
    task = po.task_of(ctx)
    assert [r["statement"] for r in po.load(task)] == [first["statement"]]
    (ctx.clip_dir / po.MARK).unlink()
    ctx.session["recording_date"], ctx.state.data["clip"]["cid"] = "2026-11-02", "clip-b"
    ctx.adapters.cpa.answer = [dict(other, quotes=["可以教教小雄吗"])]
    path = ctx.clip_dir / "speaker/speaker.srt"
    path.write_text(path.read_text().replace("小熊", "小雄"))
    po.after_run(ctx)
    assert len(po.load(task)) == 2 and po.lines(task) == []


def test_self_name_needs_an_identifiable_name_in_the_actual_quote(tmp_path):
    other = {"statement": "她爱吃火锅。", "kind": "喜好", "quotes": ["今天吃了火锅"]}
    claims = [dict(TRAIT, statement="她把自己叫作小雄。"), dict(TRAIT, statement="她有时会用昵称。"), other]
    ctx = _clip(tmp_path, "clip", "2026-11-01", claims, LINES)
    po.after_run(ctx)
    assert [r["statement"] for r in po.load(po.task_of(ctx))] == [other["statement"]]
    for claim in claims[:2]:
        old = dict(claim, witnesses=[{"checked_self_quote": True, "recording_date": "2026-11-01", "quotes": claim["quotes"]}])
        assert po._session_count(old) == 0
