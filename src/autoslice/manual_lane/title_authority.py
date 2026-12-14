"""The title and cover-text authorities, read where step 6 and step 9 use them (TASK-25).

Step 6 used to carry its own title rules in assets/manual_lane/prompts/title.md; they drifted from the authorities
("写出转折", "最好引她的原话").  Now the prompts carry the current text of the authorities, each with its sha256, and the
lane keeps only its interface (participants, JSON shape, the lane's inputs):

- the lidousha-title-cover skill (60-title points to it; its own header: it wins over title_style.md and the steps):
  section 四 (titles), section 五 (cover text) and section 八 item 3 (fact core and rhetoric; the judge's rule text),
  references/examples.md, and references/judge-prompt.md as the acceptance judge's template;
- assets/lidousha/title_style.md, the prompt-side integration note: its 标题 and 封面文案 sections;
- assets/lidousha/manual_title_overrides.v1.json: approved style references, with evidenced authorship kept
  separate from approval/override authority; the current clip's own row is left out;
- title_policy (title_policy.json and its code): the hard gates' numbers and banned vocabulary, rendered, not copied.

The skill's text is read from the deployed projection (assets/lidousha/title_editorial_method.json, built by
scripts/build_title_editorial_method.py), the same one the ordinary automatic title reads, so the step does not need
the skill directory on the machine it runs on.  The projection carries each source file's sha256.  A missing or
malformed projection, or a missing section marker, stops the step: a prompt is never sent without the rules it is
supposed to carry.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from src.autoslice.title_editorial_method import (
    EXAGGERATION_HEADING,
    EXAMPLES_FILE as EXAMPLES_FILE,
    JUDGE_RULES_LAST as JUDGE_RULES_LAST,
    JUDGE_RULES_START as JUDGE_RULES_START,
    AuthorityError as AuthorityError,
    Source,
    SourceRecord as SourceRecord,
    _read,
    cover_text,
    format_title_editorial_method,
    load_title_editorial_method,
    title_rules,
)

from . import channel
from .layout import layout

if TYPE_CHECKING:
    from .subtitle_track import TrackCue

TITLE_STYLE = channel.asset("title_style.md")
TITLE_CORPUS = channel.asset("manual_title_overrides.v1.json")
STYLE_SECTIONS = ("## 标题", "## 封面文案")


class JudgeVerdict(TypedDict):
    overall: str
    fail_reasons: list[str]
    hit_rule: NotRequired[str]         # the fact judge v2: "none" or one of the 5 fraud redline rules
    advice: NotRequired[list[str]]     # the writing judge: items its template only advises on that failed (never FAIL)


class FactVerdict(JudgeVerdict):
    """The fact judge's verdict on the title, with its verdict on the cover lines apart (`cover`): a cover text that
    fails is rewritten, the title is not thrown out with it."""
    cover: JudgeVerdict


def _style_sections(text: str) -> str:
    parts = []
    for heading in STYLE_SECTIONS:
        lines = text.splitlines()
        try:
            i = next(n for n, ln in enumerate(lines) if ln.strip() == heading)
        except StopIteration:
            raise AuthorityError(f"title_style.md: section {heading!r} not found") from None
        j = next((n for n in range(i + 1, len(lines)) if lines[n].startswith("## ")), len(lines))
        parts.append("\n".join(lines[i:j]).strip())
    return "\n\n".join(parts)


def _corpus_rows() -> tuple[list[dict], Source]:
    """Style references only; this does not change the publication override reader or its authority."""
    text, source = _read("manual_title_overrides.v1.json", TITLE_CORPUS)
    try:
        data = json.loads(text)
        rows = list(data["overrides"])
        rows.extend(r.get("append_to_entries", r) for r in data.get("entries", []))
    except (ValueError, KeyError, TypeError) as exc:
        raise AuthorityError(f"manual_title_overrides.v1.json: no /overrides list: {exc}") from exc
    return rows, source


def corpus_titles(exclude_candidate: str | None = None) -> tuple[list[str], Source]:
    """Only evidenced owner-written titles (`reviewer_written`); legacy `approved_reference` pipeline titles stay out of prompts."""
    rows, source = _corpus_rows()
    titles: list[str] = []
    for r in rows:
        if not isinstance(r, Mapping):
            continue
        label = r.get("style_authorship")
        if isinstance(label, Mapping) and label.get("kind") == "reviewer_written":
            if not str(label.get("evidence") or "").strip():
                raise AuthorityError("维护者 authorship requires evidence")
            t = str(r.get("title") or "").strip()
            if t and str(r.get("candidate_id") or "") != (exclude_candidate or "\0"):
                titles.append(t)
    return titles, source


# How many candidates this lane's title call writes: many, each with its own click reason, then the checks and the
# ranking keep the best (title skill section 4; the published title skills do the same: write ten, keep two).
LANE_CANDIDATES = 8


def gate_lines() -> str:
    """The hard gates step 6 and the upload path run (title_policy, channel_envelope), rendered from their code."""
    from src.autoslice import title_policy as tp
    from src.autoslice.profile.channel_envelope import render_talk_title_prefix

    return "\n".join([
        f"- 候选数：交付 {LANE_CANDIDATES} 个，点击理由或切入各不相同；少于 {tp._TITLE_MIN_CANDIDATES} 个不收。",
        f"- 长度：正文（前缀之后）不超过 {tp._TITLE_MAX_LEN} 字；整条含前缀不少于 {tp._TITLE_MIN_LEN} 字、"
        f"不超过 {tp._TITLE_PLATFORM_MAX_LEN} 字（title_policy.json）。",
        f"- 前缀（channel_envelope）：title_body 只写正文，on_stage 列实际出场者的名单正式名；脚本据此生成前缀，"
        f"如「{render_talk_title_prefix()}」或「{render_talk_title_prefix(('出场者',))}」。",
        "- " + tp._automatic_title_bans_prompt(),
        "- 括号、书名号、引号必须成对。",
    ])


@dataclass(frozen=True)
class TitleMethod:
    text: str                     # the block the title prompt carries
    sources: tuple[Source, ...]
    corpus_count: int

    def sources_json(self) -> list[SourceRecord]:
        return [s.as_dict() for s in self.sources]


def _source_line(sources: Sequence[Source]) -> str:
    return "；".join(f"{s.name} sha256={s.sha256}" for s in sources)


def title_method(exclude_candidate: str | None = None) -> TitleMethod:
    """The editorial method the step-6 title prompt carries: skill 三 (where the method has one), 四、五 and 八.3 and
    examples.md, title_style.md's 标题 / 封面文案 sections, authorship-labelled corpus, and gates, with source hashes."""
    editorial = load_title_editorial_method()
    style, s_style = _read(f"{channel.ASSETS_REL}/title_style.md", TITLE_STYLE)
    own_titles, s_corpus = corpus_titles(exclude_candidate)
    sources = (*editorial.sources, s_style, s_corpus)
    text = "\n\n".join([
        "## 编辑方法（以下是权威原文，按它写；来源与 sha256：" + _source_line(sources) + "）",
        format_title_editorial_method(editorial),
        "### title_style.md（接入说明：标题、封面文案）\n" + _style_sections(style),
        "### 维护者 亲写标题（有逐条作者证据；只学写法，不是本片事实）\n"
        + ("\n".join(f"- {t}" for t in own_titles) or "本列表无；skill 示范中 ★ 标记的标题有作者证据。"),
        "### 发布硬门（代码执行，候选必须先过）\n" + gate_lines(),
    ])
    return TitleMethod(text=text, sources=sources, corpus_count=len(own_titles))


