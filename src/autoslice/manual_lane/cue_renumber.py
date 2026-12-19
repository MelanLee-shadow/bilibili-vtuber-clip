"""A record that names a sentence by its number in subs/final.srt goes on naming that sentence when a step removes, splits
or joins sentences (12-19 semantictalk_1578370_1685790_12081230_m: step 3 recorded the pronoun of 句47, step 4 then left
out a lone 「嗯」 before it, and step 8 read 句47 of the new track, 「知道啊」, instead of 「安晚知道她，你是她老公吗」).

The one place that changes the number of sentences calls `follow(clip_dir, old, new)` with the track before and after
(subtitle_track.write_track does it for every writer that goes through it; game_sound, which writes its own, calls it).
Every record below is therefore always numbered as the final.srt of the moment is; no reader converts numbers itself.

A sentence of `old` goes to the sentences of `new` it overlaps in time by at least half of the shorter of the two (a
split has several, a join has one for several, a sentence left out has none).  Where no sentence changes number nothing
is read or written.  Records that are not listed here do not name sentences by number, or are read only by the step that
wrote them: doubts and not_subtitled/lone_dropped by time, speaker/*.json and sound_events by time, writing_canon.json
and name_consistency.json only for the PROCESS lines and sentence_history, read_aloud_split.json as an audit.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .entity_pronoun import PRONOUN_RE

MIN_SHARE = 0.5
Cue = Mapping[str, Any]
CueMap = dict[int, list[int]]


def number_map(old: Sequence[Cue], new: Sequence[Cue]) -> CueMap | None:
    """{number in `old`: numbers in `new`} (1-based), or None when every sentence keeps its number."""
    found: CueMap = {}
    for i, o in enumerate(old, 1):
        a, b = float(o["start_s"]), float(o["end_s"])
        found[i] = [j for j, n in enumerate(new, 1)
                    if (share := min(b, float(n["end_s"])) - max(a, float(n["start_s"]))) > 0
                    and share >= MIN_SHARE * min(b - a, float(n["end_s"]) - float(n["start_s"]))]
    return None if len(old) == len(new) and all(v == [i] for i, v in found.items()) else found


def _flat(cue: Cue) -> str:
    return str(cue["text"]).replace("\n", "")


# ----- subs/entity_settle.json -----------------------------------------------------------------------------------
def _place(bindings: Sequence[dict[str, Any]], cmap: CueMap, new: Sequence[Cue]) -> list[dict[str, Any]]:
    """The bindings with the numbers of `new`.  The pronouns of a sentence that was split follow the text: the k-th of them
    is in the sentence that holds the k-th pronoun; when the texts do not hold as many, they go to its first part (and
    stay as open as they were).  A sentence left out takes its bindings with it.  `ordinal` counts again per sentence;
    `start` and `end` stay what they were when the pronoun was settled (nothing reads them)."""
    placed: list[tuple[int, int, dict[str, Any]]] = []
    for cue in sorted({int(b["cue"]) for b in bindings}):
        group = [(at, b) for at, b in enumerate(bindings) if int(b["cue"]) == cue]
        targets = cmap.get(cue, [])
        homes = [t for t in targets for _ in PRONOUN_RE.finditer(_flat(new[t - 1]))]
        if len(targets) < 2 or len(homes) != len(group):
            homes = targets[:1] * len(group)
        placed += [(t, at, dict(b, cue=t)) for (at, b), t in zip(group, homes, strict=True)]
    placed.sort(key=lambda p: (p[0], p[1]))
    count: dict[int, int] = {}
    for t, _at, b in placed:
        count[t] = b["ordinal"] = count.get(t, 0) + 1
    return [b for _t, _at, b in placed]


def _entity(rec: dict[str, Any], cmap: CueMap, _old: Sequence[Cue], new: Sequence[Cue]) -> dict[str, Any]:
    """The record with every number in it (bindings, changes, questions, `human`, the step 9 `review` entries) of `new`.
    A review entry keeps a sentence only when every sentence that went into it was one the review had settled: a part
    that also holds another sentence's pronouns goes back to the settlement's own bindings, which stay as open as they were."""
    was = {str(b["id"]): b for b in rec.get("bindings") or []}
    bindings = _place(rec.get("bindings") or [], cmap, new)
    now = {str(b["id"]): int(b["cue"]) for b in bindings}

    def flatten(numbers: Sequence[int]) -> list[int]:
        return sorted({t for n in numbers for t in cmap.get(int(n), [])})

    questions = []
    for q in rec.get("questions") or []:
        if "cues" in q:
            questions.append(dict(q, cues=flatten(q["cues"])))
        else:       # a binding's question: the binding that was at that sentence with that word
            home = next((now[i] for i, b in was.items() if i in now and int(b["cue"]) == int(q["cue"]) and b["before"] == q["token"]), None)
            if home is not None:
                questions.append(dict(q, cue=home))
    out = dict(rec, bindings=bindings, questions=questions, human=flatten(rec.get("human") or []),
               changes=[dict(c, cue=now[str(c["binding"])]) for c in rec.get("changes") or [] if str(c.get("binding")) in now])
    if "review" in rec:
        out["review"] = []
        for entry in rec["review"]:
            settled = {int(n) for n in entry.get("cues") or []}
            whole = sorted({t for n in settled for t in cmap.get(n, []) if all(o in settled for o, ts in cmap.items() if t in ts)})
            mine = [b for b in _place(entry.get("bindings") or [], cmap, new) if b["cue"] in whole]
            out["review"].append(dict(entry, cues=whole, bindings=mine, questions=[b for b in mine if b.get("state") == "open"]))
    return out


# ----- subs/read_aloud_copy.json, subs/read_aloud_records.json, subs/game_sound.json ------------------------------
def _chars(text: str) -> tuple[str, list[int]]:
    keep = [(i, ch) for i, ch in enumerate(text) if not ch.isspace()]
    return "".join(ch for _i, ch in keep), [i for i, _ch in keep]


def _later(row: dict[str, Any], old: Cue, new: Cue) -> float:
    """`dt_s` (the record's time after the sentence starts) for the sentence that now starts at `new`."""
    return round(float(row["dt_s"]) + float(old["start_s"]) - float(new["start_s"]), 3)


def _copies(rows: list[dict[str, Any]], cmap: CueMap, old: Sequence[Cue], new: Sequence[Cue]) -> list[dict[str, Any]]:
    """The copied characters follow their text: found again by the three characters around them in the new sentence
    (`at` is a position in the sentence's text); one that is not found exactly once has no place and goes."""
    out = []
    for row in rows:
        n = int(row["cue"])
        s, pos = _chars(str(old[n - 1]["text"]))
        if int(row["at"]) not in pos:
            continue
        rank = pos.index(int(row["at"]))
        around = s[max(0, rank - 3):rank + 4]
        for t in cmap.get(n, []):
            text, new_pos = _chars(str(new[t - 1]["text"]))
            if text.count(around) == 1:
                out.append(dict(row, cue=t, at=new_pos[text.index(around) + rank - max(0, rank - 3)], dt_s=_later(row, old[n - 1], new[t - 1])))
                break
    return out


def _records(rows: list[dict[str, Any]], cmap: CueMap, old: Sequence[Cue], new: Sequence[Cue]) -> list[dict[str, Any]]:
    """The record a sentence reads goes with the part of it that reads it (read_aloud_copy.reading); none, none."""
    from . import read_aloud_copy

    out = []
    for row in rows:
        n = int(row["cue"])
        for t in cmap.get(n, []):
            if read_aloud_copy.reading(_flat(new[t - 1]), str(row["record"])):
                out.append(dict(row, cue=t, dt_s=_later(row, old[n - 1], new[t - 1])))
                break
    return out


def _first(rows: list[dict[str, Any]], cmap: CueMap, _old: Sequence[Cue], _new: Sequence[Cue]) -> list[dict[str, Any]]:
    """A verdict about a sentence that is gone stays (sound_events reads where the game spoke, by time) with no number."""
    return [dict(r, cue=(cmap.get(r["cue"]) or [None])[0]) if isinstance(r.get("cue"), int) else r for r in rows]


_Fix = Callable[[Any, CueMap, Sequence[Cue], Sequence[Cue]], Any]
RECORDS: dict[str, _Fix] = {"subs/entity_settle.json": _entity, "subs/read_aloud_copy.json": _copies,
                            "subs/read_aloud_records.json": _records}
# game_sound.json is read only by step 4, against the sentences as step 4 starts with them (and after step 4 has written its
# own cut): game_sound's cut renumbers it, step 4's writes leave it alone
STEP3_ONLY: dict[str, _Fix] = {"subs/game_sound.json": _first}


def follow(clip_dir: Path, old: Sequence[Cue], new: Sequence[Cue], *, step3: bool = False) -> None:
    """Number the records of the clip as `new` numbers the sentences `old` had (a no-op where numbers are kept)."""
    if (cmap := number_map(old, new)) is None:
        return
    for rel, fix in {**RECORDS, **(STEP3_ONLY if step3 else {})}.items():
        path = clip_dir / rel
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        fixed = fix(doc, cmap, old, new)
        if fixed != doc:
            path.write_text(json.dumps(fixed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
