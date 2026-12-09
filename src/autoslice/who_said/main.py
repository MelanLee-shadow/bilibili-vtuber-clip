"""Who mainly speaks in each line, and the short stretches of someone else inside or between them: the candidates for
an interjection the subtitles may leave out (the step that shows the subtitles judges each candidate by its meaning;
this only finds them, from the voice, so a recording without any other evidence finds them too).

Per line (`main_speakers`, added to each conclusion):
- `main_speaker_spans`: the line's time cut where the voice changes (the voice's turns), each stretch with who holds
  it, the candidates below left out; a line where the voice does not change is one stretch of its conclusion's person;
- `main`: the person (or anonymous voice) holding MAIN_SHARE or more of the line's time, else the conclusion's person;
- `interjections`: a turn of someone else strictly inside the line (the main speaker's turns on both sides) whose
  share of the line's real characters (by time) is INSIDE_CHARS_MAX or fewer; and a whole line of INSIDE_CHARS_MAX
  real characters or fewer said by one person between two lines of one other person, each within GAP_MAX_MS.
A line no source settled (the voice changes in it) whose main speaker is a named person and whose other turns are all
such candidates is that person's (中, `voice-main`): a laugh, an interjection or a short answer inside someone's line
does not make it two people's line (MAIN_DECIDES).
These are the starting points of the interjection rule (step 4: one person holds two thirds of a line; another speaks
six characters or fewer between the main speaker's words; or a whole line of six characters or fewer between two
lines of one other person 0.3 s apart), carried from the words' arrival onto the voice's turns.  A turn needs
CHANGE_MIN windows of the voice (about a second of sound), so a short laugh inside a line is often no turn at all:
it is not found here, and nothing claims it is not there."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .combine import Part, Said, name_anonymous
from .types import Line, Opinion
from .voice import VoiceOpinion

MAIN_SHARE = 2 / 3
INSIDE_CHARS_MAX = 6
GAP_MAX_MS = 300
MAIN_DECIDES = True
REAL = re.compile(r"[\u3400-\u9fff]|[A-Za-z0-9]+")


def real_chars(text: str) -> int:
    """Characters that are words: each Han character, each run of Latin letters or digits."""
    return len(REAL.findall(text))


def main_speakers(lines: Sequence[Line], said: Sequence[Said], voice: Sequence[VoiceOpinion],
                  context: Sequence[Opinion] | None, people: Sequence[str]) -> list[Said]:
    """`said` with `main`, `main_speaker_spans` and `interjections` on every line (see the module docstring)."""
    names = name_anonymous(voice, context)
    out: list[Said] = []
    for line, s, v in zip(lines, said, voice, strict=True):
        a, b = int(line["start_ms"]), int(line["end_ms"])
        row: Said = {**s}
        turns: list[Part] = [{"person": k if k in people else names.get(k), "cluster": k, "start_ms": x, "end_ms": y}
                             for k, x, y in v["turns"]]
        if not turns:
            row["main"] = s["person"]
            row["main_speaker_spans"] = [_whole(s, a, b)]
            row["interjections"] = []
            out.append(row)
            continue
        held: dict[str, int] = {}
        for t in turns:
            held[_who(t)] = held.get(_who(t), 0) + t["end_ms"] - t["start_ms"]
        top = max(held, key=held.__getitem__)
        main = top if held[top] >= MAIN_SHARE * max(b - a, 1) else None
        chars = real_chars(str(line.get("text", "")))
        inside: list[Part] = []
        if main is not None:
            for n, t in enumerate(turns):
                if _who(t) == main or n == 0 or n == len(turns) - 1:
                    continue
                share = chars * (t["end_ms"] - t["start_ms"]) / max(b - a, 1)
                if share <= INSIDE_CHARS_MAX and _who(turns[n - 1]) == main and _who(turns[n + 1]) == main:
                    inside.append(t)
        row["main"] = _name(main, turns) if main is not None else s["person"]
        others = [t for t in turns if _who(t) != main]
        person = row["main"]
        if MAIN_DECIDES and s["person"] is None and main is not None and person is not None and others \
                and all(t in inside for t in others):
            row["person"], row["sure"], row["by"] = person, "中", "voice-main"
            row["why"] = (f"{s['why']}；主要是 {person} 在说（占这句 {held[main] / max(b - a, 1):.0%} 的时间），"
                          f"中间别人短短出声，算插话候选")
            row.pop("among", None)
        row["main_speaker_spans"] = [t for t in turns if t not in inside]
        row["interjections"] = inside
        out.append(row)
    for i in range(1, len(out) - 1):
        before, mid, after = out[i - 1], out[i], out[i + 1]
        if mid["person"] is None or before["person"] is None or before["person"] != after["person"] or \
                before["person"] == mid["person"]:
            continue
        if real_chars(str(lines[i].get("text", ""))) > INSIDE_CHARS_MAX:
            continue
        if int(lines[i]["start_ms"]) - int(lines[i - 1]["end_ms"]) > GAP_MAX_MS or \
                int(lines[i + 1]["start_ms"]) - int(lines[i]["end_ms"]) > GAP_MAX_MS:
            continue
        mid["interjections"] = [_whole(mid, int(lines[i]["start_ms"]), int(lines[i]["end_ms"]))]
        mid["main_speaker_spans"] = []
    return out


def _who(t: Part) -> str:
    return t["person"] or t["cluster"]


def _name(who: str, turns: Sequence[Part]) -> str | None:
    """A main speaker as a person: None for an anonymous voice nobody named."""
    return next((t["person"] for t in turns if _who(t) == who), None)


def _whole(s: Said, a: int, b: int) -> Part:
    return {"person": s["person"], "cluster": s["person"] or "", "start_ms": a, "end_ms": b}
