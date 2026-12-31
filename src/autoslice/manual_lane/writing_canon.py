"""One word, one written form: the proper-noun table's `canonical` writing (维护者 / 11-09).

The channel's proper_nouns.json (channel.name_table) gives each word a `canonical` writing, the other writings of the SAME word in
`variants`, and a `condition` (when a text is that word).  `aliases` are other names of the same object and are never
a writing.  `variants` may still hold such a second name, so a hit is rewritten only when it is the same word:

- `find` (deterministic, no model): the non-canonical `variants` written in a text, the longest first and without
  overlap; a place that is itself part of a canonical writing is not a hit;
- characters confirmed as read aloud are kept as the source wrote them; their sentence-specific verdict is not reused
  for other sentences, titles or cover text;
- before any of that, step 3 applies the lane's deterministic surface canon (normalize.canon_text: the channel
  profile's fixed spellings, no model) to the decided subtitles of EVERY adjudication path, so a fixed spelling does
  not depend on which path wrote the subtitles or on a model verdict (维护者);
- a hit that differs from the canonical writing only in letter case is rewritten without asking;
- every other hit is put to the model once per call (purpose `writing-canon`, prompts/writing_canon.md): is this the
  word, written another way (rewrite), or another name / another word (keep);
- a name that stands in pieces (awa、awa for awawa) is written once before any of that, on every path that decides
  subtitles (name_unsplit: step 3 here, step 4's labelled track, the review's write; step 8 refuses what is left);
- every verdict is recorded in subs/writing_canon.json.  Step 3 writes the subtitle verdicts, step 6 adds the title's
  and the cover text's (a writing the subtitles already decided keeps that verdict), step 8 refuses a package whose
  final subtitles, speaker subtitles, title or cover text still hold a hit that has no `kept` verdict
  (WRITING_NOT_CANONICAL).  A failed call stops the step (WRITING_CANON_FAILED).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Sequence, Set
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from src.autoslice.subtitle_display_limits import display_width

from . import channel, cue_renumber, name_match, name_unsplit, normalize
from .runner import Ctx, StepOutcome
from .srt_text import _json_from_text
from .step_io import _ask_cpa, _cpa_ok, _fail, _log, _render, linked_session

if TYPE_CHECKING:
    from .stage_package import ReviewApplied
    from .state import CpaEvent
    from .subtitle_track import TrackCue

PURPOSE = "writing-canon"
FILE = "subs/writing_canon.json"
SCHEMA = "writing-canon.v1"
CONTEXT = 2                       # sentences shown before and after the one holding the hit
SUBTITLE, TITLE, COVER = "subtitle", "title", "cover"
KNOWN_WHERE = (SUBTITLE,)    # verdicts a title or cover text takes over instead of asking again


class _RawRow(TypedDict, total=False):
    name: str
    canonical: str
    variants: list[str]
    condition: str


_PromptRow = TypedDict("_PromptRow", {"id": int, "位置": str, "前两句": list[str], "这一句": str, "后两句": list[str],
                                      "写法": str, "规范写法": str, "条件": str})


class _Answer(TypedDict, total=False):
    id: object
    same_word: object
    why: object


class Conclusion(TypedDict):
    """The verdict on one hit, as stored in subs/writing_canon.json."""
    where: str            # subtitle | title | cover
    cue: int | None       # final.srt number (subtitle), cover line number (cover); None for a title
    row: str              # the table row
    written: str          # the writing found
    canonical: str
    verdict: str          # rewritten | kept
    basis: str            # mechanical (the surface canon) | case_only | model | owner
    why: str
    sentence: str         # the text as it stands after this step (the check matches kept verdicts on it)
    reused: NotRequired[bool]            # taken over from an earlier verdict on the same writing
    inherited: NotRequired[bool]         # taken over from the clip this one was cut from


@dataclass(frozen=True)
class Hit:
    row: str
    written: str
    canonical: str
    start: int
    end: int

    @property
    def case_only(self) -> bool:
        return self.written.lower() == self.canonical.lower()


@dataclass(frozen=True)
class Unit:
    """One text to settle: a subtitle sentence, the title, or a cover line."""
    where: str
    number: int | None
    text: str


@dataclass(frozen=True)
class _Row:
    name: str
    canonical: str
    variants: tuple[str, ...]
    condition: str


class WritingCanonFailed(Exception):
    """The model could not be had, or never answered in the contract.  `cpa` holds the records of the calls."""

    def __init__(self, detail: str, cpa: Sequence[CpaEvent] = ()) -> None:
        super().__init__(detail)
        self.detail = detail
        self.cpa = list(cpa)


@dataclass
class Resolved:
    texts: list[str]
    conclusions: list[Conclusion]
    cpa: list[CpaEvent] = field(default_factory=list)


# ----- the table and the deterministic scan ---------------------------------------------------------------------
def _load_table_from_path(path: Any) -> tuple[_Row, ...]:
    rows = cast("list[_RawRow]", json.loads(path.read_text(encoding="utf-8")))
    return tuple(_Row(r["name"], r["canonical"], tuple(r.get("variants") or ()), r.get("condition") or "")
                 for r in rows)


def _table_uncached() -> tuple[_Row, ...]:
    return _load_table_from_path(name_match.PROPER_NOUNS)


@lru_cache(maxsize=8)
def _table_cached(path_str: str, _mtime_ns: int, _size: int) -> tuple[_Row, ...]:
    return _load_table_from_path(Path(path_str))


class _WritingTableLookup:
    __name__ = "_table"
    __qualname__ = "_table"
    __wrapped__ = staticmethod(_table_uncached)

    def __call__(self) -> tuple[_Row, ...]:
        path = name_match.PROPER_NOUNS
        if not isinstance(path, Path):
            return _load_table_from_path(path)
        return _table_cached(*channel.file_cache_key(path))

    def cache_clear(self) -> None:
        _table_cached.cache_clear()
        _canonicals_cached.cache_clear()

    def cache_info(self) -> Any:
        return _table_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return channel.lru_cache_parameters(_table_cached)


_table = _WritingTableLookup()
_ORIG_TABLE = _table


def _canonicals_uncached() -> tuple[str, ...]:
    return tuple(sorted({r.canonical for r in _table() if r.canonical}, key=len, reverse=True))


@lru_cache(maxsize=8)
def _canonicals_cached(path_str: str, _mtime_ns: int, _size: int) -> tuple[str, ...]:
    return tuple(sorted({r.canonical for r in _table_cached(path_str, _mtime_ns, _size) if r.canonical}, key=len, reverse=True))


class _CanonicalsLookup:
    __name__ = "_canonicals"
    __qualname__ = "_canonicals"
    __wrapped__ = staticmethod(_canonicals_uncached)

    def __call__(self) -> tuple[str, ...]:
        if _table is not _ORIG_TABLE:
            return _canonicals_uncached()
        path = name_match.PROPER_NOUNS
        if not isinstance(path, Path):
            return _canonicals_uncached()
        return _canonicals_cached(*channel.file_cache_key(path))

    def cache_clear(self) -> None:
        _canonicals_cached.cache_clear()

    def cache_info(self) -> Any:
        return _canonicals_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return channel.lru_cache_parameters(_canonicals_cached)


_canonicals = _CanonicalsLookup()


def condition_of(row: str) -> str:
    return next((r.condition for r in _table() if r.name == row), "")


def _word_char(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


def _inside_canonical(text: str, written: str, start: int) -> bool:
    """The place is part of a longer canonical writing that holds this writing at this very offset."""
    for canonical in _canonicals():
        if len(canonical) <= len(written) or written not in canonical:
            continue
        offset = canonical.find(written)
        while offset != -1:
            if start >= offset and text[start - offset:start - offset + len(canonical)] == canonical:
                return True
            offset = canonical.find(written, offset + 1)
    return False


def find(text: str) -> list[Hit]:
    """The non-canonical writings of the table's rows in `text`, in text order.  Longer writings win and hits never
    overlap; an ASCII writing is matched as a whole word; a place inside a canonical writing is no hit; `aliases` and
    `rejected_variants` are not scanned."""
    found: list[Hit] = []
    for row in _table():
        for written in dict.fromkeys(v for v in row.variants if v and v != row.canonical):
            for match in re.finditer(re.escape(written), text):
                start, end = match.span()
                if _word_char(written[0]) and start and _word_char(text[start - 1]):
                    continue
                if _word_char(written[-1]) and end < len(text) and _word_char(text[end]):
                    continue
                if not _inside_canonical(text, written, start):
                    found.append(Hit(row.name, written, row.canonical, start, end))
    taken: list[Hit] = []
    for hit in sorted(found, key=lambda h: (-(h.end - h.start), h.start)):
        if all(hit.end <= t.start or hit.start >= t.end for t in taken):
            taken.append(hit)
    return sorted(taken, key=lambda h: h.start)


def canonical_form(text: str) -> str:
    """`text` with every hit written canonically, no judgement: the key two texts are compared on."""
    for hit in reversed(find(text)):
        text = text[:hit.start] + hit.canonical + text[hit.end:]
    return text


def _flat(text: str) -> str:
    return " ".join(text.split())


_BREAK = re.compile(r"[ \t]*\n[ \t]*")


def join_lines(text: str) -> str:
    """A sentence on one line: a line break between two ASCII letters/digits becomes one space, any other break is
    removed (no space is put between Chinese characters).  Writings are found on this text, not on the display lines."""
    return _BREAK.sub(lambda m: " " if _word_char(text[m.start() - 1:m.start()]) and _word_char(text[m.end():m.end() + 1])
                      else "", text)


# ----- the model's verdicts -------------------------------------------------------------------------------------
class _Pending(TypedDict):
    unit: int
    hit: Hit


def _accepts(ids: set[int]) -> Callable[[object], str]:
    def check(value: object) -> str:
        if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
            return "WRITING_CANON_ANSWER_INVALID: not a list of objects"
        rows = cast("list[_Answer]", value)
        got = [r.get("id") for r in rows]
        if len(set(map(str, got))) != len(got) or {g for g in got if isinstance(g, int)} != ids:
            return "WRITING_CANON_ANSWER_INVALID: ids do not match the asked ones"
        if not all(isinstance(r.get("same_word"), bool) for r in rows):
            return "WRITING_CANON_ANSWER_INVALID: same_word is not true/false"
        return ""
    return check


def _prompt_rows(units: Sequence[Unit], pending: Sequence[_Pending]) -> str:
    out: list[_PromptRow] = []
    for number, item in enumerate(pending, 1):
        unit = units[item["unit"]]
        group = [u for u in units if u.where == unit.where]
        at = group.index(unit)
        out.append({"id": number, "位置": {SUBTITLE: "字幕句", TITLE: "标题", COVER: "封面字"}[unit.where]
                    + (f" {unit.number}" if unit.number is not None else ""),
                    "前两句": [_flat(u.text) for u in group[max(0, at - CONTEXT):at]],
                    "这一句": _flat(unit.text),
                    "后两句": [_flat(u.text) for u in group[at + 1:at + 1 + CONTEXT]],
                    "写法": item["hit"].written, "规范写法": item["hit"].canonical,
                    "条件": condition_of(item["hit"].row)})
    return json.dumps(out, ensure_ascii=False, indent=1)


def _ask(ctx: Ctx, call_id: str, units: Sequence[Unit], pending: Sequence[_Pending]
         ) -> tuple[dict[int, tuple[bool, str]], CpaEvent]:
    record = _ask_cpa(ctx, call_id, _render("writing_canon.md", rows=_prompt_rows(units, pending)), purpose=PURPOSE,
                      accepts=_accepts(set(range(1, len(pending) + 1))))
    if not _cpa_ok(record):
        raise WritingCanonFailed(record.get("stderr_tail", "") or "no answer", [_log(record)])
    try:
        rows = cast("list[_Answer]", _json_from_text(record["response_text"]))
        verdicts = {cast(int, r["id"]): (cast(bool, r["same_word"]), str(r.get("why") or "").strip()) for r in rows}
        if set(verdicts) != set(range(1, len(pending) + 1)):
            raise ValueError("ids")
    except (ValueError, TypeError, KeyError):
        Path(str(record.get("cache_path", ""))).unlink(missing_ok=True)
        raise WritingCanonFailed(f"the answer cannot be read: {record.get('file')}", [_log(record)]) from None
    return verdicts, _log(record)


def resolve(ctx: Ctx, units: Sequence[Unit], *, call_id: str, known: Sequence[Conclusion] = (),
            reviewed_hits: frozenset[tuple[int, int]] = frozenset(),
            read_aloud_hits: frozenset[tuple[int, int]] = frozenset(),
            owner_words: frozenset[str] = frozenset()) -> Resolved:
    """Every hit of every unit settled: case-only hits and hits whose writing `known` already decided (one verdict for
    the writing, no disagreement) without a call, the rest in one call. Reviewed or confirmed read-aloud hits retain
    their sentence-specific choice. Raises WritingCanonFailed when the call fails or its answer never fits."""
    taken: dict[tuple[str, str], set[str]] = {}
    reusable = [c for c in known if c["basis"] not in {"review", "read_aloud_copy", "owner"}]
    for c in reusable:
        taken.setdefault((c["row"], c["written"]), set()).add(c["verdict"])
    prior = {(c["row"], c["written"]): c for c in reusable}
    hits = [find(u.text) for u in units]
    pending = [_Pending(unit=i, hit=h) for i, found in enumerate(hits) for h in found
               if units[i].where not in owner_words and (i, h.start) not in reviewed_hits | read_aloud_hits and not h.case_only
               and len(taken.get((h.row, h.written), ())) != 1]
    answers: dict[int, tuple[bool, str]] = {}
    cpa: list[CpaEvent] = []
    if pending:
        answers, event = _ask(ctx, call_id, units, pending)
        cpa.append(event)
    asked = {(p["unit"], p["hit"].start): n for n, p in enumerate(pending, 1)}
    texts: list[str] = []
    drafts: list[tuple[int, Hit, str, str, str, bool]] = []
    for i, unit in enumerate(units):
        text = unit.text
        for hit in reversed(hits[i]):
            if unit.where in owner_words:
                verdict, basis, why, reused = "kept", "owner", "频道主定稿，逐字保留", False
            elif (i, hit.start) in read_aloud_hits:
                verdict, basis, why, reused = "kept", "read_aloud_copy", "念读按原记录照抄", False
            elif hit.case_only:
                verdict, basis, why, reused = "rewritten", "case_only", "只差大小写", False
            elif (i, hit.start) in reviewed_hits:
                verdict, basis, why, reused = "kept", "review", "复审已按文字证据选定此写法", False
            elif (i, hit.start) in asked:
                same, why = answers[asked[(i, hit.start)]]
                verdict, basis, reused = ("rewritten" if same else "kept"), "model", False
            else:
                old = prior[(hit.row, hit.written)]
                verdict, basis, why, reused = old["verdict"], old["basis"], old["why"], True
            drafts.append((i, hit, verdict, basis, why, reused))
            if verdict == "rewritten":
                text = text[:hit.start] + hit.canonical + text[hit.end:]
        texts.append(text)
    conclusions: list[Conclusion] = []
    for i, hit, verdict, basis, why, reused in sorted(drafts, key=lambda d: (d[0], d[1].start)):
        unit = units[i]
        row: Conclusion = {"where": unit.where, "cue": unit.number, "row": hit.row, "written": hit.written,
                           "canonical": hit.canonical, "verdict": verdict, "basis": basis, "why": why,
                           "sentence": _flat(texts[i])}
        if reused:
            row["reused"] = True
        conclusions.append(row)
    return Resolved(texts, conclusions, cpa)


# ----- the record file ------------------------------------------------------------------------------------------
def load(clip_dir: Path) -> list[Conclusion]:
    path = clip_dir / FILE
    if not path.is_file():
        return []
    return cast("list[Conclusion]", json.loads(path.read_text(encoding="utf-8"))["conclusions"])


def save(clip_dir: Path, conclusions: Sequence[Conclusion]) -> Path:
    path = clip_dir / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": SCHEMA, "conclusions": list(conclusions)}, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


def _replace(clip_dir: Path, wheres: set[str], new: Sequence[Conclusion]) -> None:
    save(clip_dir, [*(c for c in load(clip_dir) if c["where"] not in wheres), *new])


def process_line(conclusions: Sequence[Conclusion], *, note: str = "") -> str:
    """PROCESS: `规范写法：改 N 处（原写法→规范形 及句号），保留 M 处`."""
    label = {SUBTITLE: "句", COVER: "封面第", TITLE: "标题"}
    changed: dict[str, list[str]] = {}
    for c in conclusions:
        if c["verdict"] == "rewritten":
            where = label[c["where"]] + (str(c["cue"]) if c["cue"] is not None else "")
            changed.setdefault(f"{c['written']}→{c['canonical']}", []).append(where)
    n_changed = sum(len(v) for v in changed.values())
    kept = sum(1 for c in conclusions if c["verdict"] == "kept")
    listed = "；".join(f"{pair}（{'、'.join(where)}）" for pair, where in changed.items())
    return f"规范写法{note}：改 {n_changed} 处" + (f"（{listed}）" if listed else "") + f"，保留 {kept} 处"


# ----- a name in pieces -----------------------------------------------------------------------------------------
def _unsplit(clip_dir: Path, cues: Sequence[TrackCue], *, one_speaker: bool) -> name_unsplit.Result:
    """name_unsplit on the cues of a clip: `one_speaker`: the session has one speaker, so every neighbour is the same one;
    else two neighbours are one speaker when both carry the same label.  What a viewer wrote and she read out stays."""
    def same(a: TrackCue, b: TrackCue) -> bool:
        return one_speaker or (bool(a.get("speaker")) and a.get("speaker") == b.get("speaker"))

    return name_unsplit.unsplit(cues, flat=lambda c: join_lines(str(c["text"])), same=same,
                                protected=_copied_positions(clip_dir, cues), min_s=normalize.release_min_cue_s(),
                                gap_max=normalize.release_contiguous_gap_s())


def unsplit_track(clip_dir: Path, cues: Sequence[TrackCue], *, one_speaker: bool) -> name_unsplit.Result:
    """The cues with every name that stands in pieces written once, a changed sentence laid out again within the limits
    of the lane.  Raises WritingCanonFailed for a sentence that has no layout then."""
    done = _unsplit(clip_dir, cues, one_speaker=one_speaker)
    if not done.merges:
        return done
    shaped: list[TrackCue] = []
    touched: list[bool] = []
    starts: list[int] = []
    for cue, changed in zip(done.cues, done.touched, strict=True):
        starts.append(len(shaped))
        try:
            pieces = [cast("TrackCue", dict(cue, **piece)) for piece in normalize.shape_decided_cues([cue])] if changed else [cue]
        except normalize.UnshapeableText as exc:
            raise WritingCanonFailed(f"名字合回一个写法后排不进字幕的限制：{exc}") from exc
        shaped.extend(pieces)
        touched.extend([changed] * len(pieces))
    for merge in done.merges:
        merge.cue = starts[merge.cue - 1] + 1
    return name_unsplit.Result(shaped, touched, done.merges)


def release_shape(clip_dir: Path, cues: Sequence[TrackCue], *, one_speaker: bool
                  ) -> tuple[list[TrackCue], list[normalize.LoneChar]]:
    """normalize.release_shape after the names that stand in pieces are written once: the review's one call."""
    return normalize.release_shape(unsplit_track(clip_dir, cues, one_speaker=one_speaker).cues, one_speaker=one_speaker, clip_dir=clip_dir)


