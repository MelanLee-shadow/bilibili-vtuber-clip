"""Keeping an accepted title on a step-6 re-run (60-title): when step 6 runs again for a clip that already holds a
valid acceptance receipt (`title/accepted.json`) and nobody asked for a new title, the earlier accepted title enters
round 0 as one more candidate (`prior_accepted=True`) and goes through the exact same writing-canon, deterministic
checks, hard vetoes, judges, and cover-text settling as every new candidate; when accepted, it is preferred over other
accepted candidates.  Explicitly asking for a new title (only via `redo --fresh-title`) omits it from candidates,
names it in every round's prompt with a unique request id, attempt counter, and round number so cached rounds cannot
replay it, and vetoes it if generated again.  Corrupt or wrong-shape receipts (including nested `judge`/`judge.cover`)
add no candidate, never raise, and are noted in PROCESS.md; a missing receipt is silent.  Fakes only: no model, no
network."""

from __future__ import annotations

import json

import pytest
from fakes import (pair_pass, JUDGE_PASS, QUALITY_PASS, FakeCpa, FakeRemote, fake_cover, judge_fail, make_ctx, quality_fail, srt)
from test_published_revision import _cover_push

from src.autoslice.manual_lane import (cover_import, redo, step6_title, title_acceptance, title_fresh, title_verdicts,
                                       writing_canon)
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import Adapters, RemoteResult
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.manual_lane.state import ClipState, StateError

RD = "/r/clip"
T1_BODY = "她半分钟后真的破防了"
T1 = f"【李豆沙】{T1_BODY}"
T2_BODY = "这一段她越讲越心虚了"
T2 = f"【李豆沙】{T2_BODY}"
T3_BODY = "结果她自己先笑出声了"
T3 = f"【李豆沙】{T3_BODY}"
COVER_1 = ["破防了", "半分钟就崩"]
COVER_2 = ["越讲越心虚", "她怂了吧"]


def _answer(body=T1_BODY, cover=COVER_1, *, extra=()):
    cands = [{"title_body": body, "on_stage": ["李豆沙"], "landing": 1}, *extra]
    return json.dumps({"candidates": cands, "recommended": 0, "cover_lines": list(cover)}, ensure_ascii=False)


def _step6_ctx(tmp_path, answers, *, srt_text=None, **cpa_kw):
    def script(name, body, remote):
        if name == "s6-frame":
            remote.files[f"{RD}/cover/frames.json"] = json.dumps({"chosen": 12.0, "checked": []}).encode()
            return RemoteResult(0, "", "")
        if name.startswith("s6-cover-job"):
            fake_cover(remote, RD)
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=script)
    cpa = FakeCpa(answers, **cpa_kw)
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt_text if srt_text is not None else srt(3), encoding="utf-8")
    return ctx, cpa, remote


def _no_adapters(_remote_dir):
    return Adapters()


def _receipt(ctx):
    return json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))


