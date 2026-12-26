"""Step 3: where a subtitle reads a chat record aloud word for word but for one or two characters, those characters
are written as the record has them (念的是弹幕就照弹幕原文抄).

The subtitle agent is told to copy a read-aloud record from the chat lookup; when it took the text from the picture
instead, the picture reading can be a character off (1086800_trim: the SC card 「…唱南町歌，就不想了（」 read back as
南酮).  This settles that mechanically on the decided subtitles, after the agent and before the canonical writing:

- a record counts when it was sent before the sentence ends and no earlier than its look-back (90 s for a comment,
  the whole broadcast for an SC, as for every read-aloud lookup); gifts and guards are no message bodies;
- the sentence and the record are compared on their letters and characters (no punctuation, no spaces); a stretch
  counts when it is the same on both sides but for one or two Chinese characters, with at least four equal characters
  around them, and the sentence reads at least six of the record's characters in all and, of a longer record, eight
  or most of it (a word of her own inside the reading does not count against it: 1677890 「他们提的是黑白小猪的猪屎」) (the difference may start or end both texts: 11-16 「冲b币换电池」 was rewritten
  充 at the start) -- she is plainly reading it, and only the written form of those characters differs;
- and what she said is the record's: the written characters are said like the record's (the same pinyin,
  name_match.raw_pinyin: a homophone written another way, 充/冲), or a recogniser heard the record's sound there (the
  blurred pinyin, name_match.sound_key) and not the written one (南酮: both recognisers heard nán tīng, the sound of 南町).  When she reads a comment back in
  her own words -- another pronoun, another word, a joke on it (你的ID for 我的ID, 主播 for 主包, 祥子 for 样子) --
  the sound differs and nothing is changed (the 11-18 sweep over 34 lane clips found 27 such stretches);
- the sentence's own words around it (her reply, what she adds) are never touched, nor anything when two records
  disagree on the same character.

A reading is its own sentence (REQUIREMENTS §3 「念读他人文字先查到原文再定字/独占一cue」; 12-05
semantictalk_842750_937220: the recogniser's one sentence 「点个麻婆豆腐热饮。不要」 is the comment 「赶紧点个麻婆豆腐热饮」
read out and then her answer, and the subtitle kept them as one).  `reading` is the one definition of the stretch of a
sentence that reads a record -- what the copying above compares on, and where `own_sentences` cuts: her own words
before or after it (at least PART_MIN letters) go to a sentence of their own, the reading keeping its letters exactly.
The two meet at the first recognised letter time of the later part (arrival.letter_times, as step 4 cuts a line
between two people); with no letter time there, at a punctuation mark between them, the time shared by letters; with
neither the sentence stays whole and PROCESS says so.  Her own words alone, two sentences of hers, are never cut.

An imported push (an owner's or a ruled text) is its own authority and is not rewritten.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from ..text.chat_read_aloud_match import in_chat_time_window
from .evidence_attach import DANMAKU_BEFORE_S
from .name_match import raw_pinyin, sound_key
from .recorder_events import session_lookback_s

if TYPE_CHECKING:
    from collections.abc import Callable

MIN_SPAN = 6        # equal + differing characters of one stretch
MIN_EQUAL = 4       # equal characters around the difference (both sides together)
MAX_DIFF = 2        # differing characters in one stretch
LONG_SPAN = 8       # ...and, for a record longer than that, at least this many or
MOST = 0.6          # this share of the record
_PAIRS = dict(zip("《「『“‘（([【〈", "》」』”’）)]】〉", strict=True))
_STICKER = re.compile(r"\[[^\[\]]*\]")
MAX_ASIDE = 4       # her own letters inside a reading (1677890 「他们提的是黑白小猪」: 是)
PART_MIN = 2        # letters of a part cut off a reading (no one-letter sentence: U138)


class Copy(TypedDict):
    cue: int
    at: int             # position of the character in the cue's text
    written: str
    record_has: str
    record: str
    dt_s: float


def _cjk(ch: str) -> bool:
    return "㐀" <= ch <= "鿿"


def _content(text: str) -> tuple[str, list[int]]:
    keep = [(i, ch) for i, ch in enumerate(text) if ch.isalnum()]
    return "".join(ch for _i, ch in keep), [i for i, _ch in keep]


class Stretch(TypedDict):
    at: list[int]       # positions of the differing characters in the sentence's text
    written: str
    record_has: str
    left: str           # the equal character just before ('' at the start)
    right: str          # ... and just after ('' at the end)


def _need(record: str) -> float:
    """Letters a sentence reads of `record` (its content) to be reading it."""
    return max(MIN_SPAN, min(LONG_SPAN, MOST * len(record)))


def same_letters(text: str, record: str) -> bool:
    """`text` and `record` have the same letters and characters (punctuation, spaces and case aside)."""
    return _content(text)[0].lower() == _content(record)[0].lower()


def whose(row: Mapping[str, object]) -> str:
    """Whose words a read record is: 「念的是SC，发送者X」 (sender known), 「念的是SC」 or 「念的是弹幕」."""
    if row.get("type") != "sc":
        return "念的是弹幕"
    return f"念的是SC，发送者「{' '.join(str(row['sender']).split())}」" if row.get("sender") else "念的是SC"


def _same_size_cjk(a: str, b: str) -> bool:
    return 0 < len(a) == len(b) <= MAX_DIFF and all(_cjk(ch) for ch in a + b)


def _stretch(a: str, b: str, op: tuple[str, int, int, int, int], left: int, right: int) -> Stretch:
    _t, i1, i2, j1, j2 = op
    return {"at": list(range(i1, i2)), "written": a[i1:i2], "record_has": b[j1:j2],
            "left": a[i1 - 1] if left else "", "right": a[i2] if right else ""}


def _chain(a: str, b: str, heard: Sequence[str]) -> tuple[list[tuple[str, int, int, int, int]], int, int] | None:
    """The opcodes (a: the sentence's content letters, b: the record's) of the stretch of the sentence that reads the
    record, and the first and last of them; None when it does not read it.  Equal runs joined by at most MAX_ASIDE of
    her letters and MAX_DIFF of the record's; a one- or two-character difference counts as read, also where it starts or
    ends both texts, when she said it as the record has it (she_said_the_record) -- a word said otherwise (你的ID for
    我的ID, 「APEX是我的」 answering 「APEX是你的吗」) is her own word and ends the stretch.  The stretch reading most of
    the record counts when it reads `_need` letters and holds a run of MIN_EQUAL equal ones."""
    ops = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()

    def said(k: int) -> bool:
        _t, i1, i2, j1, j2 = ops[k]
        if not _same_size_cjk(a[i1:i2], b[j1:j2]):
            return False
        left = ops[k - 1][2] - ops[k - 1][1] if k > 0 and ops[k - 1][0] == "equal" else 0
        right = ops[k + 1][2] - ops[k + 1][1] if k + 1 < len(ops) and ops[k + 1][0] == "equal" else 0
        return she_said_the_record(_stretch(a, b, ops[k], left, right), heard)

    best: tuple[int, int, int] | None = None              # (read, first, last)
    k = 0
    while k < len(ops):
        if ops[k][0] != "equal":
            k += 1
            continue
        first = last = k
        while last + 2 < len(ops) and ops[last + 2][0] == "equal" \
                and ops[last + 1][2] - ops[last + 1][1] <= MAX_ASIDE and ops[last + 1][4] - ops[last + 1][3] <= MAX_DIFF \
                and (ops[last + 1][0] != "replace" or not _same_size_cjk(a[ops[last + 1][1]:ops[last + 1][2]],
                                                                       b[ops[last + 1][3]:ops[last + 1][4]])
                     or said(last + 1)):
            last += 2
        for j in (first - 1, last + 1):
            if j in (0, len(ops) - 1) and ops[j][0] == "replace" and said(j):
                first, last = min(first, j), max(last, j)
        read = sum(i2 - i1 for t, i1, i2, j1, j2 in ops[first:last + 1]
                   if t == "equal" or (t == "replace" and _same_size_cjk(a[i1:i2], b[j1:j2])))
        run = max(i2 - i1 for t, i1, i2, _j1, _j2 in ops[first:last + 1] if t == "equal")
        if run >= MIN_EQUAL and (best is None or read > best[0]):
            best = (read, first, last)
        k = last + 1
    if best is None or best[0] < _need(b):
        return None
    return ops, best[1], best[2]


def _span(text: str, record: str, heard: Sequence[str]) -> tuple[int, int, bool, bool] | None:
    """`reading`, and whether it starts with the record's first letter and ends with its last."""
    a, _ = _content(text)
    b, _ = _content(record)
    found = _chain(a.lower(), b.lower(), heard)
    if found is None:
        return None
    ops, first, last = found
    return ops[first][1], ops[last][2], ops[first][3] == 0, ops[last][4] == len(b)