def labelled_shape(clip_dir: Path, cues: Sequence[TrackCue]) -> tuple[list[TrackCue], list[normalize.LoneChar]]:
    """Step 4's cues, which now carry their speakers: names written once across the sentences of one speaker, no overlap,
    no isolated character (normalize.join_lone_chars)."""
    return normalize.join_lone_chars(normalize._sequence(unsplit_track(clip_dir, cues, one_speaker=False).cues), clip_dir=clip_dir)


# ----- step 3 ---------------------------------------------------------------------------------------------------
def _inherited(ctx: Ctx, cues: Sequence[str]) -> list[Conclusion]:
    """The verdicts of the clip this one was cut from (import/writing_canon.json), for the sentences this clip still
    holds word for word, numbered by this clip's own sentences."""
    path = ctx.clip_dir / "import" / "writing_canon.json"
    if not path.is_file():
        return []
    where: dict[str, list[int]] = {}
    for number, text in enumerate(cues, 1):
        where.setdefault(_flat(text), []).append(number)
    out: list[Conclusion] = []
    for c in cast("list[Conclusion]", json.loads(path.read_text(encoding="utf-8"))["conclusions"]):
        free = where.get(c["sentence"]) if c["where"] == SUBTITLE else None
        if free:
            out.append(cast(Conclusion, dict(c, cue=free.pop(0), inherited=True)))
    return out


