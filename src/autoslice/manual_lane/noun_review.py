"""The nouns the step 9 review wrote, verified like the rest of the clip (administrator 2010-06-09).

The noun settlement (noun_settle) ran in step 3.  The review may rewrite a sentence afterwards and put a name where there was
none or another one, and that name must not go unchecked.  So the cues the review changed - only those, the whole clip is not
settled again - go through here, with no model call: what the review wrote is looked up where the lane already has its sources.

For each changed cue the places the review wrote are found by comparing the old and the new sentence (difflib).  Checked:

1. the place of a noun step 3 recorded (settled, confirmed or open) that the review rewrote: the review's spelling X.
2. any other written span that overlaps a name of the graph (a person, a work), or sounds exactly like one but is spelled
   differently.

X is judged by the sources, in this order: the graph (an accepted node's name or alias: `confirmed`; a name of more than one
different object: open, `ambiguous`); the clip's own text (an SC, a record she reads aloud, the screen of step 3, the frames of
step 4: `confirmed`); for the review's rewrite of a recorded noun only, one accepted node whose name sounds exactly like X
(raw pinyin, tones aside) but is spelled differently: X is written as that name (`settled`, the same sound gate as step 3);
otherwise it stays as the review wrote it and is `open` with the reason.  An open one blocks the clip by the same definition as
everything else (entity_settle.affects_meaning: the object meant is not determined; or the asker declared it).

Not caught without a model, and said so: a name the review writes that no graph name overlaps or sounds like, in a place nobody
asked about.  The review's bindings join the record under `nouns.review`, which the step 8 check reads (noun_settle.unsettled).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from difflib import SequenceMatcher
from functools import cache
from typing import TYPE_CHECKING, Any, cast

from src.autoslice.knowledge.knowledge_graph import Graph, Node

from . import entity_settle as es
from . import name_match, noun_common, noun_recheck, writing_canon
from . import noun_settle as ns
from .runner import Ctx
from .state import utc_now

if TYPE_CHECKING:
    from .stage_package import ReviewApplied
    from .subtitle_track import TrackCue

KINDS_CHECKED = ("person", "work")        # the graph names an unasked written span is compared with
Opcode = tuple[str, int, int, int, int]
_HAN_ONLY = re.compile(r"[一-鿿]+")


def _new_span(codes: Sequence[Opcode], start: int, end: int) -> tuple[int, int]:
    """Where the old span [start, end) stands in the new sentence: from the new side of the block that holds its first
    character to the new side of the block that holds its last (an empty span: the words are gone)."""
    def block(pos: int) -> Opcode:
        return next(c for c in codes if c[1] <= pos < c[2])
    first, last = block(start), block(end - 1)
    return (first[3] + start - first[1] if first[0] == "equal" else first[3],
            last[3] + end - last[1] if last[0] == "equal" else last[4] if last[0] == "replace" else last[3])


def _graph_spans(graph: Graph, text: str, region: tuple[int, int]) -> list[tuple[str, int, int]]:
    """(name, start, end) of every name of an accepted person/work node that stands in `text` and overlaps `region`."""
    out = []
    for node in graph.nodes.values():
        if node.status != "accepted" or node.kind not in KINDS_CHECKED:
            continue
        for name in dict.fromkeys(s for s in node.surfaces() if len(s) >= 2):
            at = text.find(name)
            while at != -1:
                if at < region[1] and region[0] < at + len(name):
                    out.append((name, at, at + len(name)))
                at = text.find(name, at + 1)
    return sorted(set(out))


@cache
def _pinyin(text: str) -> tuple[str, ...] | None:
    return name_match.raw_pinyin(text) if _HAN_ONLY.fullmatch(text) else None


def _soundalikes(graph: Graph, text: str, region: tuple[int, int]) -> list[tuple[str, int, int]]:
    """(window, start, end): spans of `text` overlapping `region` that sound exactly like a (Chinese) name of an accepted
    person/work node and are spelled differently (the window is not itself a name of any node)."""
    out = []
    for node in graph.nodes.values():
        if node.status != "accepted" or node.kind not in KINDS_CHECKED:
            continue
        for name in dict.fromkeys(s for s in node.surfaces() if len(s) >= 2 and _pinyin(s)):
            for i in range(max(0, region[0] - len(name) + 1), min(len(text) - len(name), region[1] - 1) + 1):
                window = text[i:i + len(name)]
                if window != name and _pinyin(window) == _pinyin(name) and not graph.find(window):
                    out.append((window, i, i + len(name)))
    return sorted(set(out))


def _exact_node(graph: Graph, spelling: str) -> Node | None:
    """The one object (alias_of-tied accepted nodes together) whose WRITTEN name (ns._from_node: what would be put in the text)
    sounds exactly like `spelling` and is spelled differently, as its node; None when there is none or more than one.  An
    alias that sounds alike is not enough: the text would get the name, not the alias (理解 is not 李豆沙 for 李姐)."""
    group_of = {i: tuple(g) for g in graph.alias_groups() for i in g}
    nodes = [n for n in graph.nodes.values() if n.status == "accepted" and n.kind in KINDS_CHECKED
             and (shown := ns._from_node(n)) is not None and shown.spelling != spelling and len(shown.spelling) >= 2
             and ns._same_sound(spelling, shown.spelling)]
    if len({group_of.get(n.id, (n.id,)) for n in nodes}) != 1:
        return None
    return nodes[0]


def judge(spelling: str, graph: Graph, clip: ns.ClipTexts, *, asked: bool, texts: Sequence[str] = ()
          ) -> tuple[str, ns.Found | None, str]:
    """(state, the source, why open) for the spelling the review wrote.  `asked`: the place was a recorded noun, for which
    the exact-sound graph name may be written in its stead - unless the written word is an ordinary word (noun_common): then
    only when that name itself stands in the clip (`texts`: its subtitles, besides the SC / screen / chat texts of `clip`)."""
    node, many = ns._unique_node(graph, spelling)
    if many:
        return ns.OPEN, None, ns.KEPT_AMBIGUOUS
    if node is not None and ns._from_node(node) is not None:
        return ns.CONFIRMED, ns.Found(spelling, "graph", ref=node.id, node=node.id), ""
    if (row := clip.holding(spelling)) is not None:
        return ns.CONFIRMED, ns.Found(spelling, "clip", ref=row[1], quote=ns._snippet(row[2], spelling)), ""
    if asked and (alike := _exact_node(graph, spelling)) is not None and (shown := ns._from_node(alike)) is not None:
        ns._judged(shown, spelling)
        shown.seen = noun_common.seen(shown.spelling, clip.standalone, clip.danmaku, list(texts))
        if shown.common and not shown.seen:
            return ns.OPEN, None, ns.KEPT_COMMON
        return ns.SETTLED, shown, ""
    return ns.OPEN, None, ns.KEPT_NO_SOURCE if asked else ns.KEPT_UNKNOWN


FUNCTION_CHARS = "了的就那对呢啦嘛吗是我你他她它在有这不也都和很"      # kept off the edges of a new stretch


def unreported(old_all: str, new: str, regions: Sequence[tuple[int, int]], covered: Sequence[tuple[int, int]]) -> list[str]:
    """The stretches of consecutive Han characters the review newly wrote (inside `regions` of `new`), that are not in the common
    word dictionary (acoustic_pinyin.phrase_words, by its own segmenter), not anywhere in the clip's earlier text `old_all`, and
    not part of a span already checked or self-reported (`covered`).  Only recorded: no model, no block."""
    out: list[str] = []
    for b1, b2 in regions:
        for run in re.finditer(r"[一-鿿]+", new[b1:b2]):
            at, stretch, start = b1 + run.start(), "", 0
            for piece in [*_segment(run.group()), ""]:
                if len(piece) == 1:
                    stretch += piece
                    continue
                word = stretch.strip(FUNCTION_CHARS)
                lead = len(stretch) - len(stretch.lstrip(FUNCTION_CHARS))
                if len(word) >= 2 and word not in old_all and not any(at + start + lead < e and s < at + start + lead + len(word) for s, e in covered):
                    out.append(word)
                start += len(stretch) + len(piece)
                stretch = ""
    return list(dict.fromkeys(out))


def _segment(text: str) -> list[str]:
    """The pinyin library's own segmenter (the dictionary `noun_common.is_common` reads): known phrases whole, the rest single characters."""
    from pypinyin.seg.mmseg import seg
    return list(seg.cut(text))


