"""Where a listening reading becomes subtitle text: the marks stay behind (text.listen_marks is their one definition).

A subtitle holds none of the listening step's marks（?） 【唱】.  Every door by which text enters the subtitle takes them
out with their brackets, and a door that takes a word under an UNSURE mark （?） in does not keep the word as settled:

  settle_doubts  step 3's decided rows (A/B, variant C, the single-speaker agent: all end in write_subtitles); a row whose
                 text carried an UNSURE mark is held as an ordinary unsettled word is: low confidence, meaning-changing,
                 no run-agreement to release it (doubt_policy.is_hold), so step 9's wide listening and review settle it.
  strip_lines    the lines the agent path hands write_subtitles ready made (`decided`).
  settle_edits   step 9's rewrites (settle_review): an edit that brings in an UNSURE mark is not applied; a corner note is
                 taken out.
  import_cues    a hand push's lines: an UNSURE mark refuses the import, any other mark is taken out of a normalised
                 import and refuses a verbatim one (nothing of a verbatim push is rewritten).

The exit check (text.audience_text, step 3's write, step 5's burn entry, step 8's guard) refuses what these let through,
so a refusal there means a new door without this one."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

from src.autoslice.text import listen_marks

HOLD_REASON = "听音对这里的词标了拿不准（{marked}），按「听音记号不上字幕」去掉记号后该句仍未定：按定不下且影响意思处理，交第 9 步宽窗听音与复审"
TEXT_KEYS = ("final_text", "other_speaker_text")


def _strip_row(row: MutableMapping[str, Any]) -> tuple[bool, bool]:
    """(changed, unsure): the marks of the row's own texts (its text, the other speaker's, each part) taken out."""
    changed = unsure = False
    for holder in (row, *[p for p in row.get("parts") or [] if isinstance(p, MutableMapping)]):
        for key in TEXT_KEYS if holder is row else ("text",):
            text = holder.get(key)
            if isinstance(text, str) and listen_marks.has(text):
                changed, unsure = True, unsure or listen_marks.has_unsure(text)
                holder[key] = listen_marks.strip(text)
    return changed, unsure


def settle_doubts(doubts: Sequence[MutableMapping[str, Any]]) -> list[dict[str, Any]]:
    """Take the listening marks out of every kept row; hold a row that carried an UNSURE mark.  Returns what was done:
    [{cue_id, before, after, unsure}] (the rows' own text before and after)."""
    from . import doubt_policy

    done = []
    for row in doubts:
        if doubt_policy.is_dropped(row):
            continue
        before = str(row.get("final_text") or "")
        changed, unsure = _strip_row(row)
        if not changed:
            continue
        if unsure:
            row["listen_marked"] = row.get("final_text")
            row["confidence"], row["affects_meaning"] = "低", True
            for key in ("runs_same", "runs_high"):
                row.pop(key, None)
            row["reasons"] = [*row.get("reasons", []), HOLD_REASON.format(marked=before)]
        done.append({"cue_id": row.get("cue_id"), "before": before, "after": row.get("final_text"), "unsure": unsure})
    return done


def process_line(rows: Sequence[Mapping[str, Any]], lines: int) -> str:
    """The PROCESS words of step 3's pass: what was taken out and which sentences were held for it."""
    held = [str(r["cue_id"]) for r in rows if r["unsure"]]
    return (f"- 听音记号不上字幕：{len(rows)} 句的记号已去掉（括号一并去掉），另有 {lines} 条成品行去了记号"
            + (f"；标了拿不准（?）的 {len(held)} 句按定不下处理：cue {'、'.join(held)}" if held else ""))


def strip_lines(lines: Sequence[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], int]:
    """The ready-made lines without the marks; a line that was nothing but a mark has no words and is left out.
    Returns (lines, how many were changed)."""
    out, changed = [], 0
    for line in lines:
        text = str(line["text"])
        if not listen_marks.has(text):
            out.append(line)
            continue
        changed += 1
        if cleaned := listen_marks.strip(text):
            out.append({**line, "text": cleaned})
    return out, changed


def settle_edits(edited: dict[int, Any], track: Sequence[Mapping[str, Any]], skipped: list[str],
                 *, rejected: set[int] | None = None) -> dict[int, Any]:
    """Step 9's rewrites: one that carries an UNSURE mark the cue did not have is not applied (the word was not settled);
    any other mark is taken out, and an edit left no different from the cue is no edit."""
    out = dict(edited)
    for n, cue in edited.items():
        text = str(cue["text"])
        if text == track[n - 1]["text"] or not listen_marks.has(text):
            continue
        cleaned = listen_marks.strip(text)
        if (listen_marks.has_unsure(text) and not listen_marks.has_unsure(str(track[n - 1]["text"]))) or not cleaned:
            out.pop(n)
            if rejected is not None:
                rejected.add(n)
            skipped.append(f"subtitle fix {n} not applied: it carries a listening mark（?）, the word under it is not settled: {text!r}"[:200])
        elif cleaned == track[n - 1]["text"] and cue.get("speaker") == track[n - 1].get("speaker"):
            out.pop(n)
        else:
            out[n] = dict(cue, text=cleaned)
    return out


def import_cues(cues: Sequence[MutableMapping[str, Any]], *, verbatim: bool) -> str:
    """A push's lines (changed in place unless verbatim).  Returns why the import is refused, or "".  An UNSURE mark is a
    word nobody settled, and a verbatim push is written as given: both are refused with the cue named; the other marks of
    a normalised push are taken out."""
    for number, cue in enumerate(cues, 1):
        text = str(cue["text"])
        if listen_marks.has_unsure(text) or (verbatim and listen_marks.has(text)):
            return f"导入的字幕第 {number} 句带听音记号，不收：「{text}」"
        if listen_marks.has(text):
            if not (cleaned := listen_marks.strip(text)):
                return f"导入的字幕第 {number} 句只有听音记号，没有字，不收：「{text}」"
            cue["text"] = cleaned
    return ""
