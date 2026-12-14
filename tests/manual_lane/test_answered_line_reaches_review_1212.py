"""Every call that settles a doubtful word carries the one answered-line rule (h1212-panda-self, h1212-answer-context-impl).

Witness (the channel owner, one clip's cue 31): she read an SC that ended 「不要吃<word>」 and answered 「就要吃，就要吃<word>」;
the recognisers wrote a near-sound for the word, the step-3 passes split, and step 9 kept the near-sound. Shown the SC without a
rule, the focused review still kept it (sandbox 12-13: 0 of 3). the channel's request (EST) So every call that settles a doubtful word carries one rule,
prompts/writing_answered_line.md, through `{answered_line_rule}` (channel.SHARED_FRAGMENTS). What the calls are shown of the
answered line comes from answer_context.py (tests/manual_lane/test_answer_context_1212.py), not from each doubt's chat list.
"""

from __future__ import annotations

from src.autoslice.manual_lane import channel, step_io

FRAGMENT = "writing_answered_line.md"     # registered as channel.SHARED_FRAGMENTS["answered_line_rule"]
RULE = (channel.PROMPTS / FRAGMENT).read_text(encoding="utf-8") if (channel.PROMPTS / FRAGMENT).is_file() else "（回应规则缺失）"
# every prompt that settles a doubtful word, rendered the way production renders it
DECIDERS = {
    "step 3, single speaker (playbook agent)": lambda: "\n".join(
        channel.prompt(n) for n in ("subtitle_agent.md", "subtitle_playbook.md", "subtitle_playbook_rules.md")),
    "step 3, linked sessions (adjudication)": lambda: step_io._render("subtitle_adjudicate.md"),
    "step 9 review": lambda: step_io._render("review.md"),
    "step 9 focused review": lambda: step_io._render("review_held.md"),
}


def test_every_call_that_settles_a_word_carries_the_one_answered_line_rule():
    assert channel.SHARED_FRAGMENTS.get("answered_line_rule") == FRAGMENT
    assert RULE.startswith("回应规则") and "{" not in RULE
    for name, render in DECIDERS.items():
        rendered = render()
        assert rendered.count(RULE) == 1 and "{answered_line_rule}" not in rendered, name