def _wrap(text: str, number: int) -> list[str]:
    """A rewritten sentence on display lines again, within the lane's own limits (normalize.wrap_lines)."""
    audit = normalize._audit()
    max_lines, max_chars = audit.DEFAULT_MAX_VISUAL_LINES, audit.DEFAULT_MAX_VISUAL_LINE_CHARS
    lines = normalize.wrap_lines(text, max_lines, max_chars)
    if len(lines) > max_lines or any(display_width(line) > max_chars for line in lines):
        raise WritingCanonFailed(f"句{number} 改成规范写法后放不进 {max_lines} 行 × {max_chars} 字：{text}")
    return lines


def _protect_reading_span(joined: str, rec_text: str, heard_n: Sequence[str], dest: set[int]) -> None:
    from . import read_aloud_copy as rac
    span = rac.reading(joined, rec_text, heard_n)
    if span is None:
        return
    a_str, a_pos = rac._content(joined)
    b_str, _ = rac._content(rec_text)
    c0, c1 = span
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a_str[c0:c1].lower(), b_str.lower(), autojunk=False).get_opcodes():
        if tag == "equal" and a_str[c0 + i1:c0 + i2] == b_str[j1:j2]:
            for k in range(c0 + i1, c0 + i2):
                dest.add(a_pos[k])


