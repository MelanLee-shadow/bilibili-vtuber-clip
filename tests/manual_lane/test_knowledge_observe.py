"""A sealed clip is read once for the names it uses that the knowledge graph lacks (knowledge_observe; the channel's request.  Fakes only: no model, no network; the graph is a small fixture."""

from __future__ import annotations

import json

from fakes import FakeRemote, make_ctx

from src.autoslice.knowledge_graph import Graph, Node, Source
from src.autoslice.manual_lane import channel_facts, knowledge_observe as ko, references
from src.autoslice.manual_lane import speaker_v8 as sv

H = sv.HOST
HOST = Node(id="person:主播甲", kind="person", names={"display": "主播甲"}, aliases=("甲甲",), summary="",
            status="accepted", sources=(Source("owner", "test", None),))


class Cpa:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, max_output_tokens=None):
        self.prompts.append(prompt_text)
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0 if self.answer is not None else 1,
                "elapsed_s": 0.1, "stderr_tail": "",
                "response_text": json.dumps({"items": self.answer}, ensure_ascii=False) if self.answer is not None else ""}


def _clip(tmp_path, monkeypatch, cid, date, answer, lines, *, reviewed=True):
    monkeypatch.setattr(ko, "graph", lambda: Graph([HOST], []))
    seeds = []
    monkeypatch.setattr(references, "offer_seeds", seeds.extend)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=Cpa(answer))
    ctx.session["recording_date"] = date
    ctx.state.data["clip"]["cid"] = cid
    (ctx.clip_dir / "speaker").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "speaker/speaker.srt").write_text("\n\n".join(
        f"{i}\n00:00:0{i},000 --> 00:00:0{i + 1},000\n[{who}] {text}" for i, (who, text) in enumerate(lines, 1)) + "\n",
        encoding="utf-8")
    if reviewed:
        seal = ctx.clip_dir / "pkg/review_manifest.json"
        seal.parent.mkdir(parents=True, exist_ok=True)
        seal.write_text("{}\n", encoding="utf-8")
        ctx.state.record("review", ok=True, reason="", products={"review_manifest": str(seal)}, cpa=[], note="")
    return ctx, seeds


ALIAS = {"type": "alias", "name": "李李", "of": "person:主播甲", "why": "观众对着她叫", "quotes": ["李李你好"]}
WORK = {"type": "entity", "name": "后会友期", "kind": "work", "why": "她在看的节目", "quotes": ["今天看后会友期"]}
LINES = [(H, "李李你好"), (H, "今天看后会友期"), (H, "甲甲来了"), (H, "谢谢小红的舰长")]


def test_names_are_kept_only_with_quotes_that_hold_them_and_only_after_the_review(tmp_path, monkeypatch):
    known = {"type": "alias", "name": "甲甲", "of": "person:主播甲", "quotes": ["甲甲来了"]}        # already a spelling
    no_node = {"type": "alias", "name": "小乙", "of": "person:没有这个人", "quotes": ["李李你好"]}
    invented = {"type": "entity", "name": "不存在的节目", "kind": "work", "quotes": ["今天看不存在的节目"]}
    elsewhere = {"type": "entity", "name": "火锅", "kind": "term", "quotes": ["李李你好"]}       # quote lacks the name
    viewer = {"type": "entity", "name": "小红", "kind": "person", "quotes": ["谢谢小红的舰长"]}   # a viewer thanked
    ctx, seeds = _clip(tmp_path, monkeypatch, "clip", "2026-11-01", [ALIAS, WORK, known, no_node, invented, elsewhere, viewer],
                       LINES)
    line = ko.after_run(ctx)
    assert "「李李」是「主播甲」的另一个叫法" in line and "后会友期" in line
    assert all(word not in line for word in ("甲甲」是", "小乙", "不存在的节目", "火锅", "小红"))
    rows = ko.load(ko.persona_observe.task_of(ctx))
    assert [(r["type"], r["name"]) for r in rows] == [("alias", "李李"), ("entity", "后会友期")]
    assert rows[0]["of"] == "person:主播甲" and rows[1]["kind"] == "work"
    assert rows[0]["witnesses"] == [{"cid": "clip", "recording_date": "2026-11-01", "quotes": ["李李你好"]}]
    assert [s["name"] for s in seeds] == ["李李", "后会友期"]                    # the crawler gets them as seeds
    assert "person:主播甲：主播甲、甲甲" in ctx.adapters.cpa.prompts[0]          # the model sees what the graph has
    assert ko.after_run(ctx) == "" and len(ctx.adapters.cpa.prompts) == 1      # a clip is read once
    unreviewed, _ = _clip(tmp_path / "u", monkeypatch, "clip", "2026-11-01", [ALIAS], LINES, reviewed=False)
    assert ko.after_run(unreviewed) == "" and unreviewed.adapters.cpa.prompts == []


