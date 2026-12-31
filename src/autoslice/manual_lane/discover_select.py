"""`discover`, selection side: recall one recording's candidates and seat the day's quota (`seat_day`).

Calls `select_semantic_session_candidates_covered` (all old-pipeline imports stay in this file per import_boundary.json),
enforces `core_draws`, `discover_title_pitch`, `resolve_quota_grant`, and topic folding (preserving non-destructive
`topic_cut` and standalone fallback when a topic leader fails seating).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

from src.autoslice.danmaku_evidence import (
    BURST_HINT_AFTER_MS,
    BURST_LEAD_MS,
    DanmakuItem,
    burst_hint_lines,
    SessionDensity,
    find_session_bursts,
    laughs,
    load_danmaku_xml,
    session_density,
)
from src.autoslice.review_evidence import SourceCue
from src.autoslice.selection_scorecard import (
    selection_rank_key,
    selection_scorecard_is_valid,
    selection_scorecard_production_admission,
)
from src.autoslice.talk_quota_authority import resolve_quota_grant

from . import channel, clip_init, core_draws, discover_aids, discover_beats, discover_overlap, discover_title_pitch, discover_voices
from .discover_media import DiscoverError, Prepared, is_date, recall_read_at, write_json
from .gates import CLIP_MAX_SECONDS, CLIP_MIN_SECONDS
from .lane_rules import rules
from .srt_text import parse_srt

RECALL_SCHEMA = "manual-lane.discover-recall.v2"
_SEGMENT_STAMP = re.compile(r"_\d{4}(\d{2})(\d{2})-(\d{2})-(\d{2})-\d{2}$")
_SLUG_MAX = 41
Selector = Callable[..., tuple[list[Any], dict[str, Any]]]

NOT_TALK, BELOW_MIN_CONFIDENCE = "NOT_TALK", "BELOW_MIN_CONFIDENCE"
BELOW_MIN_CONTENT, TITLE_NOT_COMPELLING = "BELOW_MIN_CONTENT", "TITLE_NOT_COMPELLING"
ADMISSION_HOLD, OVERLAPS_SEATED, QUOTA_FULL, EXTRA_SEAT_BELOW_SCORE = "ADMISSION_HOLD", "OVERLAPS_SEATED", "QUOTA_FULL", "EXTRA_SEAT_BELOW_SCORE"
OWNER_MARK, MUST_CUT, SAME_TOPIC = "OWNER_MARK", "MUST_CUT", "SAME_TOPIC"
NOT_ABOUT_HOST, NOT_UNDERSTOOD, NO_PEAK = "NOT_ABOUT_HOST", "NOT_UNDERSTOOD", "NO_PEAK"
BURST_IN_CANDIDATE, BURST_NOT_SELECTED, BURST_UNANSWERED = "IN_CANDIDATE", "NOT_SELECTED", "UNANSWERED"
BURSTS_UNACCOUNTED, BURST_REASK_FAILED = "BURSTS_UNACCOUNTED", "BURST_REASK_FAILED"
BEAT_REASK_FAILED = "BEAT_REASK_FAILED"
BEATS_UNACCOUNTED = "BEATS_UNACCOUNTED"
CLUE_KINDS = ("bursts", "beats")
BEAT_COUNTS = ("beats_found", "beats_held", "beats_beyond_limit")   # recall.json / ledger: detected, held by the pool, past the limit
CLUE_REASK_BEFORE_MS = 180_000                  # the lines before a burst the second question gives (its cause is before it)
# what became of a burst on the day (the funnel, `burst_funnel`): not nominated (the model's word, or none), then how far the
# candidate holding it got
BURST_GATED = "GATED"                             # its candidate failed a gate (the reason is the candidate's rejection)
BURST_PAST_GATE = "PAST_GATE"                     # its candidate passed the gates and got no seat (QUOTA_FULL, ...)
BURST_SEATED = "SEATED"
BURST_MADE = "MADE"                               # its candidate is a clip that exists
SHADOWS = ("users", "laughs")                     # the two shadow counts (20-selection.md 链路 2「影子」): recorded only
OWNER_MARK_ALREADY_BUILT = "OWNER_MARK_ALREADY_BUILT"
OWNER_MARK_NOT_TALK = "OWNER_MARK_NOT_TALK"


class RecallCallError(RuntimeError):
    """The model call of a recall failed (the segment is left for the next run)."""


class Recall(TypedDict):
    schema: str
    inputs: dict[str, str | None]
    source: dict[str, str | int]
    input_pool: list[dict[str, Any]]
    base_candidate_ids: list[str]
    beats_fp: NotRequired[str]
    diagnostics: dict[str, Any]
    bursts: NotRequired[list[dict[str, Any]]]
    beats: NotRequired[list[dict[str, Any]]]
    beats_found: NotRequired[int]
    beats_held: NotRequired[int]
    beats_beyond_limit: NotRequired[int]
    beats_covered: NotRequired[list[dict[str, Any]]]
    burst_reask: NotRequired[dict[str, Any]]
    beat_reask: NotRequired[dict[str, Any]]


def default_selector() -> Selector:
    from src.autoslice.semantic_candidate_selector import select_semantic_session_candidates_covered

    return select_semantic_session_candidates_covered


def lane_cid(candidate_id: str, segment_name: str) -> str:
    """Build globally unique slug-safe clip id from candidate_id + segment start stamp."""
    stamp = _SEGMENT_STAMP.search(segment_name)
    if stamp is None:
        raise DiscoverError("SEGMENT_NAME_UNRECOGNISED", f"{segment_name} does not end in _<YYYYMMDD>-<HH>-<MM>-<SS>")
    return fits_slug(f"{candidate_id}_{''.join(stamp.groups())}".lower())


def fits_slug(cid: str) -> str:
    """`cid`, when it can be a package slug."""
    if len(cid) > _SLUG_MAX or not re.fullmatch(r"[a-z0-9][a-z0-9_]*", cid):
        raise DiscoverError("CLIP_ID_UNUSABLE", f"{cid} does not fit the package slug rule")
    return cid


def _inputs(prepared: Prepared) -> dict[str, str | None]:
    return {"source_fp": prepared["source_fp"], "xml_sha256": prepared["xml"]["sha256"], "srt_sha256": prepared["srt_sha256"]}


def _source_facts(prepared: Prepared) -> dict[str, str | int]:
    return {"date": prepared["date"], "name": prepared["segment"], "path": prepared["path"], "size": prepared["size"],
            "mtime": prepared["mtime"], "directory": prepared["directory"]}


def load_recall(directory: Path, prepared: Prepared) -> Recall | None:
    """The recall kept in `directory` if it was made from exactly these inputs."""
    path = directory / "recall.json"
    if not path.exists():
        return None
    doc: Recall = json.loads(path.read_text(encoding="utf-8"))
    return recall_read_at(doc, path, _source_facts(prepared)) if doc.get("schema") == RECALL_SCHEMA and doc["inputs"] == _inputs(prepared) else None


def _entry(candidate: Any, source: dict[str, str | int], diagnostics: Mapping[str, Any]) -> dict[str, Any]:
    """One input_pool entry, in the shape of a selection result (clip_init.SelectionEntry reads it)."""
    cid = candidate.anchor.candidate_id
    return {"cid": cid, "candidate_id": cid, "source": source, "kind": candidate.content_type_hint,
            "start_ms": candidate.boundary.resolved_start_ms, "end_ms": candidate.boundary.resolved_end_ms,
            "confidence": candidate.boundary.start_boundary_score, "hook": diagnostics["hooks"].get(cid, ""),
            "selection_scorecard": clip_init.in_file_numbers(diagnostics["scorecards"].get(cid), candidate.cues),
            "cue_ids": [x.cue_id for x in candidate.cues], "text": "\n".join(x.text for x in candidate.cues)}


OWNER_MARKS_FILE = "owner_marks.json"        # profiles/<id>/: the accounts whose marks in the danmaku are clip requests
OWNER_MARK_NOT_COVERED = "OWNER_MARK_NOT_COVERED"


def owner_mark_rules() -> dict[str, Any] | None:
    """The channel's owner accounts and mark words, or None when the channel has none (the feature is off)."""
    from .channel import profile

    path = profile().manifest_path.parent / OWNER_MARKS_FILE
    if not path.exists():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    mids, words = doc.get("owner_mids"), doc.get("mark_text_contains")
    if (not isinstance(mids, list) or not mids or not all(isinstance(m, int) and m > 0 for m in mids)
            or not isinstance(words, list) or not words or not all(isinstance(w, str) and w for w in words)
            or not all(isinstance(doc.get(k), int) and doc[k] >= 0 for k in ("before_ms", "after_ms"))):
        raise DiscoverError("OWNER_MARKS_INVALID", f"{path}: owner_mids, mark_text_contains, before_ms, after_ms")
    return doc


