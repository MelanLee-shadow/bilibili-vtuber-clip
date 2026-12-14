"""Homophone spellings are decided by text; these tests use only fake providers."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

from agent_fakes import AgentCpa
from src.autoslice.manual_lane import doubt_policy, graph_context, normalize, playbook_step3 as pb, playbook_vote as vote
from src.autoslice.manual_lane import read_aloud_copy, spelling_doubts, stage_package, step3_subtitles, wide_held, writing_canon
from src.autoslice.manual_lane.layout import layout
from src.autoslice.manual_lane.runner import StepOutcome, run_clip
from test_review_doubt_authority import _answer, _row, _runner
from test_review_once import _srt
from test_playbook_vote import _clip
from test_vote_regressions_1202 import row
from test_wide_listen_level import _providers


def _samples(first, second):
    def run(target, a, b):
        return [*(row(i, f"刚才说幽墨小轴第{i}次") for i in range(1, 6)),
                row(6, f"幽墨，幽、{target}", confidence="高", affects_meaning=False),
                row(7, a), row(8, b)]
    return [run(first, "他们刚才走到了院子", "那我们就在这里等着吧"),
            run(second, "他们刚才走到了院子", "那我们就去门口等着呀"),
            run(second, "他们昨天跑去了楼下", "那我们就在这里等着吧")]


def _candidate(text):
    return {"text": text, "source": "multi_run", "sources": ["multi_run"]}


def _canon_would_change_the_quoted_spelling(monkeypatch):
    original = normalize.canon_text
    monkeypatch.setattr(normalize, "canon_text", lambda text: original(text.replace("幽墨小轴", "幽默小轴")))


def _seed_candidate_graph(ctx, tmp_path):
    path = Path(__file__).resolve().parents[1] / "test_community_name_wiki.py"
    spec = importlib.util.spec_from_file_location("fake_wiki_pipeline", path)
    wiki = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wiki)
    repo, graph_root = tmp_path / "wiki-repo", tmp_path / "candidate-graph"
    wiki._make_repo(repo)
    (repo / "prompts").mkdir()
    (repo / wiki.PROMPT).write_bytes((wiki.ROOT / "assets/lidousha" / wiki.PROMPT).read_bytes())
    wiki._write_json(repo / wiki.CONFIG, {"schema_version": "vtuber-slice.community-name-wiki-sources.v1",
                                         "wiki_source_hosts": [wiki.WIKI_HOST], "wiki_page_limit": 4})
    router = wiki.FakeRouter({wiki.JOI_PAGE: f"{wiki.JOI}\n{wiki.NICK_QUOTE}"})
    model = wiki.FakeModel({wiki.NICK_QUOTE: [wiki._nick("幽默小轴")]})
    graph, _ = wiki._crawl((repo, graph_root), router, model)
    alias, = graph.find("幽默小轴")
    edge, = wiki._edges(graph, alias.id, "alias_of")
    assert graph.nodes[edge.to_id].names["display"] == "轴伊Joi" and ("search", wiki.JOI_PAGE) in wiki._sources(edge)
    for rel in ("knowledge/nodes.jsonl", "knowledge/edges.jsonl"):
        ctx.adapters.remote.files[f"{layout().news_graph_root}/{rel}"] = (graph_root / rel).read_bytes()


def test_vote_witness_preserves_spellings_without_an_audio_hold():
    rows, _ = vote.merge(_samples("幽墨小轴", "幽默小轴"))
    target = rows[5]
    assert target.get("vote_conflicts")
    doubt = {"id": "d101", "state": "ADOPT", "current": target["final_text"],
             "final_text": target["final_text"], "confidence": "高", "affects_meaning": False,
             "candidates": []}
    marked = vote.mark_doubt(doubt, target)
    assert {c["text"] for c in marked["candidates"]} >= {"幽墨小轴", "幽默小轴"}
    assert not marked.get("vote_pending") and not doubt_policy.is_hold(marked)


@pytest.mark.parametrize("fallback", [False, True])
def test_three_real_step3_runs_carry_homophone_candidates_to_review(tmp_path, monkeypatch, fallback):
    samples = dict(zip(("", "b", "c"), _samples("幽墨小轴", "幽默小轴"), strict=True))
    ctx = _clip(tmp_path, monkeypatch, AgentCpa([]))
    texts = [r["final_text"] for r in samples[""]]
    source = "\n".join(f"{i}\n00:00:{3 * (i - 1):02},000 --> 00:00:{3 * i:02},000\n{text}\n"
                       for i, text in enumerate(texts, 1))
    for name in ("bcut", "jianying"):
        (ctx.clip_dir / f"asr/{name}.srt").write_text(source, encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 0, "type": "sc", "text": "幽墨小轴"}], ensure_ascii=False), encoding="utf-8")

    def fake_execute(agent, finish=False):
        assert not finish
        agent.trace["events"].append({"event": "cpa_result", "call_id": "fake-final"})
        agent.trace.update(status="COMPLETE", wall_seconds=0)
        return copy.deepcopy(samples[agent.tag])

    monkeypatch.setattr(pb._Agent, "execute", fake_execute)
    monkeypatch.setattr(step3_subtitles.game_sound, "settle", lambda *_args: None)
    monkeypatch.setattr(step3_subtitles.sound_events, "settle", lambda *_args: None)
    monkeypatch.setattr(step3_subtitles, "transcript_cut_mismatch", lambda *_args: None)
    if fallback:
        monkeypatch.setattr(pb._Agent, "unreleasable", lambda _self, _rows: [{"why": "synthetic layout failure"}])
    result = step3_subtitles.step3_subtitles(ctx)
    assert result.ok, (result.reason, result.note)
    assert json.loads((ctx.clip_dir / "subs/entity_settle.json").read_text())["status"] == "settled"      # step 3 settled its pronouns
    target = next(d for d in json.loads((ctx.clip_dir / "subs/doubts.json").read_text()) if d["id"] == "d006")
    assert {c["text"] for c in target["candidates"]} >= {"幽墨小轴", "幽默小轴"}
    assert not target.get("vote_pending") and not doubt_policy.is_hold(target)
    decision = {"id": "d006", "confidence": "高", "affects_meaning": False, "reason": "根据全文选昵称"}
    answer = _answer([decision], fixes={"subtitles": [{"cue_id": 2, "text": "幽墨，幽、幽默小轴"}]})
    review, steps, cpa, _, _ = _runner(tmp_path / "review", monkeypatch, answer, text=target["final_text"], doubt_id="d006")
    (review.clip_dir / "subs/final.srt").write_text(
        _srt([(0, 2, "幽墨小轴"), (3, 5, target["final_text"])]), encoding="utf-8")
    (review.clip_dir / "speaker/speaker.srt").write_text(
        _srt([(0, 2, "[李豆沙] 幽墨小轴"), (3, 5, "[李豆沙] " + target["final_text"])]), encoding="utf-8")
    target.update(cue_id=2, start_s=3.0, end_s=5.0)
    (review.clip_dir / "subs/doubts.json").write_text(json.dumps([target], ensure_ascii=False), encoding="utf-8")
    (review.clip_dir / "danmaku").mkdir(exist_ok=True)
    (review.clip_dir / "danmaku/lines.json").write_bytes((ctx.clip_dir / "danmaku/lines.json").read_bytes())
    _seed_candidate_graph(review, tmp_path / "review")
    calls = _providers(monkeypatch)
    assert run_clip(review, steps).stopped_at is None
    assert "幽默小轴" in (review.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert not calls and cpa.calls == ["review"] and not doubt_policy.is_hold(_row(review))


def test_subtitle_agent_hold_for_an_unseen_homophone_pair_does_not_require_audio():
    doubt = {"id": "d201", "state": "FIT_CONTEXT", "current": "今天见到小宁",
             "final_text": "今天见到小宁", "confidence": "低", "affects_meaning": True,
             "candidates": [_candidate("今天见到小宁"), _candidate("今天见到晓宁")]}
    assert not doubt_policy.is_hold(doubt)
    assert "待音频" not in doubt_policy.hold_label([dict(doubt, vote_pending=True)])


@pytest.mark.parametrize(("texts", "same"), [
    (["幽墨小轴", "幽默小轴"], True), (["今天见到小宁", "今天见到晓宁"], True),
    (["茉莉", "魔力"], False), (["幽默小轴", "幽默小丑"], False),
    (["今天见到小宁", "昨天见到晓宁"], False), (["小宁A", "晓宁B"], False),
    (["小宁", "晓宁", "小明"], False), (["小宁", "小宁"], False),
])
def test_same_pronunciation_uses_tones_and_every_candidate(texts, same):
    assert spelling_doubts.same_pronunciation(texts) is same


def test_missing_pinyin_is_not_claimed_as_a_homophone(monkeypatch):
    monkeypatch.setattr(spelling_doubts.name_match, "raw_pinyin", lambda _text: None)
    assert not spelling_doubts.same_pronunciation(["小宁", "晓宁"])


def test_vote_homophone_does_not_hide_an_independent_different_sound():
    doubt = {"id": "d550", "state": "FIT_CONTEXT", "confidence": "低", "affects_meaning": True,
             "current": "今天说幽墨小轴", "final_text": "今天说幽墨小轴",
             "vote_conflicts": [{"candidates": ["幽墨小轴", "幽默小轴"]}],
             "candidates": [_candidate("幽墨小轴"), _candidate("幽默小轴")],
             "readings": {"bcut": "今天说幽墨小轴", "jianying": "今天说幽默小丑"}}
    assert not spelling_doubts.vote_needs_audio(dict(doubt, vote_pending=True))
    assert not spelling_doubts.is_homophone(doubt) and doubt_policy.is_hold(doubt)
    assert doubt_policy.audio_holds([doubt]) == [doubt]


def test_non_vote_candidates_do_not_hide_an_independent_different_reading():
    doubt = {"id": "d551", "state": "FIT_CONTEXT", "confidence": "低", "affects_meaning": True,
             "current": "今天见到小宁", "final_text": "今天见到小宁",
             "candidates": [_candidate("今天见到小宁"), _candidate("今天见到晓宁")],
             "readings": {"bcut": "今天见到小明"}}
    assert not spelling_doubts.is_homophone(doubt) and doubt_policy.is_hold(doubt)
    assert doubt_policy.audio_holds([doubt]) == [doubt]


def test_undecided_missing_text_cannot_be_released_or_sent_to_listening(tmp_path, monkeypatch):
    ctx, _, _, _, _ = _runner(tmp_path, monkeypatch, _answer([]), text="今天见到小宁")
    doubt = {"id": "d493", "state": "UNRESOLVED", "current": "今天见到小宁", "final_text": "",
             "confidence": "低", "affects_meaning": True,
             "candidates": [_candidate("今天见到小宁"), _candidate("今天见到晓宁")]}
    assert doubt_policy.is_hold(doubt) and doubt_policy.audio_holds([doubt]) == []
    assert wide_held.prepare(ctx, [doubt], {"d493": [1]})["targets"] == []
    with_visible_text = dict(doubt, final_text="今天见到小宁")
    assert doubt_policy.is_hold(with_visible_text) and doubt_policy.audio_holds([with_visible_text]) == []


def test_unresolved_spelling_stays_unsealed_without_triggering_audio(tmp_path, monkeypatch):
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([]), text="今天见到小宁")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(state="UNRESOLVED", candidates=[_candidate("今天见到小宁"), _candidate("今天见到晓宁")])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    calls = _providers(monkeypatch)
    assert run_clip(ctx, steps).stopped_at is None
    assert doubt_policy.is_hold(_row(ctx)) and not calls and cpa.calls == ["review"] and "attest" not in fmr
    assert "无待补听疑点" in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")


def test_review_can_report_a_homophone_hold_without_triggering_wide_listening(tmp_path, monkeypatch):
    answer = json.dumps({"fixes": {}, "holds": [{"cue_id": 1, "reason": "写法不确定",
                          "candidates": ["今天见到小宁", "今天见到晓宁"]}],
                         "doubt_decisions": [], "review_md": "合成复审"}, ensure_ascii=False)
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, answer, text="今天见到小宁")
    calls = _providers(monkeypatch)
    assert run_clip(ctx, steps).stopped_at is None
    assert not doubt_policy.is_hold(_row(ctx)) and not calls and cpa.calls == ["review"]


def test_reviewed_homophone_writing_does_not_add_a_canon_model_call(tmp_path, monkeypatch):
    decision = {"id": "d101", "confidence": "高", "affects_meaning": False, "reason": "照念SC原文"}
    answer = _answer([decision], fixes={"subtitles": [{"cue_id": 1, "text": "幽墨小轴", "reason": "照念SC原文"}]})
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, answer, text="幽默小轴", doubt_id="d101")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(candidates=[_candidate("幽墨小轴"), _candidate("幽默小轴")])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(writing_canon, "_table", lambda: (writing_canon._Row(
        "昵称", "幽默小轴", ("幽墨小轴",), "同一昵称时规范写法"),))
    monkeypatch.setattr(writing_canon, "_canonicals", lambda: ("幽默小轴",))
    _canon_would_change_the_quoted_spelling(monkeypatch)
    _providers(monkeypatch)
    assert run_clip(ctx, steps).stopped_at is None
    assert cpa.calls == ["review"]
    assert "幽墨小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert any(c["written"] == "幽墨小轴" and c["verdict"] == "kept"
               for c in writing_canon.load(ctx.clip_dir))
    (ctx.clip_dir / "title/candidates.json").write_text('{"cover_lines": []}', encoding="utf-8")
    assert writing_canon.not_canonical(ctx) == ""


def test_read_aloud_copy_is_not_overwritten_by_the_writing_table(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, AgentCpa([]))
    source = "我们一起去幽墨小轴玩吧"
    (ctx.clip_dir / "subs").mkdir(exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt([(0, 2, source.replace("幽墨", "幽默"))]), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 0, "type": "sc", "text": source}], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(writing_canon, "_table", lambda: (writing_canon._Row(
        "昵称", "幽默小轴", ("幽墨小轴",), "同一昵称时规范写法"),))
    monkeypatch.setattr(writing_canon, "_canonicals", lambda: ("幽默小轴",))
    _canon_would_change_the_quoted_spelling(monkeypatch)
    copied = read_aloud_copy.settle(ctx.clip_dir, [])
    assert copied and "幽墨小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    result = writing_canon.settle_step3(ctx, StepOutcome(True), verbatim=False)
    assert result.ok and "幽墨小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert ctx.adapters.cpa.calls == []
    assert any(c["written"] == "幽墨小轴" and c["verdict"] == "kept"
               for c in writing_canon.load(ctx.clip_dir))


def test_a_stale_read_aloud_copy_does_not_protect_a_different_cue(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, AgentCpa([]))
    source = "我们一起去幽墨小轴玩吧"
    (ctx.clip_dir / "subs").mkdir(exist_ok=True)
    final = ctx.clip_dir / "subs/final.srt"
    final.write_text(_srt([(0, 2, source.replace("幽墨", "幽默"))]), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 0, "type": "sc", "text": source}], ensure_ascii=False), encoding="utf-8")
    assert read_aloud_copy.settle(ctx.clip_dir, [])
    final.write_text(_srt([(8, 10, source)]), encoding="utf-8")
    from src.autoslice.manual_lane import subtitle_track
    assert writing_canon._copied_positions(ctx.clip_dir, subtitle_track.parse_blocks(final.read_text())) == {}


def test_read_aloud_verdict_is_not_reused_for_an_unrelated_title(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, AgentCpa([]))
    monkeypatch.setattr(writing_canon, "_table", lambda: (writing_canon._Row(
        "昵称", "幽默小轴", ("幽墨小轴",), "同一昵称时规范写法"),))
    monkeypatch.setattr(writing_canon, "_canonicals", lambda: ("幽默小轴",))
    known = [{"where": "subtitle", "cue": 1, "row": "昵称", "written": "幽墨小轴", "canonical": "幽默小轴",
              "verdict": "kept", "basis": "read_aloud_copy", "why": "念读原文", "sentence": "这是幽墨小轴"}]
    calls = []
    monkeypatch.setattr(writing_canon, "_ask", lambda _ctx, _call, _units, pending:
                        (calls.append(pending) or {1: (True, "标题是昵称")}, {"call_id": "fake"}))
    result = writing_canon.resolve(ctx, [writing_canon.Unit(writing_canon.TITLE, None, "幽墨小轴来了")],
                                   call_id="fake", known=known)
    assert len(calls) == 1 and result.texts == ["幽默小轴来了"]


def test_review_reuse_does_not_skip_an_unrelated_writing_in_the_same_sentence(tmp_path, monkeypatch):
    old, new = "今天幽默小轴提到雪连子", "今天幽墨小轴提到雪连子"
    decision = {"id": "d101", "confidence": "高", "affects_meaning": False, "reason": "按语境"}
    answer = _answer([decision], fixes={"subtitles": [{"cue_id": 1, "text": new}]})
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, answer, text=old, doubt_id="d101")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(candidates=[_candidate(old), _candidate(new)])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(writing_canon, "_table", lambda: (
        writing_canon._Row("昵称", "幽默小轴", ("幽墨小轴",), "昵称"),
        writing_canon._Row("食物", "雪莲子", ("雪连子",), "食物")))
    monkeypatch.setattr(writing_canon, "_canonicals", lambda: ("幽默小轴", "雪莲子"))
    cpa.responses.append(json.dumps([{"id": 1, "same_word": False, "why": "其他词"}], ensure_ascii=False))
    _providers(monkeypatch)
    assert run_clip(ctx, steps).stopped_at is None
    assert cpa.calls == ["review", "writing-canon-review"]
    prompt = (ctx.clip_dir / "cpa/writing-canon-review.prompt.txt").read_text(encoding="utf-8")
    assert '"写法": "雪连子"' in prompt and '"写法": "幽墨小轴"' not in prompt


@pytest.mark.parametrize("short_candidates", [False, True])
def test_vote_witness_reaches_existing_review_with_graph_and_sc_without_audio(tmp_path, monkeypatch, short_candidates):
    decision = {"id": "d101", "confidence": "高", "affects_meaning": False, "reason": "按上下文选昵称"}
    answer = _answer([decision], fixes={"subtitles": [{"cue_id": 2, "text": "幽墨，幽、幽默小轴"}]})
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, answer, text="幽墨，幽、幽墨小轴", doubt_id="d101")
    final = _srt([(0, 2, "幽墨小轴"), (3, 5, "幽墨，幽、幽墨小轴")])
    speaker = _srt([(0, 2, "[李豆沙] 幽墨小轴"), (3, 5, "[李豆沙] 幽墨，幽、幽墨小轴")])
    (ctx.clip_dir / "subs/final.srt").write_text(final, encoding="utf-8")
    (ctx.clip_dir / "speaker/speaker.srt").write_text(speaker, encoding="utf-8")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    choices = ["幽墨", "幽默"] if short_candidates else ["幽墨小轴", "幽默小轴"]
    rows[0].update(cue_id=2, start_s=3.0, end_s=5.0, vote_pending=True,
                   vote_conflicts=[{"candidates": choices, "phonetic": "near"}],
                   candidates=[_candidate(t) for t in choices])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 0, "type": "sc", "text": "幽墨小轴"}], ensure_ascii=False), encoding="utf-8")
    _seed_candidate_graph(ctx, tmp_path)
    calls = _providers(monkeypatch)
    result = run_clip(ctx, steps)
    assert result.stopped_at is None
    assert "幽默小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert not doubt_policy.is_hold(_row(ctx)) and not calls and cpa.calls == ["review"]
    prompt = (ctx.clip_dir / "cpa/review.prompt.txt").read_text(encoding="utf-8")
    assert all(s in prompt for s in ("同音写法", "音频无法区分", "轴伊Joi", "幽默小轴",
                                      "zh.moegirl.org.cn", "幽墨小轴", "原文"))
    evidence_text = prompt.split("## 同音写法疑点的文字证据\n", 1)[1].split("\n\n## 最终字幕", 1)[0]
    evidence = json.loads(evidence_text[evidence_text.index("{"):])
    assert evidence["附近弹幕和SC原文"] == [
        {"id": "d101", "候选记录": [{"type": "sc", "t_s": 0, "原文": "幽墨小轴"}]}]
    assert any(e["status"] == "candidate" and "昵称：小轴、幽默小轴" in e["note"]
               and any("zh.moegirl.org.cn" in s["ref"] for s in e["sources"])
               for e in evidence["知识图别名关系"])
    assert not any("awaits audio" in s for s in ctx.state.data["review"]["skipped"])


def test_no_doubt_does_not_load_spelling_graph_or_add_material(tmp_path, monkeypatch):
    ctx, _, _, _, _ = _runner(tmp_path, monkeypatch, _answer([]), text="今天没什么疑点")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(source="NOT_SUSPICIOUS", confidence="高", affects_meaning=False,
                   candidates=[_candidate("今天见到小宁"), _candidate("今天见到晓宁")])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    # the review's background block reads the graph for every clip (h1212-v3-finish-4 item 2: the title chain's block, for_clip);
    # the spelling evidence of an unsuspicious cue still reads nothing
    monkeypatch.setattr(graph_context, "for_clip", lambda *_a: graph_context.GraphContext(graph_context.NONE, "background: not this test"))
    monkeypatch.setattr(graph_context, "load", lambda _ctx: pytest.fail("no graph read for an unsuspicious cue"))
    assert "## 同音写法疑点的文字证据" not in stage_package.review_prompt(ctx)


def test_old_wide_round_resumes_only_the_target_that_still_needs_audio(tmp_path, monkeypatch):
    ctx, _, _, _, _ = _runner(tmp_path, monkeypatch, _answer([]), text="幽默小轴")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(vote_pending=True, candidates=[_candidate("幽默小轴"), _candidate("幽默小丑")])
    rows.append({"id": "d101", "cue_id": 2, "start_s": 3.0, "end_s": 5.0, "state": "ADOPT",
                 "current": "木舟等雨停", "final_text": "木舟等雨停", "confidence": "低", "affects_meaning": True,
                 "candidates": [_candidate("木舟等雨停"), _candidate("木周等雨停")]})
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (ctx.clip_dir / "pkg/REVIEW.md").write_text("合成", encoding="utf-8")
    record = {"cpa": [], "wide_held": {"targets": [], "windows": [], "before_holds": 2,
              "rounds": [{"phase": "collecting", "held_ids": ["d493", "d101"]}]}}
    selected = []
    monkeypatch.setattr(wide_held, "collect", lambda _ctx, _wide, ids, _number:
                        (selected.append(ids) or "", {}, set()))
    monkeypatch.setattr(stage_package, "_focused_terminal", lambda *_args, **_kwargs: None)
    outcome = stage_package._finish_or_wide(ctx, record, [])
    assert outcome.reason == "CPA_CALL_FAILED" and selected == [["d493"]]


def test_legacy_duplicate_vote_ids_still_protect_ambiguous_edits():
    doubt = {"id": "d101", "vote_pending": True,
             "candidates": [_candidate("幽墨小轴"), _candidate("幽默小轴")]}
    edited, skipped = {1: {"text": "幽墨小轴"}}, []
    vote.protect_review_edits(edited, ([doubt, copy.deepcopy(doubt)], {"d101": [1]}), set(), skipped)
    assert not edited and "ambiguous" in skipped[0] and "awaits audio" not in skipped[0]


@pytest.mark.parametrize("a,b", [("幽默小轴", "幽默小丑"), ("茉莉", "魔力")])
def test_near_sounds_of_different_pronunciation_remain_held(a, b):
    doubt = {"id": "d301", "state": "ADOPT", "final_text": a, "confidence": "高",
             "affects_meaning": False, "vote_pending": True,
             "vote_conflicts": [{"candidates": [a, b], "phonetic": "near"}],
             "candidates": [_candidate(a), _candidate(b)]}
    assert doubt_policy.is_hold(copy.deepcopy(doubt))