def settle_edits(ctx: Ctx, edited: dict[int, TrackCue], track: Sequence[TrackCue], changed: ReviewApplied, *, graph: Graph
                 ) -> dict[int, TrackCue]:
    """The review's changed cues, their written nouns verified and the record's `nouns.review` extended.  The review reports
    the names it wrote or changed that are not graph names (`noun_questions` on a subtitle fix, the one definition step 3's
    agents use: review_owner.subtitle_edits carries them on the cue, they are taken off here); those, a recorded noun it rewrote,
    and any written span that overlaps or exactly sounds like a graph name are looked up.  Texts change only where a recorded
    or reported noun became a homophone of one graph name (written as that name); everything else is recorded, not rewritten.
    Besides, a new stretch of Han characters that is no common word, was not in the clip before and was not reported is one
    PROCESS line (`changed["skipped"]`), recorded only."""
    reported = {n: list(c.get("noun_questions") or []) for n, c in edited.items()}           # type: ignore[attr-defined]
    edited = {n: cast("TrackCue", {k: v for k, v in c.items() if k != "noun_questions"}) for n, c in edited.items()}
    full = es.load(ctx.clip_dir)
    record = full.get(ns.KEY)
    numbers = sorted(n for n, c in edited.items() if c["text"] != track[n - 1]["text"])
    if not numbers:
        return edited
    live = bool(record) and record.get("status") == "settled"
    record = record if live else {"bindings": [], "objects": [], "review": []}
    clip = ns.clip_texts(ctx.clip_dir)
    clip.standalone.extend(noun_recheck.frame_texts(ctx.clip_dir)[0])
    reviews: list[dict[str, Any]] = record.get("review") or []
    prior = [b for r in reviews for b in r["bindings"]]
    asked_pool = {"bindings": [*(b for b in record["bindings"] if not b.get("superseded")), *(b for b in prior if not b.get("superseded"))]}
    asks_of = {o["key"]: o["asks"] for o in record["objects"]}
    out = dict(edited)
    bindings: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    new_words: list[str] = []
    track_texts = [writing_canon.join_lines(str(c["text"])) for c in track]
    old_all = "\n".join(track_texts)
    where = noun_recheck.located(track_texts, asked_pool, states=(ns.OPEN, ns.CONFIRMED, ns.SETTLED), word="after")
    for n in numbers:
        old, new = track_texts[n - 1], writing_canon.join_lines(str(edited[n]["text"]))
        codes = [cast("Opcode", c) for c in SequenceMatcher(None, old, new, autojunk=False).get_opcodes()]
        changed_regions = [(b1, b2) for tag, _a1, _a2, b1, b2 in codes if tag != "equal" and b1 < b2]
        spans: dict[tuple[int, int], dict[str, Any]] = {}      # new span -> {was: the recorded place it replaces, spelling, asked, affects}
        for b in asked_pool["bindings"]:
            if b["id"] in where and b["cue"] == n:
                s, e = _new_span(codes, *where[b["id"]])
                if s < e and new[s:e] != b["after"]:
                    spans[(s, e)] = {"was": b, "spelling": new[s:e], "asked": True, "affects": False}
        for entry in reported[n]:
            if why := ns._bad(entry, new):
                rejected.append({"question": entry, "cue": n, "why": why})
                continue
            for m in re.finditer(re.escape(entry["text"]), new):
                key = m.span()
                if key in spans:
                    spans[key]["affects"] = entry["affects_meaning"]
                elif not any(key[0] < e2 and s2 < key[1] for s2, e2 in spans):
                    spans[key] = {"was": None, "spelling": entry["text"], "asked": True, "affects": entry["affects_meaning"]}
        for region in changed_regions:
            for name, s, e in [*_graph_spans(graph, new, region), *_soundalikes(graph, new, region)]:
                if not any(s < e2 and s2 < e for s2, e2 in spans):
                    spans[(s, e)] = {"was": None, "spelling": name, "asked": False, "affects": False}
        new_words += [f"句{n}「{w}」" for w in unreported(old_all, new, changed_regions, list(spans))]
        text = new
        for (s, e), span in sorted(spans.items(), reverse=True):
            was, spelling = span["was"], span["spelling"]
            state, found, kept = judge(spelling, graph, clip, asked=span["asked"], texts=track_texts)
            written = found.spelling if state == ns.SETTLED and found else spelling
            if state == ns.SETTLED:
                put = text[:s] + written + text[e:]
                try:
                    writing_canon._wrap(put, n)
                except writing_canon.WritingCanonFailed:
                    state, found, kept, written = ns.OPEN, None, ns.KEPT_NO_FIT, spelling
                else:
                    text = put
            declared = span["affects"] or (was is not None and (was.get("declared") is True or any(
                a.get("affects_meaning") is True for a in asks_of.get(was["object"], []))))
            bindings.append({"id": f"rv{len(reviews) + 1}n{len(bindings) + 1}", "cue": n, "start": s, "end": e, "before": spelling,
                             "after": written, "was": was["after"] if was else "", "object": ns._key(spelling), "state": state,
                             "changed": state == ns.SETTLED, **({"kept": kept} if state == ns.OPEN else {}),
                             **({"source": {k: v for k, v in found.__dict__.items() if v}} if found else {}),
                             "affects_meaning": state == ns.OPEN and es.affects_meaning(kept, declared if span["asked"] else None),
                             "of": was["id"] if was else "", "declared": declared, "reported": span["asked"] and was is None})
            if was is not None:
                was["superseded"] = bindings[-1]["id"]
        if text != new:
            out[n] = cast("TrackCue", dict(edited[n], text="\n".join(writing_canon._wrap(text, n))))
    if new_words:
        changed["skipped"].append(("未自报新词（复核新写、原稿没有、不在常用词典里、也没有自报 noun_questions；只记不拦）："
                                   + "、".join(new_words[:8]) + ("…" if len(new_words) > 8 else ""))[:300])
    if live and (bindings or rejected):
        entry = {"at": utc_now(), "cues": numbers, "bindings": sorted(bindings, key=lambda b: (b["cue"], b["start"])),
                 "questions": [b for b in bindings if b["state"] == ns.OPEN], "rejected": rejected}
        ns.save(ctx.clip_dir, {**record, "review": [*reviews, entry]})
    return out
