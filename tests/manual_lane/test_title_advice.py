"""The writing judge's advisory items (skill 八.4,): the channel's template names, on its 建议项： line, the
items whose failure is advice and not a veto (lidousha: named, setup, mishap).  An advisory failure never fails the
verdict, it is returned as `advice`, goes to the next round's writer like a fail reason, and among candidates already
judged and passed the one with fewer advice goes first; no candidate is judged for it.  A template without the line
vetoes on all four, as before.  The line is read by the caller only: the judge is sent the text that produced the
stored answers."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import QUALITY_PASS, FakeCpa, FakeRemote, make_ctx, pair_pass, pick_answer, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step6_title, title_acceptance, title_authority
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice import title_editorial_method
from src.autoslice.title_editorial_method import load_title_editorial_method

REPO = Path(__file__).resolve().parents[2]
# The commit whose projection (skill 863c3d11) the writing judge's stored answers were produced from; a
# deliberate change of what the writing judge reads is re-measured and moves this commit.
STORED_ANSWERS_COMMIT = "8e8ab3d30e205a1d3a0c9a8a22490cae40f38c3f"
BODIES = ["她半分钟后真的破防了", "这一段她越讲越心虚了", "她把自己的台词全部拆台了"]


def _answer(**items):
    """A writing judge's answer: QUALITY_PASS with the named items failed (`named="why"`)."""
    answer = json.loads(QUALITY_PASS)
    for key, why in items.items():
        answer[key] = {**answer[key], "ok": False, "why": why}
    if items:
        answer.update(overall="FAIL", fail_reasons=[f"{k} 不过" for k in items])
    return answer


def test_the_channels_template_declares_named_setup_mishap_and_open_advisory():
    shape = title_authority.quality_shape(load_title_editorial_method().quality_template)
    assert shape.advisory == ("named", "setup", "mishap", "open")


def test_an_answer_failing_only_named_passes_with_one_advice_entry():
    verdict = title_authority.quality_verdict(_answer(named="分不出是哪位嘉宾说的"))
    assert verdict == {"overall": "PASS", "fail_reasons": [],
                       "advice": [title_authority.QUALITY_ITEM["named"] + "（分不出是哪位嘉宾说的）"]}


@pytest.mark.parametrize("key", ["named", "setup", "mishap", "open"])
def test_an_omitted_advisory_item_is_marked_unjudged_not_failed(key):
    missing = _answer()
    del missing[key]
    verdict = title_authority.quality_verdict(missing)
    assert verdict == {"overall": "PASS", "fail_reasons": [],
                       "advice": [title_authority.QUALITY_ITEM[key] + "（写法判官没有判这一项）"]}
    judged = title_authority.quality_verdict(_answer(**{key: "没通过"}))
    assert judged["advice"] == [title_authority.QUALITY_ITEM[key] + "（没通过）"]


def test_judges_fail_explained_by_advice_does_not_veto():
    answer = _answer(named="分不清人")
    assert answer["overall"] == "FAIL"
    assert title_authority.quality_verdict(answer) == {
        "overall": "PASS", "fail_reasons": [], "advice": [title_authority.QUALITY_ITEM["named"] + "（分不清人）"]}


def test_judges_unexplained_fail_still_vetoes():
    answer = _answer()
    answer["overall"] = "FAIL"
    assert title_authority.quality_verdict(answer) == {"overall": "FAIL", "fail_reasons": ["写法判官判 FAIL"]}


def test_failing_open_is_advisory_while_a_hard_veto_beside_it_still_fails():
    # `open` is now advisory (passes with advice when alone, preventing over-strict rejection of natural punchlines)
    soft_only = title_authority.quality_verdict(_answer(open="后面又解释了原因", setup="把猪塑当成实物塑像"))
    assert soft_only["overall"] == "PASS" and soft_only["fail_reasons"] == []
    assert title_authority.QUALITY_ITEM["open"] + "（后面又解释了原因）" in soft_only["advice"]
    assert title_authority.QUALITY_ITEM["setup"] + "（把猪塑当成实物塑像）" in soft_only["advice"]

    # Hard vetoes (e.g. banned editor_comment or pair failure) still fail while keeping advisory items in `advice`
    hard_and_soft = _answer(open="后面又解释了原因", setup="要读两遍")
    hard_and_soft["banned"]["editor_comment"] = "给出了最致命的一击"
    verdict = title_authority.quality_verdict(hard_and_soft)
    assert verdict["overall"] == "FAIL"
    assert "编辑的评语：给出了最致命的一击" in verdict["fail_reasons"]
    assert title_authority.QUALITY_ITEM["open"] + "（后面又解释了原因）" in verdict["advice"]
    assert title_authority.QUALITY_ITEM["setup"] + "（要读两遍）" in verdict["advice"]