def _copied_positions(clip_dir: Path, cues: Sequence[TrackCue], *, live_cues: frozenset[int] = frozenset()) -> dict[int, set[int]]:
    """Map confirmed read-aloud character offsets onto the current joined subtitle text."""
    from . import read_aloud_copy as rac

    path = clip_dir / "subs/read_aloud_copy.json"
    recs_path = clip_dir / "subs/read_aloud_records.json"
    chat_path = clip_dir / "danmaku/lines.json"
    if not chat_path.is_file():
        return {}
    chat = json.loads(chat_path.read_text(encoding="utf-8"))
    found: dict[int, set[int]] = {}
    heard = rac.heard_over(clip_dir, cues)
    if recs_path.is_file():
        for rrow in json.loads(recs_path.read_text(encoding="utf-8")):
            n = int(rrow["cue"])
            if not 1 <= n <= len(cues) or n in live_cues:
                continue
            if not any(event.get("text") == rrow["record"] and
                       abs(float(event["t_s"]) - float(cues[n - 1]["start_s"]) - float(rrow["dt_s"])) <= 0.051
                       for event in chat):
                continue
            _protect_reading_span(join_lines(str(cues[n - 1]["text"])), str(rrow["record"]),
                                  heard[n - 1] if n <= len(heard) else (), found.setdefault(n, set()))
    if not path.is_file() or live_cues:
        for n, rec in rac.read_records(cues, chat, heard).items():
            if path.is_file() and n not in live_cues:
                continue
            _protect_reading_span(join_lines(str(cues[n - 1]["text"])), str(rec.get("text") or ""),
                                  heard[n - 1] if n <= len(heard) else (), found.setdefault(n, set()))
    if not path.is_file():
        return found
    for row in json.loads(path.read_text(encoding="utf-8")):
        n, at = row["cue"], row["at"]
        if not 1 <= n <= len(cues):
            continue  # a later step removed the cue
        raw = str(cues[n - 1]["text"])
        if not 0 <= at < len(raw) or raw[at] != row["record_has"]:
            continue  # the cue changed after the copy was recorded
        if not any(event.get("text") == row["record"] and
                   abs(float(event["t_s"]) - float(cues[n - 1]["start_s"]) - float(row["dt_s"])) <= 0.051
                   for event in chat):
            continue  # cue number or time changed; the old copy cannot identify this cue
        joined = join_lines(raw)
        positions = [i for i, char in enumerate(joined) if not char.isspace()]
        rank = sum(not char.isspace() for char in raw[:at])
        if rank < len(positions) and joined[positions[rank]] == row["record_has"]:
            found.setdefault(n, set()).add(positions[rank])
    return found