def reading(text: str, record: str, heard: Sequence[str] = ()) -> tuple[int, int] | None:
    """[first, end) of the content letters (letters and digits, text_overlap.key order) of `text` that read `record`
    aloud, or None when it does not read it (see `_chain`; `heard`: what the recognisers wrote over the sentence)."""
    span = _span(text, record, heard)
    return None if span is None else (span[0], span[1])


def record_reach(text: str, record: str, heard: Sequence[str] = ()) -> int | None:
    """How far into `record`'s content letters the `reading` in `text` gets (its end on the record's side), or None when
    `text` does not read `record`.  answer_context reads it to find the part of a record not yet read."""
    a, _ = _content(text)
    b, _ = _content(record)
    found = _chain(a.lower(), b.lower(), heard)
    return None if found is None else found[0][found[2]][4]


def differences(text: str, record: str, heard: Sequence[str] = ()) -> list[Stretch]:
    """Each stretch where `text` reads `record` but for one or two Chinese characters she said as the record has them:
    inside its `reading`, with MIN_EQUAL equal letters around it."""
    a, pos = _content(text)
    b, _ = _content(record)
    found = _chain(a.lower(), b.lower(), heard)
    if found is None:
        return []
    ops, first, last = found
    out: list[Stretch] = []
    for k in range(first, last + 1):
        tag, i1, i2, j1, j2 = ops[k]
        if tag != "replace" or not _same_size_cjk(a[i1:i2], b[j1:j2]):
            continue
        before = ops[k - 1] if k > 0 else None          # None: the difference starts both texts
        after = ops[k + 1] if k + 1 < len(ops) else None  # None: it ends both
        if (before and before[0] != "equal") or (after and after[0] != "equal"):
            continue
        left = before[2] - before[1] if before else 0
        right = after[2] - after[1] if after else 0
        if left + right < MIN_EQUAL:
            continue
        st = _stretch(a, b, ops[k], left, right)
        out.append(dict(st, at=[pos[i] for i in st["at"]]))      # type: ignore[misc]
    return out


