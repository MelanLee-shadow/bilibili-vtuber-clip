"""Step 4's frame readings as a source for the nouns step 3 could not settle (administrator 2010-06-09).

The nouns are settled in step 3 (noun_settle), before step 4 has read the video frames, so a name that is on the screen could
not be a source then.  After step 4, with no model call, the nouns still `open` are looked at once more against what the
frames show; what a frame settles is written (and only the recorded places), the record is updated, and the step 8 gate
reads the record as it is then.

Read, never written: speaker/screen-readings.json and speaker/cue-readings.json (step4_other_voices.read_frames).  Field
`frames[]`: `ok` and `source`/`error` (a frame is RESOLVED when `ok` is true and it is not step4_other_voices.is_unresolved;
an unresolved frame is no evidence) and the text it saw: `video_subtitle` and each `subtitle_regions[].text`.
(`look-*-readings.json` are free-text answers of an agent and are not read.)

A frame settles a place the way the other clip texts do (noun_settle): the heard spelling written on the screen confirms it; one
different spelling that sounds the same (raw pinyin, tones aside) replaces it - unless the heard spelling is itself a name the
graph knows; a blurred sound passes only when the object is also confirmed by another source (noun_settle._independent); two
different spellings, or a spelling that names more than one object in the graph, settle nothing.  Only places kept for want of a
source are looked at (RECHECKABLE): a place kept for ambiguity or for a spelling that does not fit its lines stays as it is.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from functools import wraps
from pathlib import Path
from typing import Any

from src.autoslice.knowledge.knowledge_graph import Graph

from . import entity_pronoun as ep
from . import entity_settle as es
from . import knowledge_observe, subtitle_track, writing_canon
from . import noun_settle as ns
from .runner import Ctx, StepOutcome
from .state import utc_now
from .step4_other_voices import is_unresolved

READINGS = ("speaker/screen-readings.json", "speaker/cue-readings.json")
PERSONS = "speaker/persons.json"            # step4_speaker.PERSONS (not imported: step 4 imports a lot)
RECHECKABLE = frozenset({ns.KEPT_NO_SOURCE, ns.KEPT_DANMAKU, ns.KEPT_LOOKUP, ns.KEPT_SOUND, ns.KEPT_UNKNOWN})
FRAME = "frame"


def frame_texts(clip_dir: Path) -> tuple[list[tuple[str, str, str]], dict[str, int]]:
    """((kind, ref, text) of every text a RESOLVED frame saw, {file: resolved frames}).  ref names the file, the frame id and
    its time, for the record."""
    rows: list[tuple[str, str, str]] = []
    counts: dict[str, int] = {}
    for name in READINGS:
        path = clip_dir / name
        if not path.is_file():
            continue
        frames = json.loads(path.read_text(encoding="utf-8"))["frames"]
        counts[name] = 0
        for f in frames:
            if f.get("ok") is not True or is_unresolved(f):
                continue
            counts[name] += 1
            seen = [f.get("video_subtitle"), *(r.get("text") for r in f.get("subtitle_regions") or [])]
            rows += [(FRAME, f"{name}#{f.get('id')}@{f.get('t')}s", " ".join(str(t).split())) for t in seen if t]
    return rows, counts


def _spelling(heard: str, rows: Sequence[tuple[str, str, str]], *, loose: bool) -> dict[str, tuple[str, str]]:
    """{spelling: (ref, text)} of the spans of the frame texts as long as `heard` that sound like it (not the heard one)."""
    size, found = len(heard), {}
    for _kind, ref, text in rows:
        for i in range(len(text) - size + 1):
            span = text[i:i + size]
            if span != heard and ns._same_sound(heard, span, loose=loose) and (not loose or not ns._same_sound(heard, span)):
                found.setdefault(writing_canon.canonical_form(span), (ref, text))
    return found


def located(texts: Sequence[str], record: Mapping[str, Any], *, states: Sequence[str] = (ns.OPEN,), word: str = "before"
            ) -> dict[str, tuple[int, int]]:
    """{binding id: (start, end) in the texts as they stand now} for the places in `states` that can be found again (by their
    `word`: `before` while the place keeps its words, `after` once a settlement wrote another).  Step 3 wrote
    the record on the sentences as the noun settlement saw them; the writing table rewrote some of them after, so the recorded
    offsets may have moved.  A place is found again by its words: the cue holds exactly as many of them as the record has places
    with those words, and the k-th of them is the k-th place.  Any other count finds nothing (the place stays as it is)."""
    out: dict[str, tuple[int, int]] = {}
    for n, text in enumerate(texts, 1):
        mine = sorted((b for b in record["bindings"] if b["cue"] == n and b["state"] in (ns.OPEN, ns.CONFIRMED, *states)),
                      key=lambda b: b["start"])
        for spelled in {b[word] for b in mine}:
            same = [b for b in mine if b[word] == spelled]
            at = [m.start() for m in re.finditer(re.escape(spelled), text)]
            if len(at) == len(same):
                out.update({b["id"]: (i, i + len(spelled)) for b, i in zip(same, at, strict=True) if b["state"] in states})
    return out


def settle_open(ctx: Ctx, texts: Sequence[str], record: Mapping[str, Any], rows: Sequence[tuple[str, str, str]], graph: Graph,
                fits: Callable[[int, str], bool]) -> dict[str, tuple[ns.Found, tuple[int, int]]]:
    """{binding id: (the spelling a frame gives, where it stands now)} for the open places of `record` that a frame settles;
    the rest are left out.  Nothing is written here."""
    where = located(texts, record)
    open_ = [b for b in record["bindings"] if b["id"] in where and b.get("kept") in RECHECKABLE and len(b["before"]) >= 2]
    if not open_ or not rows:
        return {}
    masked = ep.mask(texts, [ep.Occurrence(b["id"], b["cue"] - 1, *where[b["id"]], b["before"]) for b in open_])
    clip = ns.clip_texts(ctx.clip_dir)
    clip.standalone.extend(rows)
    confirmed = {ns._entity(graph, b["after"])[0] for b in record["bindings"]
                 if b["state"] in (ns.SETTLED, ns.CONFIRMED) and not (b.get("source") or {}).get("fuzzy")}
    out: dict[str, tuple[ns.Found, tuple[int, int]]] = {}
    for b in sorted(open_, key=lambda b: (b["cue"], b["start"]), reverse=True):
        heard = b["before"]
        if held := next((r for r in rows if heard in r[2]), None):
            found = ns.Found(heard, "clip", ref=held[1], quote=ns._snippet(held[2], heard))
        else:
            if any(n.status != "retired" for n in graph.find(heard)):
                continue        # the heard spelling is a name the graph knows: a frame writing it otherwise is a conflict, not a source
            exact = _spelling(heard, rows, loose=False)
            loose = {} if exact else _spelling(heard, rows, loose=True)
            pool = exact or loose
            if len(pool) != 1:
                continue        # no frame says it, or two frames write it differently: nothing is settled
            name, (ref, text) = next(iter(pool.items()))
            node, many = ns._unique_node(graph, name)
            if many or (node is not None and ns._from_node(node) is None):
                continue
            found = ns.Found(name, "clip", ref=ref, quote=ns._snippet(text, name))
            if not exact:
                why = ns._independent(ctx, found, clip, graph, confirmed, masked)
                if not why:
                    continue
                found = ns.replace_fuzzy(found, why)
            start, end = where[b["id"]]
            if not fits(b["cue"], texts[b["cue"] - 1][:start] + name + texts[b["cue"] - 1][end:]):
                continue
        out[b["id"]] = (found, where[b["id"]])
    return out


def recheck(ctx: Ctx, *, graph: Graph | None = None) -> list[str]:
    """Settle the open nouns the frame readings settle; the PROCESS lines.  Nothing happens (and nothing is written) for a clip
    without a noun record, without open nouns, or without resolved frame texts."""
    clip_dir = Path(str(ctx.clip_dir))
    full = es.load(clip_dir)
    record = full.get(ns.KEY)
    if not record or record.get("status") != "settled" or not any(b["state"] == ns.OPEN for b in record["bindings"]):
        return []
    rows, counts = frame_texts(clip_dir)
    final = clip_dir / "subs/final.srt"
    cues = subtitle_track.parse_blocks(final.read_text(encoding="utf-8"))
    texts = [writing_canon.join_lines(str(c["text"])) for c in cues]

    def fits(cue: int, text: str) -> bool:
        try:
            writing_canon._wrap(text, cue)
        except writing_canon.WritingCanonFailed:
            return False
        return not [h for h in writing_canon.find(text) if h.written not in {x.written for x in writing_canon.find(texts[cue - 1])}]

    graph = graph if graph is not None else knowledge_observe.graph()
    chosen = settle_open(ctx, texts, record, rows, graph, fits)
    if not chosen:
        full[ns.KEY] = {**record, "recheck": {"at": utc_now(), "frames": counts, "settled": []}}
        es.save(clip_dir, full)
        return []
    now = list(texts)
    for b in sorted((b for b in record["bindings"] if b["id"] in chosen), key=lambda b: (b["cue"], chosen[b["id"]][1]), reverse=True):
        found, (start, end) = chosen[b["id"]]
        now[b["cue"] - 1] = now[b["cue"] - 1][:start] + found.spelling + now[b["cue"] - 1][end:]
    changed = [n for n, (was, new) in enumerate(zip(texts, now, strict=True), 1) if was != new]
    wrapped = {n: "\n".join(writing_canon._wrap(now[n - 1], n)) for n in changed}
    _write_track(clip_dir, texts, wrapped)
    done: list[dict[str, Any]] = []
    for b in record["bindings"]:
        if b["id"] not in chosen:
            continue
        found = chosen[b["id"]][0]
        state = ns.CONFIRMED if found.spelling == b["before"] else ns.SETTLED
        b.update(state=state, after=found.spelling, changed=state == ns.SETTLED, affects_meaning=False,
                 source={k: v for k, v in found.__dict__.items() if v}, rechecked=FRAME)
        b.pop("kept", None)
        done.append(b)
    record["changes"] = [*record["changes"], *({"cue": b["cue"], "from": b["before"], "to": b["after"], "binding": b["id"]}
                                               for b in done if b["changed"])]
    record["questions"] = ns.questions_of(record["objects"], record["bindings"])
    record["recheck"] = {"at": utc_now(), "frames": counts, "settled": [b["id"] for b in done]}
    ns._observe(ctx, done, {o["key"]: o["kind"] for o in record["objects"]}, graph)
    es.save(clip_dir, {**full, ns.KEY: record})
    return [f"名词复核（第 4 步画面帧，不调模型）：{len(done)} 处由画面文字定案（"
            + "、".join(f"{b['before']}→{b['after']}" if b["changed"] else f"{b['before']} 原样确认" for b in done) + "）"]


def _write_track(clip_dir: Path, old: Sequence[str], wrapped: Mapping[int, str]) -> None:
    """The same cue texts into subs/final.srt, speaker/speaker.srt (labels stay), the persons table's text copy and the writing
    table's sentence copy; a file whose cues are not the final cues' (cue for cue, same text) is left as it is."""
    tracks = {}
    for name in ("subs/final.srt", "speaker/speaker.srt"):
        path = clip_dir / name
        if path.is_file():
            tracks[path] = subtitle_track.parse_blocks(path.read_text(encoding="utf-8"))
            if [writing_canon.join_lines(str(c["text"])) for c in tracks[path]] != list(old):
                raise es.EntitySettleFailed(f"{name} 的字幕和 subs/final.srt 逐句对不上，名词复核不改它", [])
    for path, cues in tracks.items():
        for n, text in wrapped.items():
            cues[n - 1]["text"] = text
        path.write_text(subtitle_track.format_blocks(cues, labels=True), encoding="utf-8")
    persons = clip_dir / PERSONS
    if persons.is_file():
        rows = json.loads(persons.read_text(encoding="utf-8"))
        if len(rows) == len(old):
            for n, text in wrapped.items():
                rows[n - 1]["text"] = text
            persons.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    table = writing_canon.load(clip_dir)
    if table:
        for c in table:
            n = c.get("cue")
            if c["where"] == writing_canon.SUBTITLE and n in wrapped and c["sentence"] == writing_canon._flat(old[n - 1]):
                c["sentence"] = writing_canon._flat(writing_canon.join_lines(wrapped[n]))
        writing_canon.save(clip_dir, table)


def with_recheck(step4: Callable[[Ctx], StepOutcome]) -> Callable[[Ctx], StepOutcome]:
    """Step 4, then the open nouns once more against the frames it read (`recheck`) when it is done."""
    @wraps(step4)
    def run(ctx: Ctx) -> StepOutcome:
        outcome = step4(ctx)
        if outcome.ok:
            try:
                outcome.process.extend(recheck(ctx))
            except es.EntitySettleFailed as exc:
                return StepOutcome(False, reason=es.FAILED, note=exc.detail, cpa=outcome.cpa, process=outcome.process)
        return outcome
    return run