def owner_marks(xml: Path, marks_rules: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Danmaku marks sent by owner_mids containing mark_text_contains, oldest first."""
    if marks_rules is None or not xml.exists():
        return []
    from xml.etree import ElementTree

    mids = {int(m) for m in marks_rules["owner_mids"]}
    try:
        root = ElementTree.fromstring(xml.read_bytes())
    except ElementTree.ParseError:                  # the recall gets no hints from it either (recall_segment)
        return []
    marks = []
    for node in root.iter("d"):
        fields, text = (node.get("p") or "").split(","), (node.text or "").strip()
        try:
            at_ms, mid = round(float(fields[0]) * 1000), int(fields[6])
        except (IndexError, ValueError):
            continue
        if mid in mids and any(word in text for word in marks_rules["mark_text_contains"]):
            marks.append({"at_ms": at_ms, "text": text, "mid": mid})
    return sorted(marks, key=lambda m: m["at_ms"])


def _marked(entry: Mapping[str, Any], at_ms: int, after_ms: int) -> bool:
    """A mark is sent while the moment is on or soon after it: the candidate holds it, or ended at most `after_ms` before."""
    return int(entry["start_ms"]) <= at_ms <= int(entry["end_ms"]) + after_ms


def _attach_owner_marks(doc: Recall, cues: Sequence[SourceCue] | None, xml: Path, directory: Path, *,
                        ask: Callable[[str], str], selector: Selector | None) -> Recall:
    """Bind each owner mark to a candidate (running local recall around uncovered marks) and cache in recall.json."""
    marks_rules = owner_mark_rules()
    marks = owner_marks(xml, marks_rules)
    if doc.get("owner_marks", {}).get("marks") == marks:
        return doc
    pool = list(doc["input_pool"])
    for entry in pool:
        entry.pop("owner_mark", None)
    tied = []
    for mark in marks:
        holders = [e for e in pool if _marked(e, mark["at_ms"], int(marks_rules["after_ms"]))] if marks_rules else []
        if not holders and marks_rules:
            if cues is None:
                cues = _cues(directory)
            lo, hi = mark["at_ms"] - int(marks_rules["before_ms"]), mark["at_ms"] + int(marks_rules["after_ms"])
            near = [c for c in cues if c.source_end_ms > lo and c.source_start_ms < hi]
            if near:
                found, diagnostics = (selector or default_selector())(
                    near, llm_call=ask, max_candidates=3, danmaku_hints=None, danmaku_xml=xml if xml.exists() else None)
                known = {e["cid"] for e in pool}
                for candidate in found:
                    entry = _entry(candidate, doc["source"], diagnostics)
                    if entry["cid"] not in known and _marked(entry, mark["at_ms"], int(marks_rules["after_ms"])):
                        pool.append(entry)
                        holders.append(entry)
        if holders:                                  # the one holding the mark itself before one that ended just before it
            best = min(holders, key=lambda e: (not int(e["start_ms"]) <= mark["at_ms"] <= int(e["end_ms"]),
                                                abs(int(e["end_ms"]) - mark["at_ms"])))
            best["owner_mark"] = dict(mark)
        tied.append({**mark, "candidate_id": best["candidate_id"] if holders else None})
    doc = Recall(**{**doc, "input_pool": pool})
    doc["owner_marks"] = {"marks": marks, "tied": tied}  # type: ignore[typeddict-unknown-key]
    write_json(directory / "recall.json", doc)
    return doc


def _cues(directory: Path) -> list[SourceCue]:
    return [SourceCue(cue_id=str(c["id"]), source_start_ms=round(c["start_s"] * 1000), source_end_ms=round(c["end_s"] * 1000),
                      text=c["text"]) for c in parse_srt((directory / "bcut.srt").read_text(encoding="utf-8"))]


def counted(item: DanmakuItem) -> bool:
    """Viewer-typed non-cheer danmaku eligible for burst density."""
    from src.autoslice.semantic_candidate_selector import chat_is_cheer

    return not item.machine and not chat_is_cheer(item.text)


def _danmaku(directory: Path) -> list[DanmakuItem] | None:
    """The recording's danmaku, or None when it has no readable file (the selector says so in its diagnostics)."""
    xml = directory / "source.xml"
    if not xml.exists():
        return None
    try:
        return load_danmaku_xml(xml)
    except ValueError:
        return None


def session_danmaku_density(directories: Sequence[Path]) -> SessionDensity | None:
    """Day-wide danmaku density across all prepared recordings."""
    return session_density([items for d in directories if (items := _danmaku(d)) is not None], counted)


def _shadow_counted(kind: str) -> Callable[[DanmakuItem], bool]:
    return counted if kind == "users" else lambda item: counted(item) and laughs(item)


def session_shadow_density(directories: Sequence[Path]) -> dict[str, SessionDensity | None]:
    """Day-wide shadow densities (unique users and laughs) using the same threshold rule as bursts."""
    recordings = [items for d in directories if (items := _danmaku(d)) is not None]
    return {kind: session_density(recordings, _shadow_counted(kind), per_user=kind == "users") for kind in SHADOWS}


def shadow_bursts(directory: Path, densities: Mapping[str, SessionDensity | None], bursts: Sequence[Mapping[str, Any]],
                  entries: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Diagnostic shadow bursts logged for later evaluation (invisible to recall and seating)."""
    items = _danmaku(directory)
    found: dict[str, list[dict[str, Any]]] = {}
    for kind in SHADOWS:
        density = densities.get(kind)
        found[kind] = [] if items is None or density is None else [
            {"start_ms": b.start_ms, "end_ms": b.end_ms, "count": b.count, "threshold": density.threshold,
             "main": any(b.start_ms < int(m["end_ms"]) and int(m["start_ms"]) < b.end_ms for m in bursts),
             "candidate_id": next((e["candidate_id"] for e in entries
                                   if _holds(e, {"start_ms": b.start_ms, "end_ms": b.end_ms}, "bursts")), None)}
            for b in find_session_bursts(items, threshold=density.threshold, counted=_shadow_counted(kind),
                                         per_user=kind == "users")]
    return found


def recall_segment(prepared: Prepared, directory: Path, *, ask: core_draws.Ask, density: SessionDensity | None,
                   selector: Selector | None = None, hear: discover_voices.Hear | None = None,
                   following: Prepared | None = None, ask_beats: core_draws.Ask | None = None,
                   run_draws: bool = True) -> Recall:
    """Recall one recording with its numbered clues, then label the resulting candidates."""
    xml = directory / "source.xml"
    scan = discover_beats.scan_for(prepared, following)
    doc = load_recall(directory, prepared)
    cues = None
    # a recall (read back or new) that has no beats yet is the one the beat leads are added to, once
    beats = (discover_beats.detect(prepared, directory, scan, ask_beats or ask, following)
             if scan is not None and (doc is None or "beats" not in doc) else None)
    if doc is None:
        cues = _cues(directory)
        items = _danmaku(directory)
        bursts: list[dict[str, Any]] = []
        if items is not None and density is not None:
            numbered = burst_hint_lines(items, find_session_bursts(items, threshold=density.threshold, counted=counted),
                                        baseline=density.baseline)
            bursts = [{"id": clue_id, "start_ms": burst.start_ms, "end_ms": burst.end_ms, "count": burst.count,
                       "baseline": density.baseline, "threshold": density.threshold, "hint": line}
                      for clue_id, burst, line in numbered]
        candidates, diagnostics = (selector or default_selector())(
            cues, llm_call=ask, max_candidates=int(rules("discover")["recall_max_candidates"]),
            danmaku_xml=xml if xml.exists() else None, **_clue_hints(bursts, []), **_focus(cues, items))
        source = _source_facts(prepared)
        pool = [_entry(c, source, diagnostics) for c in candidates]
        doc = Recall(schema=RECALL_SCHEMA, inputs=_inputs(prepared), source=source, input_pool=pool,
                     base_candidate_ids=[entry["candidate_id"] for entry in pool], diagnostics=diagnostics, bursts=bursts)
    if "base_candidate_ids" not in doc:        # a recall made before beat leads existed: its pool is the original one
        doc["base_candidate_ids"] = [entry["candidate_id"] for entry in doc["input_pool"]]
    doc = _reask_clues(_settle_clues(doc, directory), cues, directory, ask=ask, selector=selector, kinds=("bursts",))
    if scan is not None and beats is not None:
        doc["beats_fp"] = scan.fingerprint
        doc = _settle_clues(_offer_beats(doc, beats, scan.recall_limit), directory)
    doc = _reask_clues(doc, cues, directory, ask=ask, selector=selector, kinds=("beats",))
    doc = _settle_clues(_attach_owner_marks(doc, cues, xml, directory, ask=ask, selector=selector), directory)
    doc, voices = _ensure_voiceprint(doc, prepared, directory, hear)
    return _with_draws(doc, prepared, directory, ask, hear, voices=voices) if run_draws else doc


def _focus(cues: Sequence[SourceCue], items: Sequence[DanmakuItem] | None) -> dict[str, Any]:
    if not core_draws.has_stories():
        return {}
    return {"selection_focus": core_draws.focus(),
            "reading_aids": discover_aids.reading_aids("\n".join(c.text for c in cues), [i.text for i in items or []])}


def _hint_text(clues: Sequence[Mapping[str, Any]]) -> str | None:
    return "\n".join(str(clue["hint"]) for clue in clues) or None


def _clue_hints(bursts: Sequence[Mapping[str, Any]], beats: Sequence[Mapping[str, Any]]) -> dict[str, str | None]:
    hints = {"danmaku_hints": _hint_text(bursts)}
    if beats:
        hints["beat_hints"] = _hint_text(beats)
    return hints


def _offer_beats(doc: Recall, beats: Sequence[dict[str, Any]], limit: int) -> Recall:
    """Partition detected beats into already-covered vs top-`limit` uncovered leads to ask about."""
    pool = doc["input_pool"]
    covered = [any(_holds(entry, beat, "beats") for entry in pool) for beat in beats]
    held = [beat for beat, is_held in zip(beats, covered) if is_held]
    uncovered = [beat for beat, is_held in zip(beats, covered) if not is_held]    # still in rank order
    asked = uncovered[:limit]
    doc["beats"] = discover_beats.hints(asked)
    doc["beats_found"] = len(beats)
    doc["beats_held"] = len(held)
    doc["beats_beyond_limit"] = len(uncovered) - len(asked)
    doc["beats_covered"] = discover_beats.hints(held, "H")
    return doc


def _holds(entry: Mapping[str, Any], clue: Mapping[str, Any], kind: str) -> bool:
    """A candidate overlaps the clue, allowing for delayed reactions only for bursts."""
    lead = BURST_LEAD_MS if kind == "bursts" else 0
    return int(entry["start_ms"]) < int(clue["end_ms"]) and int(clue["start_ms"]) - lead < int(entry["end_ms"])


def _settle_clues(doc: Recall, directory: Path) -> Recall:
    """Use the model's reason for declining a clue, otherwise require a candidate that holds it."""
    pool = doc["input_pool"]
    for kind in CLUE_KINDS:
        clues = doc.get(kind) or []
        reask = doc.get(f"{kind[:-1]}_reask") or {}
        answers = {**(doc["diagnostics"].get(f"{kind[:-1]}_answers") or {}), **(reask.get("answers") or {})}
        for clue in clues:
            answer = answers.get(clue["id"])
            declined = answer is not None and not answer["selected"]
            holder = None if declined else next((entry for entry in pool if _holds(entry, clue, kind)), None)
            clue.update(disposition=BURST_NOT_SELECTED if declined else BURST_IN_CANDIDATE if holder else BURST_UNANSWERED,
                        candidate_id=holder["candidate_id"] if holder else None,
                        selected=None if answer is None else bool(answer["selected"]),
                        reason=str(answer["reason"]) if answer else "",
                        reask=next((state for state, key in (("NO_LINES", "no_lines"), ("ASKED", "asked"), ("FAILED", "failed"),
                                                      ("COVERED_BY_EARLIER_ASK", "covered"))
                                    if clue["id"] in (reask.get(key) or ())), None))
        for entry in pool:
            entry.pop(kind, None)
            held = [clue for clue in clues if clue["disposition"] == BURST_IN_CANDIDATE and _holds(entry, clue, kind)]
            if kind == "beats":
                held = sorted(held + [clue for clue in doc.get("beats_covered") or [] if _holds(entry, clue, kind)],
                              key=lambda clue: (clue["start_ms"], clue["end_ms"], clue["rank"]))
            if held:
                entry[kind] = [clue["id"] for clue in held] if kind == "bursts" else [
                    {key: value for key, value in clue.items()
                     if key not in ("disposition", "candidate_id", "selected", "reason", "reask")} for clue in held]
    write_json(directory / "recall.json", doc)
    return doc


def _reask_clues(doc: Recall, cues: Sequence[SourceCue] | None, directory: Path, *, ask: Callable[[str], str],
                 selector: Selector | None, kinds: Sequence[str] = CLUE_KINDS) -> Recall:
    """Re-ask about each unresolved clue of `kinds` alone. Only a failed call is retried in the next round."""
    from src.autoslice.semantic_candidate_selector import LlmCallError

    def pending(kind: str) -> list[dict[str, Any]]:
        kept: dict[str, Any] = doc.get(f"{kind[:-1]}_reask") or {}  # type: ignore[assignment]
        done = [*(kept.get("asked") or []), *(kept.get("covered") or [])]
        return [clue for clue in doc.get(kind) or []
                if clue["disposition"] == BURST_UNANSWERED and clue["id"] not in done]

    todo = {kind: clues for kind in kinds if (clues := pending(kind))}
    if not todo:
        return doc
    if cues is None:
        cues = _cues(directory)
    focus = _focus(cues, _danmaku(directory))
    xml = directory / "source.xml"
    pool, known = list(doc["input_pool"]), {e["cid"] for e in doc["input_pool"]}
    for kind, clues in todo.items():
        reask_key = f"{kind[:-1]}_reask"
        kept = doc.get(reask_key) or {}
        asked, no_lines = list(kept.get("asked") or []), list(kept.get("no_lines") or [])
        covered = list(kept.get("covered") or [])
        answers, failed = dict(kept.get("answers") or {}), {}
        for clue in clues:                       # in the clues' own order (recording order); the pool grows as they are asked
            clue_id = clue["id"]
            if any(_holds(entry, clue, kind) for entry in pool):     # an earlier question of this round already brought one in
                covered.append(clue_id)
                continue
            lo, hi = int(clue["start_ms"]) - CLUE_REASK_BEFORE_MS, int(clue["end_ms"]) + BURST_HINT_AFTER_MS
            near = [c for c in cues if c.source_end_ms > lo and c.source_start_ms < hi]
            if not near:
                asked.append(clue_id)
                no_lines.append(clue_id)
                continue
            hints = _clue_hints([clue], []) if kind == "bursts" else _clue_hints([], [clue])
            try:
                found, diagnostics = (selector or default_selector())(
                    near, llm_call=ask, max_candidates=3, danmaku_xml=xml if xml.exists() else None,
                    **hints, **focus)
            except (RecallCallError, LlmCallError) as exc:
                failed[clue_id] = f"{type(exc).__name__}: {str(exc)[:300]}"
                continue
            asked.append(clue_id)
            for candidate in found:
                entry = _entry(candidate, doc["source"], diagnostics)
                if entry["cid"] not in known and _holds(entry, clue, kind):
                    pool.append(entry)
                    known.add(entry["cid"])
            if answer := (diagnostics.get(f"{kind[:-1]}_answers") or {}).get(clue_id):
                answers[clue_id] = answer
        doc[reask_key] = {"asked": asked, "answers": answers, "no_lines": no_lines, "failed": failed, "covered": covered}
    return _settle_clues(Recall(**{**doc, "input_pool": pool}), directory)


def _read_saved_voices(directory: Path) -> core_draws.Voices | None:
    pred_path = directory / "voiceprint/pred.json"
    if not pred_path.is_file():
        return None
    try:
        preds = json.loads(pred_path.read_text(encoding="utf-8")).get("predictions") or []
        units_path = directory / "voiceprint/units.json"
        if units_path.is_file():
            units = json.loads(units_path.read_text(encoding="utf-8")).get("units") or []
            if units:
                return discover_voices.host_prob(units, preds)
        return {str(r["id"]): float((r.get("probs") or {}).get(channel.HOST, 0.0)) for r in preds if isinstance(r, Mapping) and r.get("ok") and "id" in r}
    except (OSError, ValueError):
        return None


def _ensure_voiceprint(doc: Recall, prepared: Prepared, directory: Path,
                       hear: discover_voices.Hear | None) -> tuple[Recall, core_draws.Voices | None]:
    if not core_draws.has_stories() or hear is None:
        return doc, None
    if not core_draws.pending(doc["input_pool"]) and (directory / "voiceprint/pred.json").is_file():
        return doc, _read_saved_voices(directory)
    timed = _cues(directory)
    wanted = {str(c) for e in doc["input_pool"] if e.get("kind") == "talk" for c in e["cue_ids"]}
    heard = hear(prepared, directory, {c.cue_id: (c.source_start_ms, c.source_end_ms) for c in timed if c.cue_id in wanted})
    voices = heard["host_prob"]
    doc["voiceprint"] = {"note": heard["note"], "lines": len(voices or {})}  # type: ignore[typeddict-unknown-key]
    write_json(directory / "recall.json", doc)
    return doc, voices


def _with_draws(doc: Recall, prepared: Prepared, directory: Path, ask: core_draws.Ask,
                hear: discover_voices.Hear | None, *, voices: core_draws.Voices | None = None,
                peer_guests: Collection[str] | None = None, is_multi_state: bool = False) -> Recall:
    if core_draws.pending(doc["input_pool"], peer_guests=peer_guests, is_multi_state=is_multi_state):
        cues = {c.cue_id: (c.source_start_ms, c.text) for c in _cues(directory)} if core_draws.has_stories() else None
        if voices is None and core_draws.has_stories() and hear is not None:
            doc, voices = _ensure_voiceprint(doc, prepared, directory, hear)
        core_draws.label(doc["input_pool"], ask, cues, voices, peer_guests=peer_guests, is_multi_state=is_multi_state)
        write_json(directory / "recall.json", doc)
    return doc


def label_segment_draws(prepared: Prepared, directory: Path, ask: core_draws.Ask, *,
                        peer_guests: Collection[str] | None, is_multi_state: bool = False) -> list[dict[str, Any]]:
    doc = load_recall(directory, prepared)
    if doc is None:
        return []
    doc = _with_draws(
        doc, prepared, directory, ask, None, voices=_read_saved_voices(directory),
        peer_guests=peer_guests, is_multi_state=is_multi_state,
    )
    return [dict(e, cid=lane_cid(e["candidate_id"], prepared["segment"])) for e in doc["input_pool"]]


@dataclass(frozen=True)
class Seating:
    seated: list[dict[str, Any]]
    rejected: list[dict[str, Any]]
    policy: dict[str, Any]


def _span(entry: Mapping[str, Any]) -> tuple[str, int, int]:
    return str(entry["source"]["name"]), int(entry["start_ms"]), int(entry["end_ms"])


def _topic_piece_span(member: Mapping[str, Any]) -> tuple[str, int, int]:
    name = str(member["source"]["name"])
    tc = member.get("topic_cut")
    if isinstance(tc, Mapping):
        if isinstance(tc.get("start_ms"), int) and isinstance(tc.get("end_ms"), int):
            return name, int(tc["start_ms"]), int(tc["end_ms"])
        s_c, e_c, src_dir = tc.get("start_cue"), tc.get("end_cue"), (member.get("source") or {}).get("directory")
        if isinstance(s_c, int) and isinstance(e_c, int) and src_dir and (srt_p := Path(str(src_dir)) / "bcut.srt").is_file():
            by_id = {c["id"]: c for c in parse_srt(srt_p.read_text(encoding="utf-8"))}
            if s_c in by_id and e_c in by_id:
                return name, round(float(by_id[s_c]["start_s"]) * 1000), round(float(by_id[e_c]["end_s"]) * 1000)
    return _span(member)


def _spans(entry: Mapping[str, Any]) -> list[tuple[str, int, int]]:
    members = entry.get("topic_members")
    return [_topic_piece_span(m) for m in members] if members else [_span(entry)]


def _union_ms(spans: Sequence[tuple[str, int, int]]) -> int:
    union: list[list[Any]] = []
    for name, start, end in sorted(spans):
        if union and union[-1][0] == name and start < union[-1][2]:
            union[-1][2] = max(union[-1][2], end)
        else:
            union.append([name, start, end])
    return sum(end - start for _, start, end in union)


def _topic_length_ms(*entries: Mapping[str, Any]) -> int:
    return _union_ms([_topic_piece_span(p) for e in entries for p in (e.get("topic_members") or [e])])


def _length_ms(*entries: Mapping[str, Any]) -> int:
    return _union_ms([span for entry in entries for span in _spans(entry)])


def _with_lead_in(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    if not entry.get("lead_in"):
        return entry
    return dict(entry, topic_members=sorted([*entry["lead_in"], entry], key=_span),
                topic_theme=entry.get("topic_theme") or str(entry.get("hook", "")),
                topic_why=entry.get("topic_why") or str(entry["lead_in"][0].get("hook", "")))


def _overlaps(entry: Mapping[str, Any], taken: Sequence[tuple[str, int, int]], *, exempt: bool = False) -> bool:
    return discover_overlap.overlaps_taken(entry, _spans(entry), taken, exempt_min_duration=exempt)


def _fold_topics(marked: list[Mapping[str, Any]], ranked: list[Mapping[str, Any]], reject: Callable[..., None],
                 unleading: set[str], *, peer_guests: Collection[str] | None = None,
                 is_multi_state: bool = False) -> None:
    """Fold same-topic candidates into one seat under [CLIP_MIN_SECONDS, CLIP_MAX_SECONDS] with subset seam safety."""
    by_topic: dict[str, list[Mapping[str, Any]]] = {}
    cut = [e for e in ranked if core_draws.must_cut(e, peer_guests=peer_guests, is_multi_state=is_multi_state)]
    for entry in [*marked, *(e for e in cut if not core_draws.takes_seat(e, peer_guests=peer_guests, is_multi_state=is_multi_state)),
                  *(e for e in cut if core_draws.takes_seat(e, peer_guests=peer_guests, is_multi_state=is_multi_state)),
                  *(e for e in ranked if not core_draws.must_cut(e, peer_guests=peer_guests, is_multi_state=is_multi_state))]:
        if entry.get("topic") and str(entry["cid"]) not in unleading:
            by_topic.setdefault(str(entry["topic"]), []).append(entry)
    min_ms = round(CLIP_MIN_SECONDS * 1000)
    for members in by_topic.values():
        lead, folded = members[0], [m for m in members[1:] if not any(m is e for e in marked)]
        taken, fold_rej, cap_rej = [lead], [], []
        for member in folded:
            length_ms = _topic_length_ms(*taken, member)
            if length_ms <= CLIP_MAX_SECONDS * 1000:
                taken.append(member)
                fold_rej.append((member, f"same matter as {lead['cid']}: made as one clip with it"))
            else:
                cap_rej.append((member, f"same matter as {lead['cid']}: not made (joined with it the clip would be "
                                        f"{length_ms // 1000} s, over {CLIP_MAX_SECONDS:.0f} s)"))
        if len(taken) > 1:
            pieces = sorted((piece for e in taken for piece in e.get("topic_members") or [e]), key=_topic_piece_span)
            verified = {(str(p[0]), str(p[1])) for pc in pieces for p in (pc.get("topic_verified_seams") or []) if len(p) == 2}
            seams_ok = (not verified) or all((str(pieces[i]["cid"]), str(pieces[i + 1]["cid"])) in verified for i in range(len(pieces) - 1))
            if (any(p.get("topic_cut") for p in pieces) and _topic_length_ms(*taken) < min_ms) or not seams_ok:
                continue
            for member, detail in [*fold_rej, *cap_rej]:
                ranked[:] = [e for e in ranked if e is not member]
                reject(member, SAME_TOPIC, detail)
            home = marked if any(lead is e for e in marked) else ranked
            home[next(i for i, e in enumerate(home) if e is lead)] = dict(lead, topic_members=pieces)
        elif cap_rej:
            for member, detail in cap_rej:
                ranked[:] = [e for e in ranked if e is not member]
                reject(member, SAME_TOPIC, detail)


def quality(entry: Mapping[str, Any]) -> float:
    return float(entry["selection_scorecard"]["effective_score"])


def _rank(entry: Mapping[str, Any], *, peer_guests: Collection[str] | None = None,
          is_multi_state: bool = False) -> tuple[bool, int, int, float, float, float, str]:
    tier, _, confidence, cid = selection_rank_key(entry)
    pts = core_draws.content(entry, peer_guests=peer_guests, is_multi_state=is_multi_state) + core_draws.burst_points(entry) + discover_title_pitch.pitch_points(cast(Any, entry))
    return tier >= 3, *discover_title_pitch.seat_rank_tuple(cast(Any, entry)), -pts, -quality(entry), confidence, cid


def _admitted(pool: Sequence[Mapping[str, Any]], done: set[str], lowest: float,
              reject: Callable[..., None], *, peer_guests: Collection[str] | None = None,
              is_multi_state: bool = False) -> list[Mapping[str, Any]]:
    eligible, least = [], core_draws.floor()
    for entry in pool:
        if entry["cid"] in done:
            continue
        confidence = entry.get("confidence")
        if entry.get("kind") != "talk":
            reject(entry, NOT_TALK, f"kind={entry.get('kind')}: the song lane is not discover's")
        elif not isinstance(confidence, (int, float)) or confidence < lowest:
            reject(entry, BELOW_MIN_CONFIDENCE, f"confidence={confidence}, lowest {lowest}")
        elif (admission := selection_scorecard_production_admission(entry.get("selection_scorecard"))).get("status") != "ADMIT":
            reject(entry, ADMISSION_HOLD, f"{admission.get('reason_code')}: {admission.get('reason', '')}"[:200])
        elif (closed := core_draws.gate(entry)) is not None:
            reject(entry, *closed)
        elif least is not None and core_draws.content(entry, peer_guests=peer_guests, is_multi_state=is_multi_state) < least and not core_draws.must_cut(entry, peer_guests=peer_guests, is_multi_state=is_multi_state) and not discover_title_pitch.rescues_content_floor(cast(Any, entry)):
            reject(entry, BELOW_MIN_CONTENT, f"content points {core_draws.content(entry, peer_guests=peer_guests, is_multi_state=is_multi_state)}, lowest {least} "
                                             f"(effective_score {quality(entry)} does not count)")
        elif not core_draws.must_cut(entry, peer_guests=peer_guests, is_multi_state=is_multi_state) and (uncompelling := discover_title_pitch.gate(cast(Any, entry), cast(Any, pool))) is not None:
            reject(entry, *uncompelling)
        else:
            eligible.append(entry)
    return eligible


def _seated_cids(seating: Seating) -> set[str]:
    return {str(m["cid"]) for e in seating.seated for m in [e, *(e.get("topic_members") or [])]}


def burst_swaps(date: str, pool: Sequence[Mapping[str, Any]], built: Sequence[Mapping[str, Any]],
                seating: Seating, *, peer_guests: Collection[str] | None = None,
                is_multi_state: bool = False) -> dict[str, list[str]]:
    if not any(e.get("bursts") for e in pool):
        return {"in": [], "out": []}
    plain = seat_day(date, [{k: v for k, v in e.items() if k != "bursts"} for e in pool], built, peer_guests=peer_guests, is_multi_state=is_multi_state)
    now, then = _seated_cids(seating), _seated_cids(plain)
    return {"in": sorted(now - then), "out": sorted(then - now)}


def clue_funnel(segments: Sequence[Mapping[str, Any]], pool: Sequence[Mapping[str, Any]], seating: Seating | None,
                made: set[str], kind: str = "bursts") -> list[dict[str, Any]]:
    """Report the furthest stage reached by each clue or the reason it was left out."""
    seated = _seated_cids(seating) if seating is not None else set()
    why = {str(r["cid"]): r for r in seating.rejected} if seating is not None else {}

    def reach(entry: Mapping[str, Any]) -> tuple[int, str, str]:
        cid = str(entry["cid"])
        if cid in made:
            return 4, BURST_MADE, ""
        if cid in seated:
            return 3, BURST_SEATED, ""
        if seating is None:
            return 0, BURST_IN_CANDIDATE, ""
        rejection = why.get(cid, {})
        past = rejection.get("reason") in (QUOTA_FULL, OVERLAPS_SEATED, SAME_TOPIC, EXTRA_SEAT_BELOW_SCORE)
        return (2 if past else 1), BURST_PAST_GATE if past else BURST_GATED, str(rejection.get("reason", ""))

    rows = []
    for rec in segments:
        for clue in rec.get(kind) or []:
            row = {"segment": rec["name"], "id": clue["id"], "start_ms": clue["start_ms"], "end_ms": clue["end_ms"],
                   "stage": clue["disposition"], "cid": None, "why": clue.get("reason", "")}
            if kind == "bursts":
                row["count"] = clue["count"]
            holders = [e for e in pool if _span(e)[0] == rec["name"] and any(
                (held["id"] if kind == "beats" else held) == clue["id"] for held in e.get(kind, []))]
            if clue["disposition"] == BURST_IN_CANDIDATE and holders:
                best = max(holders, key=reach)
                _, stage, reason = reach(best)
                row.update(stage=stage, cid=best["cid"], why=reason)
            rows.append(row)
    return rows


burst_funnel = clue_funnel  # The original burst-only callers use the default kind.


def seat_day(date: str, pool: Sequence[Mapping[str, Any]], built: Sequence[Mapping[str, Any]], *,
             peer_guests: Collection[str] | None = None, is_multi_state: bool = False) -> Seating:
    """Seat the day's free quota slots, unfolding failed topic leads and enforcing `peer_guests` on collab draws."""
    unleading: set[str] = set()
    while True:
        seating = _seat_once(date, pool, built, unleading, peer_guests=peer_guests, is_multi_state=is_multi_state)
        seated = {str(e["cid"]) for e in seating.seated}
        failed = {str(e["cid"]) for e in pool if e.get("topic") and str(e["cid"]) not in seated | unleading
                  and any(r["cid"] == e["cid"] and r["reason"] != SAME_TOPIC for r in seating.rejected)
                  and any(r["reason"] == SAME_TOPIC and r["detail"].startswith(f"same matter as {e['cid']}:") for r in seating.rejected)}
        if not failed:
            return seating
        unleading |= failed


def _seat_once(date: str, pool: Sequence[Mapping[str, Any]], built: Sequence[Mapping[str, Any]], unleading: set[str], *,
               peer_guests: Collection[str] | None = None, is_multi_state: bool = False) -> Seating:
    pool = [_with_lead_in(e) for e in pool]
    if not is_date(date):
        raise DiscoverError("BAD_DATE", f"{date!r} is not YYYY-MM-DD")
    cfg = rules("discover")
    grant = resolve_quota_grant(date, "talk")
    live = [b for b in built if not b.get("released")]         # the clips that can still be published hold the seats
    slots = max(0, grant.cap - len(live))
    policy: dict[str, Any] = {"scope": "talk", "cap": grant.cap, "extra_slot_min_score": grant.extra_slot_min_score,
                              "policy_source": grant.source, "built": len(built), "free_seats": slots,
                              **({"released": {str(b["cid"]): str(b["released"]) for b in built if b.get("released")}}
                                 if len(live) != len(built) else {})}
    rejected: list[dict[str, Any]] = []

    def reject(entry: Mapping[str, Any], reason: str, detail: str = "") -> None:
        name, start, end = _span(entry)
        rejected.append({"cid": entry["cid"], "candidate_id": entry["candidate_id"], "segment": name, "start_ms": start,
                         "end_ms": end, "reason": reason, "detail": detail, "hook": str(entry.get("hook", ""))[:80]})

    # a built clip joined from several candidates (`covers`) holds every one of them: none is seated again
    done = {str(b["cid"]) for b in built} | {str(c["cid"]) for b in built for c in b.get("covers", [])}
    taken = list(built_spans := [(str(c["segment"]), int(c["start_ms"]), int(c["end_ms"])) for b in built for c in b.get("covers") or [b]])
    per_segment = Counter(str(b["segment"]) for b in live)
    seated: list[dict[str, Any]] = []
    marked: list[Mapping[str, Any]] = [e for e in pool if e.get("owner_mark") and str(e["cid"]) not in done]
    ranked = sorted(_admitted([e for e in pool if not any(e is m for m in marked)], done, float(cfg["min_confidence"]), reject, peer_guests=peer_guests, is_multi_state=is_multi_state),
                    key=lambda e: _rank(e, peer_guests=peer_guests, is_multi_state=is_multi_state))
    _fold_topics(marked, ranked, reject, unleading, peer_guests=peer_guests, is_multi_state=is_multi_state)
    for entry in marked:
        if _overlaps(entry, taken, exempt=True):
            reject(entry, OWNER_MARK_ALREADY_BUILT, "a built or seated clip of the same recording already covers the mark")
        elif entry.get("kind") != "talk":
            reject(entry, OWNER_MARK_NOT_TALK, f"kind={entry.get('kind')}: marked, but the song lane is not discover's")
        else:
            seated.append(dict(entry, seat_reason=OWNER_MARK))
            taken.extend(_spans(entry))
    policy["owner_marked"] = len(seated)
    seated_cut = [e for e in ranked if core_draws.must_cut(e, peer_guests=peer_guests, is_multi_state=is_multi_state)]
    for entry in seated_cut:
        ranked.remove(entry)
    for entry in [e for e in seated_cut if not core_draws.takes_seat(e, peer_guests=peer_guests, is_multi_state=is_multi_state)]:
        if _overlaps(entry, taken, exempt=True):
            reject(entry, OVERLAPS_SEATED, "overlaps a seated or built candidate of the same recording")
        else:
            seated.append(dict(entry, seat_reason=MUST_CUT, must_cut=core_draws.must_cut(entry, peer_guests=peer_guests, is_multi_state=is_multi_state)))
            taken.extend(_spans(entry))
    owner_seats = len(seated)
    policy["must_cut"] = owner_seats - policy["owner_marked"]
    for entry in [e for e in seated_cut if core_draws.takes_seat(e, peer_guests=peer_guests, is_multi_state=is_multi_state)]:
        if _overlaps(entry, taken, exempt=True):
            reject(entry, OVERLAPS_SEATED, "overlaps a seated or built candidate of the same recording")
        elif len(seated) - owner_seats >= slots:
            reject(entry, QUOTA_FULL, f"must-cut {core_draws.must_cut(entry, peer_guests=peer_guests, is_multi_state=is_multi_state)} takes a seat: {grant.cap} seats on {date} "
                                      f"({grant.source}), {len(live)} already built")
        else:
            seated.append(dict(entry, seat_reason=MUST_CUT, must_cut=core_draws.must_cut(entry, peer_guests=peer_guests, is_multi_state=is_multi_state)))
            taken.extend(_spans(entry))
            per_segment[_span(entry)[0]] += 1
    policy["must_cut_seated"] = len(seated) - owner_seats

    def extra_seat_ok(entry: Mapping[str, Any]) -> bool:
        gate = grant.extra_slot_min_score          # seats past the base seats (grant.base_cap) exist only where a dated authority made them
        if gate is None or len(live) + len(seated) - owner_seats + 1 <= grant.base_cap:
            return True
        return bool(selection_scorecard_is_valid(entry.get("selection_scorecard")) and quality(entry) >= gate)

    def seat(entry: Mapping[str, Any]) -> None:
        seated.append(dict(entry))
        taken.extend(_spans(entry))
        per_segment[_span(entry)[0]] += 1

    pitched = any(isinstance(e.get("title_pitch"), Mapping) for e in pool)
    deferred = []
    for entry in ranked:
        if _overlaps(entry, taken):
            reject(entry, OVERLAPS_SEATED, "overlaps a seated or built candidate of the same recording")
        elif len(seated) - owner_seats < slots and (pitched or per_segment[_span(entry)[0]] < int(cfg["per_segment_soft_cap"])) and extra_seat_ok(entry):
            seat(entry)
        else:
            deferred.append(entry)
    for entry in deferred:                           # the per-recording limit is soft: slack is refilled in rank order
        if _overlaps(entry, taken):
            reject(entry, OVERLAPS_SEATED, "overlaps a seated or built candidate of the same recording")
        elif len(seated) - owner_seats >= slots:
            reject(entry, QUOTA_FULL, f"{grant.cap} seats on {date} ({grant.source}), {len(live)} already built")
        elif extra_seat_ok(entry):
            seat(entry)
        else:
            reject(entry, EXTRA_SEAT_BELOW_SCORE, f"seat {len(live) + len(seated) - owner_seats + 1} needs score >= {grant.extra_slot_min_score}")
    return Seating(seated=discover_overlap.attach_seat_bounds(seated, built_spans, _spans), rejected=rejected, policy=policy)