def _contains(heard: tuple[str, ...], part: tuple[str, ...] | None) -> bool:
    return bool(part) and any(heard[i:i + len(part)] == part for i in range(len(heard) - len(part) + 1))  # type: ignore[arg-type]


def she_said_the_record(st: Stretch, heard: Sequence[str]) -> bool:
    """The written characters are said as the record's (the same pinyin: a homophone written another way), or a
    recogniser heard the record's sound and not theirs.  Only the exact pinyin settles it alone: under the blurred key
    zhen and zheng are one sound, and 11-20 785950 「李豆沙从未认证过」 (both recognisers 认证, a viewer's pun 认真过
    just before) would have been copied as 认真."""
    if raw_pinyin(st["written"]) is not None and raw_pinyin(st["written"]) == raw_pinyin(st["record_has"]):
        return True
    keys = [k for k in (sound_key(h) for h in heard) if k]
    rec = sound_key(st["left"] + st["record_has"] + st["right"])
    own = sound_key(st["left"] + st["written"] + st["right"])
    return any(_contains(k, rec) for k in keys) and not any(_contains(k, own) for k in keys)


def copies(cues: Sequence[Mapping[str, object]], rows: Sequence[Mapping[str, object]],
           heard: Sequence[Sequence[str]] = ()) -> list[Copy]:
    """The characters to write as the records have them, by cue number (1-based).  `heard[n - 1]`: what the
    recognisers wrote over the n-th sentence's time."""
    out: list[Copy] = []
    for n, cue in enumerate(cues, 1):
        text, start, end = str(cue["text"]), float(str(cue["start_s"])), float(str(cue["end_s"]))
        found: dict[int, tuple[str, str, Mapping[str, object]]] = {}
        clash: set[int] = set()
        for row in rows:
            if not _in_window(row, start, end):
                continue
            for st in differences(text, str(row["text"]), heard[n - 1] if n <= len(heard) else ()):
                for at, written, has in zip(st["at"], st["written"], st["record_has"], strict=True):
                    if at in found and found[at][1] != has:
                        clash.add(at)
                    found.setdefault(at, (written, has, row))
        for at in sorted(set(found) - clash):
            written, has, row = found[at]
            out.append({"cue": n, "written": written, "record_has": has, "record": str(row["text"]),
                        "dt_s": round(float(str(row["t_s"])) - start, 1), "at": at})
    return out


