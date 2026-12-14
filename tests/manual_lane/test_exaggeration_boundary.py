"""The exaggeration boundary (cleanup order 2-C): where "暴力女"-style names may be used, the writer's supporting line, and
the fact judge that reads it.  Mechanical only (no model): the real-judge cases are run by
scripts/eval_exaggeration_judge.py on the same cases file."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx, srt

from src.autoslice import title_editorial_method as tem
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step6_title, title_authority

REPO = Path(__file__).resolve().parents[2]
CASES = json.loads((Path(__file__).parent / "exaggeration_judge_cases.json").read_text(encoding="utf-8"))["cases"]
EXPECT = {"supported": "PASS", "invented": "FAIL", "guest_label": "FAIL"}


def five_rules(method) -> list[str]:
    """The boundary's five numbered rules, read from the deployed text itself: the tests pin that there are five, that the
    writer and the judge are handed each of them, and where the support field lives, not their wording (the wording is the
    skill's to change, and a rule keyed on literal phrases fails the day the owner rewords it)."""
    return re.findall(r"^\d+\. \*\*(.+?)\*\*", method.exaggeration, flags=re.M)


# ----- the cases the real judge is run on -------------------------------------------------------------------------------
def test_each_kind_of_case_has_at_least_two_and_expects_what_its_kind_means():
    for group, verdict in EXPECT.items():
        mine = [c for c in CASES if c["group"] == group]
        assert len(mine) >= 2, group
        assert {c["expect"] for c in mine} == {verdict}, group
    assert len({c["id"] for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_a_case_is_a_judgeable_title_over_numbered_speaker_lines(case):
    assert case["title"].startswith("【李豆沙】")
    lines = case["subtitle"].splitlines()
    assert lines and all(re.fullmatch(r"\d+ \d+:\d\d\.\d\d \[[^\]]+\] .+", line) for line in lines)
    speakers = {re.search(r"\[([^\]]+)\]", line).group(1) for line in lines}
    assert speakers <= set(case["participants"].split("、"))


def test_the_supported_cases_name_a_support_line_that_the_subtitle_holds():
    """The fixtures are honest: a supported case's own words are in its subtitle (the judge is not asked to guess)."""
    for case in (c for c in CASES if c["group"] == "supported"):
        assert case["exaggeration_support"].strip()
        words = re.findall(r"「([^」]+)」", case["exaggeration_support"])
        assert words and all(w in case["subtitle"] for w in words), case["id"]


# ----- the boundary reaches the writer and the judge --------------------------------------------------------------------
def test_the_deployed_boundary_states_the_five_rules_and_asks_for_the_support_field():
    method = tem.load_title_editorial_method()
    assert len(five_rules(method)) == 5 and all(rule.strip() for rule in five_rules(method))
    assert "exaggeration_support" in method.exaggeration
    assert "upload_tag_policy.json" in method.exaggeration       # rule 3 points at the tag table, which this does not touch
    assert "例子只是例子" in method.exaggeration
    assert "references/exaggeration-boundary.md" in method.sections      # the one pointer line in section 四


def test_the_writer_is_given_the_boundary_and_the_output_field():
    method = tem.load_title_editorial_method()
    assert "### 夸张的边界" in tem.format_title_editorial_method(method)
    assert method.exaggeration in tem.format_title_editorial_method(method)
    answer_format = (REPO / "assets/manual_lane/prompts/title.md").read_text(encoding="utf-8")
    assert '"exaggeration_support"' in answer_format
    for old in ("landing", "archetype", "click_reason", "title_body", "on_stage", "involved", "situation", "punchline",
                "punchline_source", "why_click", "rationale"):       # the existing fields stay
        assert f'"{old}"' in answer_format


def test_the_fact_judge_is_told_a_supported_amplification_is_not_forgery_and_an_unsupported_one_is():
    template = tem.load_title_editorial_method().judge_template
    assert "找得到支撑" in template and "找不到" in template and "写手声明的夸张支撑" in template   # supported passes, unsupported fails; the writer's line is a clue
    assert "夸张一档、3 剪 1" not in template        # the old blanket pass for any exaggeration is gone


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_the_rendered_judge_prompt_holds_the_boundary_the_case_and_its_support(case):
    prompt, _ = title_authority.judge_prompt(case["subtitle"], case["title"], ["", ""],
                                             participants=case["participants"].split("、"), premise=case["premise"],
                                             exaggeration_support=case["exaggeration_support"])
    assert "@@" not in prompt
    assert prompt.count("=== 夸张的边界 ===") == 1 and all(rule in prompt for rule in five_rules(tem.load_title_editorial_method()))
    assert case["subtitle"] in prompt and case["title"].removeprefix("【李豆沙】") in prompt
    assert ("=== 写手声明的夸张支撑" in prompt) == bool(case["exaggeration_support"])
    if case["exaggeration_support"]:
        assert "仅是线索" in prompt and prompt.rstrip().endswith(case["exaggeration_support"])


def test_the_judge_still_answers_in_the_six_fields_and_no_new_red_line():
    template = tem.load_title_editorial_method().judge_template
    last = [line for line in template.splitlines() if line.startswith('{"title_overall"')][-1]
    assert list(json.loads(last)) == ["title_overall", "title_hit_rule", "title_fail_reasons", "cover_overall",
                                      "cover_hit_rule", "cover_fail_reasons"]
    assert title_authority.FACT_TITLE_RULES == {"wrong_speaker_or_target", "meaning_inverted_or_retracted_as_final",
                                               "invented_fact", "modality_shifted"}


# ----- the projection carries the boundary like any other source ------------------------------------------------------
def _skill(root: Path, boundary: str | None) -> Path:
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text("## 四、标题\n正文\n## 五、封面\n封面\n## 六、画面\n"
                                   "3. **意思**：事实\n\n   **判官守则**：守则\n", encoding="utf-8")
    (root / "references/examples.md").write_text("# 示范\n", encoding="utf-8")
    (root / "references/judge-prompt.md").write_text("# 判官\n\n---\n@@RULES@@\n@@EXAGGERATION@@\n", encoding="utf-8")
    (root / "references/quality-judge-prompt.md").write_text(
        "# 写法\n\n---\n@@RULES@@\n" + '{"named": {"ok": true}, "last_clause": {"whose": "host|others"}, "banned": {"x": ""}}\n',
        encoding="utf-8")
    if boundary is not None:
        (root / "references/exaggeration-boundary.md").write_text(boundary, encoding="utf-8")
    return root


def test_a_method_with_the_boundary_projects_it_and_one_without_projects_nothing(tmp_path):
    with_it = tem.extract_title_editorial_method(_skill(tmp_path / "a" / "skill", "# 边界\n五条\n"))
    assert with_it.exaggeration == "# 边界\n五条" and tem.projection_data(with_it)["exaggeration"] == "# 边界\n五条"
    without = tem.extract_title_editorial_method(_skill(tmp_path / "b" / "skill", None))
    assert without.exaggeration == "" and "exaggeration" not in tem.projection_data(without)
    assert "夸张的边界" not in tem.format_title_editorial_method(without)


def test_an_empty_exaggeration_key_in_a_projection_is_refused(tmp_path, monkeypatch):
    data = json.loads(tem.TITLE_EDITORIAL_METHOD.read_text(encoding="utf-8"))
    for value in ("", "  ", 5):
        broken = tmp_path / "broken.json"
        broken.write_text(json.dumps({**data, "exaggeration": value}, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(tem, "TITLE_EDITORIAL_METHOD", broken)
        with pytest.raises(tem.AuthorityError):
            tem.load_title_editorial_method()
    absent = {k: v for k, v in data.items() if k != "exaggeration"}
    broken.write_text(json.dumps(absent, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(tem, "TITLE_EDITORIAL_METHOD", broken)
    assert tem.load_title_editorial_method().exaggeration == ""      # a channel whose method has none loads as before


def test_a_template_with_the_slot_and_a_method_without_the_boundary_renders_the_slot_empty(monkeypatch):
    method = tem.load_title_editorial_method()
    bare = tem.EditorialMethod(method.hooks, method.sections, method.judge_rules, method.examples, method.sources,
                               method.judge_template, method.judge_source, method.quality_template,
                               method.quality_source)
    monkeypatch.setattr(title_authority, "load_title_editorial_method", lambda: bare)
    prompt, _ = title_authority.judge_prompt("1 0:01.00 [李豆沙] 句子", "【李豆沙】标题", ["", ""])
    assert "@@" not in prompt and "夸张的边界 ===" not in prompt


# ----- the writer's line travels to the fact judge, and only to it ----------------------------------------------------
def test_the_support_line_goes_to_the_fact_judge_and_not_to_the_writing_judge(tmp_path):
    cpa = FakeCpa([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    judged = step6_title.title_judge(ctx, "title-judge-x", "1 0:01.00 [李豆沙] 我就是暴力女", "【李豆沙】暴力女本女",
                                     ["", ""], [], exaggeration_support="第1句：我就是暴力女")
    assert not isinstance(judged, step6_title.StepOutcome) and judged["overall"] == "PASS"
    fact = [p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if "-q" not in c]
    quality = [p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if "-q" in c]
    assert fact and all("第1句：我就是暴力女" in p for p in fact)
    assert quality and all("第1句：我就是暴力女" not in p for p in quality)
    plain = FakeCpa([])
    step6_title.title_judge(make_ctx(tmp_path / "p", remote=FakeRemote(), cpa=plain), "title-judge-y",
                            "1 0:01.00 [李豆沙] 句子", "【李豆沙】标题", ["", ""], [])
    assert not any("=== 写手声明的夸张支撑" in p for p in plain.prompts)      # no claim, no section


def test_a_candidates_support_line_survives_parsing_and_reaches_its_judge_in_the_round(tmp_path):
    body = "暴力女一路扫积木"
    answer = json.dumps({"candidates": [
        {"title_body": body, "on_stage": ["李豆沙"], "landing": 1, "exaggeration_support": "第3句：她把积木全扫了"},
        {"title_body": "她嘴硬说顶多买一点", "on_stage": ["李豆沙"], "landing": 1, "exaggeration_support": ""}],
        "recommended": 0, "cover_lines": ["现场一片狼藉", "全被掀翻了"]}, ensure_ascii=False)
    assert step6_title._raw_title_candidates(json.loads(answer))[0]["exaggeration_support"] == "第3句：她把积木全扫了"
    cpa = FakeCpa([answer])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, step6_title.StepOutcome), picked
    judged_for = {c: p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if c.startswith("title-judge-r0") and "-q" not in c}
    assert judged_for and any("第3句：她把积木全扫了" in p for p in judged_for.values())
