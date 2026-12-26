"""The title and cover-text authorities, read where step 6 and step 9 use them (TASK-25).

The prompts carry the current text of the authorities, each with its sha256; the lane keeps only its interface
(participants, the lane's inputs):

- the title-cover skill (60-title points to it): references/writer-prompt.md, the one definition of how the title and the
  cover text are written (the writer's prompt body, title_writer); section 三 (finding the landings, for the reading);
  section 五 题封成对 with references/pair-judge-prompt.md (the pair judge); section 八 item 3 with
  references/judge-prompt.md (the fact judge);
- title_policy (title_policy.json and its code): the hard gates' numbers and banned vocabulary, rendered, not copied
  (title_policy.gate_section).

The skill's text is read from the deployed projection (assets/<channel>/title_editorial_method.json, built by
scripts/build_title_editorial_method.py), so the step does not need the skill directory on the machine it runs on.  The
projection carries each source file's sha256.  A missing or malformed projection, or a missing section marker, stops the
step: a prompt is never sent without the rules it is supposed to carry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from src.autoslice.title_editorial_method import (
    EXAGGERATION_HEADING,
    JUDGE_RULES_LAST as JUDGE_RULES_LAST,
    JUDGE_RULES_START as JUDGE_RULES_START,
    AuthorityError as AuthorityError,
    EditorialMethod as EditorialMethod,
    Source,
    SourceRecord as SourceRecord,
    cover_text,
    load_title_editorial_method as load_title_editorial_method,
)

from . import channel
from .layout import layout

if TYPE_CHECKING:
    from .subtitle_track import TrackCue


class JudgeVerdict(TypedDict):
    overall: str
    fail_reasons: list[str]
    hit_rule: NotRequired[str]         # the fact judge v2: "none" or one of the 5 fraud redline rules


class FactVerdict(JudgeVerdict):
    """The fact judge's verdict on the title, with its verdict on the cover lines apart (`cover`): a cover text that
    fails is rewritten, the title is not thrown out with it."""
    cover: JudgeVerdict


def hook_rules() -> str:
    """Skill section 三 (how the landings of a clip are found), for the prompts that read the clip before the title is
    written; "" when the channel's method has no such section."""
    return load_title_editorial_method().hooks


UNMARKED_PAIRING = "（未标明）"      # what a prompt shows when the reading chose no pairing (an older state, an imported title)


def fact_rules(editorial: EditorialMethod) -> str:
    """Section 八 item 3 with the channel's audience name put in (its sentence on the audience is written once for every
    channel, `{fans_name}`); a channel with none is said to have a fan name."""
    return editorial.judge_rules.replace("{fans_name}", str(channel.text()["fans_name"]).strip() or "粉丝名")


def cover_text_rules() -> tuple[str, Source]:
    """The writer body's cover-text section, for prompts that only rewrite the cover lines."""
    editorial = load_title_editorial_method()
    return cover_text(editorial), editorial.sources[1]


def review_rules() -> tuple[str, tuple[Source, ...]]:
    """The title rules step 9 reviews by (U74): the writer body (references/writer-prompt.md) and section 八 item 3,
    with their source line."""
    editorial = load_title_editorial_method()
    writer, skill = editorial.sources[1], editorial.sources[0]
    return (f"（{layout().cover_skill_name} skill 原文，writer-prompt.md sha256={writer.sha256}，SKILL.md sha256={skill.sha256}）\n"
            + editorial.writer + "\n\n" + fact_rules(editorial)), (writer, skill)


# ----- subtitles with speakers --------------------------------------------------------------------------------------
def speaker_names(names: Sequence[str], *, host: str, guest_label: str) -> dict[str, str]:
    """speaker.srt's guest label stands for the one other participant when the session has exactly one."""
    guests = [n for n in names if n != host]
    return {guest_label: guests[0]} if len(guests) == 1 else {}


def _mmss(seconds: float) -> str:
    m, s = divmod(max(0.0, float(seconds)), 60.0)
    return f"{int(m)}:{s:05.2f}"


def numbered_lines(track: Sequence[TrackCue], rename: Mapping[str, str]) -> str:
    """`序号 m:ss.ss [说话人] 文字` (the label only where the track has one), final.srt numbering."""
    from .subtitle_track import plain_text

    out = []
    for i, c in enumerate(track, 1):
        spk = c.get("speaker")
        label = f"[{rename.get(spk, spk)}] " if spk else ""
        out.append(f"{i} {_mmss(c['start_s'])} {label}{plain_text(str(c['text']))}")
    return "\n".join(out)