def read_records(cues: Sequence[Mapping[str, object]], rows: Sequence[Mapping[str, object]],
                 heard: Sequence[Sequence[str]] = ()) -> dict[int, Mapping[str, object]]:
    """The chat record each sentence reads aloud (`reading`), by cue number (1-based): the latest one in its window when
    several are read.  Whoever wrote the record is who the words inside the reading speak for - its 我 is the sender,
    not the host (entity_settle shows this to the model that binds pronouns)."""
    out: dict[int, Mapping[str, object]] = {}
    for n, cue in enumerate(cues, 1):
        text, start, end = str(cue["text"]), float(str(cue["start_s"])), float(str(cue["end_s"]))
        for row in rows:
            if _in_window(row, start, end) and reading(text, str(row["text"]), heard[n - 1] if n <= len(heard) else ()):
                if n not in out or float(str(row["t_s"])) > float(str(out[n]["t_s"])):
                    out[n] = row
    return out


class Cut(TypedDict):
    cue: int            # the sentence's number before any cut (1-based)
    text: str
    parts: list[str]
    times: list[list[float]]
    record: str
    by: str             # "letters": a recognised letter time; "mark": a punctuation mark, the time shared by letters; "": not cut
    why: str


def _in_window(row: Mapping[str, object], start: float, end: float) -> bool:
    """A record she can be reading in a sentence from `start` to `end`: a message (a gift, a guard or a sticker alone --
    「[Doro_Doro]」 -- is no message body) sent before the sentence ends and within its look-back."""
    kind = str(row.get("type") or "")
    if kind in {"gift", "guard"} or _STICKER.fullmatch(str(row["text"]).strip()):
        return False
    lookback = session_lookback_s(kind) if kind == "sc" else DANMAKU_BEFORE_S
    return in_chat_time_window(row, start, end, lookback_s=lookback)


def _part_text(text: str) -> str:
    """One part of a cut sentence on display lines again (normalize.wrap_lines), within the lane's limits."""
    from . import normalize
    from .writing_canon import join_lines

    audit = normalize._audit()
    return "\n".join(normalize.wrap_lines(join_lines(text).strip(), audit.DEFAULT_MAX_VISUAL_LINES,
                                          audit.DEFAULT_MAX_VISUAL_LINE_CHARS))