def _normalize_copied(text: str, positions: set[int]) -> tuple[str, list[normalize.CanonHit], list[tuple[int, int]]]:
    """Keep confirmed copied characters and their table hits while normalizing surrounding text."""
    if not positions:
        normalized, hits = normalize.canon_text(text)
        return normalized, hits, []
    spans = [(p, p + 1) for p in positions]
    spans += [(h.start, h.end) for h in find(text) if any(h.start <= p < h.end for p in positions)]
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    result, hits, protected, at = "", [], [], 0
    for start, end in merged:
        before, changes = normalize.canon_text(text[at:start])
        result += before
        hits.extend(changes)
        protected.append((len(result), len(result) + end - start))
        result += text[start:end]
        at = end
    tail, changes = normalize.canon_text(text[at:])
    return result + tail, [*hits, *changes], protected


def settle_step3(ctx: Ctx, outcome: StepOutcome, *, verbatim: bool) -> StepOutcome:
    """Step 3's decided subtitles (subs/final.srt) written canonically.  Only the words change: the sentences, their
    times and speakers stay.  A `verbatim` push (a clip cut out of a finished one) is already canonical and is not
    asked again: it takes over the verdicts of the clip it was cut from."""
    from . import subtitle_track as st

    if not outcome.ok:
        return outcome
    path = ctx.clip_dir / "subs/final.srt"
    cues = st.parse_blocks(path.read_text(encoding="utf-8"))
    try:         # first of all, whatever path decided the subtitles (a verbatim push too: nothing here is asked)
        pieced = unsplit_track(ctx.clip_dir, cues, one_speaker=not linked_session(ctx.session))
    except WritingCanonFailed as exc:
        return failed(exc, outcome.cpa, outcome.process)
    if pieced.merges:
        path.write_text(st.format_blocks(pieced.cues, labels=True), encoding="utf-8")
        cue_renumber.follow(ctx.clip_dir, cues, pieced.cues, step3=True)       # a sentence left out: the records after it keep theirs
        cues = pieced.cues
    one_name = [Conclusion(where=SUBTITLE, cue=m.cue, row=m.name, written=m.written, canonical=m.canonical, verdict="rewritten",
                           basis="mechanical", why=f"「{m.reading}」读出来是一个名字，写成一个写法", sentence=_flat(m.sentence))
                for m in pieced.merges]
    joined = [join_lines(str(c["text"])) for c in cues]
    if verbatim:
        done = _inherited(ctx, joined)
        note = "（沿用原片结论）"
    else:
        copied = _copied_positions(ctx.clip_dir, cues)
        fixed_copies = [_normalize_copied(t, copied.get(n, set())) for n, t in enumerate(joined, 1)]
        fixed = [(text, hits) for text, hits, _spans in fixed_copies]
        read_aloud_hits = frozenset((i, h.start) for i, (text, _hits, spans) in enumerate(fixed_copies)
                                    for h in find(text) if any(h.start < b and a < h.end for a, b in spans))
        try:
            res = resolve(ctx, [Unit(SUBTITLE, n, t) for n, (t, _hits) in enumerate(fixed, 1)],
                          call_id=PURPOSE, read_aloud_hits=read_aloud_hits)
        except WritingCanonFailed as exc:
            return failed(exc, outcome.cpa, outcome.process)
        res.conclusions[:0] = [
            Conclusion(where=SUBTITLE, cue=n, row=str(h["canonical"]), written=str(h["surface"]),
                       canonical=str(h["canonical"]), verdict="rewritten", basis="mechanical",
                       why=str(h["authority"]), sentence=_flat(res.texts[n - 1]))
            for n, (_t, hits) in enumerate(fixed, 1) for h in hits]
        changed = [n for n, (was, now) in enumerate(zip(joined, res.texts, strict=True), 1) if was != now]
        try:
            wrapped = {n: _wrap(res.texts[n - 1], n) for n in changed}
        except WritingCanonFailed as exc:
            return failed(exc, [*outcome.cpa, *res.cpa], outcome.process)
        done, note = res.conclusions, ""
        if changed:
            for n, lines in wrapped.items():      # only a rewritten sentence is wrapped again; the others keep their lines
                cues[n - 1]["text"] = "\n".join(lines)
            path.write_text(st.format_blocks(cues, labels=True), encoding="utf-8")
        outcome.cpa.extend(res.cpa)
    done = [*one_name, *done]
    outcome.products["writing_canon"] = str(save(ctx.clip_dir, done))
    outcome.process.append(process_line(done, note=note))
    return outcome