def hook_rules() -> str:
    """Skill section 三 (how the landings of a clip are found), for the prompts that read the clip before the title is
    written; "" when the channel's method has no such section."""
    return load_title_editorial_method().hooks


UNMARKED_PAIRING = "（未标明）"      # what a prompt shows when the reading chose no pairing (an older state, an imported title)


def cover_text_rules() -> tuple[str, Source]:
    """Skill section 五 (cover text), for prompts that only rewrite the cover lines."""
    editorial = load_title_editorial_method()
    return cover_text(editorial), editorial.sources[0]


def review_rules() -> tuple[str, tuple[Source, ...]]:
    """The title rules step 9 reviews by (U74): skill 四、五 and 八.3, with their source line."""
    editorial = load_title_editorial_method()
    source = editorial.sources[0]
    return (f"（{layout().cover_skill_name} skill 原文，sha256={source.sha256}）\n"
            + editorial.sections + "\n\n" + editorial.judge_rules), (source,)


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
    """The files the two judges read now (the skill, the fact judge's and the writing judge's prompts), as
    step6_title.title_judge records them in a title's receipt: a receipt naming other hashes was judged by another
    version of the skill."""
    editorial = load_title_editorial_method()
    return [s.as_dict() for s in dict.fromkeys((editorial.sources[0], editorial.judge_source, editorial.quality_source))]