def test_a_failed_call_is_said_and_the_clip_is_read_next_time(tmp_path, monkeypatch):
    ctx, _ = _clip(tmp_path, monkeypatch, "clip", "2026-11-01", None, LINES)
    assert "模型没有回答" in ko.after_run(ctx) and not (ctx.clip_dir / ko.MARK).exists()


def _chat(ctx, *rows):
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(list(rows), ensure_ascii=False), encoding="utf-8")


def test_a_name_only_the_subtitles_bear_out_stays_in_the_file_and_out_of_the_prompts(tmp_path, monkeypatch):
    """Replaces the first half of test_a_name_two_sessions_bear_out_reaches_the_subtitle_agent (维护者/11: the
    finished subtitles are a model's writing, two sessions of them prove nothing).  Kept: a clip is one witness per
    session and the row accumulates them."""
    first, _ = _clip(tmp_path, monkeypatch, "clip", "2026-11-01", [ALIAS], LINES)
    ko.after_run(first)
    task = ko.persona_observe.task_of(first)
    first.session["recording_date"], first.state.data["clip"]["cid"] = "2026-11-02", "clip-b"
    (first.clip_dir / ko.MARK).unlink()
    ko.after_run(first)
    rows = ko.load(task)
    assert len(rows) == 1 and [w["recording_date"] for w in rows[0]["witnesses"]] == ["2026-11-01", "2026-11-02"]
    assert ko.sessions(rows[0]) == 2 and ko.lines(task) == [] and channel_facts.observed(task) == ""


def test_a_name_viewers_typed_in_two_sessions_reaches_the_subtitle_agent(tmp_path, monkeypatch):
    first, _ = _clip(tmp_path, monkeypatch, "clip", "2026-11-01", [ALIAS], LINES)
    _chat(first, {"t_s": 1.0, "text": "李李晚上好", "sender": "观众一"}, {"t_s": 2.0, "text": "[某某_大笑]", "sender": "观众二"})
    ko.after_run(first)
    task = ko.persona_observe.task_of(first)
    assert ko.lines(task) == [] and channel_facts.observed(task) == ""      # one session, one viewer: not enough yet
    first.session["recording_date"], first.state.data["clip"]["cid"] = "2026-11-02", "clip-b"
    _chat(first, {"t_s": 1.0, "text": "李李你好呀", "sender": "观众二"})
    (first.clip_dir / ko.MARK).unlink()
    ko.after_run(first)
    assert ko.lines(task) == ["- 「李李」是「主播甲」的另一个叫法（2 场直播的切片里出现过，有人手打的字为证，尚未审定）"]
    assert "「李李」是「主播甲」的另一个叫法" in channel_facts.for_subtitles(task)


def test_a_name_with_little_typed_evidence_is_a_lead_only_where_this_clip_has_it(tmp_path, monkeypatch):
    ctx, _ = _clip(tmp_path, monkeypatch, "clip", "2026-11-01", [ALIAS], LINES)
    _chat(ctx, {"t_s": 1.0, "text": "李李晚上好", "sender": "观众一"})
    ko.after_run(ctx)
    task = ko.persona_observe.task_of(ctx)
    assert ko.lines(task) == []
    [line] = ko.lines(task, here=["今天李李来了"])
    assert "候选" in line and "不据此改字" in line