def _verdicts_with(tmp_path, monkeypatch, **row_extra):
    top = json.loads(title_verdicts.VERDICTS.read_text(encoding="utf-8"))
    row = {"no": len(top["clips"]) + 1, "cid": "clip", "main_line": "本片主线", "punchline": "本片笑点",
           "owner_comment": "频道主原话",
           "candidates": [{"letter": "A", "title_body": T1_BODY, "grade": -1, "label": "差", "refused": "writing"}]}
    row.update(row_extra)
    top["clips"].append(row)
    path = tmp_path / "verdicts.json"
    path.write_text(json.dumps(top, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    return path


def _add_batch_peer(ctx, peer_cid: str, peer_title: str) -> None:
    """Create another clip in the same batch so `title_history.recent_titles` changes `history.batch`."""
    state_path = ctx.state.path.parent / f"{peer_cid}.json"
    peer_state = json.loads(ctx.state.path.read_text(encoding="utf-8"))
    peer_state["clip"]["cid"] = peer_cid
    state_path.write_text(json.dumps(peer_state, ensure_ascii=False), encoding="utf-8")
    title_path = ctx.clip_dir.parent / peer_cid / "title/title.txt"
    title_path.parent.mkdir(parents=True, exist_ok=True)
    title_path.write_text(peer_title + "\n", encoding="utf-8")


# ----- 1. Unchanged inputs across prompt-history change: prior accepted title kept ----------------------------------

def test_unchanged_inputs_keep_accepted_title_across_rerun_with_changed_prompt_history(tmp_path):
    """Witness: step 6 is re-run (e.g. to redo the cover) after another clip changed the batch's prompt history.
    Even though round 0 now sees a different prompt and proposes a different title T2, the earlier accepted title T1
    enters round 0 through the same checks and judges and is kept."""
    ctx, cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1
    first_receipt = _receipt(ctx)
    assert first_receipt["title"] == T1 and first_receipt["cover_lines"] == COVER_1
    assert "subtitles_sha256" not in first_receipt and "speaker_srt_sha256" not in first_receipt

    # Another clip in the batch writes its title, changing history.batch and therefore the generation prompt.
    _add_batch_peer(ctx, "peer_clip", "【李豆沙】隔壁刚起的一条不同标题")

    out = redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    assert out["fresh_title"] is False
    assert not (ctx.clip_dir / "title/title.txt").exists()
    assert not (ctx.clip_dir / "title/candidates.json").exists()
    assert (ctx.clip_dir / title_acceptance.RECEIPT).is_file()

    # Re-run step 6 with CPA proposing a different title T2: T1 enters round 0, passes checks & judges, and is kept.
    cpa2 = FakeCpa([_answer(T2_BODY, COVER_2)])
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa2, danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1
    assert title_acceptance.problem(ctx.clip_dir) == ""
    assert any("沿用原有过判标题" in line for line in second.process)
    # Prompt history genuinely changed between the two runs.
    p1 = cpa1.title_prompts[0]
    p2 = cpa2.title_prompts[0]
    assert p1 != p2 and "隔壁刚起的一条不同标题" in p2
    # Prior cover lines stayed with the kept title instead of taking T2's cover lines.
    cands_doc = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert cands_doc["chosen"]["prior_accepted"] is True
    assert cands_doc["cover_lines"] == COVER_1


def test_cover_import_and_withdraw_keep_accepted_title_and_write_cover_lines_on_withdraw(tmp_path):
    """Importing a cover drops cover_lines from the receipt; withdrawing it re-runs step 6 where the earlier accepted
    title is still kept and takes the cover lines the writer wrote in that round (writer_cover_for_prior), judged
    with it; nothing is written anew."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    cover_import.import_cover(ctx.state, ctx.clip_dir, _cover_push(tmp_path / "push", lines=("导入一", "导入二")),
                              decided_by="owner", authority="U1")
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, COVER_2)]),
                            danmaku=ctx.adapters.danmaku)
    imp_out = si.step6_title_cover(ctx)
    assert imp_out.ok, imp_out
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1
    assert "cover_lines" not in _receipt(ctx)

    cover_import.withdraw(ctx.state, ctx.clip_dir, decided_by="owner", reason="换自动封面")
    _add_batch_peer(ctx, "peer_wd", "【李豆沙】另一条改变本批提示词的标题")
    cpa_wd = FakeCpa([_answer(T2_BODY, COVER_2), json.dumps({"cover_lines": ["补写一行", "补写笑点"]}, ensure_ascii=False)])
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa_wd, danmaku=ctx.adapters.danmaku)
    wd_out = si.step6_title_cover(ctx)
    assert wd_out.ok, wd_out
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1
    assert not any(c.startswith("cover-text-fix") for c in cpa_wd.calls)
    assert _receipt(ctx)["cover_lines"] == COVER_2


# ----- 2. Changed subtitles that no longer support earlier title: not kept, reason in PROCESS.md --------------------

def test_changed_subtitles_breaking_quote_reject_prior_title_and_explain_in_process(tmp_path):
    """When changed subtitles drop a line the earlier title quoted, it fails deterministic `quotes` checks in round 0,
    the new title wins, and PROCESS.md states why the earlier title was not kept."""
    quoted_body = '她脱口一句"我不行了"后真的破防了'
    quoted_srt = "1\n00:00:00,000 --> 00:00:02,000\n我不行了\n\n2\n00:00:02,000 --> 00:00:04,000\n句子二\n"
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(quoted_body, COVER_1)], srt_text=quoted_srt)
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n完全改掉的句子\n", encoding="utf-8")

    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, COVER_2)]),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert any("未沿用" in line and "引号核对未过" in line for line in second.process), second.process


def test_changed_subtitles_failing_judge_reject_prior_title_and_explain_in_process(tmp_path):
    """When changed subtitles cause either judge to fail the earlier title, it is not kept, the generated title wins,
    and PROCESS.md records the judge's reason."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(4), encoding="utf-8")

    # Judge call 0 evaluates prior_cand (T1) -> fail; call 1 evaluates generated T2 -> pass.
    ctx.adapters = Adapters(remote=ctx.adapters.remote,
                            cpa=FakeCpa([_answer(T2_BODY, COVER_2)], judge=[judge_fail("新字幕已不再支持原笑点"), JUDGE_PASS]),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert any("未沿用" in line and "新字幕已不再支持原笑点" in line for line in second.process), second.process


def test_writing_judge_failure_rejects_prior_title_and_explains_in_process(tmp_path):
    """Writing judge failure on the earlier title also prevents keeping it and records the reason."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(4), encoding="utf-8")

    # Quality judge call 0 evaluates prior_cand (T1) -> fail; call 1 evaluates generated T2 -> pass.
    ctx.adapters = Adapters(remote=ctx.adapters.remote,
                            cpa=FakeCpa([_answer(T2_BODY, COVER_2)],
                                        quality=[quality_fail("没有第四节要的那一下"), QUALITY_PASS]),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert any("未沿用" in line and "写法" in line for line in second.process), second.process


# ----- 3. Owner-rejected title is never chosen ----------------------------------------------------------------------

def test_owner_rejected_prior_title_is_never_kept(tmp_path, monkeypatch):
    """A title graded bad by the channel owner is vetoed when injected as `prior_accepted` so it is never kept."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    _verdicts_with(tmp_path, monkeypatch)  # grades T1_BODY as -1 ("差")
    _add_batch_peer(ctx, "peer_rej", "【李豆沙】隔壁另一条改变提示词的标题")
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)

    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, COVER_2)]),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert any("未沿用" in line and "否决" in line for line in second.process), second.process


# ----- 4. Duplicate of a published title after writing_canon is never chosen (Finding 1) ----------------------------

