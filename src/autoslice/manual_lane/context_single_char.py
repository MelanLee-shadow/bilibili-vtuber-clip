"""Single source of truth for single-character utterances verified as complete turns in dialogue context.

Raw ASR single-character cues are often shattered half-words (e.g. a trailing syllable split across a pause),
which `subtitle_validation` rejects (`SRT_SINGLE_CJK_CHARACTER`) and `normalize.join_lone_chars` merges or drops.
However, when a context-aware adjudicator (Step 3 dialogue-context agent, Step 4 multi-voice context listener,
or owner import) explicitly confirms that a single character is a complete standalone utterance in its surrounding
context (such as a countdown beat, a direct single-character answer to a question, or a standalone callout), it is
recorded here by timestamp and text so shaping, renumbering, packaging, and release validation all preserve it
at its true spoken time without cross-silence concatenation or character-whitelist patches.
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from . import text_overlap

if TYPE_CHECKING:
    from .subtitle_track import TrackCue

STEP3_PATH = "subs/context_verified_singles.json"
STEP4_PATH = "speaker/context_verified_singles.json"
TIME_TOLERANCE_S = 0.35


class VerifiedSingle(TypedDict):
    start_s: float
    end_s: float
    text: str
    basis: str


def _write(path: Path, rows: Sequence[VerifiedSingle]) -> None:
    from .step_io import _write_atomic

    cleaned = [
        VerifiedSingle(
            start_s=round(float(r["start_s"]), 3),
            end_s=round(float(r["end_s"]), 3),
            text=str(r["text"]).strip(),
            basis=str(r["basis"]).strip(),
        )
        for r in rows
        if len(text_overlap.key(str(r["text"]))) == 1
    ]
    if not cleaned:
        path.unlink(missing_ok=True)
        return
    _write_atomic(path, json.dumps(cleaned, ensure_ascii=False, indent=1) + "\n")


def record_step3(clip_dir: Path, rows: Sequence[VerifiedSingle]) -> None:
    _write(clip_dir / STEP3_PATH, rows)


def record_step4(clip_dir: Path, rows: Sequence[VerifiedSingle]) -> None:
    _write(clip_dir / STEP4_PATH, rows)


def load_all(clip_dir: Path | None) -> list[VerifiedSingle]:
    if clip_dir is None:
        return []
    out: list[VerifiedSingle] = []
    for rel in (STEP3_PATH, STEP4_PATH):
        p = clip_dir / rel
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                out.extend(cast("list[VerifiedSingle]", [r for r in raw if isinstance(r, dict)]))
    return out


def verified_cue_numbers(clip_dir: Path | None, cues: Sequence[TrackCue]) -> set[int]:
    """1-based cue numbers in `cues` confirmed as complete standalone single-character utterances in context."""
    from .subtitle_track import plain_text

    stored = load_all(clip_dir)
    out: set[int] = set()
    for idx, cue in enumerate(cues, 1):
        txt = plain_text(str(cue.get("text") or ""))
        key = text_overlap.key(txt)
        if len(key) != 1:
            continue
        if cue.get("context_verified") is True or cue.get("_cv") is True:
            out.add(idx)
            continue
        s0 = float(cue["start_s"])
        e0 = float(cue["end_s"])
        if any(
            text_overlap.key(r["text"]) == key
            and min(e0, float(r["end_s"])) > max(s0, float(r["start_s"])) - TIME_TOLERANCE_S
            for r in stored
        ):
            out.add(idx)
    return out
