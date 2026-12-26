"""Recognize a displayed sentence that continues into the next cue while the host speaks over it."""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from itertools import groupby
from pathlib import Path

from . import text_overlap
from .lane_rules import resolve_asr_plan
from .srt_text import SrtCue, parse_srt
from .step4_other_voices import FrameReading

# In speech a demonstrative can directly precede its classifier. Other extra
# or missing characters (negation, a reaction, a quantity) are significant.
_CLASSIFIER_ONE = re.compile(r"([这那])一(?=[个位只双把条件本张颗棵根台部座幅套首段遍场对匹辆门份句种次])")


def _line(frame: FrameReading) -> tuple[str, list[float]] | None:
    regions = frame.get("subtitle_regions", ())
    if (not frame["ok"] or not frame.get("video_playing") or frame.get("source") not in {"vision", "local_ocr"}
            or len(regions) != 1):
        return None
    word = text_overlap.key(regions[0]["text"])
    box = regions[0]["box"]
    if (len(word) < 3 or word != text_overlap.key(frame.get("video_subtitle"))
            or len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
        return None
    return word, box


def _same_band(a: list[float], b: list[float]) -> bool:
    height = min(a[3]-a[1], b[3]-b[1])
    return (max(a[3]-a[1], b[3]-b[1]) <= 1.6*height and abs(a[1]-b[1]) <= .7*height
            and (abs(a[0]-b[0]) <= .025 or abs((a[0]+a[2]) - (b[0]+b[2])) <= .07))


def _asr_pair_in_dir(asr_dir: Path) -> tuple[str, str]:
    roles_path = asr_dir / "roles.json"
    if roles_path.is_file():
        try:
            doc = json.loads(roles_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict):
            p1, p2 = str(doc.get("primary") or "").strip(), str(doc.get("secondary") or "").strip()
            if p1 and p2 and p1 != p2:
                return (p1, p2)
    p1_cfg, p2_cfg = resolve_asr_plan().step3_pair
    if (asr_dir / f"{p1_cfg}.srt").is_file() and (asr_dir / f"{p2_cfg}.srt").is_file():
        return (p1_cfg, p2_cfg)
    if (asr_dir / "bcut.srt").is_file() and (asr_dir / "jianying.srt").is_file():
        return ("bcut", "jianying")
    return (p1_cfg, p2_cfg)


def _next_speech(asr_dir: Path, following: str, original: str, start: float, end: float) -> bool:
    # A distinctive four-character run of the *other* utterance must be
    # independently audible before its cue starts, on both recognisers' clocks.
    fragments = {following[i:i+4] for i in range(len(following)-3) if following[i:i+4] not in original}
    for name in _asr_pair_in_dir(asr_dir):
        path = asr_dir / f"{name}.srt"
        if not fragments or not path.is_file():
            return False
        heard = [text_overlap.key(cue["text"]) for cue in parse_srt(path.read_text(encoding="utf-8-sig"))
                 if start <= cue["start_s"] < end and cue["end_s"] > start]
        fragments = {part for part in fragments if any(part in line for line in heard)}
    return bool(fragments)


def displayed_ending(text: str, next_text: str, cue: SrtCue, following: SrtCue,
                     frames: Sequence[FrameReading], next_frames: Sequence[FrameReading],
                     asr_dir: Path, window: float) -> bool:
    """Call only for two complete, clock-verified cues. Keep any unaccounted spoken character."""
    window = min(window, 3.0)
    end = cue["end_s"]
    if not frames or len(next_frames) < 3 or abs(end-following["start_s"]) > .1:
        return False
    original = text_overlap.key(text)
    prefix = ""
    previous = None
    for frame in sorted(frames, key=lambda f: f["t"]):
        line = _line(frame)
        if not line:
            return False
        word, box = line
        if not prefix and not original.startswith(word):
            continue
        if previous and not _same_band(previous[1], box):
            return False
        if not previous or word != previous[0]:
            if not original.startswith(prefix + word):
                return False
            prefix += word
        previous = line
    if not previous or len(prefix) <= len(previous[0]):
        return False
    tail = original[len(prefix):]
    if len(tail) < 4:
        return False
    after = sorted((f for f in next_frames if end <= f["t"] <= end + window), key=lambda f: f["t"])
    words = []
    for frame in after:
        line = _line(frame)
        if not line or not _same_band(previous[1], line[1]):
            return False
        words.append(line[0])
    groups = [(word, sum(1 for _ in hits)) for word, hits in groupby(words)]
    if len(groups) != 2 or groups[0][0] != previous[0] or groups[1][1] < 2:
        return False
    displayed = groups[1][0]
    if displayed != tail and _CLASSIFIER_ONE.sub(r"\1", displayed, count=1) != tail:
        return False
    return _next_speech(asr_dir, text_overlap.key(next_text), original, max(cue["start_s"], end-window), end)