@pytest.mark.parametrize("with_subtitle_verdict", [True, False], ids=["known_subtitle_verdict", "model_verdict"])
def test_post_canon_published_duplicate_is_vetoed_and_not_kept(tmp_path, monkeypatch, with_subtitle_verdict):
    """Finding 1: an earlier accepted title written with a non-canonical variant (母鸡卡) whose writing-canon rewrite
    (mujica) matches a published title must be caught as `published_duplicate` and not kept — both when subtitles
    already recorded the verdict and when writing-canon resolves it via the model."""
    prior_title = "【李豆沙】母鸡卡半分钟后真的破防了"
    published_title = "【李豆沙】mujica半分钟后真的破防了"

    def _same_mujica(prompt: str) -> str:
        rows = json.loads(prompt[prompt.index("["):prompt.rindex("]") + 1])
        return json.dumps([{"id": r["id"], "same_word": r["写法"] == "母鸡卡", "why": "简称"} for r in rows],
                          ensure_ascii=False)

    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)], writing_canon=_same_mujica)
    # Clip holds an earlier accepted title using the non-canonical spelling "母鸡卡".
    title_acceptance.write(ctx.clip_dir, prior_title, "step6", {
        "overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    }, cover_lines=COVER_1, pair=pair_pass(prior_title, COVER_1 or ()))
    if with_subtitle_verdict:
        writing_canon.save(ctx.clip_dir, [{
            "where": "subtitle", "cue": 1, "row": "mujica", "written": "母鸡卡",
            "canonical": "mujica", "verdict": "rewritten", "basis": "model", "why": "简称", "sentence": "mujica",
        }])

    # Another clip was now published with the canonical spelling.
    monkeypatch.setattr(step6_title.title_history, "published_titles",
                        lambda cid, limit=12: ([published_title], "已发标题：可读 1 条，登记缺标题 0 条"))

    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert any("未沿用" in line and "重复" in line for line in second.process), second.process


def test_post_canon_kept_variant_is_not_falsely_treated_as_published_duplicate(tmp_path, monkeypatch):
    """When writing-canon decides a variant is NOT the same word (`kept`), it is not falsely rejected as a duplicate
    of the canonical published title."""
    prior_body = "母鸡卡半分钟后真的破防了"
    published_title = "【李豆沙】mujica半分钟后真的破防了"

    def _keep_all(prompt: str) -> str:
        rows = json.loads(prompt[prompt.index("["):prompt.rindex("]") + 1])
        return json.dumps([{"id": r["id"], "same_word": False, "why": "另有所指"} for r in rows], ensure_ascii=False)

    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(prior_body, COVER_1)], writing_canon=_keep_all)
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    (ctx.clip_dir / writing_canon.FILE).unlink(missing_ok=True)
    monkeypatch.setattr(step6_title.title_history, "published_titles",
                        lambda cid, limit=12: ([published_title], "已发标题：可读 1 条，登记缺标题 0 条"))

    ctx.adapters = Adapters(remote=ctx.adapters.remote,
                            cpa=FakeCpa([_answer(T2_BODY, COVER_2)], writing_canon=_keep_all),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == f"【李豆沙】{prior_body}"


# ----- 5. Fresh title: different title even with shared cache on later rounds (Finding 6) ---------------------------

def test_redo_fresh_title_produces_different_title_even_with_shared_cache_for_later_rounds(tmp_path):
    """Finding 6: `redo --fresh-title` persists the previous title in state, omits it from round 0, names it in EVERY
    round's prompt (0, 1, 2) so even a shared CPA cache holding old answers for round 1+ (`title-regen-1`) with no
    prompt files on disk cannot replay the old title, and vetoes the old title if generated again."""
    # First run: round 0 fails judge -> round 1 (title-regen-1) produces T1 and passes.
    # Both round 0 and round 1 prompts are cached in a shared prompt->response cache.
    bad_body = '她脱口一句"不存在的原话"后愣住了'
    shared_cache: dict[str, str] = {}

    class CachingCpa(FakeCpa):
        def call(self, *, prompt, model, effort, max_tokens=None, cache_path=None, timeout=180, run=0, **kw):
            key = f"{model}:{effort}:{run}:{prompt}"
            if key in shared_cache:
                out = shared_cache[key]
                self.calls.append(f"CACHE:{self._next_tag(prompt)}")
                self.prompts.append((f"CACHE:{self._next_tag(prompt)}", prompt))
                return {"ok": True, "response_text": out, "cached": True}
            res = super().call(prompt=prompt, model=model, effort=effort, max_tokens=max_tokens,
                               cache_path=cache_path, timeout=timeout, run=run, **kw)
            if res.get("ok"):
                shared_cache[key] = res["response_text"]
            return res

        def _next_tag(self, prompt: str) -> str:
            return "title" if "请针对下面的原因重写" not in prompt else "title-regen"

    cpa1 = CachingCpa([_answer(bad_body, COVER_1), _answer(T1_BODY, COVER_1)])
    ctx, _, _ = _step6_ctx(tmp_path, [])
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa1, danmaku=ctx.adapters.danmaku)
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1
    assert "title-regen-1" in cpa1.calls

    # Delete all saved prompt files under clip_dir/cpa/ (the Finding 6 condition: no prompt files on disk).
    for pf in (ctx.clip_dir / "cpa").glob("*.prompt.txt"):
        pf.unlink()

    out = redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
    assert out["fresh_title"] is True
    assert not (ctx.clip_dir / title_acceptance.RECEIPT).exists()
    state_after_redo = ClipState.load(ctx.state.path).data
    assert state_after_redo[title_acceptance.FRESH_TITLE_KEY]["previous_title"] == T1

    # Re-run: round 0 again fails quotes -> triggers round 1 (`title-regen-1`).
    # Neither round 0 nor round 1 may hit the shared cache; round 1 proposes T1 (vetoed!) and T2 (chosen!).
    cpa2 = CachingCpa([
        _answer(bad_body, COVER_2),
        _answer(T1_BODY, COVER_2, extra=({"title_body": T2_BODY, "on_stage": ["李豆沙"], "landing": 1},)),
    ])
    ctx.state = ClipState.load(ctx.state.path)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa2, danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    # Neither round 0 nor round 1 hit the shared cache from run 1, and both named the old title in the prompt.
    assert not any(c.startswith("CACHE:title") for c in cpa2.calls), cpa2.calls
    assert len(cpa2.title_prompts) == 2
    assert T1_BODY in cpa2.title_prompts[0] and T1_BODY in cpa2.title_prompts[1]
    # T1 in round 1 was vetoed with fresh_title_requested.
    cands_doc = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    t1_cands = [c for c in cands_doc["candidates"] if c["title"] == T1]
    assert t1_cands and all("fresh_title_requested" in c["checks"]["failed"] for c in t1_cands)
    # Flag is cleared once step 6 produces a title.
    assert title_acceptance.FRESH_TITLE_KEY not in ClipState.load(ctx.state.path).data


def test_redo_fresh_title_refuses_when_title_cover_not_in_closure(tmp_path):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)
    with pytest.raises(StateError, match="--fresh-title"):
        redo.redo_clip(task=tmp_path, cid="clip", start="tags", adapters_for=_no_adapters, fresh_title=True)


