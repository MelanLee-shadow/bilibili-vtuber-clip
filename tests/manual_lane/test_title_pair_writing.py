"""The writing half of the title/cover pair : the writer writes each pair with its own division (`pairing`),
the pair judge (skill 五 「题封成对」, references/pair-judge-prompt.md) reads the cover words beside the title -- never the
pairing the reading chose -- and vetoes a pair whose division does not hold or whose order is wrong, and the block step
only lays out.  Fakes only: no model, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_title_keep import T1_BODY, _answer, _step6_ctx

from src.autoslice.manual_lane import step6_title, title_acceptance, title_authority
from src.autoslice.manual_lane.runner import StepOutcome

PROMPTS = Path(__file__).resolve().parents[2] / "assets/manual_lane/prompts"
PAIR_OK = {"division_holds": True, "order_ok": True, "why": ""}


# ----- the judge ------------------------------------------------------------------------------------------------
def test_the_pair_judge_reads_the_cover_words_beside_the_title_and_the_pair_rules():
    text, sources = title_authority.pair_prompt("1 0:00.00 [李豆沙] 一句", "【李豆沙】标题正文", ["封面甲", "封面乙"])
    editorial = title_authority.load_title_editorial_method()
    assert "封面甲 / 封面乙" in text and "标题正文" in text and editorial.pair_rules.strip() in text and "@@" not in text
    assert sources == (editorial.sources[0], editorial.pair_source)
    bare, _ = title_authority.pair_prompt("1 0:00.00 [李豆沙] 一句", "【李豆沙】标题正文", [])
    assert "（无封面字）" in bare


def test_the_pair_rules_are_the_skills_section_verbatim():
    from src.autoslice import title_editorial_method as tem

    root = Path(__file__).resolve().parents[2]
    for channel in ("huali", "sumi", "sumire"):
        skill = (root / "assets" / channel / "title_method/SKILL.md").read_text(encoding="utf-8")
        section = skill.split(tem.SKILL_PAIR_SECTION[0], 1)[1].split(tem.SKILL_PAIR_SECTION[1], 1)[0].strip()
        deployed = json.loads((root / "assets" / channel / "title_editorial_method.json").read_text(encoding="utf-8"))
        assert section and deployed["pair_rules"].strip() in skill and deployed["pair_rules"].strip() in section


@pytest.mark.parametrize("pair,reason", [({"division_holds": False}, "division_holds"),
                                         ({"order_ok": False}, "order_ok")])
def test_a_pair_whose_division_or_order_does_not_hold_is_failed(pair, reason):
    verdict = title_authority.pair_verdict({"pair": {**PAIR_OK, **pair}})
    assert verdict[reason] is False and title_authority.PAIR_REASONS[reason]


@pytest.mark.parametrize("answer", [{}, {"pair": {"division_holds": None, "order_ok": True}}, {"pair": "PASS"}])
def test_a_pair_judge_answer_without_both_items_is_no_verdict(answer):
    with pytest.raises(title_authority.UnreadableVerdict):
        title_authority.pair_verdict(answer)


# ----- the writer -----------------------------------------------------------------------------------------------
def test_the_writer_is_not_told_the_readings_pairing_and_states_each_pairs_division(tmp_path):
    answer = json.dumps({"candidates": [{"sells": "事", "landing": 1, "pairing": "封面演、标题给第二样东西",
                                         "title_body": T1_BODY, "cover_lines": ["半分钟能怎样", "破防了"],
                                         "on_stage": ["李豆沙"], "involved": [], "support": "", "why": "x"}],
                         "order": [0]}, ensure_ascii=False)
    ctx, cpa, _ = _step6_ctx(tmp_path, [answer])
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    prompt = cpa.title_prompts[0]
    assert "题封配合（读片定的" not in prompt and "互相解释" not in prompt
    saved = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert saved["chosen"]["pairing"] == "封面演、标题给第二样东西"


def test_the_judge_of_a_round_is_given_the_cover_and_no_pairing(tmp_path, monkeypatch):
    seen = []
    real = title_authority.pair_prompt

    def spy(track_lines, title, cover_lines):
        seen.append(list(cover_lines))
        return real(track_lines, title, cover_lines)

    monkeypatch.setattr(title_authority, "pair_prompt", spy)
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, ["半分钟能怎样", "破防了"])])
    assert not isinstance(step6_title._pick_title(ctx), StepOutcome)
    assert seen and all(cover == ["半分钟能怎样", "破防了"] for cover in seen)


def test_a_receipt_records_the_pair_contract_it_was_written_under(tmp_path):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, ["半分钟能怎样", "破防了"])])
    assert not isinstance(step6_title._pick_title(ctx), StepOutcome)
    receipt = json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["pair_rules"] == title_acceptance.PAIR_RULES == 3
    assert receipt["pair"]["overall"] == "PASS" and "pairing" not in receipt["pair"]


# ----- the block step only lays out -----------------------------------------------------------------------------
def test_the_block_step_is_told_it_only_lays_out_and_never_moves_title_words_onto_the_cover():
    text = (PROMPTS / "cover_blocks_write.md").read_text(encoding="utf-8")
    assert "这一步只排版" in text and "不把标题里的说法搬到封面上" in text and "不改配合方式" in text
    assert not (PROMPTS / "cover_text_write.md").exists()     # only step 6's writer writes the pair: no cover-only writer