def test_a_template_without_the_advisory_line_vetoes_on_all_four_items(monkeypatch):
    template = "\n".join(line for line in load_title_editorial_method().quality_template.splitlines()
                         if not line.startswith(title_authority.QUALITY_ADVISORY_LINE))
    assert title_authority.quality_shape(template).advisory == ()
    monkeypatch.setattr(title_authority, "load_title_editorial_method", lambda: SimpleNamespace(quality_template=template))
    for key in title_authority.QUALITY_OK:
        verdict = title_authority.quality_verdict(_answer(**{key: "x"}))
        assert verdict["overall"] == "FAIL" and "advice" not in verdict, key


def test_an_advisory_line_naming_something_else_is_refused():
    template = load_title_editorial_method().quality_template.replace("建议项：named、setup、mishap、open", "建议项：named、swap")
    try:
        title_authority.quality_shape(template)
    except title_authority.AuthorityError as exc:
        assert "swap" in str(exc)
    else:
        raise AssertionError("an advisory line naming a non-item must be refused")


@pytest.mark.parametrize("line", ["建议项:named、setup、mishap", "  建议项: named、setup、mishap",
                                  "建议项 :named、setup、mishap"])
def test_ascii_colon_after_advisory_is_rejected(line):
    original = load_title_editorial_method().quality_template
    template = original.replace("建议项：named、setup、mishap、open", line)
    assert template != original
    with pytest.raises(title_authority.AuthorityError, match="全角冒号"):
        title_authority.quality_shape(template)