def test_a_name_that_differs_only_in_case_is_one_observation_and_emote_codes_are_not_chat(tmp_path, monkeypatch):
    task = tmp_path / "task"
    ko.add_observed(task, [{"type": "entity", "name": "doro", "kind": "term", "quotes": ["a doro"]}], {"cid": "a", "recording_date": "d1"})
    ko.add_observed(task, [{"type": "entity", "name": "Doro", "kind": "term", "quotes": ["a Doro"]}], {"cid": "b", "recording_date": "d2"})
    [row] = ko.load(task)
    assert row["name"] == "doro" and ko.sessions(row) == 2
    ctx, _ = _clip(tmp_path / "c", monkeypatch, "clip", "2026-11-01", None, LINES)
    _chat(ctx, {"t_s": 1.0, "text": "[李李_大笑]你好"}, {"t_s": 2.0, "text": "[李李_大笑]"})
    assert ko.chat(ctx) == ["你好"] and ko.chat_typed(ctx, "李李") == []


def test_a_name_the_viewers_use_only_in_the_chat_is_kept_from_the_chat(tmp_path, monkeypatch):
    # 907000 (11-14): the subtitles said "lily" (what ASR heard), the chat said 「李李」; reading the subtitles only, the
    # graph never learnt her nickname.  A chat quote stands only when it is one chat line, letter for letter.
    chat_alias = {"type": "alias", "name": "甲宝", "of": "person:主播甲", "why": "SC 对着她这样叫", "quotes": ["甲宝晚上好"]}
    joined = {"type": "entity", "name": "乙乙乙", "kind": "term", "why": "x", "quotes": ["晚上好乙乙乙"]}  # spans two lines
    ctx, _ = _clip(tmp_path, monkeypatch, "clip", "2026-11-01", [chat_alias, joined], [(H, "lily 你好")])
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps([
        {"t_s": 1.0, "text": "甲宝晚上好", "type": "sc", "sender": "观众丙"}, {"t_s": 2.0, "text": "乙乙乙"},
        {"t_s": 3.0, "text": "舰长", "type": "guard", "sender": "观众丁"}], ensure_ascii=False), encoding="utf-8")
    line = ko.after_run(ctx)
    assert "「甲宝」是「主播甲」的另一个叫法" in line and "乙乙乙" not in line
    prompt = ctx.adapters.cpa.prompts[0]
    assert "甲宝晚上好" in prompt and "观众丙" not in prompt and "舰长" not in prompt.split("醒目留言（")[-1]


def test_sealed_clips_harvest_mishearings_and_promote_after_two_sessions(tmp_path, monkeypatch):
    node = Node(id="community:abc", kind="community", names={"display": "abc", "subtitle": "abc"},
                aliases=(), summary="", status="accepted", sources=(Source("owner", "test", None),))
    monkeypatch.setattr(ko, "graph", lambda: Graph([node], []))
    monkeypatch.setattr(references, "offer_seeds", lambda _s: None)
    task_dir = tmp_path / "shared-task"
    monkeypatch.setattr(ko.persona_observe, "task_of", lambda _c: task_dir)
    for idx, (cid, day) in enumerate([("clip-one", "2010-05-01"), ("clip-two", "2010-05-02")], 1):
        ctx = make_ctx(tmp_path / cid, remote=FakeRemote(), cpa=Cpa([]))
        ctx.session["recording_date"] = day
        ctx.state.data["clip"]["cid"] = cid
        (ctx.clip_dir / "speaker").mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "speaker/speaker.srt").write_text(
            f"1\n00:00:01,000 --> 00:00:03,000\n[{H}] 然后abc账号已封禁\n", encoding="utf-8"
        )
        (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "subs/doubts.json").write_text(json.dumps([{
            "id": "d001",
            "final_text": "然后abc账号已封禁",
            "readings": {"bcut": "然后请问熊账号已封禁", "jianying": "然后请问熊账号已封禁"},
        }], ensure_ascii=False), encoding="utf-8")
        seal = ctx.clip_dir / "pkg/review_manifest.json"
        seal.parent.mkdir(parents=True, exist_ok=True)
        seal.write_text("{}\n", encoding="utf-8")
        ctx.state.record("review", ok=True, reason="", products={"review_manifest": str(seal)}, cpa=[], note="")
        ko.after_run(ctx)
        if idx == 1:
            assert ko.observed_mishearing_pairs(task_dir) == []
        else:
            promoted = ko.observed_mishearing_pairs(task_dir)
            assert len(promoted) == 1 and promoted[0]["misheard"] == "请问熊" and promoted[0]["standard"] == "abc"