def test_persisted_fresh_title_vetoes_prior_title_and_keeps_flag_if_step_fails(tmp_path):
    """A persisted `redo --fresh-title` request avoids and vetoes the prior title even when CPA repeats it;
    if step 6 fails before producing a title, the persisted `fresh_title` state flag is NOT prematurely cleared, and
    the retry calls CPA without hitting the failed attempt's cache."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    # Request a fresh title via redo --fresh-title; CPA only returns T1 across all 3 rounds -> vetoed -> fails.
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
    ctx.state = ClipState.load(ctx.state.path)
    ctx.adapters = Adapters(remote=ctx.adapters.remote,
                            cpa=FakeCpa([_answer(T1_BODY, COVER_2)] * 3),
                            danmaku=ctx.adapters.danmaku)
    failed = si.pick_title(ctx)
    assert isinstance(failed, StepOutcome) and not failed.ok
    saved_fresh = ClipState.load(ctx.state.path).data.get(title_acceptance.FRESH_TITLE_KEY)
    assert isinstance(saved_fresh, dict) and saved_fresh.get("previous_title") == T1 and saved_fresh.get("attempt") == 1

    # Now retry WITHOUT clearing the CPA cache -> attempt counter bumps so CPA is actually called and T2 wins.
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, COVER_2)]),
                            danmaku=ctx.adapters.danmaku)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T2
    assert title_acceptance.FRESH_TITLE_KEY not in ClipState.load(ctx.state.path).data


# ----- 6. Invalid receipt shapes (Finding 11): no crash, noted in PROCESS.md; missing is silent ---------------------

@pytest.mark.parametrize("raw_content,label", [
    ("{broken json", "invalid_json"),
    ("[]", "list_root"),
    ("null", "null_root"),
    (json.dumps({"title": 123, "by": "step6", "judge": None}), "non_string_title"),
    (json.dumps({"title": T1, "by": "step6", "judge": "PASS"}), "non_dict_judge"),
    (json.dumps({"title": T1, "by": "step6",
                 "judge": {"overall": "PASS", "quality": [{"overall": "PASS"}],
                           "cover": {"overall": "FAIL"}}}), "cover_missing_fail_reasons"),
    (json.dumps({"title": T1, "by": "step6",
                 "judge": {"overall": "PASS", "quality": [{"overall": "PASS"}],
                           "cover": {"overall": 123, "fail_reasons": []}}}), "cover_bad_overall_type"),
    (json.dumps({"title": T1, "by": "step6",
                 "judge": {"overall": "PASS", "quality": ["PASS"]}}), "quality_non_dict_item"),
])
def test_invalid_receipt_shapes_never_crash_add_no_candidate_and_note_in_process(tmp_path, raw_content, label):
    """Finding 11: any corrupt or wrong-shape `title/accepted.json` (including nested `judge.cover` missing
    `fail_reasons`) is rejected by `load_receipt`, never crashes step 6, adds no prior candidate, and records the
    problem in PROCESS.md."""
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)])
    receipt_path = ctx.clip_dir / title_acceptance.RECEIPT
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(raw_content, encoding="utf-8")

    loaded = title_acceptance.load_receipt(ctx.clip_dir)
    assert loaded.status == "corrupt" and loaded.receipt is None and loaded.error

    out = si.step6_title_cover(ctx)
    assert out.ok, (label, out)
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert any("原有过判记录损坏" in line for line in out.process), out.process
    cands_doc = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert not any(c.get("prior_accepted") for c in cands_doc["candidates"])


def test_missing_receipt_is_silent_in_process(tmp_path):
    """When `title/accepted.json` does not exist, step 6 runs normally with no corrupt/unaccepted receipt note."""
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)])
    assert title_acceptance.load_receipt(ctx.clip_dir).status == "missing"
    out = si.step6_title_cover(ctx)
    assert out.ok, out
    assert not any("过判记录" in line for line in out.process), out.process


# ----- 7. Receipt metadata: without cover_lines/involved vs with involved (never reading candidates.json) -----------

def test_receipt_without_cover_lines_or_involved_still_keeps_title_and_writes_cover_lines(tmp_path):
    """A valid receipt without `cover_lines` or `involved` still enters round 0 as `prior_accepted`, and takes the cover
    lines the writer wrote in that round, judged with it (11-28 687120: the writer recommended another title, the kept
    one went out with no lines, and they were written anew from 「缺少封面字」)."""
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2),
                                         json.dumps({"cover_lines": ["按标题补写", "笑点收尾"]}, ensure_ascii=False)])
    # Write a minimal valid receipt with no cover_lines and no involved.
    title_acceptance.write(ctx.clip_dir, T1, "step6", {
        "overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    assert "cover_lines" not in _receipt(ctx) and "involved" not in _receipt(ctx)

    out = si.step6_title_cover(ctx)
    assert out.ok, out
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1
    assert _receipt(ctx)["cover_lines"] == COVER_2
    assert not any(c.startswith("cover-text-fix") for c in _cpa.calls)
    judged = [p for c, p in zip(_cpa.calls, _cpa.prompts, strict=True) if c == "title-judge-r0-1"]
    assert judged and all(line in judged[0] for line in COVER_2)
    assert any("没有存下封面字" in line for line in out.process)


def test_receipt_involved_survives_redo_and_enforces_involved_named_without_reading_candidates_json(tmp_path):
    """`involved` recorded in `title/accepted.json` survives `redo` (which deletes `title/candidates.json`) and still
    drives `involved_named` when a guest is added to the session; `title/candidates.json` is never read."""
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)])
    ctx.session["participants"] = [["李豆沙"], ["礼墨Sumi"]]
    ctx.state.save()
    # Earlier accepted title omitted 礼墨Sumi even though it declared involved=["礼墨Sumi"].
    title_acceptance.write(ctx.clip_dir, T1, "step6", {
        "overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    }, cover_lines=COVER_1, involved=["礼墨Sumi"], pair=pair_pass(T1, COVER_1 or ()))
    # Corrupt candidates.json on disk must be ignored (not read for keeping).
    cands_path = ctx.clip_dir / "title/candidates.json"
    cands_path.write_text("{not valid json", encoding="utf-8")

    # Round 0 generates a valid collab title naming 礼墨Sumi.
    collab_answer = json.dumps({
        "candidates": [{"title_body": "礼墨Sumi把她逗到破防了", "on_stage": ["李豆沙", "礼墨Sumi"], "landing": 1}],
        "recommended": 0, "cover_lines": COVER_2,
    }, ensure_ascii=False)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([collab_answer]), danmaku=ctx.adapters.danmaku)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    title, _cover_lines, process, _calls, _path = picked
    assert title == "【李豆沙×礼墨Sumi】礼墨Sumi把她逗到破防了"
    cands_doc = json.loads(cands_path.read_text(encoding="utf-8"))
    prior_cands = [c for c in cands_doc["candidates"] if c.get("prior_accepted")]
    assert len(prior_cands) == 1 and "involved_named" in prior_cands[0]["checks"]["failed"]
    assert not any("candidates.json" in line for line in process), process


# ----- 8. Owner-chosen title and retitle keep expected behavior -----------------------------------------------------

def test_owner_approved_title_keeps_pre_piece_authority_over_prior_receipt(tmp_path, monkeypatch):
    """When the owner chose a title body in `title_owner_verdicts`, the exact pre-piece owner-approved path governs."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    _verdicts_with(tmp_path, monkeypatch, approved_title_body=T3_BODY, approved_evidence="频道主定了新题",
                   candidates=[{"letter": "A", "title_body": T1_BODY, "grade": 1, "label": "可"}])
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)

    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T3_BODY, COVER_2)]),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T3