def _marked(text: str, pos: Sequence[int], k: int) -> bool:
    """A punctuation mark between the content letters k-1 and k of `text` (a space alone only outside Latin words)."""
    gap = text[pos[k - 1] + 1:pos[k]]
    return bool(gap.strip()) or (bool(gap) and not (text[pos[k - 1]].isascii() and text[pos[k]].isascii()))


def _cut_at(text: str, pos: Sequence[int], k: int) -> int:
    """Where `text` is cut before its content letter k: the marks after letter k-1 stay with it, but an opening
    bracket or quotation mark that is closed after it goes with the letter it opens (「对，《绯弹的亚里亚》」 is cut
    before 《; the unclosed （ of 「就不想了（」 is the record's own and stays)."""
    gap = range(pos[k - 1] + 1, pos[k])
    return next((i for i in gap if text[i] in _PAIRS and _PAIRS[text[i]] in text[pos[k]:]), pos[k])


def _cuts(text: str, rows: Sequence[Mapping[str, object]], heard: Sequence[str]) -> tuple[list[tuple[int, bool]], str]:
    """Where `text` changes between reading a record and her own words: (content letter index, whether the reading
    meets the record's own first or last letter there), and the record.  A part of fewer than PART_MIN letters, or one
    that is only a start of the record's words again (a false start: 「奖励，奖励你一瓶拿铁蛋白粉」, 「白色，白色相册老师」),
    stays with the reading next to it."""
    a, _ = _content(text)
    found = sorted((span, str(row["text"])) for row in rows if (span := _span(text, str(row["text"]), heard)) is not None)
    if not found:
        return [], ""
    merged: list[list[int]] = []
    edge: set[int] = set()
    for (x, y, at_first, at_last), _rec in found:
        edge |= {x} if at_first else set()
        edge |= {y} if at_last else set()
        if merged and x <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], y)
        else:
            merged.append([x, y])
    records = [_content(rec)[0].lower() for _span, rec in found]
    bounds = [0, *sorted({b for span in merged for b in span} - {0, len(a)}), len(a)]
    inside = [any(x <= bounds[i] and bounds[i + 1] <= y for x, y in merged) for i in range(len(bounds) - 1)]

    def hers(i: int) -> bool:
        part = a[bounds[i]:bounds[i + 1]].lower()
        return inside[i] or (len(part) >= PART_MIN and not any(part in rec for rec in records))

    i = 0
    while i < len(inside):
        if hers(i) or len(inside) == 1:
            i += 1
            continue
        into = i - 1 if i > 0 and (inside[i - 1] or i + 1 == len(inside) or not inside[i + 1]) else i + 1
        del bounds[max(i, into)]
        inside[min(i, into)] = inside[i] or inside[into]
        del inside[max(i, into)]
        i = 0
    return [(k, k in edge) for k in bounds[1:-1]], found[0][1]


