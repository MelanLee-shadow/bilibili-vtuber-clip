"""The writing half of the title/cover pair: the writer is told the pairing the reading chose and states how the pair is
divided, the writing judge reads the cover words beside the title and vetoes a pair whose division does not hold or whose
order is wrong, and the block step only lays out.  Fakes only: no model, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_title_keep import COVER_1, T1_BODY, _answer, _step6_ctx

from src.autoslice.manual_lane import step6_title, title_acceptance, title_authority, title_understanding
from src.autoslice.manual_lane.runner import StepOutcome

PROMPTS = Path(__file__).resolve().parents[2] / "assets/manual_lane/prompts"
PAIR_OK = {"division_holds": True, "order_ok": True, "why": ""}


def _quality(**pair):
    return {"named": {"ok": True, "why": ""}, "mishap": {"ok": True, "words": "x", "why": ""},
            "last_clause": {"text": "x", "whose": "host", "evidence": "3"},
            "banned": {k: "" for k in title_authority.quality_shape(
                title_authority.load_title_editorial_method().quality_template).banned},
            "pronouns": [], "setup": {"ok": True, "why": ""}, "open": {"ok": True, "why": ""},
            "swap": {"holds_with_other_host": False, "why": ""}, "pair": {**PAIR_OK, **pair}, "overall": "PASS",
            "fail_reasons": []}


# ----- the judge ------------------------------------------------------------------------------------------------
def test_the_writing_judge_reads_the_cover_words_and_the_pairing_beside_the_title():
    text, _ = title_authority.quality_prompt("1 0:00.00 [李豆沙] 一句", "【李豆沙】标题正文", ["封面甲", "封面乙"], "互相解释")
    assert "封面字：封面甲 / 封面乙" in text and "读片定的题封配合：互相解释" in text and "@@" not in text
    bare, _ = title_authority.quality_prompt("1 0:00.00 [李豆沙] 一句", "【李豆沙】标题正文")
    assert "封面字：（无封面字）" in bare and "读片定的题封配合：（未标明）" in bare


def test_the_template_asks_for_the_pair_item_and_the_judge_answer_is_checked_against_it():
    template = title_authority.load_title_editorial_method().quality_template
    assert title_authority.quality_shape(template).pair
    assert title_authority.quality_verdict(_quality())["overall"] == "PASS"


@pytest.mark.parametrize("pair,reason", [({"division_holds": False}, "题封分工不成立"),
                                         ({"order_ok": False}, "题封顺序泄底"),
                                         ({"division_holds": None}, "题封分工不成立")])
def test_a_pair_whose_division_or_order_does_not_hold_is_failed_by_the_writing_judge(pair, reason):
    verdict = title_authority.quality_verdict(_quality(**pair))
    assert verdict["overall"] == "FAIL" and any(reason in r for r in verdict["fail_reasons"])


def test_a_writing_judge_answer_without_the_pair_item_is_not_a_pass():
    answer = _quality()
    del answer["pair"]
    verdict = title_authority.quality_verdict(answer)
    assert verdict["overall"] == "FAIL" and any("没有判题封分工" in r for r in verdict["fail_reasons"])


def test_a_template_that_does_not_ask_for_the_pair_is_not_held_to_it(monkeypatch):
    """Another channel's template without the item is judged as before."""
    editorial = title_authority.load_title_editorial_method()
    template = "\n".join(line.replace('"pair":{"division_holds":true,"order_ok":true,"why":""},', "")
                         for line in editorial.quality_template.splitlines())
    monkeypatch.setattr(title_authority, "load_title_editorial_method",
                        lambda: type(editorial)(**{**editorial.__dict__, "quality_template": template}))
    answer = _quality()
    del answer["pair"]
    assert not title_authority.quality_shape(template).pair
    assert title_authority.quality_verdict(answer)["overall"] == "PASS"


# ----- the writer -----------------------------------------------------------------------------------------------
def test_the_writer_is_told_the_pairing_and_its_halves_and_states_the_division(tmp_path):
    pair = {"title_carries": "回答", "cover_carries": "话题", "loudest_on": "标题"}
    answer = json.dumps({"candidates": [{"title_body": T1_BODY, "on_stage": ["李豆沙"], "landing": 1}], "recommended": 0,
                         "pair": pair, "cover_lines": ["半分钟能怎样", "破防了"]}, ensure_ascii=False)
    ctx, cpa, _ = _step6_ctx(tmp_path, [answer])
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    prompt = cpa.title_prompts[0]
    assert "题封配合（读片定的，标题和封面字是一对，两边各自完整自足）：互相解释；情境/实例锚点在字幕第 3 句，反差/笑点落点在第 5 句" in prompt
    assert "顶层 pair 写明分工" in prompt and '"pair": {"title_carries"' in prompt
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["pair"] == pair


def test_the_judge_of_a_round_is_given_the_cover_and_the_pairing(tmp_path, monkeypatch):
    seen = []
    real = title_authority.quality_prompt

    def spy(track_lines, title, cover_lines=(), pairing=""):
        seen.append((list(cover_lines), pairing))
        return real(track_lines, title, cover_lines, pairing)

    monkeypatch.setattr(title_authority, "quality_prompt", spy)
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, ["半分钟能怎样", "破防了"])])
    assert not isinstance(step6_title._pick_title(ctx), StepOutcome)
    assert seen and all(pairing == title_understanding.MUTUAL and cover == ["半分钟能怎样", "破防了"] for cover, pairing in seen)


def test_a_receipt_records_the_pair_contract_it_was_written_under(tmp_path):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, ["半分钟能怎样", "破防了"])])
    assert not isinstance(step6_title._pick_title(ctx), StepOutcome)
    receipt = json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["pair_rules"] == title_acceptance.PAIR_RULES == 3


# ----- the block step only lays out -----------------------------------------------------------------------------
def test_the_block_step_is_told_it_only_lays_out_and_never_moves_title_words_onto_the_cover():
    text = (PROMPTS / "cover_blocks_write.md").read_text(encoding="utf-8")
    assert "这一步只排版" in text and "不把标题里的说法搬到封面上" in text and "不改配合方式" in text
    assert not (PROMPTS / "cover_text_write.md").exists()     # only step 6's writer writes the pair: no cover-only writer