def test_retitle_replaces_old_prior_title_and_keeps_new_one_under_same_evidence(tmp_path, monkeypatch):
    """An unsatisfied `retitle` verdict does not enter the old receipt in round 0; once a new title is accepted under
    that `retitle_evidence`, a subsequent re-run enters and keeps that new title."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    _verdicts_with(tmp_path, monkeypatch,
                   retitle_evidence="换个新标题",
                   candidates=[{"letter": "A", "title_body": T1_BODY, "grade": 1, "label": "可"}])
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, COVER_2)]),
                            danmaku=ctx.adapters.danmaku)
    second = si.step6_title_cover(ctx)
    assert second.ok, second
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2
    assert _receipt(ctx)["retitle_evidence"] == "换个新标题"
    ctx.state.record("title_cover", ok=True, reason="", products=second.products, cpa=[], note=second.note)

    # Re-run again under the same retitle evidence with changed prompt history: T2 is kept even if CPA proposes T3.
    _add_batch_peer(ctx, "peer_rt", "【李豆沙】隔壁另一条改变提示词的标题")
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T3_BODY, COVER_1)]),
                            danmaku=ctx.adapters.danmaku)
    third = si.step6_title_cover(ctx)
    assert third.ok, third
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T2


def test_double_redo_fresh_title_preserves_previous_title(tmp_path):
    """Running `redo --fresh-title` a second time before step 6 runs must preserve `previous_title` in state instead of
    overwriting it with `True` once `title/accepted.json` and `title/title.txt` are already deleted."""
    ctx, _cpa1, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
    assert ClipState.load(ctx.state.path).data[title_acceptance.FRESH_TITLE_KEY]["previous_title"] == T1

    # Second redo --fresh-title when receipt and title.txt are already gone must keep previous_title.
    redo.redo_clip(task=tmp_path, cid="clip", start="subtitles", adapters_for=_no_adapters, fresh_title=True)
    assert ClipState.load(ctx.state.path).data[title_acceptance.FRESH_TITLE_KEY]["previous_title"] == T1

    # Step 6 still names T1 in prompt and vetoes T1 if CPA returns it alongside T2.
    cpa2 = FakeCpa([_answer(T1_BODY, COVER_2, extra=({"title_body": T2_BODY, "on_stage": ["李豆沙"], "landing": 1},))])
    ctx.state = ClipState.load(ctx.state.path)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa2, danmaku=ctx.adapters.danmaku)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T2
    assert T1_BODY in cpa2.title_prompts[0]


def test_prior_collab_title_with_case_fixed_partner_name_is_kept(tmp_path):
    """A prior accepted collab title whose partner spelling differs only in letter case is case-fixed by
    `formal.fix_case` before `on_stage` is extracted, so `title_checks` accepts it instead of falsely failing
    `on_stage_known`/`named`/`prefix_names`."""
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)])
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    ctx.state.save()
    prior_raw = "【李豆沙×雾深girimi】雾深girimi把她逗到破防了"
    expected = "【李豆沙×雾深Girimi】雾深Girimi把她逗到破防了"
    title_acceptance.write(ctx.clip_dir, prior_raw, "step6", {
        "overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    }, cover_lines=COVER_1, pair=pair_pass(prior_raw, COVER_1 or ()))

    collab_alt = json.dumps({
        "candidates": [{"title_body": "雾深Girimi听完自己先笑了", "on_stage": ["李豆沙", "雾深Girimi"], "landing": 1}],
        "recommended": 0, "cover_lines": COVER_2,
    }, ensure_ascii=False)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([collab_alt]), danmaku=ctx.adapters.danmaku)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    title, _cover_lines, process, _calls, _path = picked
    assert title == expected
    assert any(f"{prior_raw} → {expected}" in line for line in process), process


# ----- 9. Round 4 audit-probe regressions: baseline parity, legacy involved migration, fresh-title cache isolation --

def test_no_receipt_ordinary_clip_matches_baseline_even_with_owner_dislike_verdict(tmp_path, monkeypatch):
    """Round 4 item 1 (probe 1a): an ordinary clip with no earlier receipt must behave identically to baseline
    424d20ba6 — generated candidates are NOT vetoed by `owner_rejected`."""
    _verdicts_with(tmp_path, monkeypatch)  # grades T1_BODY as -1 ("差")
    answer = _answer(T1_BODY, COVER_1, extra=({"title_body": T2_BODY, "on_stage": ["李豆沙"], "landing": 1},))
    ctx, _, _ = _step6_ctx(tmp_path, [answer] * 4)
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T1


def test_published_revision_clip_r2_reaches_online_title_when_generated_title_was_disliked(tmp_path, monkeypatch):
    """Round 4 item 1 (probe 1b): a published revision (`clip_r2`, `revised_from.cid=clip`) must reach
    `title_online` and keep the online title even when every generated candidate matches an owner-disliked verdict."""
    import shutil

    _verdicts_with(tmp_path, monkeypatch)  # grades T1_BODY as -1 ("差")
    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)] * 4)
    newdir = tmp_path / "clips/clip_r2"
    shutil.move(str(ctx.clip_dir), str(newdir))
    ctx.clip_dir = newdir
    ctx.state.data["clip"]["cid"] = "clip_r2"
    ctx.state.data["revised_from"] = {"cid": "clip", "reason": "字幕修订"}
    ctx.state.path = tmp_path / "state/clip_r2.json"
    ctx.state.save()
    origin = tmp_path / "clips/clip/upload/online.json"
    origin.parent.mkdir(parents=True)
    origin.write_text(json.dumps({"title": "【李豆沙】线上的原题"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(step6_title.title_history, "edited_title", lambda *_a, **_kw: None)

    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】线上的原题"


def test_owner_approved_title_with_post_canon_published_duplicate_matches_baseline(tmp_path, monkeypatch):
    """Round 4 item 1 (probe 2): an owner-approved title whose writing-canon rewrite matches a published title must
    keep baseline 424d20ba6 behavior instead of failing with `TITLE_NO_CANDIDATE`."""
    body = "母鸡卡半分钟后真的破防了"

    def _alias_yes(prompt: str) -> str:
        rows = json.loads(prompt[prompt.index("["):prompt.rindex("]") + 1])
        return json.dumps([{"id": r["id"], "same_word": r["写法"] == "母鸡卡", "why": "简称"} for r in rows],
                          ensure_ascii=False)

    _verdicts_with(tmp_path, monkeypatch, approved_title_body=body, approved_evidence="频道主选定这条",
                   candidates=[{"letter": "A", "title_body": body, "grade": 1, "label": "可"}])
    monkeypatch.setattr(step6_title.title_history, "published_titles",
                        lambda cid, limit=12: (["【李豆沙】mujica半分钟后真的破防了"], "已发标题：可读 1 条"))
    ctx, _, _ = _step6_ctx(tmp_path, [_answer(body, COVER_1)] * 4, writing_canon=_alias_yes)
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】mujica半分钟后真的破防了"


def test_redo_migrates_involved_from_candidates_json_into_old_format_receipt(tmp_path):
    """Round 4 item 3 (probe 4): when `redo` deletes `title/candidates.json` for a clip with an old-format receipt
    lacking `involved`, it copies `chosen.involved` into `title/accepted.json` first so `involved_named` still fires
    on re-run."""
    cover_fix = json.dumps({"cover_lines": ["新的封面", "新笑点"]}, ensure_ascii=False)
    collab_answer = json.dumps({
        "candidates": [{"title_body": "雾深Girimi把她逗到破防了", "on_stage": ["李豆沙", "雾深Girimi"], "landing": 1}],
        "recommended": 0, "cover_lines": COVER_2,
    }, ensure_ascii=False)
    ctx, _, _ = _step6_ctx(tmp_path, [collab_answer, cover_fix])
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    ctx.state.save()
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    title_file.write_text(T1 + "\n", encoding="utf-8")
    old = {"title": T1, "on_stage": ["李豆沙"], "involved": ["雾深Girimi"]}
    cand = ctx.clip_dir / "title/candidates.json"
    cand.write_text(json.dumps({"chosen": old}, ensure_ascii=False), encoding="utf-8")
    # Old-format receipt: valid, accepted, NO `involved` field.
    title_acceptance.write(ctx.clip_dir, T1, "step6", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    assert "involved" not in _receipt(ctx)
    ctx.state.record("title_cover", ok=True, reason="",
                     products={"title": str(title_file), "candidates": str(cand)}, cpa=[], note="")

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    assert not cand.exists()
    assert _receipt(ctx)["involved"] == ["雾深Girimi"]

    ctx.state = ClipState.load(ctx.state.path)
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙×雾深Girimi】雾深Girimi把她逗到破防了"
    prior = next(c for c in json.loads(cand.read_text(encoding="utf-8"))["candidates"] if c.get("prior_accepted"))
    assert "involved_named" in prior["checks"]["failed"]


def test_fresh_title_never_reuses_cache_across_rounds_or_retry_attempts(tmp_path):
    """Round 4 item 4 (probe 5): under `--fresh-title`, every round carries its round number and attempt counter so
    round 2 (`title-regen-2`) cannot hit round 1's cache even with identical feedback, and retrying after failure
    with a model that yields a new title actually calls CPA and succeeds."""
    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)] * 4)
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    title_file.write_text(T1 + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, T1, "step6", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    ctx.state.record("title_cover", ok=True, reason="", products={"title": str(title_file)}, cpa=[], note="")
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
    ctx.state = ClipState.load(ctx.state.path)

    first = step6_title._pick_title(ctx)
    assert isinstance(first, StepOutcome) and not first.ok
    calls1 = [(e.get("call_id"), bool(e.get("cached"))) for e in first.cpa
              if e.get("call_id") in ("title", "title-regen-1", "title-regen-2")]
    assert calls1 == [("title", False), ("title-regen-1", False), ("title-regen-2", False)], calls1
    assert ClipState.load(ctx.state.path).data.get(title_acceptance.FRESH_TITLE_KEY)

    # Retry WITHOUT deleting disk cache: must call the new CPA and succeed with T2, clearing the flag.
    retry = FakeCpa([_answer(T2_BODY, COVER_2)] * 4)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=retry, danmaku=ctx.adapters.danmaku)
    second = step6_title._pick_title(ctx)
    assert not isinstance(second, StepOutcome), second
    assert second[0] == T2
    assert len(retry.title_prompts) == 1
    assert title_acceptance.FRESH_TITLE_KEY not in ClipState.load(ctx.state.path).data


# ----- 10. Round 5 audit-probe regressions: revision refusal, canon-rewritten involved carry, single fresh entry ----

def test_redo_fresh_title_refuses_published_revision(tmp_path):
    """Round 5 item 1 (probe A): `redo --fresh-title` on a revision of a published manuscript (`revised_from` set)
    must be refused at redo time with a `StateError`, leaving state and receipt untouched."""
    import shutil

    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    newdir = tmp_path / "clips/clip_r2"
    shutil.move(str(ctx.clip_dir), str(newdir))
    ctx.clip_dir = newdir
    ctx.state.data["clip"]["cid"] = "clip_r2"
    ctx.state.data["revised_from"] = {"cid": "clip", "reason": "字幕修订"}
    ctx.state.path = tmp_path / "state/clip_r2.json"
    ctx.state.save()
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    title_file.write_text(T1 + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, T1, "online", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    ctx.state.record("title_cover", ok=True, reason="", products={"title": str(title_file)}, cpa=[], note="")
    before_state = ctx.state.path.read_bytes()

    with pytest.raises(StateError, match=r"revision.*owner's word"):
        redo.redo_clip(task=tmp_path, cid="clip_r2", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
    assert ctx.state.path.read_bytes() == before_state
    assert (ctx.clip_dir / title_acceptance.RECEIPT).is_file()


def test_redo_carries_involved_when_writing_canon_changed_chosen_title_spelling(tmp_path):
    """Round 5 item 4 (probe B): when an old-format receipt lacks `involved` and writing canon rewrote `chosen.title`
    (pre-canon `母鸡卡` in `candidates.json` vs post-canon `mujica` in `title.txt` and `accepted.json`), `redo`
    recognizes the same run via `title/title.txt == receipt['title']` and carries `chosen.involved` into the receipt."""
    pre_canon_body = "母鸡卡半分钟后真的破防了"
    pre_canon_title = f"【李豆沙】{pre_canon_body}"
    post_canon_title = "【李豆沙】mujica半分钟后真的破防了"

    def _alias_yes(prompt: str) -> str:
        rows = json.loads(prompt[prompt.index("["):prompt.rindex("]") + 1])
        return json.dumps([{"id": r["id"], "same_word": r["写法"] == "母鸡卡", "why": "简称"} for r in rows],
                          ensure_ascii=False)

    cover_fix = json.dumps({"cover_lines": ["新的封面", "新笑点"]}, ensure_ascii=False)
    collab_answer = json.dumps({
        "candidates": [{"title_body": "雾深Girimi把她逗到破防了", "on_stage": ["李豆沙", "雾深Girimi"], "landing": 1}],
        "recommended": 0, "cover_lines": COVER_2,
    }, ensure_ascii=False)
    ctx, _, _ = _step6_ctx(tmp_path, [collab_answer, cover_fix], writing_canon=_alias_yes)
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    ctx.state.save()

    # Simulate files written by an older step-6 run where writing canon changed 母鸡卡 -> mujica:
    # candidates.json holds pre-canon chosen.title + involved; title.txt and accepted.json hold post-canon title (no involved).
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    title_file.write_text(post_canon_title + "\n", encoding="utf-8")
    cand = ctx.clip_dir / "title/candidates.json"
    cand.write_text(json.dumps({"chosen": {"title": pre_canon_title, "on_stage": ["李豆沙"],
                                           "involved": ["雾深Girimi"]}}, ensure_ascii=False), encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, post_canon_title, "step6", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    assert "involved" not in _receipt(ctx)
    ctx.state.record("title_cover", ok=True, reason="",
                     products={"title": str(title_file), "candidates": str(cand)}, cpa=[], note="")

    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    assert not cand.exists()
    assert _receipt(ctx)["involved"] == ["雾深Girimi"]

    ctx.state = ClipState.load(ctx.state.path)
    ctx.session = ctx.state.data["session"]
    picked = step6_title.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙×雾深Girimi】雾深Girimi把她逗到破防了"
    prior = next(c for c in json.loads(cand.read_text(encoding="utf-8"))["candidates"] if c.get("prior_accepted"))
    assert "involved_named" in prior["checks"]["failed"]


@pytest.mark.parametrize("mode", ["missing_title_txt", "mismatched_title_txt"])
def test_redo_does_not_carry_involved_when_title_txt_missing_or_mismatched_and_notes_summary(tmp_path, mode):
    """Round 5 item 4: when `candidates.json` has `chosen.involved` and the receipt lacks `involved`, but
    `title/title.txt` is missing or differs from the receipt's title, `redo` carries nothing and notes it in both
    `RedoResult['summary']` and `PROCESS.md`."""
    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)])
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    if mode == "mismatched_title_txt":
        title_file.write_text(T2 + "\n", encoding="utf-8")
    cand = ctx.clip_dir / "title/candidates.json"
    cand.write_text(json.dumps({"chosen": {"title": T1, "on_stage": ["李豆沙"], "involved": ["雾深Girimi"]}},
                               ensure_ascii=False), encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, T1, "step6", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    ctx.state.record("title_cover", ok=True, reason="",
                     products={"title": str(title_file), "candidates": str(cand)}, cpa=[], note="")

    out = redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    assert "involved" not in _receipt(ctx)
    assert "未迁入 involved" in out["summary"]
    assert "未迁入 involved" in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")


def test_step6_entries_accept_no_fresh_title_keyword():
    """Round 5 item 5: `step6_title_cover`, `pick_title`, `_pick_title`, and `_title_rounds` have no `fresh_title`
    keyword parameter; `redo --fresh-title` is the single entry point."""
    import inspect

    for fn in (step6_title.step6_title_cover, step6_title.pick_title,
               step6_title._pick_title, step6_title._title_rounds):
        assert "fresh_title" not in inspect.signature(fn).parameters, fn.__name__


def test_back_to_back_redo_fresh_title_t1_t2_t1_t3_never_replays_cached_t2(tmp_path, monkeypatch):
    """Round 5 item 5 (probe C): back-to-back `redo --fresh-title` requests cycling T1 -> T2 -> T1 -> T3 each carry a
    unique request id (even when executed at the exact same timestamp), so the third request (avoiding T1 again) makes
    a live model call and produces T3 rather than replaying cached T2."""
    import datetime as _dt

    fixed_now = _dt.datetime(2026, 11, 28, 12, 0, 0, tzinfo=_dt.timezone.utc)

    class _FrozenDateTime(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    monkeypatch.setattr(redo.dt, "datetime", _FrozenDateTime)

    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    first = si.step6_title_cover(ctx)
    assert first.ok, first
    ctx.state.record("title_cover", ok=True, reason="", products=first.products, cpa=[], note=first.note)
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == T1

    seen_requests: list[str] = []
    for wanted_body in (T2_BODY, T1_BODY, T3_BODY):
        redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
        ctx.state = ClipState.load(ctx.state.path)
        req_id = ctx.state.data[title_acceptance.FRESH_TITLE_KEY]["request"]
        assert req_id not in seen_requests
        seen_requests.append(req_id)

        cpa = FakeCpa([_answer(wanted_body, COVER_2)] * 3)
        ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa, danmaku=ctx.adapters.danmaku)
        out = step6_title.pick_title(ctx)
        assert not isinstance(out, StepOutcome), out
        assert out[0] == f"【李豆沙】{wanted_body}"
        assert len(cpa.title_prompts) == 1
        title_events = [(e.get("call_id"), bool(e.get("cached"))) for e in out[3] if e.get("call_id") == "title"]
        assert title_events == [("title", False)], title_events
        ctx.state.record("title_cover", ok=True, reason="",
                         products={"title": str(ctx.clip_dir / "title/title.txt"), "candidates": str(out[4])},
                         cpa=[], note="")
        ctx.state.save()


# ----- 11. Round 6: redo involved-carry provenance guards (step 6 DONE + by=='step6' + title.txt match) ------------

def test_redo_does_not_carry_involved_from_failed_step6_candidates_after_cover_import(tmp_path):
    """Round 6 reviewer case: after cover import forgets step 6 and a failed step-6 re-run overwrites
    `title/candidates.json` (`TITLE_NOT_ACCEPTED`, `title_cover` status `STOPPED`), `redo` must NOT attach that
    failed candidate's `involved` to the earlier receipt, must say why in the redo summary and PROCESS.md, and the
    next step-6 run must still keep the earlier title."""
    from src.autoslice.manual_lane.runner import Step, run_clip

    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, COVER_1)])
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    ctx.state.save()
    title_file = ctx.clip_dir / "title/title.txt"
    cand = ctx.clip_dir / "title/candidates.json"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    title_file.write_text(T1 + "\n", encoding="utf-8")
    cand.write_text(json.dumps({"chosen": {"title": T1, "on_stage": ["李豆沙"]}}, ensure_ascii=False), encoding="utf-8")
    # Old-format valid step6 receipt without `involved`.
    title_acceptance.write(ctx.clip_dir, T1, "step6", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    ctx.state.record("title_cover", ok=True, reason="",
                     products={"title": str(title_file), "candidates": str(cand)}, cpa=[], note="")

    # Import cover forgets title_cover while leaving title.txt and accepted.json on disk.
    cover_import.import_cover(ctx.state, ctx.clip_dir, _cover_push(tmp_path / "push", lines=("一行", "二行")),
                              decided_by="owner", authority="测试授权")
    subs = ctx.clip_dir / "subs/final.srt"
    subs.write_text("1\n00:00:00,000 --> 00:00:02,000\n我半分钟后真的破防了\n", encoding="utf-8")
    answer = json.loads(_answer("雾深Girimi听完以后愣住了", COVER_2))
    answer["candidates"][0]["involved"] = ["雾深Girimi"]
    cpa_fail = FakeCpa([json.dumps(answer, ensure_ascii=False)] * 3, judge=[judge_fail("不符合本片")] * 10)
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa_fail, danmaku=ctx.adapters.danmaku)
    failed = run_clip(ctx, [Step(6, "title_cover", "title cover", step6_title.step6_title_cover)])
    assert failed.reason == "TITLE_NOT_ACCEPTED"
    assert ClipState.load(ctx.state.path).step("title_cover").get("status") == "STOPPED"
    assert json.loads(cand.read_text(encoding="utf-8"))["chosen"]["involved"] == ["雾深Girimi"]
    assert title_file.read_text(encoding="utf-8").strip() == _receipt(ctx)["title"] == T1

    # Redo must NOT copy the failed candidate's involved into the earlier receipt, and must note why.
    out = redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    assert "involved" not in _receipt(ctx)
    assert "未迁入 involved" in out["summary"] and "STOPPED" in out["summary"]
    assert "未迁入 involved" in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")

    # On the next step-6 run with passing judges, T1 is kept (no bogus involved_named).
    ctx.state = ClipState.load(ctx.state.path)
    ctx.session = ctx.state.data["session"]
    subs.write_text("1\n00:00:00,000 --> 00:00:02,000\n我半分钟后真的破防了哈哈\n", encoding="utf-8")
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T3_BODY, COVER_2)] * 3),
                            danmaku=ctx.adapters.danmaku)
    res = run_clip(ctx, [Step(6, "title_cover", "title cover", step6_title.step6_title_cover)])
    assert res.stopped_at is None, (res.stopped_at, res.reason)
    assert title_file.read_text(encoding="utf-8").strip() == T1
    prior = next(c for c in json.loads(cand.read_text(encoding="utf-8"))["candidates"] if c.get("prior_accepted"))
    assert "involved_named" not in prior["checks"]["failed"]


def test_redo_does_not_carry_involved_for_review_receipt_and_notes_summary(tmp_path):
    """Round 6: a receipt written by `review` (even with `title_cover` DONE and `title.txt == receipt['title']`)
    has no candidate of its own in `title/candidates.json`; `redo` carries nothing and says why in the summary."""
    ctx, _, _ = _step6_ctx(tmp_path, [_answer(T2_BODY, COVER_2)])
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.parent.mkdir(parents=True, exist_ok=True)
    title_file.write_text(T1 + "\n", encoding="utf-8")
    cand = ctx.clip_dir / "title/candidates.json"
    cand.write_text(json.dumps({"chosen": {"title": T1, "on_stage": ["李豆沙"], "involved": ["雾深Girimi"]}},
                               ensure_ascii=False), encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, T1, "review", {
        "overall": "PASS", "fail_reasons": [],
        "runs": [{"overall": "PASS", "fail_reasons": []}],
        "quality": [{"overall": "PASS", "fail_reasons": []}],
        "cover": {"overall": "PASS", "fail_reasons": []},
        "authorities": [],
    })
    ctx.state.record("title_cover", ok=True, reason="",
                     products={"title": str(title_file), "candidates": str(cand)}, cpa=[], note="")

    out = redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=_no_adapters)
    assert "involved" not in _receipt(ctx)
    assert "未迁入 involved" in out["summary"] and "review" in out["summary"]
    assert "未迁入 involved" in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")


def test_a_clip_state_that_cannot_be_read_stops_instead_of_missing_a_fresh_title_request(tmp_path):
    """an unreadable state file read as "no `redo --fresh-title` request", and the old title was kept."""
    from types import SimpleNamespace

    from src.autoslice.manual_lane.input_guard import InputUnreadable

    path = tmp_path / "state.json"
    path.write_text('{"fresh_title": {"previous_title": "旧', encoding="utf-8")
    with pytest.raises(InputUnreadable, match="换新标题的请求"):
        title_fresh.fresh_title_request(SimpleNamespace(state=SimpleNamespace(data={}, path=path)))
