"""What the channel is: the host's basic facts (assets/<profile>/persona.md), read in one place.

Every model call that judges her words reads the same facts: what the subtitles say (step 3: how she names herself,
her catchphrases, how she calls her audience), who is speaking (step 4), what the clip is about and how to title it
(step 6).  Owner one capability, one interface, used wherever the pipeline needs it.  The file is rendered
from the fact ledger (persona_facts), so a fact accepted later reaches every reader.
"""
from __future__ import annotations

import re
from pathlib import Path
from . import channel

PERSONA = channel.asset("persona.md")
COVER_SECTION = "## 封面表情/角色映射"
COVER_WORD = "封面"            # a fact line labelled with this word is about the cover picture, not about how she talks


def basics(text: str | None = None) -> str:
    """persona.md whole, without its cover-expression section (from that heading line to the next `## ` heading or
    the end)."""
    if text is None:
        text = PERSONA.read_text(encoding="utf-8")
    kept: list[str] = []
    skipping = False
    for line in text.splitlines():
        if line.startswith(COVER_SECTION):
            skipping = True
            continue
        if skipping and line.startswith("## "):
            skipping = False
        if not skipping:
            kept.append(line)
    return "\n".join(kept).strip()


METRIC = channel.asset("slice_selection_metric.md")
TIERS_SECTION = "## 优先级分层"


def core_attractions(text: str | None = None) -> str:
    """What viewers come to the channel for, by tier: the `## 优先级分层` section of the selection metric, the same
    definition selection ranks by, so the title is built on the moment selection would rank highest (owner
    the title should stay on the channel's core attraction).  Raises KeyError when the section is
    missing."""
    if text is None:
        text = METRIC.read_text(encoding="utf-8")
    start = text.find(TIERS_SECTION)
    if start < 0:
        raise KeyError(TIERS_SECTION)
    end = text.find("\n## ", start + len(TIERS_SECTION))
    return text[start:end if end >= 0 else len(text)].strip()


def spoken(text: str | None = None) -> str:
    """The facts a reader of her speech needs: `basics` without the lines whose label is about the cover picture, and
    without the ledger's markers."""
    lines = []
    for line in basics(text).splitlines():
        label = line.lstrip("- ").split("：", 1)[0]
        if COVER_WORD in label or line.startswith("# "):
            continue
        lines.append(line.split(" <!--", 1)[0].rstrip())
    return "\n".join(lines).strip()


def fans(text: str | None = None) -> str:
    """The fan-culture line (how the audience is called), without its bullet; "" when the file has none."""
    if text is None:
        text = PERSONA.read_text(encoding="utf-8")
    return next((ln.strip()[2:] for ln in text.splitlines() if ln.strip().startswith("- 粉丝文化")), "")


SUBTITLE_NOTE = ("频道基本事实（主播是谁、怎么称呼自己和观众、说话的习惯；用来判断一个音在她嘴里更可能是哪个词、"
                 "一句话像不像她会说的。它不是语音证据：不能据此补她没说的字，也不能推翻来源一致的音）：")


def self_references() -> tuple[str, ...]:
    profile = channel.profile()
    return tuple(dict.fromkeys((profile.display_name, profile.short_name, *profile.self_reference_aliases)))


def outside_quotes(text: str) -> list[str]:
    return re.split(r'「[^」]*」|“[^”]*”|『[^』]*』|"[^"]*"', text)


SELF_REFERENCE_NOTE = (
    "只在主播本人自述中核对自称。多路听写只有部分音节相同、其余分歧或漏听时，不能当成整个名字读音一致，"
    "也不要拼出没有独立依据的新称呼。对照同场清楚的自述、本人用法和已有听音；待审观察和同一听写的多次采纳都不能互证。"
    "初稿采用惯用自称而改稿依据不足时保留有据的初稿。"
    "确实说出的别称照写；念读、引用、他人姓名和观众对主播的称呼各依原文，不套用自称。"
)


OBSERVED_HEAD = "## 切片里多次观察到（尚未经频道主审定，只作线索）"


def observed(task: Path | None) -> str:
    """What the task's clips have shown of her and of the names they use in several sessions (persona_observe.lines,
    knowledge_observe.lines), as a block; "" when none."""
    from . import knowledge_observe, persona_observe

    rows = [*persona_observe.lines(task), *knowledge_observe.lines(task)] if task is not None else []
    return "\n".join([OBSERVED_HEAD, *rows]) if rows else ""


def for_subtitles(task: Path | None = None, seen: str | None = None) -> str:
    """The block the subtitle agent reads (step 3).  `seen`: the `observed` block a run that started earlier read."""
    names = "频道登记的主播称呼（供核对，不互相替换）：" + "、".join(self_references())
    note = SELF_REFERENCE_NOTE + "若已有涉及主播自称的 noun_questions，在该项的 why 开头注明「主播自称」。"
    if seen and task is not None:
        from . import persona_observe

        seen = persona_observe.filter_snapshot(task, seen)
    return "\n".join(filter(None, [SUBTITLE_NOTE, spoken(), names, note, observed(task) if seen is None else seen]))