# ----- step 6 ---------------------------------------------------------------------------------------------------
def _settle_units(ctx: Ctx, units: Sequence[Unit], call_id: str, cpa_calls: list[CpaEvent], *,
                  owner_words: frozenset[str] = frozenset()) -> Resolved:
    known = [c for c in load(ctx.clip_dir) if c["where"] in KNOWN_WHERE]
    res = resolve(ctx, units, call_id=call_id, known=known, owner_words=owner_words)
    cpa_calls.extend(res.cpa)
    _replace(ctx.clip_dir, {u.where for u in units}, res.conclusions)
    return res


def settle_title_cover(ctx: Ctx, title: str, cover_lines: Sequence[str], cpa_calls: list[CpaEvent], *,
                       owner_title: bool = False, owner_cover: bool = False) -> tuple[str, list[str], str]:
    """Record owner-decided wording exactly, and canonicalize only the generated parts."""
    fixed = frozenset(key for key, owned in ((TITLE, owner_title), (COVER, owner_cover)) if owned)
    res = _settle_units(ctx, [Unit(TITLE, None, title), *(Unit(COVER, n, t) for n, t in enumerate(cover_lines, 1))],
                        "writing-canon-title", cpa_calls, owner_words=fixed)
    return res.texts[0], res.texts[1:], process_line(res.conclusions, note="（标题与封面字）")