def support_of(candidate: Mapping[str, object]) -> str:
    """The subtitle line the writer says backs an exaggerated name in this candidate's title ("" when it names none):
    a lead the fact judge is shown, never evidence (the judge checks the subtitles)."""
    return str(candidate.get("exaggeration_support") or "").strip()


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
        "@@RULES@@": editorial.judge_rules,
        "@@EXAGGERATION@@": f"{EXAGGERATION_HEADING}\n{editorial.exaggeration}\n" if editorial.exaggeration else "",
    }
    text = _JUDGE_SLOT_RE.sub(lambda m: slots[m.group(0)], editorial.judge_template)
    if exaggeration_support.strip():
        text += f"\n\n=== 写手声明的夸张支撑（仅是线索，须自己在最终字幕里核对）===\n{exaggeration_support.strip()}"
    return text, (editorial.sources[0], editorial.judge_source)


# ----- the writing judge (skill section 八 item 4, references/quality-judge-prompt.md) -------------------------------
QUALITY_RUNS = 2   # 八.4: 每条标题跑两次；两次结论不一样时加判第三次取多数（step6_title.title_judge）
QUALITY_OK = ("named", "mishap", "setup", "open")          # items answered {"ok": true|false}
QUALITY_ADVISORY_LINE = "建议项："   # template line naming the QUALITY_OK items that only advise; none: all four veto
QUALITY_NOT_LANDING = ("others", "editor")   # last_clause.whose that never ends a title; the template's other values may
QUALITY_ITEM = {"named": "认不出这句话是谁对谁说的", "mishap": "没有第四节要的那一下", "setup": "会被读错，或那句话字面读不懂",
                "open": "没有停在落点上（后面还有解释、结果，或把经过讲完了）"}
PAIR_REASONS = {"division_holds": "题封分工不成立", "order_ok": "题封顺序泄底"}
QUALITY_BANNED = {"editor_comment": "编辑的评语", "editor_question": "编辑抬杠式的发问或感叹",
                  "person_switch": "半路换人称", "trailing_other_quote": "尾挂他人引号没接出反差、接错话、读不出谁在说或缺前提",
                  "flow_list": "流水账", "catalog": "把几段情节串成目录",
                  "colon": "用了冒号", "news_tone": "新闻腔或旁白转述", "machine_words": "机器味词",
                  "two_names": "同一个人两种叫法", "missing_carrier": "漏掉作品/周边/游戏载体导致误读为现实事件"}


@dataclass(frozen=True)
class QualityShape:
    """What the channel's writing-judge template asks (its JSON line): the endings that may close a title (the
    last_clause.whose values it offers, less others/editor) and the styles it bans outright (the keys of `banned`).
    Each channel's section 四 says both (lidousha: hers or said to her; the template channels also a fan's line made
    of the clip's material), and its template is written from it."""
    landing: tuple[str, ...]
    banned: tuple[str, ...]
    advisory: tuple[str, ...] = ()   # QUALITY_OK items whose failure is advice, not a veto (its 建议项： line)
    pair: bool = False               # the template judges the title and the cover words as a pair (its JSON line has `pair`)