def subtitle_text(track: Sequence[TrackCue]) -> str:
    """The cues' words alone, one cue per line (no numbers, times or speaker labels): what a name is looked for in."""
    from .subtitle_track import plain_text

    return "\n".join(plain_text(str(c["text"])) for c in track)


def speaker_srt(track: Sequence[TrackCue], rename: Mapping[str, str]) -> str:
    """The track as SRT with `[说话人] ` labels, for title_cover_quotes (its quote and speaker check)."""
    from .subtitle_track import fmt_ts, plain_text

    blocks = []
    for i, c in enumerate(track, 1):
        spk = c.get("speaker")
        label = f"[{rename.get(spk, spk)}] " if spk else ""
        blocks.append(f"{i}\n{fmt_ts(float(c['start_s']))} --> {fmt_ts(float(c['end_s']))}\n{label}"
                      f"{plain_text(str(c['text']))}")
    return "\n\n".join(blocks) + "\n"


# ----- the acceptance judge (skill section 八 item 3, references/judge-prompt.md v2) --------------------------------
JUDGE_RUNS = 1            # judge-prompt.md v2: 首遍 PASS 直接放行
JUDGE_REVIEW_RUNS = 3     # 仅首遍 FAIL 时补跑第 2、3 遍，按 2/3 多数决裁定
FACT_TITLE_RULES = frozenset({
    "wrong_speaker_or_target",
    "meaning_inverted_or_retracted_as_final",
    "invented_fact",
    "modality_shifted",
})
FACT_COVER_RULES = frozenset({*FACT_TITLE_RULES, "cover_wrong_speaker"})
_JUDGE_SLOT_RE = re.compile(r"@@(?:PREFIX|TITLE|COVER1|COVER2|PARTICIPANTS|PREMISE|SUBTITLE|RULES|EXAGGERATION)@@")


def judge_authorities() -> list[SourceRecord]:
    """The files the two judges read now (the skill, the fact judge's and the pair judge's prompts), as
    step6_title.title_judge records them in a title's receipt: a receipt naming other hashes was judged by another
    version of the skill."""
    editorial = load_title_editorial_method()
    return [s.as_dict() for s in dict.fromkeys((editorial.sources[0], editorial.judge_source, editorial.pair_source))]


def support_of(candidate: Mapping[str, object]) -> str:
    """The subtitle line the writer says backs a qualified name or a line pushed one step further in this candidate
    (its `support`; "" when it names none): a lead the fact judge is shown, never evidence (the judge checks the
    subtitles)."""
    return str(candidate.get("support") or "").strip()


def judge_prompt(
    track_lines: str,
    title: str,
    cover_lines: Sequence[str],
    *,
    participants: Sequence[str] = (),
    premise: str = "",
    exaggeration_support: str = "",
) -> tuple[str, tuple[Source, ...]]:
    """judge-prompt.md's template (the text after its first `---` line) with @@RULES@@ = section 八 item 3 verbatim,
    @@PARTICIPANTS@@ / @@PREMISE@@ = known session participants and verified background, @@SUBTITLE@@ = the final
    subtitles with speakers, the title's prefix, body and two cover lines, and @@EXAGGERATION@@ = the channel's
    exaggeration boundary (empty for a method without one).  `exaggeration_support` is the line the writer says backs an
    exaggerated name in the title: appended after the title as a lead only; the judge checks it against the subtitles."""
    from src.autoslice.profile.channel_envelope import parse_talk_title

    editorial = load_title_editorial_method()
    env = parse_talk_title(title)
    prefix, body = (env.prefix, env.body) if env is not None else ("", title)
    lines = [str(cover_lines[0]) if cover_lines else "", " / ".join(str(x) for x in cover_lines[1:]) if len(cover_lines) > 1 else ""]
    who = "、".join(str(p).strip() for p in participants if str(p).strip()) or "未额外提供（以标题前缀与字幕说话人为准）"
    bg = premise.strip() or "无额外场次背景（以本场参与者与最终字幕为准）"
    slots = {
        "@@PREFIX@@": prefix,
        "@@TITLE@@": body,
        "@@COVER1@@": lines[0],
        "@@COVER2@@": lines[1],
        "@@PARTICIPANTS@@": who,
        "@@PREMISE@@": bg,
        "@@SUBTITLE@@": track_lines,
        "@@RULES@@": fact_rules(editorial),
        "@@EXAGGERATION@@": f"{EXAGGERATION_HEADING}\n{editorial.exaggeration}\n" if editorial.exaggeration else "",
    }
    text = _JUDGE_SLOT_RE.sub(lambda m: slots[m.group(0)], editorial.judge_template)
    if exaggeration_support.strip():
        text += f"\n\n=== 写手声明的夸张支撑（仅是线索，须自己在最终字幕里核对）===\n{exaggeration_support.strip()}"
    return text, (editorial.sources[0], editorial.judge_source)


