"""Bind review changes to the files consumed by the rebuilt package."""
from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

if TYPE_CHECKING:
    from .review_owner import Dissent
    from .runner import Ctx
    from .stage_package import ReviewDoubt, ReviewNote
    from .state import CpaEvent
    from .wide_held import WideProgress


class ReviewApplied(TypedDict):
    subtitles: int
    speakers: int
    title: bool
    cover: bool
    tags: bool
    holds: int
    decisions: int
    skipped: list[str]
    cpa: list[CpaEvent]
    dissent: NotRequired[list[Dissent]]
    adopted: NotRequired[list[str]]     # owner-decided clip: the sentences he did not touch that the review changed
    read_aloud: NotRequired[list[str]]  # the review's texts that read a chat record, written as the record has them
    cover_notes: NotRequired[list[str]]

class ReviewCounts(TypedDict):
    subtitles: int
    speakers: int
    title: bool
    cover: bool
    tags: bool
    holds: int
    decisions: int

class ReviewRecord(TypedDict):
    call: str | None
    cpa: list[CpaEvent]
    applied: ReviewCounts
    skipped: list[str]
    notes: list[ReviewNote]
    rebuild: bool
    held_ids: NotRequired[list[str]]
    fresh_rebuild: NotRequired[bool]
    wide_held: NotRequired[WideProgress]
    self_reference_notices: NotRequired[list[str]]
    dissent: NotRequired[list[Dissent]]
    reach: NotRequired[dict[str, Any]]
    pending_rewind: NotRequired[list[str]]
    story_or_compilation_intact: NotRequired[bool]
    structural_fault_kind: NotRequired[str | None]
    structural_reason: NotRequired[str | None]


def record_notices_and_get_holds(ctx: Ctx, process: list[str], doubts: list[ReviewDoubt],
                                 numbers: dict[str, list[int]]) -> list[ReviewDoubt]:
    from . import channel_facts, doubt_policy

    notices = channel_facts.self_reference_notices(ctx.clip_dir, doubts, numbers)
    review = ctx.state.data["review"]
    if notices:
        review["self_reference_notices"] = notices
        process += notices
    else:
        review.pop("self_reference_notices", None)
    return doubt_policy.holds(doubts)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(ctx, applied):
    clip = ctx.clip_dir
    result = {}
    for field, rel in (("subtitles", "subs/final.srt"), ("speakers", "speaker/speaker.srt"),
                       ("title", "title/title.txt"), ("cover", "cover/cover.png")):
        if applied.get(field):
            result[field] = _sha(clip / rel)
    if applied.get("cover"):
        result["cover_lines"] = json.loads((clip / "title/candidates.json").read_text(encoding="utf-8"))["cover_lines"]
    if applied.get("tags"):
        tags = ctx.state.data["reviewed_tags"]
        result["tags"] = {"kept": tags["kept"], "removed": tags["removed"]}
    return result


def missing(ctx, expected):
    pkg = ctx.clip_dir / "pkg"
    errors = []
    for field, rel in (("subtitles", "final.srt"), ("speakers", "speaker.srt"),
                       ("title", "title.txt"), ("cover", "cover.png")):
        if field in expected and (not (pkg / rel).is_file() or _sha(pkg / rel) != expected[field]):
            errors.append(f"{field} 未到达 pkg/{rel}")
    if "cover_lines" in expected:
        member = pkg / f"{ctx.state.data['clip']['cid']}.member.json"
        try:
            if json.loads(member.read_text(encoding="utf-8"))["cover_claims"]["lines"] != expected["cover_lines"]:
                errors.append("封面字未到达成片包清单")
        except (OSError, ValueError, KeyError):
            errors.append("无法核对成片包清单的封面字")
    if "tags" in expected:
        try:
            tags = {str(x).casefold() for x in json.loads((pkg / "tags.json").read_text(encoding="utf-8"))["final_tags"]}
            wanted = expected["tags"]
            if any(str(t).casefold() not in tags for t in wanted["kept"]) or any(
                    str(t).casefold() in tags for t in wanted["removed"]):
                errors.append("复审采用的标签增删未全部到达成片包")
        except (OSError, ValueError, KeyError, TypeError):
            errors.append("无法核对成片包标签")
    return errors


# Notes are prose, not an executable fix. Flag change language conservatively; an explicit interval note is outside step 9.
_CHANGE = re.compile(r"改|替换|换成|换为|更换|删|去掉|移除|补上|补充|增加|添加|加上|应(?:当|该)?(?:写|用|为|是)|"
                     r"建议|最好|需要|须(?:要)?|缺(?:少|了)|纠正|调整|修正|写成|写为|漏(?:字|句|掉)|不应该|应为")