def quality_shape(template: str) -> QualityShape:
    lines = [line for line in template.splitlines() if line.startswith('{"named"')]
    try:
        example = json.loads(lines[-1])
        whose = str(example["last_clause"]["whose"]).split("|")
        banned = tuple(example["banned"])
    except (IndexError, ValueError, KeyError, TypeError) as exc:
        raise AuthorityError(f"writing-judge template: its JSON line is missing or malformed: {exc}") from exc
    landing = tuple(w for w in whose if w not in QUALITY_NOT_LANDING)
    if not landing or not banned:
        raise AuthorityError("writing-judge template: its JSON line offers no ending or bans nothing")
    if any(re.match(r"建议项\s*:", line.strip()) for line in template.splitlines()):
        raise AuthorityError("writing-judge template: 建议项须使用全角冒号（：）")
    declared = [line.strip()[len(QUALITY_ADVISORY_LINE):] for line in template.splitlines()
                if line.strip().startswith(QUALITY_ADVISORY_LINE)]
    if len(declared) > 1:
        raise AuthorityError(f"writing-judge template: more than one {QUALITY_ADVISORY_LINE} line")
    advisory = tuple(x for x in re.split(r"[、,，\s]+", declared[0]) if x) if declared else ()
    if not set(advisory) <= set(QUALITY_OK) or (declared and not advisory):
        raise AuthorityError(f"writing-judge template: {QUALITY_ADVISORY_LINE} names {advisory}, not items of {QUALITY_OK}")
    return QualityShape(landing, banned, advisory, "pair" in example)


def quality_model_text(template: str) -> str:
    """The template as the model reads it: without its 建议项： line, which only the caller reads (quality_shape), so the
    judge is sent the same bytes as from a template that has no such line."""
    return "\n".join(line for line in template.split("\n") if not line.strip().startswith(QUALITY_ADVISORY_LINE))


def quality_prompt(track_lines: str, title: str, cover_lines: Sequence[str] = (), pairing: str = ""
                   ) -> tuple[str, tuple[Source, ...]]:
    """quality-judge-prompt.md's template (after its first `---`, less its 建议项： line) with @@RULES@@ = section 四 verbatim, @@SUBTITLE@@ =
    the final subtitles with speakers, the title's prefix and body, and the cover words and the pairing the reading chose
    they go with (@@COVER@@, @@PAIRING@@)."""
    from src.autoslice.profile.channel_envelope import parse_talk_title

    editorial = load_title_editorial_method()
    env = parse_talk_title(title)
    prefix, body = (env.prefix, env.body) if env is not None else ("", title)
    text = quality_model_text(editorial.quality_template)
    for key, value in (("@@PREFIX@@", prefix), ("@@TITLE@@", body), ("@@SUBTITLE@@", track_lines),
                       ("@@COVER@@", " / ".join(cover_lines) or "（无封面字）"), ("@@PAIRING@@", pairing or UNMARKED_PAIRING),
                       ("@@RULES@@", title_rules(editorial)), ("@@PAIR_RULES@@", editorial.pair_rules if hasattr(editorial, "pair_rules") else editorial.sections.partition("### 题封成对\n")[2].strip())):
        text = text.replace(key, value)
    return text, (editorial.sources[0], editorial.quality_source)


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


class UnreadableVerdict(ValueError):
    """A judge's answer that cannot be read as its verdict.  It is no conclusion (neither PASS nor FAIL): the caller
    (step6_title.title_judge) stops on it as on a judge call that gave no answer."""


def has_pair_judge() -> bool:
    """Whether the active channel's writing-judge template judges the title and cover as a pair."""
    return quality_shape(load_title_editorial_method().quality_template).pair