@pytest.mark.parametrize("fault", ["missing_json", "ascii_colon"])
def test_builder_rejects_bad_writing_template_before_writing_projection(tmp_path, monkeypatch, fault):
    skill = tmp_path / "skill"
    references = skill / "references"
    references.mkdir(parents=True)
    (skill / "SKILL.md").write_text("## 四、标题\n正文\n## 五、封面\n封面\n## 六、画面\n"
                                    "3. **意思**：x\n\n   **判官守则**：y\n", encoding="utf-8")
    (references / "examples.md").write_text("示例", encoding="utf-8")
    (references / "judge-prompt.md").write_text("# 模板\n\n---\n@@RULES@@\n", encoding="utf-8")
    template = load_title_editorial_method().quality_template
    broken = (template.replace('{"named"', '{"not_named"') if fault == "missing_json" else
              template.replace("建议项：", "建议项:"))
    assert broken != template
    (references / "quality-judge-prompt.md").write_text("# 模板\n\n---\n" + broken, encoding="utf-8")
    out = tmp_path / "projection.json"
    out.write_text("existing projection", encoding="utf-8")
    command = [sys.executable, str(REPO / "scripts/build_title_editorial_method.py"),
               "--skill-root", str(skill), "--output", str(out)]
    run = subprocess.run(command, cwd=REPO, capture_output=True, text=True)
    assert run.returncode != 0 and "writing-judge template" in run.stderr
    assert out.read_text(encoding="utf-8") == "existing projection"
    (references / "quality-judge-prompt.md").write_text("# 模板\n\n---\n" + template, encoding="utf-8")
    run = subprocess.run(command, cwd=REPO, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", out)
    assert title_authority.quality_verdict(_answer(named="分不清人"))["overall"] == "PASS"


def _projection_at(commit, tmp_path):
    shown = subprocess.run(["git", "-C", str(REPO), "show", f"{commit}:assets/lidousha/title_editorial_method.json"],
                           capture_output=True)
    if shown.returncode:
        pytest.skip(f"commit {commit} is not in this tree's history (a snapshot without it)")
    path = tmp_path / "base_method.json"
    path.write_bytes(shown.stdout)
    return path


def test_the_writing_judge_is_sent_the_text_without_the_advisory_line(tmp_path, monkeypatch):
    """The 建议项： line is read only by the caller (quality_shape); stripping it leaves the exact template text sent to
    the model, with section 四 verbatim in @@RULES@@."""
    subtitles = "1 0:01.00 [李豆沙] 我没有破防\n2 0:03.50 [弹幕] 破防了"
    title = "【李豆沙】她半分钟后真的破防了"
    now = title_authority.quality_prompt(subtitles, title)[0]
    method = load_title_editorial_method()
    assert title_authority.QUALITY_ADVISORY_LINE in method.quality_template
    assert title_authority.QUALITY_ADVISORY_LINE not in now
    plain_template = "\n".join(line for line in method.quality_template.split("\n")
                               if not line.strip().startswith(title_authority.QUALITY_ADVISORY_LINE))
    assert plain_template == title_authority.quality_model_text(method.quality_template)
    monkeypatch.setattr(title_authority, "load_title_editorial_method",
                        lambda: SimpleNamespace(
                            quality_template=plain_template,
                            sections=method.sections,
                            sources=method.sources,
                            quality_source=method.quality_source,
                        ))
    base = title_authority.quality_prompt(subtitles, title)[0]
    assert now == base
    assert title_authority.QUALITY_ADVISORY_LINE not in base


# ----- the round: advice is recorded and reaches the writer; it never buys another judgement -----------------------
def _cand(body):
    return {"title_body": body, "on_stage": ["李豆沙"], "landing": 1}


def _round(*bodies):
    return json.dumps({"candidates": [_cand(b) for b in bodies], "recommended": 0, "cover_lines": ["破防了", "半分钟就崩"]},
                      ensure_ascii=False)


def _run(tmp_path, answers, **options):
    cpa = FakeCpa(answers, **options)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    return ctx, cpa, si.pick_title(ctx)


def _judge_calls(cpa):
    return sorted(c for c in cpa.calls if c.startswith("title-judge"))


def test_a_first_candidate_passing_with_advice_ends_the_rounds_judging_as_before(tmp_path):
    advised = json.dumps(_answer(named="分不出是哪位嘉宾说的"), ensure_ascii=False)
    ctx, cpa, picked = _run(tmp_path / "advised", [_round(*BODIES)], pick=[pick_answer([0, 1, 2])], quality=[advised])
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙】{BODIES[0]}"
    _b, base_cpa, base_picked = _run(tmp_path / "plain", [_round(*BODIES)], pick=[pick_answer([0, 1, 2])],
                                     quality=[QUALITY_PASS])
    assert base_picked[0] == picked[0]
    assert _judge_calls(cpa) == _judge_calls(base_cpa)
    assert not any(c.startswith("title-judge-r0c") for c in cpa.calls)
    record = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    first = record["candidates"][0]
    assert first["accepted"] is True and step6_title.advice_count(first["judge"]) == 2   # both runs advised
    assert first["judge"]["advice"] == [title_authority.QUALITY_ITEM["named"] + "（分不出是哪位嘉宾说的）"]
    receipt = json.loads((ctx.clip_dir / "title/accepted.json").read_text(encoding="utf-8"))
    assert receipt["title"] == picked[0]


def _judged(title, advice):
    return {"title": title, "accepted": True, "checks": {"ok": True, "failed": [], "score": 1.0},
            "judge": {"overall": "PASS", "quality": [{"overall": "PASS", "fail_reasons": [], "advice": advice}] * 2}}


def test_of_candidates_already_judged_and_passed_the_one_with_fewer_advice_is_chosen():
    rnd = {"candidates": [_judged("甲", ["a"]), _judged("乙", []), _judged("丙", ["a", "b"])], "order": [0, 1, 2]}
    chosen, forced = step6_title._choose_title([rnd])
    assert chosen is not None and chosen["title"] == "乙" and forced is False


def test_equal_advice_keeps_the_rounds_order():
    rnd = {"candidates": [_judged("甲", ["a"]), _judged("乙", ["b"])], "order": [1, 0]}
    chosen, _forced = step6_title._choose_title([rnd])
    assert chosen is not None and chosen["title"] == "乙"


def test_advice_reaches_the_next_rounds_feedback(tmp_path):
    failed = _answer(open="后面又解释了原因", named="分不出是哪位嘉宾说的")
    failed["banned"]["editor_comment"] = "给出了最致命的一击"
    rounds = [_round(*[f"第{r}轮的{b}" for b in BODIES]) for r in range(2)]
    _ctx, cpa, picked = _run(tmp_path, rounds, pick=[pick_answer([0, 1, 2]) for _ in range(2)],
                             quality=[json.dumps(failed, ensure_ascii=False)] * 3)
    assert not isinstance(picked, StepOutcome), picked
    feedback = [p for p in cpa.prompts if "上一轮候选没有一条通过" in p]
    assert feedback, "the second round was asked with the first round's feedback"
    assert "写法建议（第八节第 4 条，不否决）：" + title_authority.QUALITY_ITEM["named"] + "（分不出是哪位嘉宾说的）" in feedback[0]
    assert title_authority.QUALITY_ITEM["open"] + "（后面又解释了原因）" in feedback[0]
    assert "编辑的评语：给出了最致命的一击" in feedback[0]


def test_old_receipt_without_advice_is_still_accepted(tmp_path):
    title = "【李豆沙】她半分钟后真的破防了"
    plain = {"overall": "PASS", "fail_reasons": []}
    judge = {"overall": "PASS", "fail_reasons": [], "runs": [plain, plain], "quality": [plain, plain],
             "cover": plain, "authorities": []}
    title_acceptance.write(tmp_path, title, "step6", judge, pair=pair_pass(title))
    receipt = json.loads((tmp_path / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert "advice" not in receipt["judge"] and all("advice" not in r for r in receipt["judge"]["quality"])
    assert title_acceptance.load_receipt(tmp_path).status == "ok"
    assert title_acceptance.problem(tmp_path, title=title) == ""
    assert title_acceptance.problem(tmp_path, title=title + "改")


@pytest.mark.parametrize("third,expected", [("pass", "PASS"), ("fail", "FAIL")])
def test_an_advised_run_counts_in_the_majority_and_the_receipt(tmp_path, third, expected):
    advised = json.dumps(_answer(named="分不清人", open="后面多了一拍决定"), ensure_ascii=False)
    rej_obj = _answer(open="后面多了一拍决定")
    rej_obj["banned"]["editor_comment"] = "场外总结"
    rejected = json.dumps(rej_obj, ensure_ascii=False)

    class PerRunCpa(FakeCpa):
        def _quality_answer(self, call_id):
            return {"1": advised, "2": rejected, "3": QUALITY_PASS if third == "pass" else rejected}[
                call_id.rsplit("-q", 1)[1]]

    cpa = PerRunCpa([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    title = "【李豆沙】她半分钟后真的破防了"
    judged = step6_title.title_judge(ctx, "title-judge-majority", "字幕", title, ["封面"], [])
    assert not isinstance(judged, StepOutcome)
    assert judged["overall"] == expected
    assert [r["overall"] for r in judged["quality"]] == ["PASS", "FAIL", expected]
    assert judged["quality"][0]["advice"] == [
        title_authority.QUALITY_ITEM["named"] + "（分不清人）",
        title_authority.QUALITY_ITEM["open"] + "（后面多了一拍决定）",
    ]
    assert any(call.endswith("-q3") for call in cpa.calls)
    title_acceptance.write(ctx.clip_dir, title, "step6", judged)
    assert title_acceptance.load_receipt(ctx.clip_dir).status == ("ok" if expected == "PASS" else "unaccepted")


def test_sumire_zhusu_candidate_passes_under_relaxed_writing_judge_and_blind_read_prompts():
    """Real regression (Sumire 12072002_trim cand #8): writing judge flagged setup+mishap over '猪塑';
    both are advisory (along with open), and blind-read prompts explicitly exempt X塑 + channel glossary."""
    from src.autoslice.manual_lane import channel

    sumire_cand8_q = _answer(
        mishap="前15个字只读得出有用就拿来玩，得先懂猪塑才看得出她在拆自己的台",
        setup="「猪塑」是圈内说法，单看标题可能把它理解成猪的塑像",
    )
    verdict = title_authority.quality_verdict(sumire_cand8_q)
    assert verdict["overall"] == "PASS" and verdict["fail_reasons"] == []
    assert len(verdict["advice"]) == 2

    t_blind = channel.prompt("title_blind_read.md")
    c_blind = channel.prompt("cover_blind_read.md")
    assert "X塑" in t_blind and "猪塑" in t_blind and "{blind_read_glossary}" not in t_blind
    assert "X塑" in c_blind and "猪塑" in c_blind and "{blind_read_glossary}" not in c_blind
    if channel.PROFILE_ID == "lidousha":
        assert "侄女＝直女" in t_blind and "侄女＝直女" in c_blind