def own_sentences(cues: Sequence[Mapping[str, object]], rows: Sequence[Mapping[str, object]],
                  heard: Sequence[Sequence[str]] = (),
                  times: Callable[[], Sequence[Sequence[tuple[int, int] | None]]] | None = None
                  ) -> tuple[list[dict[str, object]], list[Cut]]:
    """The sentences with each reading of a record (`reading`) cut from her own words around it, and the cuts made
    or not made.  `heard[n - 1]`: what the recognisers wrote over the n-th sentence (heard_over); `times()[n - 1]`: the
    recognised time (ms) of each content letter of the n-th sentence, or None (arrival.letter_times), asked only when a
    sentence is to be cut."""
    out: list[dict[str, object]] = []
    made: list[Cut] = []
    letter_times: Sequence[Sequence[tuple[int, int] | None]] | None = None
    for n, cue in enumerate(cues, 1):
        text, start, end = str(cue["text"]), float(str(cue["start_s"])), float(str(cue["end_s"]))
        cuts, record = _cuts(text, [r for r in rows if _in_window(r, start, end)], heard[n - 1] if n <= len(heard) else ())
        if not cuts:
            out.append(dict(cue))
            continue
        if letter_times is None:
            letter_times = times() if times is not None else []
        timed = letter_times[n - 1] if n <= len(letter_times) else []
        _a, pos = _content(text)
        at: list[float] = []
        by = "letters"
        for k, at_edge in cuts:
            first = next((t for t in timed[k:] if t is not None), None) if len(timed) == len(pos) else None
            before = [t for t in timed[:k] if t is not None] if len(timed) == len(pos) else []
            marked = _marked(text, pos, k)
            if first is not None and (marked or at_edge) and start < first[0] / 1000 < end \
                    and all(t[0] < first[0] for t in before):
                at.append(first[0] / 1000)
            elif marked:
                at.append(start + (end - start) * k / len(pos))
                by = "mark"
            else:
                at = []
                break
        spans = list(pairwise([start, *at, end]))
        if not at or any(y - x <= 0 for x, y in spans):
            made.append({"cue": n, "text": text, "parts": [], "times": [], "record": record, "by": "",
                         "why": "念读和她自己的话之间没有标点，也没有识别到念到原文开头或结尾那个字的时间"})
            out.append(dict(cue))
            continue
        starts = [0, *(_cut_at(text, pos, k) for k, _edge in cuts), len(text)]
        parts = [_part_text(text[x:y]) for x, y in pairwise(starts)]
        for part, (x, y) in zip(parts, spans, strict=True):
            out.append(dict(cue, text=part, start_s=round(x, 3), end_s=round(y, 3)))
        made.append({"cue": n, "text": text, "parts": parts, "times": [[round(x, 3), round(y, 3)] for x, y in spans],
                     "record": record, "by": by, "why": ""})
    return out, made


def own_line(made: Sequence[Cut]) -> str:
    cut = [c for c in made if c["parts"]]
    kept = [c for c in made if not c["parts"]]
    if not made:
        return "- 念读独占一句：没有念读和自己的话同在一句"
    how = {"letters": "按字的时间", "mark": "按标点，时间按字数分"}
    items = [f"第 {c['cue']} 句「{c['text']}」拆成「{'」「'.join(c['parts'])}」（{how[c['by']]}；念的：{c['record'][:40]}）" for c in cut]
    items += [f"第 {c['cue']} 句「{c['text']}」没拆：{c['why']}（念的：{c['record'][:40]}）" for c in kept]
    return f"- 念读独占一句：拆 {len(cut)} 句、没拆 {len(kept)} 句——" + "；".join(items)


def apply(cues: list[dict[str, object]], found: Sequence[Copy]) -> None:
    for c in found:
        cue = cues[c["cue"] - 1]
        text = str(cue["text"])
        cue["text"] = text[:c["at"]] + c["record_has"] + text[c["at"] + 1:]


def process_line(found: Sequence[Copy]) -> str:
    if not found:
        return "- 念读照原记录：没有只差一两个字的念读句"
    items = "；".join(f"第 {c['cue']} 句「{c['written']}」→「{c['record_has']}」（原记录：{c['record'][:40]}）" for c in found)
    return f"- 念读照原记录：改 {len(found)} 处——{items}"


def heard_over(clip_dir: Path, cues: Sequence[Mapping[str, object]]) -> list[list[str]]:
    """For each sentence, what the recognisers (primary/secondary asr/<provider>.srt) wrote over its time."""
    from . import subtitle_track as st
    from .lane_rules import asr_roles

    names = dict.fromkeys((*asr_roles(clip_dir), "bcut", "jianying", "local_xasr"))
    asr = [st.parse_blocks(p.read_text(encoding="utf-8"))
           for name in names if (p := clip_dir / f"asr/{name}.srt").is_file()]
    return [[str(seg["text"]) for track in asr for seg in track
             if float(str(seg["start_s"])) < float(str(c["end_s"])) and float(str(seg["end_s"])) > float(str(c["start_s"]))]
            for c in cues]


