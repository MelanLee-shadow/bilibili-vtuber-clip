"""What the channel is: the host's basic facts (assets/<profile>/persona.md), read in one place.

Every model call that judges her words reads the same facts: what the subtitles say (step 3: how she names herself,
her catchphrases, how she calls her audience), who is speaking (step 4), what the clip is about and how to title it
(step 6).  Owner one capability, one interface, used wherever the pipeline needs it.  The file is rendered
from the fact ledger (persona_facts), so a fact accepted later reaches every reader.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from . import channel

if TYPE_CHECKING:
    from .stage_package import ReviewDoubt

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
    if seen and task is not None:
        from . import persona_observe

        seen = persona_observe.filter_snapshot(task, seen)
    return "\n".join(filter(None, [SUBTITLE_NOTE, spoken(), names, SELF_REFERENCE_NOTE, observed(task) if seen is None else seen]))


def _related_self_name(w_key: str, n_key: str, *, strict_len: bool) -> bool:
    from . import name_match
    from .syllable_confusion import split_syllable

    kw, kn = name_match.sound_key(w_key), name_match.sound_key(n_key)
    if kw and kn and kw == kn:
        return True
    pw, pn = name_match.raw_pinyin(w_key), name_match.raw_pinyin(n_key)
    if pw and pn and kw and kn and len(kw) == len(kn):
        diffs = [i for i in range(len(kw)) if kw[i] != kn[i]]
        if len(diffs) == 1:
            sa, sb = split_syllable(pw[diffs[0]]), split_syllable(pn[diffs[0]])
            if sa and sb and ((sa.initial and sa.initial == sb.initial) or (sa.medial, sa.rime) == (sb.medial, sb.rime)):
                return True
    return (not strict_len) and bool(set(w_key) & set(n_key))


def _self_name_parts(text: str) -> list[str]:
    from . import text_overlap

    parts = outside_quotes(re.sub(r"《[^》]*》|〈[^〉]*〉", " ", text))
    return [key for part in parts if (key := text_overlap.key(part))]


def self_reference_notices(clip_dir: Path, doubts: list[ReviewDoubt], numbers: dict[str, list[int]]) -> list[str]:
    """Report only a flagged spelling still in its own final cues, even if review cleared the hold."""
    from . import speaker_v8, step3_evidence, subtitle_track, text_overlap

    flagged = [(d, c) for d in doubts for c in d.get("vote_conflicts") or () if c.get("self_reference")]
    if not flagged:
        return []
    track = subtitle_track.read_track(clip_dir)
    names = sorted(filter(None, map(text_overlap.key, self_references())), key=len, reverse=True)
    notices = []
    for d, conflict in flagged:
        owned = [track[n - 1] for n in numbers.get(str(d["id"]), []) if 1 <= n <= len(track)]
        if (not owned or d.get("dropped") or d.get("read_aloud") or d.get("source") == step3_evidence.REVIEWER_SOURCE
                or any(c.get("speaker") not in (None, "", speaker_v8.HOST) for c in owned)):
            continue
        written = conflict["self_reference"]
        # A registered alias may contain the disputed spelling. Mask only that occurrence.
        remaining = " ".join(_self_name_parts(d["final_text"] or ""))
        for name in names:
            remaining = remaining.replace(name, " ")
        if text_overlap.key(written) in remaining:
            at = subtitle_track.fmt_ts(float(owned[0]["start_s"]))
            notices.append(f"自称提醒（交付时请转告频道负责人，不阻塞）{at} 终稿「{written}」，登记「{conflict['high_prior']}」")
    return list(dict.fromkeys(notices))


def _revision(label: str, row: dict[str, Any] | None) -> str:
    if not row:
        return f"{label}未记录"
    wording = "删句" if row.get("drop") else f"「{row.get('final_text') or ''}」"
    return f"{label}{wording}（{row.get('confidence') or '置信度未记录'}），理由：{row.get('reason') or '未记录'}"


def mark_self_references(ctx, final_doubts, *, bcut=()) -> list[tuple[str, str, str]]:
    """Route unverified host self-name coinages/flips onto `vote_conflicts` (homophones -> text review; near-sound -> wide audio)."""
    import math
    from difflib import SequenceMatcher
    from ..text.acoustic_pinyin import phrase_words
    from . import doubt_policy, knowledge_observe, noun_common, playbook_vote, sentence_history, speaker_v8, spelling_doubts, step3_evidence, text_overlap

    phrases = phrase_words()
    names = {text_overlap.key(n): n for n in self_references() if len(text_overlap.key(n)) >= 2 and n not in phrases}
    if not names:
        return []
    known = {text_overlap.key(k) for k in playbook_vote._known_names()} | set(names)
    clip_dir = ctx.clip_dir
    dm_path = clip_dir / "danmaku/lines.json"
    raw_chat = (sentence_history._json(dm_path) or []) if dm_path.is_file() else []
    chat_rows = [(float(r.get("t_s", 0.0)), text_overlap.key(str(r.get("text") or "")))
                 for r in raw_chat if isinstance(r, dict) and r.get("type") not in {"gift", "guard"} and r.get("text")]
    vote_path = clip_dir / "subs/agent-vote.json"
    if vote_path.is_file():
        ballot = sentence_history._json(vote_path)
        tags = [str(r.get("tag") or "") for r in (ballot.get("runs") or ())
                if isinstance(r, dict) and r.get("status") == "COMPLETE"] if isinstance(ballot, dict) else []
    else:
        tags = [""] if (clip_dir / "subs/agent-trace.json").is_file() else []
    runs = []
    for tag in tags:
        trace = sentence_history._json(sentence_history.trace_path(clip_dir, tag))
        if isinstance(trace, dict):
            _, draft = sentence_history._plan_and_draft(trace)
            finals = {str(r["id"]): r for r in (trace.get("final_rows") or ()) if isinstance(r, dict) and "id" in r}
            runs.append((draft, finals))
    prior_tables = [table for pair in runs for table in pair if table]
    cue_ends = {int(c["id"]): float(c["end_s"]) for c in bcut if isinstance(c, dict) and "id" in c and "end_s" in c}
    clip_start_ms = int(((getattr(ctx, "state", None) and getattr(ctx.state, "data", {}) or {}).get("clip") or {}).get("start_ms") or 0)
    hits: list[tuple[str, str, str]] = []
    for d in final_doubts:
        if (d.get("source") == step3_evidence.REVIEWER_SOURCE or doubt_policy.is_dropped(d)
                or d.get("read_aloud") or d.get("reply_to") or d.get("speaker") not in (None, "", speaker_v8.HOST)):
            continue
        final_text = str(d.get("final_text") or "")
        unquoted = _self_name_parts(final_text)
        if not unquoted:
            continue
        end_s = (float(d["end_s"]) if d.get("end_s") is not None else cue_ends.get(int(d["cue_id"]))
                 if d.get("cue_id") in cue_ends else (float(d["abs_end_ms"]) - clip_start_ms) / 1000.0
                 if d.get("abs_end_ms") is not None else math.inf)
        selected, idx_map = playbook_vote.letters(final_text)
        thanked = [text_overlap.key(s) for s in knowledge_observe.thanked_senders(final_text)]
        questions = [q for q in (d.get("noun_questions") or ()) if isinstance(q, dict)]

        def excluded(written: str, w_key: str) -> bool:
            return (len(w_key) < 2 or w_key in known or written in phrases or w_key in phrases or noun_common.is_common(written)
                    or not any(w_key in u for u in unquoted) or any(w_key in s for s in thanked)
                    or any(t_s <= end_s and w_key in ck for t_s, ck in chat_rows)
                    or any(text_overlap.key(str(q.get("text") or "")) == w_key
                           and re.search(r"不是.{0,4}自称", str(q.get("why") or "")) for q in questions))

        found: list[tuple[str, str]] = []
        did = str(d.get("id") or "")
        for table in prior_tables:
            row = table.get(did) or {}
            before = "" if row.get("drop") or row.get("reply_to") else playbook_vote.letters(str(row.get("final_text") or ""))[0]
            if not before or before == selected:
                continue
            for op, i1, i2, j1, j2 in SequenceMatcher(None, before, selected, autojunk=False).get_opcodes():
                if op != "replace":
                    continue
                for n_key, canon in names.items():
                    for pos in range(max(0, i1 - len(n_key) + 1), min(len(before) - len(n_key) + 1, i2)):
                        if before[pos:pos + len(n_key)] != n_key:
                            continue
                        w0, w1 = j1 - (i1 - pos), j2 + (pos + len(n_key) - i2)
                        if (0 <= w0 < w1 <= len(selected) and 2 <= w1 - w0 <= max(5, len(n_key) + 1)
                                and before[:pos] == selected[:w0] and before[pos + len(n_key):] == selected[w1:]):
                            w_key = selected[w0:w1]
                            written = final_text[idx_map[w0]:idx_map[w1 - 1] + 1]
                            if not excluded(written, w_key) and _related_self_name(w_key, n_key, strict_len=False):
                                if (written, canon) not in found:
                                    found.append((written, canon))
        for q in questions:
            if q.get("kind") != "person" or re.search(r"不是.{0,4}自称|观众|同学|朋友|同事|家人", str(q.get("why") or "")):
                continue
            written = str(q.get("text") or "").strip("「」“”『』\"' ")
            w_key = text_overlap.key(written)
            if excluded(written, w_key):
                continue
            for n_key, canon in names.items():
                if len(w_key) == len(n_key) and _related_self_name(w_key, n_key, strict_len=True):
                    if (written, canon) not in found:
                        found.append((written, canon))
        for written, canon in found:
            d.setdefault("candidates", [])
            phon = "same" if spelling_doubts.same_pronunciation([written, canon]) else "near"
            why = (f"主播自称位置写成未登记同音词「{written}」（登记称呼「{canon}」），交复审核对规范写法" if phon == "same"
                   else f"主播自称位置写成未证实近音词「{written}」（登记称呼「{canon}」），须结合宽窗复听裁决（不直接改字）")
            conflict = {"candidates": [written, canon], "high_prior": canon, "phonetic": phon, "self_reference": written}
            playbook_vote.mark_doubt(d, {"vote_conflicts": [conflict]}, why=why)
            if phon == "near":
                # Identical wording can have different reasons. Keep each run's two judgments together.
                d["self_reference_drafts"] = [
                    f"第{i}遍 {_revision('初稿', first.get(did))}；{_revision('自查后', last.get(did))}"
                    for i, (first, last) in enumerate(runs, 1) if did in first or did in last
                ]
            hits.append((did, written, canon))
    return hits
