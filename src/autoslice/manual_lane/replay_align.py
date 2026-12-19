"""Where a surviving recording sits inside the official replay: audio anchors, the wall-clock mapping they give, and when it is refused.

The replay has the stream's whole content and a clock of its own: its position `r` and the wall clock `w` differ by an offset that
drifts slowly (2.5 s over 69 min on) and that jumps where the replay swallowed seconds (4.3 s between two segments on
).  A surviving CONTINUOUS recording (docs/pipeline/10-source-recording.md) puts a known wall time on every second of its
audio, so finding a stretch of it in the replay gives an anchor `(wall, replay)`.  Two anchors that bracket a span interpolate it;
a third that is off their line, or a pair whose offsets change faster than the replay is known to drift, says the replay swallowed
something between them: then no single mapping is made, and each piece of the span is named only from an anchor close enough to
promise its name (`piece_offset`).  A FRAGMENTED recording has a continuous opening only (`continuous_prefix`); past it, its
media offset is not a wall offset and it gives no anchor.

Audio is 8 kHz mono; a stretch is found by normalised cross-correlation.  A hit counts only when it is high and its best rival is
far below it.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from .head_seek import input_seek, seek_point
from .lane_rules import rules as lane_rules
from .replay_rescue_config import SECTION, Rules

SR = 8000
BLOCK_S = 600.0                    # a search is cut into blocks of this many seconds (memory: the FFT is of block + template)
GLOBAL_STEP = 1.0


class MediaTimeout(Exception):
    """ffmpeg or ffprobe did not finish in the time lane_rules allows: the attempt fails (and is retried, within `max_attempts`)."""


class AlignError(Exception):
    """A mapping that cannot be made, or a piece that cannot be named: `code` is the reason the report carries."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def pcm(path: str, start: float = 0.0, duration: float | None = None) -> np.ndarray:
    """The audio of `path` (from `start`, for `duration` seconds) as 8 kHz mono float32: sample n is the sound at `start + n / SR` on the file's own
    clock.  No input-side seek is made in the head of the file (`head_seek`): the part before `start` is dropped after decoding."""
    start = max(start, 0.0)
    point = seek_point(start)
    command = ["ffmpeg", "-nostdin", "-v", "error", *input_seek(point), "-i", path]
    if start > point:
        command += ["-ss", f"{start - point:.3f}"]
    if duration is not None:
        command += ["-t", f"{duration:.3f}"]
    limit = float(lane_rules(SECTION)["media_timeout_s"])      # type: ignore[arg-type]
    try:
        run = subprocess.run([*command, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, check=False, timeout=limit)
    except subprocess.TimeoutExpired as exc:
        raise MediaTimeout(f"ffmpeg reading the audio of {path} did not finish within {limit:.0f} s") from exc
    if run.returncode != 0:
        raise AlignError("AUDIO_DECODE_FAILED", f"{path}: {run.stderr.decode('utf-8', 'replace')[-200:]}")
    return np.frombuffer(run.stdout, dtype=np.int16).astype(np.float32)


@dataclass(frozen=True)
class Hit:
    at: float          # seconds from the start of the searched signal
    ncc: float
    rival: float       # the best correlation at least one second away from the hit


def _ncc(template: np.ndarray, block: np.ndarray) -> np.ndarray:
    n = len(template)
    size = 1 << (len(block) + n - 1).bit_length()
    t = (template - template.mean()) / (template.std() + 1e-9)
    corr = np.fft.irfft(np.fft.rfft(block, size) * np.conj(np.fft.rfft(t, size)), size)[: len(block) - n + 1]
    wide = block.astype(np.float64)
    c1, c2 = np.concatenate([[0.0], np.cumsum(wide)]), np.concatenate([[0.0], np.cumsum(wide * wide)])
    mean = (c1[n:] - c1[:-n]) / n
    var = np.maximum((c2[n:] - c2[:-n]) / n - mean * mean, 1e-9)
    return np.asarray(corr / (n * np.sqrt(var)))


def locate(template: np.ndarray, signal: np.ndarray, lo: float = 0.0, hi: float | None = None) -> Hit | None:
    """The best place of `template` in `signal[lo:hi]` (seconds), searched block by block; None when the signal is shorter."""
    first = int(max(lo, 0.0) * SR)
    last = len(signal) if hi is None else min(len(signal), int(hi * SR))
    n = len(template)
    if last - first < n or template.std() < 1e-3:
        return None
    pieces: list[tuple[int, np.ndarray]] = []
    block = int(BLOCK_S * SR)
    for start in range(first, last - n + 1, block):
        part = signal[start: min(last, start + block + n - 1)]
        pieces.append((start, _ncc(template, part)))
    best = max(((s + int(np.argmax(c)), float(c.max())) for s, c in pieces), key=lambda x: x[1])
    rival = 0.0
    for s, c in pieces:
        cut = c.copy()
        near = best[0] - s
        cut[max(0, near - SR): max(0, near + SR + 1)] = -1.0
        rival = max(rival, float(cut.max()) if len(cut) else 0.0)
    return Hit(best[0] / SR, best[1], rival)


@dataclass(frozen=True)
class Anchor:
    """A stretch of a recording found in the replay: its wall time and its replay position."""
    stem: str
    t_in_file: float
    wall: float
    replay: float
    ncc: float
    rival: float
    length: float = 0.0          # seconds of the replay (from `replay`) the template matched over: the offset is proven across all of it

    @property
    def offset(self) -> float:
        return self.wall - self.replay


def _accept(hit: Hit | None, rules: Rules) -> bool:
    return hit is not None and hit.ncc >= rules.anchor_min_ncc and hit.rival <= rules.anchor_peak_ratio * hit.ncc


def find_anchor(replay: np.ndarray, audio: np.ndarray, *, stem: str, start_wall: float, t: float, length: float,
                rules: Rules, expect: float | None, window: float) -> Anchor | None:
    """The stretch `[t, t+length)` of a recording's `audio` (a recording that starts at `start_wall`) in `replay`.  `expect` is the replay
    position it should be near (searched ±`window`); None searches the whole replay."""
    template = audio[int(t * SR): int((t + length) * SR)]
    if len(template) < length * SR * 0.9:
        return None
    lo, hi = (0.0, None) if expect is None else (max(0.0, expect - window), expect + window + length)
    hit = locate(template, replay, lo, hi)
    if not _accept(hit, rules):
        return None
    assert hit is not None
    return Anchor(stem, round(t, 3), start_wall + t, round(hit.at, 4), round(hit.ncc, 3), round(hit.rival, 3), round(length, 3))


@dataclass(frozen=True)
class Prefix:
    """How much of a FRAGMENTED recording's opening is one wall-clock stretch (its media offset is its wall offset), measured against
    the replay: `seconds` of it, with the anchors at its start and end."""
    stem: str
    seconds: float
    anchors: tuple[Anchor, ...]


def continuous_prefix(replay: np.ndarray, audio: np.ndarray, *, stem: str, start_wall: float, rules: Rules, expect: float | None,
                      window: float) -> Prefix:
    """Walk a recording from its start in `scan_step_s` steps: a window is continuous when it sits in the replay exactly where the
    first one's offset puts it (±`scan_offset_tolerance_s`).  The walk stops at the first window that does not; nothing after it is
    claimed, however well a later window matches."""
    first = find_anchor(replay, audio, stem=stem, start_wall=start_wall, t=1.0, length=rules.scan_window_s, rules=rules,
                        expect=expect, window=window)
    if first is None:
        return Prefix(stem, 0.0, ())
    last, t = first, 1.0
    total = len(audio) / SR
    while t + rules.scan_step_s + rules.scan_window_s <= total:
        t += rules.scan_step_s
        found = find_anchor(replay, audio, stem=stem, start_wall=start_wall, t=t, length=rules.scan_window_s, rules=rules,
                            expect=first.replay + (t - 1.0), window=rules.scan_offset_tolerance_s + 1.0)
        if found is None or abs(found.offset - first.offset) > rules.scan_offset_tolerance_s:
            break
        last = found
    # a window that matched proves its first step, not all of its length (a window may hold a second of the next patch): claim one step
    return Prefix(stem, round(last.t_in_file + rules.scan_step_s, 3), (first, last) if last is not first else (first,))


@dataclass(frozen=True)
class Mapping:
    """wall = replay + offset0 + rate * (replay - r0), from the anchors in `anchors` (a straight line through their offsets)."""
    r0: float
    offset0: float
    rate: float
    residual: float
    anchors: tuple[Anchor, ...] = field(default=())

    def wall(self, replay: float) -> float:
        return replay + self.offset0 + self.rate * (replay - self.r0)

    def replay_at(self, wall: float) -> float:
        return (wall - self.offset0 + self.rate * self.r0) / (1.0 + self.rate)


def fit_single(anchors: Sequence[Anchor], rules: Rules) -> Mapping:
    """One straight line through the anchors' offsets, or the refusal: fewer than two anchors, a line steeper than the replay is known
    to drift (`max_drift_rate`), or an anchor off the line by more than `residual_tolerance_s` - the replay swallowed seconds between
    them, and what lies between cannot be named from either side by one mapping."""
    ordered = sorted(anchors, key=lambda a: a.replay)
    if len(ordered) < 2 or ordered[-1].replay - ordered[0].replay < rules.scan_step_s:
        raise AlignError("ANCHORS_ONE_SIDED", f"{len(ordered)} anchor(s): a span needs one on each side")
    x = np.array([a.replay for a in ordered])
    y = np.array([a.offset for a in ordered])
    rate, intercept = np.polyfit(x - x[0], y, 1)
    residual = float(np.max(np.abs(y - (intercept + rate * (x - x[0])))))
    if abs(rate) > rules.max_drift_rate:
        raise AlignError("ANCHORS_DISAGREE", f"offset changes {y[-1] - y[0]:+.2f} s over {x[-1] - x[0]:.0f} s of replay "
                         f"(rate {rate:+.2e}, more than {rules.max_drift_rate:g}): the replay swallowed seconds between the anchors")
    if residual > rules.residual_tolerance_s:
        raise AlignError("ANCHORS_DISAGREE", f"an anchor is {residual:.2f} s off the line through the others (more than "
                         f"{rules.residual_tolerance_s:g}): the replay swallowed seconds between them")
    return Mapping(float(x[0]), float(intercept), float(rate), residual, tuple(ordered))


def _gap_to(anchor: Anchor, at: float) -> float:
    """How far `at` (replay seconds) lies from the stretch of the replay the anchor proved (its window), 0 inside it."""
    return max(anchor.replay - at, at - (anchor.replay + anchor.length), 0.0)


def truth_range(anchors: Sequence[Anchor], at: float, rules: Rules) -> tuple[float, float, bool]:
    """Every offset (wall minus replay) the replay may truly have at `at` given only what the anchors measured: (lowest, highest, whether
    an anchor's own window is within `scan_window_s` of `at`).  Next to an anchor the offset is that anchor's, widened by the replay's drift
    over the distance.  Between two anchors it may be anywhere from one's offset to the other's: drift and a swallowed stretch (07-25: 4.3 s
    at once) cannot be told apart, and the step may lie on either side of `at`.  (The offset is taken to move one way between two measured
    points; a drift that reverses and a step that undoes it are not modelled.)  Beyond the last anchor on one side nothing measures what
    happens after it: AlignError PIECE_NOT_ANCHORED."""
    ordered = sorted(anchors, key=lambda a: a.replay)
    before = [a for a in ordered if a.replay <= at]
    after = [a for a in ordered if a.replay >= at]
    for a in ([before[-1]] if before else []) + ([after[0]] if after else []):
        gap = _gap_to(a, at)
        if gap <= rules.scan_window_s:
            slack = rules.max_drift_rate * gap
            return a.offset - slack, a.offset + slack, True
    if not before or not after:
        raise AlignError("PIECE_NOT_ANCHORED", f"no anchor on {'the later' if before else 'the earlier'} side of replay {at:.0f} s: a swallowed stretch "
                         "beyond the last anchor would not be seen, and the piece is farther from the anchor than its own window")
    lo, hi = before[-1], after[0]
    return min(lo.offset, hi.offset), max(lo.offset, hi.offset), False


def name_bound(anchors: Sequence[Anchor], at: float, used: float, rules: Rules) -> float:
    """The most a piece named with offset `used` at replay second `at` can be off: the anchors' own error (0.3 s) plus the farthest the
    truth may be from `used` (`truth_range`).  Refused (PIECE_NOT_ANCHORED) when that is more than `name_tolerance_s`: a name is never
    declared more exact than the anchors can show.  Not the fit's residual - two anchors fit any line exactly - and not drift only: a
    swallowed stretch anywhere between the anchors moves the truth by all of the difference of their offsets."""
    low, high, _near = truth_range(anchors, at, rules)
    bound = 0.3 + max(abs(used - low), abs(high - used))
    if bound > rules.name_tolerance_s:
        raise AlignError("PIECE_NOT_ANCHORED", f"at replay {at:.0f} s the offset may be anywhere from {low:+.2f} to {high:+.2f} s (the anchors around "
                         f"it differ, or are far): a name could be {bound:.1f} s off (more than {rules.name_tolerance_s:g})")
    return bound


def piece_offset(anchors: Sequence[Anchor], first: float, last: float, rules: Rules) -> tuple[float, float, Anchor]:
    """What names a piece `[first, last]` of the replay when no single mapping exists: the offset of the anchor next to it, else the middle
    of the range the truth may lie in, and the bound `name_bound` declares for it.  Refused (a piece that does not converge is not
    landed) when that bound is more than `name_tolerance_s`.  Returns (offset, bound, the nearest anchor)."""
    if not anchors:
        raise AlignError("NO_ANCHOR", "no surviving recording could be found in the replay")
    low, high, near = truth_range(anchors, first, rules)
    nearest = min(anchors, key=lambda a: _gap_to(a, first))
    used = nearest.offset if near else (low + high) / 2
    return used, name_bound(anchors, first, used, rules), nearest
