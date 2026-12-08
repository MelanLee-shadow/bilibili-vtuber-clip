"""Every prompt that writes speech down carries the one mixed-language writing rule, from its one definition.

REQUIREMENTS §6 「中日混杂各写原文」 and §12 「生成端与检查端同一定义」: the rule lives in
prompts/writing_mixed_language.md and reaches a prompt only through `{mixed_language_rule}` (channel.fill).
A listening prompt must be registered below: as carrying the rule, as not writing speech, or as not carrying it yet
with the reason; a new listen_*.md that is in none of them fails here.
"""
from __future__ import annotations

import pytest

from src.autoslice.manual_lane import channel, step3_materials, step_io

PROMPTS = channel.PROMPTS
FRAGMENT = channel.SHARED_FRAGMENTS["mixed_language_rule"]
RULE = (PROMPTS / FRAGMENT).read_text(encoding="utf-8")

# Prompts that write speech down, each rendered the way production renders it.
CARRIES = {
    "listen_single.md": lambda: channel.prompt("listen_single.md"),
    "subtitle_adjudicate.md": lambda: step_io._render("subtitle_adjudicate.md"),
}
# Listening prompts whose answer is not a transcript.
NOT_SPEECH = {
    "listen_game_sound.md": "只判断字幕里的外文和数字是谁发出的（人还是游戏），不写听写稿",
    "listen_sound_event.md": "只判断有没有非说话的声音事件，不写听写稿",
}
# Listening prompts that write speech down but do not carry the rule yet. Each changes production transcripts, so it
# changes only after its own measured runs (admin 2010-06-08: listed, not changed in this fix).
PENDING_MEASUREMENT = {
    "listen_wide.md": "宽窗补听（wide_held）的听写，现写「用简体中文逐字听写」；改写法会改生产听写，待单独实测",
    "listen_blind.md": "疑点盲听的默认听写提示词，现写「用简体中文逐字听写」；改写法会改生产听写，待单独实测",
    "listen_two_speakers.md": "分人听写（variant_c），现写「用简体中文逐字听写」；改写法会改生产听写，待单独实测",
}


def test_every_listening_prompt_is_registered_once():
    listening = {path.name for path in PROMPTS.glob("listen_*.md")}
    groups = [set(CARRIES) & listening, set(NOT_SPEECH), set(PENDING_MEASUREMENT)]
    registered = set().union(*groups)
    assert listening == registered, f"unregistered: {sorted(listening - registered)}; gone: {sorted(registered - listening)}"
    assert sum(len(group) for group in groups) == len(registered)


@pytest.mark.parametrize("name", sorted(CARRIES))
def test_speech_prompts_render_the_shared_rule(name):
    template = (PROMPTS / name).read_text(encoding="utf-8")
    assert "{mixed_language_rule}" in template, f"{name} must read the rule from {FRAGMENT}"
    rendered = CARRIES[name]()
    assert rendered.count(RULE) == 1 and "{mixed_language_rule}" not in rendered


def test_the_rule_is_written_only_in_its_fragment():
    assert RULE.strip() and "\n" not in RULE
    copies = [path.name for path in PROMPTS.glob("*.md") if path.name != FRAGMENT and RULE in path.read_text(encoding="utf-8")]
    assert copies == []


def test_hybrid_whole_clip_draft_carries_the_shared_rule():
    """Experimental hybrid mode: its three whole-clip drafts write speech down too (exp branch only)."""
    rendered = step3_materials.hybrid_draft_prompt({})
    assert rendered.count(RULE) == 1
    assert RULE not in (channel.REPO_ROOT / "src/autoslice/manual_lane/step3_materials.py").read_text(encoding="utf-8")