def settle(clip_dir: Path, process: list[str],
           letters: Callable[[], Mapping[str, Sequence[Sequence[str | int]]]] | None = None) -> list[Copy]:
    """subs/final.srt with each reading of a chat record its own sentence (own_sentences; `letters`: the clip's
    recognised letters, arrival.clip_letters, fetched only when a sentence is cut) and the read-aloud characters written
    as the records (subs/../danmaku/lines.json) have them; the changes go to PROCESS, subs/read_aloud_split.json and
    subs/read_aloud_copy.json."""
    from . import subtitle_track as st

    lines = clip_dir / "danmaku/lines.json"
    path = clip_dir / "subs/final.srt"
    if not lines.is_file() or not path.is_file():
        process.append("- 念读照原记录：没有本片弹幕记录，未核对")
        return []
    rows = json.loads(lines.read_text(encoding="utf-8"))
    cues = st.parse_blocks(path.read_text(encoding="utf-8"))

    def times() -> Sequence[Sequence[tuple[int, int] | None]]:
        from .arrival import letter_times

        spans = [{"start_ms": round(float(str(c["start_s"])) * 1000), "end_ms": round(float(str(c["end_s"])) * 1000),
                  "text": str(c["text"])} for c in cues]
        return letter_times(spans, letters()) if letters is not None else []    # type: ignore[arg-type]

    split, made = own_sentences(cues, rows, heard_over(clip_dir, cues), times)      # type: ignore[arg-type]
    found = copies(split, rows, heard_over(clip_dir, split))
    if found:
        apply(split, found)
    if found or len(split) != len(cues):
        path.write_text(st.format_blocks(split, labels=True), encoding="utf-8")       # type: ignore[arg-type]
    recs_out = [
        {"cue": n, "record": str(rec["text"]), "dt_s": round(float(str(rec["t_s"])) - float(str(split[n - 1]["start_s"])), 1)}
        for n, rec in sorted(read_records(split, rows, heard_over(clip_dir, split)).items())
    ]
    (clip_dir / "subs/read_aloud_records.json").write_text(json.dumps(recs_out, ensure_ascii=False, indent=1) + "\n",
                                                           encoding="utf-8")
    (clip_dir / "subs/read_aloud_split.json").write_text(json.dumps(made, ensure_ascii=False, indent=1) + "\n",
                                                         encoding="utf-8")
    (clip_dir / "subs/read_aloud_copy.json").write_text(json.dumps(found, ensure_ascii=False, indent=1) + "\n",
                                                        encoding="utf-8")
    process.append(process_line(found))
    process.append(own_line(made))
    return found


def settle_edits(clip_dir: Path, edited: dict[int, dict[str, object]], track: Sequence[Mapping[str, object]],
                 notes: list[str]) -> dict[int, dict[str, object]]:
    """Step 9's review: its new texts copied from the chat records as step 3's were -- one definition on every path
    (11-16 1668160: the review rewrote her reading of 「冲b币换电池」 as 充, a homophone fix).  Runs before the
    canonical writing, as at step 3 (a word the writing table settles is written its way in a reading too: 11-20).  An
    edit that only changed the reading of a record is then no edit."""
    lines = clip_dir / "danmaku/lines.json"
    numbers = [n for n, c in edited.items() if c["text"] != track[n - 1]["text"]]
    if not numbers or not lines.is_file():
        return edited
    cues = [dict(edited[n]) for n in numbers]
    found = copies(cues, json.loads(lines.read_text(encoding="utf-8")), heard_over(clip_dir, cues))
    if not found:
        return edited
    apply(cues, found)
    out = dict(edited)
    for n, cue in zip(numbers, cues, strict=True):
        if cue["text"] == track[n - 1]["text"] and cue.get("speaker") == track[n - 1].get("speaker"):
            out.pop(n)
        else:
            out[n] = cue
    notes.append("复审改字后" + process_line([{**c, "cue": numbers[c["cue"] - 1]} for c in found]).lstrip("- "))
    return out