def settle_cover(ctx: Ctx, cover_lines: Sequence[str], cpa_calls: list[CpaEvent], *, call_id: str
                 ) -> tuple[list[str], str]:
    """Cover text that was written again (shortened), written canonically.  Returns (lines, PROCESS line)."""
    res = _settle_units(ctx, [Unit(COVER, n, t) for n, t in enumerate(cover_lines, 1)], call_id, cpa_calls)
    return res.texts, process_line(res.conclusions, note="（封面字）")


def failed(exc: WritingCanonFailed, cpa_calls: Sequence[CpaEvent], process: Sequence[str] = ()) -> StepOutcome:
    return _fail("WRITING_CANON_FAILED", exc.detail, cpa=[*cpa_calls, *exc.cpa], process=process)


# ----- step 8 ---------------------------------------------------------------------------------------------------
def not_canonical(ctx: Ctx) -> str:
    """"" when the final subtitles, the speaker subtitles, the title and the cover text hold no hit that lacks a
    `kept` verdict, or a name that stands in pieces (name_unsplit would still change the subtitles); else the places
    and writings, for WRITING_NOT_CANONICAL."""
    from . import subtitle_track as st

    clip = ctx.clip_dir
    kept = Counter((c["where"], c["sentence"], c["written"]) for c in load(clip) if c["verdict"] == "kept")
    texts: list[tuple[str, str, str]] = []     # (place label, where, text)
    left: list[str] = []
    for name in ("subs/final.srt", "speaker/speaker.srt"):
        cues = st.parse_blocks((clip / name).read_text(encoding="utf-8"))
        texts += [(f"{name} 句{n}", SUBTITLE, join_lines(str(c["text"]))) for n, c in enumerate(cues, 1)]
        left += [f"{name} 句{m.first}：{m.written}（一个名字，应写成 {m.canonical}）"
                 for m in _unsplit(clip, cues, one_speaker=not linked_session(ctx.session)).merges]
    texts.append(("标题", TITLE, (clip / "title/title.txt").read_text(encoding="utf-8").strip()))
    candidates = json.loads((clip / "title/candidates.json").read_text(encoding="utf-8"))
    texts += [(f"封面字第{n}行", COVER, str(t)) for n, t in enumerate(candidates.get("cover_lines") or [], 1)]
    used: Counter[tuple[str, str, str, str]] = Counter()
    for place, where, text in texts:
        for hit in find(text):
            key = (where, _flat(text), hit.written)
            used[(place.split(" ")[0], *key)] += 1
            if used[(place.split(" ")[0], *key)] > kept[key]:
                left.append(f"{place}：{hit.written}（应为 {hit.canonical}）")
    return "；".join(left)[:600]


