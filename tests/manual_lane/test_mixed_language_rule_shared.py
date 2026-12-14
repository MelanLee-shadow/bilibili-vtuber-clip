"""Every prompt that writes or adjudicates speech carries the one mixed-language writing rule, from its one definition.

REQUIREMENTS §6 「中日混杂各写原文」 and §12 「生成端与检查端同一定义」: the rule lives in
prompts/writing_mixed_language.md and reaches every speech-writing or subtitle-adjudicating prompt only through
`{mixed_language_rule}` (channel.fill). Every `listen_*.md` prompt and every Step 3 / Step 9 subtitle decision prompt
must be registered below with zero pending exemptions, and none may coerce whole-utterance monolingual transcription.
"""
from __future__ import annotations

import pytest

from src.autoslice.manual_lane import channel, step3_materials, step_io

PROMPTS = channel.PROMPTS
FRAGMENT = channel.SHARED_FRAGMENTS["mixed_language_rule"]
RULE = (PROMPTS / FRAGMENT).read_text(encoding="utf-8")

# Every prompt that writes speech down or adjudicates/reviews subtitle wording, rendered the way production renders it.
CARRIES = {
    "listen_single.md": lambda: channel.prompt("listen_single.md"),
    "listen_blind.md": lambda: channel.prompt("listen_blind.md"),
    "listen_two_speakers.md": lambda: channel.prompt("listen_two_speakers.md"),
    "listen_wide.md": lambda: channel.prompt("listen_wide.md"),
    "listen_collab.md": lambda: channel.prompt("listen_collab.md"),
    "subtitle_playbook_rules.md": lambda: channel.prompt("subtitle_playbook_rules.md"),
    "subtitle_adjudicate.md": lambda: step_io._render("subtitle_adjudicate.md"),
    "review.md": lambda: step_io._render("review.md"),
    "review_held.md": lambda: step_io._render("review_held.md"),
}
ADJUDICATES_SLOTS = (
    "subtitle_playbook_rules.md",
    "subtitle_adjudicate.md",
    "review.md",
    "review_held.md",
)
# Listening prompts whose answer is not a transcript.
NOT_SPEECH = {
    "listen_game_sound.md": "只判断字幕里的外文和数字是谁发出的（人还是游戏），不写听写稿",
    "listen_sound_event.md": "只判断有没有非说话的声音事件，不写听写稿",
}
MONOLINGUAL_COERCIONS = ("中文听写员", "用简体中文逐字", "用简体中文依次", "外语语境的中文怪音串")


def test_every_listening_prompt_is_registered_once():
    listening = {path.name for path in PROMPTS.glob("listen_*.md")}
    groups = [set(CARRIES) & listening, set(NOT_SPEECH)]
    registered = set().union(*groups)
    assert listening == registered, f"unregistered: {sorted(listening - registered)}; gone: {sorted(registered - listening)}"
    assert sum(len(group) for group in groups) == len(registered)


@pytest.mark.parametrize("name", sorted(CARRIES))
def test_speech_prompts_render_the_shared_rule(name):
    template = (PROMPTS / name).read_text(encoding="utf-8")
    assert "{mixed_language_rule}" in template, f"{name} must read the rule from {FRAGMENT}"
    rendered = CARRIES[name]()
    assert rendered.count(RULE) == 1 and "{mixed_language_rule}" not in rendered
    for banned in MONOLINGUAL_COERCIONS:
        assert banned not in rendered, f"{name} still contains monolingual assumption {banned!r}"


@pytest.mark.parametrize("name", ADJUDICATES_SLOTS)
def test_adjudication_and_review_prompts_specify_per_slot_code_switch_restoration(name):
    rendered = CARRIES[name]()
    assert "音节槽位" in rendered and "按槽拼合" in rendered


def test_the_rule_is_written_only_in_its_fragment():
    assert RULE.strip() and "\n" not in RULE
    assert "以中文为主" in RULE and "偶尔会穿插日文" in RULE and "同一句" in RULE and "不把整句同化" in RULE
    copies = [path.name for path in PROMPTS.glob("*.md") if path.name != FRAGMENT and RULE in path.read_text(encoding="utf-8")]
    assert copies == []


def test_hybrid_whole_clip_draft_carries_the_shared_rule():
    base = step3_materials.base_prompt([], [], {}, 10.0, {}, {"status": "NONE"}, {"leads": []})
    assert base.count(RULE) == 1
    rendered = step3_materials.hybrid_draft_prompt({})
    assert rendered.count(RULE) == 1
    assert RULE not in (channel.REPO_ROOT / "src/autoslice/manual_lane/step3_materials.py").read_text(encoding="utf-8")