# Only a concrete instruction (new words, or a named removal/addition) is a proposed change; a note that keeps a field,
# finds nothing to change or argues a point is an explanation (replayed over 115 host reviews, 12-02).
_CONCRETE = re.compile(r"改为|改成|替换|换成|换为|(?<![对相反响适供效呼答])应(?:当|该)?(?:写|改|为)|补回|补上|(?:删除|删去|去掉|移除|增加|添加|加上)"
                       r"(?:标签|.{0,6}[「『“‘\"])")
_NEGATED = re.compile(r"(?:不|没有|未|无需|无须|勿)[^。；，]{0,8}$")
_QUOTES = re.compile(r"[「『“‘\"]([^」』”’\"]+)[」』”’\"]")


def note_warnings(ctx, notes, applied):
    result = []
    for note in notes:
        item, text = str(note.get("item") or ""), str(note.get("text") or "").strip()
        if not text or (item == "3" and not any(name in text for name in ("字幕", "说话人", "标题", "封面", "标签"))):
            continue
        if re.search(r"^(?:没有|无|无需|不用|不必).{0,8}(?:修改|改动|更改|调整|问题)[。！! ]*$", text):
            continue
        if not _CHANGE.search(text) or not any(not _NEGATED.search(text[:m.start()]) for m in _CONCRETE.finditer(text)):
            result.append("复审记录只作为说明；其中若有成品改动建议，未采用：" + text)
            continue
        fields = ({"1": ["subtitles"], "2": ["speakers"], "4": ["title", "cover"], "5": ["tags"]}.get(item)
                  or ["subtitles", "speakers", "title", "cover", "tags"])
        if "封面" in text:
            fields = ["cover"]
        elif "标题" in text:
            fields = ["title"]
        elif "字幕" in text:
            fields = ["subtitles"]
        elif "说话人" in text:
            fields = ["speakers"]
        elif "标签" in text:
            fields = ["tags"]
        quotes = _QUOTES.findall(text)
        actual = []
        if "cover" in fields and applied.get("cover"):
            actual.extend(json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["cover_lines"])
        if "title" in fields and applied.get("title"):
            actual.append((ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip())
        if "tags" in fields and applied.get("tags"):
            tags = ctx.state.data.get("reviewed_tags", {})
            actual.extend([*tags.get("kept", []), *tags.get("removed", [])])
        # Unless the proposed words themselves can be matched, do not assume that another fix in the same field is it.
        if any(any(q in str(value) for value in actual) for q in quotes):
            result.append("复审记录与已采用的字段有重合；其中未写进 fixes 的其他建议未采用：" + text)
            continue
        result.append("复审在记录里提出了改动但未采用：" + text + "（该建议只在 notes 中，未作为对应 fix 处理）")
    return result


def unsupported(fixes):
    """Unknown structured fields must never disappear as if they were adopted."""
    return [f"review fix not applied (unsupported field {key}): {value!r}"[:300]
            for key, value in fixes.items()
            if key not in {"subtitles", "speakers", "title", "cover", "title_cover", "tags"} and value not in (None, [], {})]


def has_adoption_activity(applied, record):
    return (any(applied.get(k) for k in ("subtitles", "speakers", "title", "cover", "tags"))
            or bool(record.get("skipped") or record.get("notes") or record.get("dissent")))


def adoption_summary(applied, record):
    active = has_adoption_activity(applied, record)
    what = "本次写入源文件的变更（重建后才算到达成片包）" if active else "本次执行实际变更"
    cover = f"，封面字{'已改' if applied.get('cover') else '未改'}" if active else ""
    return (f"- {what}：字幕 {applied['subtitles']} 条，说话人 {applied['speakers']} 条，"
            f"标题{'已改' if applied['title'] else '未改'}{cover}，标签{'已改' if applied['tags'] else '未改'}；"
            f"复审新增定不下 {applied['holds']} 句；明确处置疑点 {applied['decisions']} 条")


def process_summary(applied, record, call):
    fb = f"；{call['fallback_note']}，待人工抽查" if call.get("fallback_note") else ""
    active = has_adoption_activity(applied, record)
    cover = f"，封面字{'已改' if applied.get('cover') else '未改'}" if active else ""
    ending = "修改写入源文件后重建核对" if active else "修改直接采用"
    return (f"CPA 复审（{call['model']}{fb}，一次）：字幕修改 {applied['subtitles']} 条，"
            f"说话人修改 {applied['speakers']} 条，标题{'已改' if applied['title'] else '未改'}{cover}，"
            f"标签{'已改' if applied['tags'] else '未改'}，新增定不下且影响意思 {applied['holds']} 句（{ending}）")


def confirm(review_md):
    """Mark package arrival only after the caller has compared the actual package files."""
    from .step_io import _write_atomic

    line = "- 重建核对：上述实际变更已到达成片包。"
    text = review_md.read_text(encoding="utf-8")
    if line not in text:
        _write_atomic(review_md, text.rstrip() + "\n\n" + line + "\n")