# ----- step 9 ---------------------------------------------------------------------------------------------------
def settle_edits(ctx: Ctx, edited: dict[int, TrackCue], track: Sequence[TrackCue], changed: ReviewApplied,
                 *, reviewed_cues: frozenset[int] = frozenset()
                 ) -> dict[int, TrackCue]:
    """The review's new texts in the table's canonical writing, as step 3 left every sentence (one word, one written
    form on every path). Previously decided writings reuse their verdict; a same-sound edit already judged by this
    review reuses that choice. Other new hits are asked once. All verdicts join subs/writing_canon.json."""
    numbers = [n for n, c in edited.items() if c["text"] != track[n - 1]["text"]]
    units = [Unit(SUBTITLE, n, join_lines(str(edited[n]["text"]))) for n in numbers]
    if not any(find(u.text) for u in units):
        return edited
    known = load(ctx.clip_dir)
    try:
        reviewed = set()
        for i, unit in enumerate(units):
            if unit.number not in reviewed_cues:
                continue
            old = join_lines(str(track[cast(int, unit.number) - 1]["text"]))
            changes = [(a, b) for tag, _i, _j, a, b in SequenceMatcher(None, old, unit.text, autojunk=False).get_opcodes()
                       if tag != "equal" and a < b]
            reviewed.update((i, h.start) for h in find(unit.text) if any(h.start < b and a < h.end for a, b in changes))
        merged_track = [edited.get(idx, c) for idx, c in enumerate(track, 1)]
        copied_review = _copied_positions(ctx.clip_dir, merged_track, live_cues=frozenset(numbers))
        ra_hits = frozenset(
            (i, h.start) for i, u in enumerate(units)
            for h in find(u.text) if any(h.start <= p < h.end for p in copied_review.get(cast(int, u.number), ()))
        )
        res = resolve(ctx, units, call_id=f"{PURPOSE}-review", known=known,
                      reviewed_hits=frozenset(reviewed), read_aloud_hits=ra_hits)
    except WritingCanonFailed as exc:
        changed["cpa"].extend(exc.cpa)
        changed["skipped"].append(f"review texts not checked for canonical writing: {exc.detail}"[:160])
        return edited
    changed["cpa"].extend(res.cpa)
    save(ctx.clip_dir, [*known, *res.conclusions])
    out = dict(edited)
    for n, unit, text in zip(numbers, units, res.texts, strict=True):
        if text == unit.text:
            continue
        cue = cast("TrackCue", dict(edited[n], text=text))
        if text == join_lines(str(track[n - 1]["text"])) and cue.get("speaker") == track[n - 1].get("speaker"):
            out.pop(n)
        else:
            out[n] = cue
    return out


def shape_review_edit(
    cue: TrackCue,
    *,
    preserve_words: bool,
    protected_spans: normalize.SpanMask | None = None,
) -> list[TrackCue]:
    """Shape a same-sound review choice without silently normalizing it again."""
    if not preserve_words:
        return normalize.shape_cues([cue], protected_spans=[protected_spans] if protected_spans is not None else None)
    return [cast("TrackCue", dict(cue, **part)) for part in normalize.shape_decided_cues([cue])]


def refuse_unshapeable_edits(edited: dict[int, TrackCue], track: Sequence[TrackCue], preserve_words: Set[int],
                             skipped: list[str], *, rejected: set[int] | None = None) -> dict[int, TrackCue]:
    """A review edit whose text has no layout within the subtitle limits (normalize.unshapeable_why: a title or a run of
    punctuation longer than a line) is not applied, with its reason in `skipped`: the cue keeps its text, a speaker change
    in the same fix stays.  The check is the shaping the writer will do (shape_review_edit)."""
    out = dict(edited)
    for n, cue in edited.items():
        if cue["text"] == track[n - 1]["text"]:
            continue
        try:
            shape_review_edit(cue, preserve_words=n in preserve_words)
        except normalize.UnshapeableText as exc:
            why = normalize.unshapeable_why(str(cue["text"])) or str(exc)
            skipped.append(f"review edit not applied (第 {n} 句，改后的字排不进字幕，{why}): {str(cue['text'])!r:.80}")
            if rejected is not None:
                rejected.add(n)
            if cue.get("speaker") == track[n - 1].get("speaker"):
                out.pop(n)
            else:
                out[n] = cast("TrackCue", dict(cue, text=track[n - 1]["text"]))
    return out