def check_quality_template() -> None:
    """Raise AuthorityError when the deployed writing-judge template is not one quality_verdict can read."""
    quality_shape(load_title_editorial_method().quality_template)


def quality_verdict(parsed: Any) -> JudgeVerdict:
    """Recompute the writing judge's verdict from its items: a failed or unjudged veto item fails the title.  An
    answer that is not an object, or has none of the writing-judge item keys, is no verdict: UnreadableVerdict.
    The template's advisory items never veto; their reasons go to `advice` on PASS and FAIL, with missing keys marked
    as unjudged.  The judge's own FAIL is overridden when only advisory items failed or were unjudged; if no item
    failed or was unjudged, an unexplained FAIL still vetoes.  The judge's own fail_reasons come first on a FAIL."""
    if not isinstance(parsed, Mapping):
        raise UnreadableVerdict("写法判官回包不是规定的 JSON 对象")
    if not any(key in parsed for key in (*QUALITY_OK, "last_clause", "banned", "pronouns", "swap")):
        raise UnreadableVerdict("写法判官回包缺少所有规定判项")
    shape = quality_shape(load_title_editorial_method().quality_template)
    why: list[str] = []
    advice: list[str] = []
    for key in QUALITY_OK:
        item = parsed.get(key)
        if not (isinstance(item, Mapping) and item.get("ok") is True):
            reason = QUALITY_ITEM[key]
            if key in shape.advisory and key not in parsed:
                reason += "（写法判官没有判这一项）"
            elif isinstance(item, Mapping) and item.get("why"):
                reason += f"（{item.get('why')}）"
            (advice if key in shape.advisory else why).append(reason)
    last = _mapping(parsed.get("last_clause"))
    if last.get("whose") not in shape.landing:
        why.append(f"最后一个分句「{last.get('text', '')}」不是这个频道第四节允许的收尾（{last.get('whose')}）")
    banned = parsed.get("banned") if isinstance(parsed.get("banned"), Mapping) else None
    if banned is None or any(not isinstance(banned.get(k), str) for k in shape.banned):
        why.append("写法判官没有逐项判直接毙掉的写法（" + "、".join(shape.banned) + "）")
    else:
        why += [f"{QUALITY_BANNED.get(k, k)}：{v}" for k, v in banned.items() if isinstance(v, str) and v.strip()]
    pronouns = parsed.get("pronouns")
    if not isinstance(pronouns, list):
        why.append("写法判官没有逐个判“我/她/自己”指谁")
    else:
        why += [f"「{p.get('word')}」看不出指谁" for p in pronouns if isinstance(p, Mapping) and p.get("clear") is not True]
    swap = _mapping(parsed.get("swap"))
    if swap.get("holds_with_other_host") is not False:
        why.append("换成别的主播照样成立（只剩一个换谁都一样的话题）")
    if shape.pair:
        pair = _mapping(parsed.get("pair"))
        if not pair:
            why.append("写法判官没有判题封分工")
        else:
            if pair.get("division_holds") is not True:
                why.append(PAIR_REASONS["division_holds"])
            if pair.get("order_ok") is not True:
                why.append(PAIR_REASONS["order_ok"])
    own = [str(r) for r in (parsed.get("fail_reasons") or []) if str(r).strip()]
    if str(parsed.get("overall") or "").upper() != "PASS" and not why and not advice:
        why.append("写法判官判 FAIL")
    verdict: JudgeVerdict = {"overall": "FAIL", "fail_reasons": list(dict.fromkeys([*own, *why]))} if why else \
        {"overall": "PASS", "fail_reasons": []}
    if advice:
        verdict["advice"] = advice
    return verdict


def pair_item(parsed: Any) -> dict[str, bool] | None:
    """The writing judge's pair item of one answer (division_holds, order_ok), or None when the answer has none: no verdict."""
    pair = _mapping(_mapping(parsed).get("pair"))
    return {k: pair.get(k) is True for k in PAIR_REASONS} if pair else None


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
