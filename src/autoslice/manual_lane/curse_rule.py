"""A heavy curse in the host's own line is written only when no source objects by syllable count (维护者; Fable ruling
h1213-nimade-consult/RULING.md, third version, section 2).

Why.  986580 line 23 was written 「你妈的！」 on a 2:1 vote of three drafts that do not hear audio, while the recogniser that heard
the audio wrote four syllables (「念麻麻的」, the host's catchphrase 「捏麻麻滴」 said fast).  the channel's request.  A word with a very low prior needs
more than a majority of agents that never heard the audio.

The one rule (the words and their softened forms are the channel profile's data, `channel.heavy_curse`):

  * a heavy word in the host's line.  Matching is by word (`pattern`), so 妈妈, 爸爸妈妈的, 不是你妈妈, 曹操 are not it; a curse
    in the text of a danmaku or SC the host reads aloud is not the host's own;
  * the line, with punctuation, fillers (doubt_policy.FILLERS) and the erhua 儿 taken off, is exactly the word (`whole`).  A
    heavy word inside a longer line is held for a person (no syllable count can be laid on a part of a line);
  * the sources are the ones that heard the audio: the four recognisers (bcut, jianying, MAI, MOSS) and the listening answers
    already made, each as it reads this line (`step3_evidence._trimmed_readings`, then cut to the line), and the dedicated
    listening (lane_rules curse_rule.listening_model: one neutral model, three answers kept).  The three drafts of step 3 do
    not hear audio: they count only toward "three drafts agree", never as a reading.

  write      the three drafts wrote the word, every reading counts as many syllables as the word and no listening answer
             carries a question or doubt mark, and the dedicated listening (three answers) is there and agrees.  While no
             model is named for it nothing is written.  Listed on the anomaly page as 需要人听, never blocks;
  soften     else, when the clip carries the host's softened form of the word on at least `min_soft_lines` other lines and
             at least one reading counts as many syllables as that form: the line is written with it.  Listed, never blocks;
  hold       else the line is held for a person to hear: a vote conflict on its doubt row (an ordinary hold,
             `doubt_policy.is_hold`; no new state), a row set up first when the cue has none.  The clip is not sealed.

`settle` is the one place that applies it, run after the speakers are known (step 4: the return of `step4_speaker`), at the end of
`stage_package.apply_fixes` (the whole-package and the focused review: whatever they wrote or decided) and before the seal
(`stage_package._finish`, no rewrite: a line it would change is held); running it twice changes nothing the second time.  An owner's own lines (an import he decided sentence by sentence) are not touched.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import channel as _channel, syllable_count, text_overlap
from .lane_rules import rules

if TYPE_CHECKING:
    from . import subtitle_track

RECORD = "subs/curse_rule.json"
DEDICATED = "listen/curse_listen.json"      # {doubt id: [the dedicated listening's answers]}
SCHEMA = "manual-lane.curse-rule.v1"
Kind = Literal["write", "soften", "hold"]
LISTEN_BEFORE_S = 0.6                       # a listening line belongs to a final line when it begins within this long before it ...
LISTEN_BEFORE_END_S = 0.15                  # ... and before this long before its end (the next sentence is not this one)
SOFT = "（?）"                                # the second candidate of a hold that has no softened form to name


# ----- the channel's words -----------------------------------------------------------------------------------------------
_ORIG_HEAVY_CURSE = _channel.heavy_curse
_ORIG_CHANNEL_TEXT = _channel.text
_ORIG_CHANNEL_PROFILE = _channel.profile


def _channel_curse_uncached_words() -> tuple[tuple[str, re.Pattern[str]], ...]:
    return tuple((str(w["word"]), re.compile(str(w["pattern"]))) for w in _channel.heavy_curse()["words"])


def _channel_curse_uncached_softened() -> dict[str, tuple[str, ...]]:
    return {str(s["curse"]): tuple(str(f) for f in s["forms"]) for s in _channel.heavy_curse()["softened"]}


def _channel_patched() -> bool:
    return (
        _channel.heavy_curse is not _ORIG_HEAVY_CURSE
        or _channel.text is not _ORIG_CHANNEL_TEXT
        or _channel.profile is not _ORIG_CHANNEL_PROFILE
    )


@lru_cache(maxsize=8)
def _words_cached(_text_key: tuple[str, int, int]) -> tuple[tuple[str, re.Pattern[str]], ...]:
    return _channel_curse_uncached_words()


@lru_cache(maxsize=8)
def _softened_cached(_text_key: tuple[str, int, int]) -> dict[str, tuple[str, ...]]:
    return _channel_curse_uncached_softened()


class _WordsLookup:
    __name__ = "_words"
    __qualname__ = "_words"
    __wrapped__ = staticmethod(_channel_curse_uncached_words)

    def __call__(self) -> tuple[tuple[str, re.Pattern[str]], ...]:
        if _channel_patched():
            return _channel_curse_uncached_words()
        return _words_cached(_channel.text_cache_key())

    def cache_clear(self) -> None:
        _words_cached.cache_clear()

    def cache_info(self) -> Any:
        return _words_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return _channel.lru_cache_parameters(_words_cached)


class _SoftenedLookup:
    __name__ = "_softened"
    __qualname__ = "_softened"
    __wrapped__ = staticmethod(_channel_curse_uncached_softened)

    def __call__(self) -> dict[str, tuple[str, ...]]:
        if _channel_patched():
            return _channel_curse_uncached_softened()
        return _softened_cached(_channel.text_cache_key())

    def cache_clear(self) -> None:
        _softened_cached.cache_clear()

    def cache_info(self) -> Any:
        return _softened_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return _channel.lru_cache_parameters(_softened_cached)


_words = _WordsLookup()
_softened = _SoftenedLookup()


def reset() -> None:
    """Forget the channel data read (tests that switch the profile)."""
    _words.cache_clear()
    _softened.cache_clear()


@dataclass(frozen=True)
class Match:
    word: str
    start: int
    end: int


def find(text: str) -> list[Match]:
    """The heavy words in `text`, by word, left to right; no two overlap (the earlier, longer one wins)."""
    hits = sorted((Match(word, m.start(), m.end()) for word, pattern in _words() for m in pattern.finditer(text or "")),
                  key=lambda m: (m.start, -(m.end - m.start)))
    out: list[Match] = []
    for hit in hits:
        if not out or hit.start >= out[-1].end:
            out.append(hit)
    return out


def _body(text: str) -> str:
    """The letters of `text` without fillers and the erhua: what a line says."""
    from .doubt_policy import FILLERS

    return "".join(ch for ch in text_overlap.key(text) if ch not in FILLERS and ch != syllable_count.ERHUA)


def whole(line: str, hit: Match) -> bool:
    """The line is the word itself (punctuation, fillers and the erhua aside)."""
    return _body(line) == _body(hit.word)


# ----- the evidence of one line ------------------------------------------------------------------------------------------
@dataclass
class Evidence:
    readings: dict[str, str] = field(default_factory=dict)    # source -> its reading of this line (sources that heard the audio)
    drafts: tuple[str, ...] = ()                              # each completed draft's text of this sentence
    dedicated: tuple[str, ...] = ()                           # the dedicated listening's answers
    read_aloud: tuple[str, ...] = ()                          # danmaku / SC texts near the sentence
    soft: Mapping[str, int] = field(default_factory=dict)     # softened form -> other lines of the clip that carry it


@dataclass(frozen=True)
class Verdict:
    kind: Kind | None                  # None: not a case of this rule
    word: str = ""
    why: str = ""
    form: str = ""                     # soften: the form to write
    counts: Mapping[str, int] = field(default_factory=dict)   # source -> syllables of its reading
    objections: tuple[str, ...] = ()  # the sources whose count differs or whose answer carries a mark


def _settings() -> tuple[str | None, int, int, int]:
    r = rules("curse_rule")
    return r.get("listening_model"), int(r.get("listening_answers", 3)), int(r.get("min_soft_lines", 2)), int(r.get("drafts", 3))


def judge(line: str, ev: Evidence, *, seat: str | None = None, answers: int = 3, soft_lines: int = 2, drafts: int = 3) -> Verdict:
    """The one predicate: what the rule makes of this host line.  Pure: the line, its evidence, the settings."""
    hits = find(line)
    if not hits:
        return Verdict(None)
    hit = hits[0]
    if any(find(text) for text in ev.read_aloud):
        return Verdict(None, hit.word, "念的弹幕/SC原文里有这个词")
    if len(hits) > 1 or not whole(line, hit):
        return Verdict("hold", hit.word, "重脏话在更长的一句里，没有办法在整句上数音节，挂起等人听")
    want = syllable_count.count(hit.word)
    counts = {s: syllable_count.count(t) for s, t in {**ev.readings, **{f"dedicated#{i + 1}": t for i, t in enumerate(ev.dedicated)}}.items()}
    marks = tuple(s for s, t in {**ev.readings, **{f"dedicated#{i + 1}": t for i, t in enumerate(ev.dedicated)}}.items()
                  if s.startswith(("audio:", "dedicated")) and syllable_count.unsure(t))
    objections = tuple(dict.fromkeys([s for s, n in counts.items() if n != want] + list(marks)))
    drafts_agree = len(ev.drafts) >= drafts and all(any(h.word == hit.word for h in find(d)) for d in ev.drafts)
    heard = len(ev.dedicated) >= answers and seat is not None
    if drafts_agree and not objections and heard:
        return Verdict("write", hit.word, "三遍写稿一致，各来源音节数都对得上，专门听音三遍都对得上", counts=counts)
    reasons = []
    if not drafts_agree:
        reasons.append("三遍写稿没有都写这个词")
    if objections:
        reasons.append("有来源提出异议：" + "、".join(f"{s}（{counts[s]} 个音节）" if s in counts and counts[s] != want else f"{s}（带问号）"
                                                  for s in objections))
    if seat is None:
        reasons.append("专门听音还没有指定模型")
    elif not heard:
        reasons.append("专门听音没有三遍回答")
    for form in _softened().get(hit.word, ()):
        if ev.soft.get(form, 0) >= soft_lines and any(n == syllable_count.count(form) for n in counts.values()):
            return Verdict("soften", hit.word, "；".join(reasons) + f"；本片别处有 {ev.soft[form]} 句「{form}」，且有来源听到 "
                           f"{syllable_count.count(form)} 个音节", form=form, counts=counts, objections=objections)
    return Verdict("hold", hit.word, "；".join(reasons) + "；没有可写的软化说法", counts=counts, objections=objections)


# ----- a reading cut to one line -----------------------------------------------------------------------------------------
def _tokens(text: str) -> list[tuple[str, str]]:
    """(the letter, the text that goes with it) for each letter of `text` that is aligned: a letter or digit, or a bare ?
    (a syllable not made out); punctuation and （?） marks ride with the letter before them."""
    out: list[tuple[str, str]] = []
    pending = ""
    i = 0
    while i < len(text):
        mark = syllable_count.FLAG.match(text, i)
        if mark:
            if out:
                out[-1] = (out[-1][0], out[-1][1] + mark.group())
            else:
                pending += mark.group()
            i = mark.end()
            continue
        ch = text[i]
        if ch.isalnum() or ch == "?":
            out.append((ch.lower(), pending + ch))
            pending = ""
        elif out:
            out[-1] = (out[-1][0], out[-1][1] + ch)
        else:
            pending += ch
        i += 1
    return out


def line_of(reading: str, parts: Sequence[str], index: int) -> str:
    """The part of `reading` that sits where parts[index] sits in parts joined: the final words of the sentence the reading
    was made for (`parts`, one per final line it owns) are aligned to it letter by letter, and the stretch under line `index`
    is cut out (a replaced stretch is divided in proportion).  Empty when nothing of the reading is there."""
    start = len("".join(text_overlap.key(p) for p in parts[:index]))
    end = start + len(text_overlap.key(parts[index]))
    whole_final = "".join(text_overlap.key(p) for p in parts)
    tokens = _tokens(reading)
    letters = "".join(t for t, _chunk in tokens)
    ops = SequenceMatcher(None, whole_final, letters, autojunk=False).get_opcodes()

    def at(p: int) -> int:
        for tag, i1, i2, j1, j2 in ops:
            if i1 <= p <= i2:
                if tag == "equal":
                    return j1 + (p - i1)
                if i2 == i1:
                    return j1
                return j1 + round((p - i1) / (i2 - i1) * (j2 - j1))
        return len(letters)

    a, b = at(start), at(end)
    return "".join(chunk for _t, chunk in tokens[a:b])


# ----- the evidence of a clip, read from its saved files ------------------------------------------------------------------
class ClipEvidence:
    """What one clip's saved files say about its sentences: the cue readings of the recognisers and the listening answers, the
    drafts.  Built once, only when a heavy line asks (a clip with none costs nothing)."""

    def __init__(self, clip_dir: Path) -> None:
        from .evidence_attach import attach_asr, own_witness_lines, segments_from_srt_cues
        from .srt_text import parse_srt
        from .step3_evidence import _whole_clip_sources

        from .lane_rules import asr_roles

        self.dir = clip_dir
        self.primary_name, self.secondary_name = asr_roles(clip_dir)
        p1_path, p2_path = clip_dir / f"asr/{self.primary_name}.srt", clip_dir / f"asr/{self.secondary_name}.srt"
        # a clip with no recogniser files has no readings: nothing then objects, and nothing can support a softened form either
        self.bcut = parse_srt(p1_path.read_text(encoding="utf-8")) if p1_path.exists() else []
        jianying = parse_srt(p2_path.read_text(encoding="utf-8")) if p2_path.exists() else []
        self.jy = attach_asr(self.bcut, segments_from_srt_cues(jianying), source=self.secondary_name)
        self.lines: dict[str, list[Any]] = {}
        for name in ("mai", "moss"):
            path = clip_dir / f"witness/{name}.json"
            doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if doc.get("status") == "OK":
                self.lines[f"asr:{name}"] = [{"abs_start_s": seg["start_ms"] / 1000, "end_s": seg.get("end_ms", seg["start_ms"]) / 1000,
                                              "text": seg["text"], **({"speaker": str(seg["speaker"])} if seg.get("speaker") else {})}
                                             for seg in doc.get("segments", [])]
        own_witness_lines(self.bcut, self.lines)
        self.listen: dict[str, list[tuple[float, str]]] = {}      # a listening answer is one line per sentence, each with its time
        path = clip_dir / "listen/readings.json"
        for rec in json.loads(path.read_text(encoding="utf-8")) if path.exists() else []:
            if rec.get("status") != "OK" or not rec.get("audio"):
                continue
            base, tempo = float(rec["audio"][0]), float(rec.get("tempo") or 1.0)
            for ln in rec.get("lines", []):
                text = ln if isinstance(ln, str) else str(ln.get("text", ""))
                rel = float((ln.get("start_s", ln.get("start")) if isinstance(ln, dict) else None) or 0.0)
                if text.strip():
                    self.listen.setdefault(f"audio:{rec.get('slug')}@{rec.get('win')}", []).append((base + rel * tempo, text.strip()))
        self.sources = _whole_clip_sources(self.bcut, self.jy, self.lines)
        self.drafts = self._drafts()

    def _drafts(self) -> dict[str, list[str]]:
        """{doubt id: each completed draft's final text of that sentence}, in the order of the draft files."""
        out: dict[str, list[str]] = {}
        for path in sorted((self.dir / "subs").glob("agent-trace*.json"), key=lambda p: (p.name != "agent-trace.json", p.name)):
            rows = json.loads(path.read_text(encoding="utf-8")).get("final_rows") or []
            for row in rows:
                if isinstance(row, dict) and not row.get("drop") and row.get("id"):
                    out.setdefault(str(row["id"]), []).append(str(row.get("final_text") or ""))
        return out

    def cue_readings(self, cue_id: int) -> dict[str, str]:
        """Each source's reading of the sentence (bcut: its own text), neighbours' words trimmed as step 3's evidence does."""
        from . import overlap_join
        from .step3_evidence import _trimmed_readings

        index = next((i for i, c in enumerate(self.bcut) if int(c["id"]) == cue_id), None)
        if index is None:
            return {}
        cue = self.bcut[index]
        prev = self.bcut[index - 1] if index else None
        nxt = self.bcut[index + 1] if index + 1 < len(self.bcut) else None
        out = {self.primary_name: str(cue["text"])}
        jy_text = self.jy.text(cue_id)
        if jy_text:
            out[self.secondary_name] = overlap_join.trim_reading(jy_text, cue, prev, nxt, self.sources)[0]
        out.update(_trimmed_readings(cue, self.lines, prev, nxt, self.sources))
        return {s: t for s, t in out.items() if t}

    def listened(self, start_s: float, end_s: float) -> dict[str, str]:
        """Each listening answer's line(s) that begin where this final line is said (a listener writes one line per sentence and
        times it), joined; an answer with none there says nothing about this line."""
        out = {}
        for source, rows in self.listen.items():
            here = " ".join(text for t, text in rows if start_s - LISTEN_BEFORE_S <= t <= end_s - LISTEN_BEFORE_END_S)
            if here:
                out[source] = here
        return out

    def dedicated(self, doubt_id: str) -> tuple[str, ...]:
        path = self.dir / DEDICATED
        doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return tuple(str(a) for a in doc.get(doubt_id, ()))


# ----- one clip ------------------------------------------------------------------------------------------------------------
@dataclass
class Item:
    n: int                              # final.srt number
    start_s: float
    before: str
    verdict: Verdict
    doubt: str = ""
    readings: dict[str, str] = field(default_factory=dict)
    drafts: tuple[str, ...] = ()
    dedicated: tuple[str, ...] = ()
    after: str = ""

    def record(self) -> dict[str, Any]:
        return {"n": self.n, "start_s": round(self.start_s, 3), "kind": self.verdict.kind, "word": self.verdict.word,
                "doubt": self.doubt, "before": self.before, "after": self.after, "why": self.verdict.why,
                "readings": {s: {"text": t, "syllables": syllable_count.count(t)} for s, t in self.readings.items()},
                "drafts": list(self.drafts), "dedicated": list(self.dedicated), "objections": list(self.verdict.objections)}


_SAFE_COMPOUNDS = re.compile(
    r"(?:体操|早操|做操|课间操|广播操|健身操|操场|操作|操心|操控|操练|操纵|操盘|操办|操持|操劳|操守|曹操|节操|情操|贞操|同室操戈)"
)


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _edge_word(line: str) -> tuple[str, str]:
    """Return `(word, 'head'|'tail')` when an isolated interjection sits at either end of a multi-clause line."""
    from . import channel

    parts = re.findall(r"[^\W_]+", line)
    if len(parts) < 2:
        return "", ""
    isolated = set(channel.heavy_curse()["isolated"])
    if parts[0] in isolated:
        return parts[0], "head"
    if parts[-1] in isolated:
        return parts[-1], "tail"
    return "", ""


def _single_source(line: str, cue: subtitle_track.TrackCue, ev: ClipEvidence, evidence: Evidence) -> Verdict | None:
    word, side = _edge_word(line)
    if not word:
        return None

    def confirms(text: str) -> bool:
        cleaned = _SAFE_COMPOUNDS.sub("", text)
        key = text_overlap.key(cleaned)
        if not key:
            return False
        if key == word or _edge_word(cleaned)[0] == word:
            return True
        return key.startswith(word) if side == "head" else key.endswith(word)

    if any(map(confirms, (*evidence.read_aloud, *evidence.dedicated))):
        return None
    sources = dict(evidence.readings)
    c_start, c_end = float(cue["start_s"]), float(cue["end_s"])
    for b in ev.bcut:
        if float(b["start_s"]) < c_end and float(b["end_s"]) > c_start:
            for src, txt in ev.cue_readings(int(b["id"])).items():
                if confirms(txt):
                    sources[src] = txt
    heard = {s for s, t in sources.items() if confirms(t)}
    if len(heard) == 1 and heard <= {"bcut", "jianying", "local_xasr"}:
        return Verdict("hold", word, f"合句边缘的「{word}」仅有 {next(iter(heard))} 识别，须复听确认")
    return None


def _heavy_lines(clip_dir: Path, host: str, exempt: Set[int] | None) -> list[tuple[int, subtitle_track.TrackCue]]:
    """The final lines of the host that carry a heavy word (the owner's own, `exempt`, left out; None: all of them are his)."""
    from . import subtitle_track

    if exempt is None:
        return []
    return [(n, c) for n, c in enumerate(subtitle_track.read_track(clip_dir), 1) if n not in exempt
            and c.get("speaker") in (None, "", host)
            and (find(line := subtitle_track.plain_text(str(c["text"]))) or _edge_word(line)[0])]


def plan(clip_dir: Path, *, start_ms: int, host: str, exempt: Set[int] | None = frozenset(),
         evidence: ClipEvidence | None = None) -> list[Item]:
    """What the rule makes of every heavy line of the clip's host (no writes).  `exempt`: the cue numbers that are the owner's own
    (None: all of them: an owner's import that cannot say which sentences he edited)."""
    from . import subtitle_track

    track = subtitle_track.read_track(clip_dir)
    heavy = _heavy_lines(clip_dir, host, exempt)
    if not heavy:
        return []
    ev = evidence or ClipEvidence(clip_dir)
    doubts = json.loads((clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    numbers = subtitle_track.doubt_finals(doubts, track, ev.bcut, start_ms)
    owner = {n: did for did, ns in numbers.items() for n in ns}
    by_id = {str(d["id"]): d for d in doubts}
    seat, answers, soft_lines, drafts = _settings()
    flats = {n: _flat(subtitle_track.plain_text(str(c["text"]))) for n, c in enumerate(track, 1)}
    items = []
    for n, cue in heavy:
        line = subtitle_track.plain_text(str(cue["text"]))
        did = owner.get(n, "")
        row = by_id.get(did, {})
        owned = numbers.get(did, [n])
        parts = [subtitle_track.plain_text(str(track[m - 1]["text"])) for m in owned]
        readings = {}
        if row.get("cue_id") is not None:
            for source, text in ev.cue_readings(int(row["cue_id"])).items():
                piece = line_of(text, parts, owned.index(n))
                if piece:
                    readings[source] = piece
        readings.update(ev.listened(float(cue["start_s"]), float(cue["end_s"])))
        soft = {f: sum(f in flat for m, flat in flats.items() if m != n) for forms in _softened().values() for f in forms}
        evidence_of_line = Evidence(readings, tuple(ev.drafts.get(did, ())), ev.dedicated(did) if did else (),
                                    tuple(str(x) for x in (row.get("danmaku") or ())) + tuple(str(x) for x in ([row["read_aloud"]] if row.get("read_aloud") else ())),
                                    soft)
        verdict = judge(line, evidence_of_line, seat=seat, answers=answers, soft_lines=soft_lines, drafts=drafts)
        if verdict.kind is None:
            verdict = _single_source(line, cue, ev, evidence_of_line) or verdict
        if verdict.kind is None:
            continue
        item = Item(n, float(cue["start_s"]), line, verdict, did, readings, evidence_of_line.drafts, evidence_of_line.dedicated)
        if verdict.kind == "soften":
            hit = find(line)[0]
            item.after = line[:hit.start] + verdict.form + line[hit.end:]
        items.append(item)
    return items


# ----- applying ------------------------------------------------------------------------------------------------------------
def _unmark(row: dict[str, Any]) -> None:
    """Take back what an earlier run of the rule put on a doubt row (so a line that now passes is no longer held)."""
    mine = row.pop("curse_rule", None)
    if not mine:
        return
    row["vote_conflicts"] = [c for c in row.get("vote_conflicts") or [] if not c.get("curse_rule")]
    row["candidates"] = [c for c in row.get("candidates") or [] if c.get("source") != "curse_rule"]
    row["reasons"] = [r for r in row.get("reasons") or [] if r != mine.get("reason")]
    for key in ("vote_conflicts", "candidates", "reasons"):
        if not row[key]:
            row.pop(key)
    if not row.get("vote_conflicts"):
        row.pop("vote_pending", None)


def _mark(row: dict[str, Any], item: Item) -> None:
    alternative = (item.verdict.form or next(iter(_softened().get(item.verdict.word, ())), "")) or SOFT
    reason = f"重脏话「{item.verdict.word}」：{item.verdict.why}"
    candidates = [item.before, alternative]
    row["vote_conflicts"] = [*(row.get("vote_conflicts") or []),
                             {"candidates": candidates, "phonetic": "near", "reason": reason, "curse_rule": True}]
    row["vote_pending"] = True
    row["candidates"] = [*(row.get("candidates") or []),
                         *({"text": t, "source": "curse_rule", "sources": ["curse_rule"]} for t in candidates)]
    row["reasons"] = [*(row.get("reasons") or []), reason]
    row["curse_rule"] = {"reason": reason}


def settle(clip_dir: Path, *, start_ms: int, host: str, exempt: Set[int] | None = frozenset(), rewrite: bool = True) -> list[Item]:
    """Apply the rule to the clip: soften the lines it softens (`rewrite`), hold the lines it holds, release what no longer needs
    holding, write the record.  Returns every item that is a case.  Idempotent."""
    from . import subtitle_track

    if not rules("curse_rule").get("enabled", True):
        return []
    path = clip_dir / "subs/doubts.json"
    if not path.is_file() and not _heavy_lines(clip_dir, host, exempt):
        return []                                  # nothing for the rule to do and no table to keep
    doubts = json.loads(path.read_text(encoding="utf-8"))    # a heavy line with no doubt table is an error, not a pass
    before = json.dumps(doubts, ensure_ascii=False, sort_keys=True)
    for row in doubts:
        _unmark(row)
    items = plan(clip_dir, start_ms=start_ms, host=host, exempt=exempt)
    by_id = {str(d["id"]): d for d in doubts}
    track = subtitle_track.read_track(clip_dir)
    kept = [e for e in _read_record(clip_dir) if e["kind"] == "soften" and any(
        e["after"] and e["after"] in subtitle_track.plain_text(str(c["text"])) and abs(float(c["start_s"]) - e["start_s"]) < 0.01 for c in track)]
    changed = False
    for item in items:
        if item.verdict.kind == "soften" and rewrite:
            cue = track[item.n - 1]
            cue["text"] = re.sub("|".join(re.escape(c) for c in (item.verdict.word,)), item.verdict.form, str(cue["text"]), count=1)
            changed = True
            row = by_id.get(item.doubt)
            if row is not None:
                row["final_text"] = str(row.get("final_text") or "").replace(item.verdict.word, item.verdict.form, 1)
        elif item.verdict.kind in ("hold", "soften"):
            row = by_id.get(item.doubt)
            if row is None:
                cue = track[item.n - 1]
                row = {"id": f"cr{item.n:03d}", "cue_id": None, "start_s": cue["start_s"], "end_s": cue["end_s"],
                       "current": item.before, "state": "KEEP", "final_text": item.before, "source": "CURSE_RULE"}
                doubts.append(row)
                by_id[row["id"]] = row
                item.doubt = row["id"]
            _mark(row, item)
    if changed:
        has_speakers = (clip_dir / "speaker/speaker.srt").exists() and all(c.get("speaker") for c in track)
        subtitle_track.write_track(clip_dir, track, speakers=has_speakers)
    if json.dumps(doubts, ensure_ascii=False, sort_keys=True) != before:
        path.write_text(json.dumps(doubts, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_record(clip_dir, items, kept)
    refresh_anomaly(clip_dir)
    return items


def settle_ctx(ctx: Any, *, rewrite: bool) -> list[Item]:
    """`settle` for a running clip: the clip's host label and start, and the owner's own lines (an import he decided sentence by
    sentence) left alone."""
    from . import subtitle_track

    from .review_owner import _owner_numbers
    from .speaker_v8 import HOST
    from .step_import import owner_decided

    exempt: Set[int] | None = _owner_numbers(ctx, subtitle_track.read_track(ctx.clip_dir)) if owner_decided(ctx) else frozenset()
    return settle(ctx.clip_dir, start_ms=int(ctx.state.data["clip"]["start_ms"]), host=HOST, exempt=exempt, rewrite=rewrite)


def process_lines(items: Sequence[Item]) -> list[str]:
    """What the rule did, for the step's process record."""
    return [f"重脏话规则：第 {i.n} 句「{i.before}」" + {"soften": f"改为「{i.after}」", "hold": "挂起等人听，成片不封存",
            "write": "放行（列入异常页，需要人听）"}[str(i.verdict.kind)] + f"：{i.verdict.why}" for i in items]


MARK = "### 重脏话"


def refresh_anomaly(clip_dir: Path) -> None:
    """The package's anomaly page carries the record's section (and only one of it), whoever wrote the page last."""
    page = clip_dir / "pkg/ANOMALY.md"
    if not page.is_file():
        return
    body = page.read_text(encoding="utf-8")
    if MARK in body:
        head, _, rest = body.partition("\n" + MARK)
        after = rest.split("\n### ", 1)
        body = head.rstrip("\n") + ("\n\n### " + after[1] if len(after) > 1 else "") + "\n"
    section = anomaly_text(clip_dir)
    page.write_text(body.rstrip("\n") + ("\n" + section + "\n" if section else "\n"), encoding="utf-8")


def _read_record(clip_dir: Path) -> list[dict[str, Any]]:
    path = clip_dir / RECORD
    return json.loads(path.read_text(encoding="utf-8")).get("lines", []) if path.exists() else []


def _write_record(clip_dir: Path, items: Sequence[Item], kept: Sequence[dict[str, Any]]) -> None:
    path = clip_dir / RECORD
    lines = [e for e in kept if not any(abs(i.start_s - e["start_s"]) < 0.01 for i in items)]
    lines += [dict(i.record(), after=i.after) for i in items]
    if not lines:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": SCHEMA, "lines": sorted(lines, key=lambda e: e["start_s"])}, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def anomaly_text(clip_dir: Path) -> str:
    """The record as lines for the package's anomaly page ('' when the rule did nothing).  Never blocks anything."""
    lines = _read_record(clip_dir)
    if not lines:
        return ""
    out = ["\n### 重脏话（主播本人的话；需要人听，不拦发布）"]
    for e in lines:
        said = "；".join(f"{s}「{r['text']}」{r['syllables']}" for s, r in e["readings"].items())
        if e["kind"] == "write":
            out.append(f"- 第 {e['n']} 句「{e['before']}」按规则放行（{e['why']}）。各家读法：{said}")
        elif e["kind"] == "soften":
            out.append(f"- 第 {e['n']} 句改前「{e['before']}」改后「{e['after']}」（{e['why']}）。各家读法：{said}")
        else:
            out.append(f"- 第 {e['n']} 句「{e['before']}」挂起，成片不封存，等人听（{e['why']}）。各家读法：{said}")
    return "\n".join(out)
