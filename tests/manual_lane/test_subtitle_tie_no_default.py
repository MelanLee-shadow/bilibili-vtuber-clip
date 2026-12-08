"""A tie between readings is decided from the whole clip, never by defaulting to one recogniser or to the current draft.

REQUIREMENTS §6: 定字交CPA按全片上下文取最可能读法,不默认留现稿(U108);上下文也定不了且影响意思才拦(U58).
§12: 生成端与检查端同一定义 — so the check reads the text the subtitle agents are actually given
(step3_materials.base_prompt, shared by the production and hybrid modes) plus every subtitle prompt file, and finds any
instruction that settles a choice by naming a default source.  2010-06-08 686120 00:02 「我觉得→我真的」 was kept from
the draft under R6 「没有两个相同时默认 BCUT」.
"""
from __future__ import annotations

import re

from src.autoslice.manual_lane import step3_materials
from src.autoslice.manual_lane.step_io import PROMPTS

SOURCES = r"(?:BCUT|剪映|Gemini|MAI|MOSS|ASR|现稿|当前稿|底稿)"
DEFAULTING = re.compile(rf"默认\s*(?:采用|取|用|按|写)?\s*{SOURCES}|(?:保留|沿用|维持)\s*(?:现稿|当前稿|底稿)")

# Rules whose default is not a tie between readings of the same words, each with its own authority. A new rule that
# defaults to a source needs the same: an entry here naming why §6 does not govern it.
NOT_A_READING_TIE = {
    "R3/R4": "REQUIREMENTS §6「表外专名同对象近音的写法均可」：无来源名字取哪一家的写法都不算错，"
             "默认 BCUT 只为全片写法一致，不是在两种意思之间挑一个",
    "R7": "计次不是读法之争，改它须单独实测",
}


def _rule_of(lines: list[str], index: int) -> str:
    for line in reversed(lines[:index + 1]):
        tag = re.match(r"- (R\d+[a-z]?(?:/R\d+[a-z]?)*(?:/N\d+)?)[：:]", line)
        if tag:
            return tag.group(1)
    return "(no rule)"


def _defaults(text: str) -> list[tuple[str, str]]:
    lines = text.splitlines()
    return [(_rule_of(lines, i), line.strip()) for i, line in enumerate(lines) if DEFAULTING.search(line)]


def test_no_subtitle_prompt_settles_a_tie_by_defaulting_to_a_source_or_the_draft():
    agent_prompt = step3_materials.base_prompt([], [], {}, 10.0, {}, {"status": "NONE"}, {"leads": [], "clues": []})
    texts = {"step3 agent prompt": agent_prompt,
             **{p.name: p.read_text(encoding="utf-8") for p in sorted(PROMPTS.glob("subtitle_*.md"))}}
    found = [(name, rule, line) for name, text in texts.items() for rule, line in _defaults(text)
             if rule not in NOT_A_READING_TIE]
    assert not found, f"a subtitle prompt defaults a tie to one source or the draft instead of the whole clip: {found}"


def test_the_detector_sees_the_old_r6_and_the_exempt_rules_still_exist():
    old_r6 = "- R6：在有意义的读法间逐槽取两个独立来源共有的字（BCUT/剪映/Gemini 家族/MAI/MOSS），没有两个相同时默认 BCUT。"
    assert _defaults(old_r6) == [("R6", old_r6)]
    assert _defaults("- R9：其他规则\n  不一致时保留现稿。") == [("R9", "不一致时保留现稿。")]
    rules = (PROMPTS / "subtitle_playbook_rules.md").read_text(encoding="utf-8")
    present = {rule for rule, _ in _defaults(rules)}
    assert present <= set(NOT_A_READING_TIE), present    # an exemption names a rule that really defaults
    assert "R6" not in present