# ----- the pair judge (skill section 五 题封成对, references/pair-judge-prompt.md) ------------------------------------
PAIR_RUNS = 2   # each pair is judged twice; a third run is asked when the two differ, the majority counts
PAIR_REASONS = {"division_holds": "题封分工不成立", "order_ok": "题封顺序泄底"}


def pair_prompt(track_lines: str, title: str, cover_lines: Sequence[str]) -> tuple[str, tuple[Source, ...]]:
    """pair-judge-prompt.md's template (after its first `---`) with @@PAIR_RULES@@ = section 五 题封成对 verbatim,
    @@SUBTITLE@@ = the final subtitles with speakers, the title's prefix and body, and the cover words (@@COVER@@)."""
    from src.autoslice.profile.channel_envelope import parse_talk_title

    editorial = load_title_editorial_method()
    env = parse_talk_title(title)
    prefix, body = (env.prefix, env.body) if env is not None else ("", title)
    text = editorial.pair_template
    for key, value in (("@@PREFIX@@", prefix), ("@@TITLE@@", body), ("@@SUBTITLE@@", track_lines),
                       ("@@COVER@@", " / ".join(cover_lines) or "（无封面字）"), ("@@PAIR_RULES@@", editorial.pair_rules)):
        text = text.replace(key, value)
    return text, (editorial.sources[0], editorial.pair_source)


class UnreadableVerdict(ValueError):
    """A judge's answer that cannot be read as its verdict.  It is no conclusion (neither PASS nor FAIL): the caller
    (step6_title.title_judge) stops on it as on a judge call that gave no answer."""


def pair_verdict(parsed: Any) -> dict[str, bool]:
    """The pair judge's answer (division_holds, order_ok), or UnreadableVerdict: an answer with no pair item is no
    verdict, never a pass."""
    pair = parsed.get("pair") if isinstance(parsed, Mapping) else None
    if not isinstance(pair, Mapping) or not all(isinstance(pair.get(k), bool) for k in PAIR_REASONS):
        raise UnreadableVerdict("成对判官回包没有 pair 项（division_holds、order_ok）")
    return {k: pair[k] is True for k in PAIR_REASONS}


def _half(parsed: Mapping[str, Any], side: str, allowed_rules: frozenset[str]) -> JudgeVerdict:
    raw_rule = parsed.get(f"{side}_hit_rule")
    if not isinstance(raw_rule, str) or not raw_rule.strip():
        raise UnreadableVerdict(f"判官回包缺 {side}_hit_rule")
    hit_rule = raw_rule.strip().lower()
    if hit_rule == "none":
        return {"overall": "PASS", "hit_rule": "none", "fail_reasons": []}
    if hit_rule not in allowed_rules:
        raise UnreadableVerdict(f"判官回包 {side}_hit_rule 非法（{raw_rule!r}）")
    raw_reasons = parsed.get(f"{side}_fail_reasons")
    if raw_reasons is not None and not isinstance(raw_reasons, list):
        raise UnreadableVerdict(f"判官回包 {side}_fail_reasons 必须是列表")
    reasons = [str(r) for r in (raw_reasons or []) if str(r).strip()]
    if not reasons:
        reasons = [f"判官命中事实红线 {hit_rule}（未写原因）"]
    return {"overall": "FAIL", "hit_rule": hit_rule, "fail_reasons": reasons}


def judge_verdict(parsed: Any) -> FactVerdict:
    """The fact judge v2's 6-field verdict: title_overall / title_hit_rule / title_fail_reasons and cover_overall /
    cover_hit_rule / cover_fail_reasons.  Enforces `*_hit_rule == "none"` -> PASS even if the model wrote FAIL.
    An answer that is not an object, lacks PASS/FAIL for either overall, or lacks a valid hit_rule is no verdict:
    UnreadableVerdict, never a FAIL."""
    if not isinstance(parsed, Mapping):
        raise UnreadableVerdict("判官回包不是规定的 JSON 对象")
    absent = [f"{side}_overall" for side in ("title", "cover")
              if str(parsed.get(f"{side}_overall") or "").upper() not in {"PASS", "FAIL"}]
    if absent:
        raise UnreadableVerdict(f"判官回包缺 {' 和 '.join(absent)}")
    return {**_half(parsed, "title", FACT_TITLE_RULES), "cover": _half(parsed, "cover", FACT_COVER_RULES)}
