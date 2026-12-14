"""Name same-clip anonymous MOSS tracks from strong old-path machine cues."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal, TypeAlias, TypedDict

from .lane_rules import SpeakerInclipRules

Interval: TypeAlias = tuple[int, int]
BaselineSpan: TypeAlias = tuple[int, int, bool | None]
Fallback: TypeAlias = Literal[
    "disabled", "no_cached_tracks", "wrong_clock", "insufficient_anchors", "no_unique_host", "no_reliable_other"
]
Method: TypeAlias = Literal["fallback", "duration", "words"]


class EvidenceRow(TypedDict):
    i: int
    a: int
    b: int
    text: str
    p: float | None
    threshold: float
    words: Sequence[Interval | None]


class AnonymousTrack(TypedDict):
    duration_ms: int
    spans: Sequence[tuple[int, int, str]]


class Anchor(TypedDict):
    i: int
    cluster: str
    host: bool
    score: float
    threshold: float


class ClusterVotes(TypedDict):
    host: int
    other: int


class RowPrediction(TypedDict):
    i: int
    a: int
    b: int
    old: bool | None
    override: bool | None
    cross: bool
    eligible: bool
    method: Method
    cluster_ms: dict[str, int]
    protection: str | None


class Prediction(TypedDict):
    fallback: Fallback | None
    clock_issue: str | None
    names: dict[str, bool]
    anchors: list[Anchor]
    votes: dict[str, ClusterVotes]
    insufficient_anchors: list[str]
    rows: list[RowPrediction]
    changed: list[int]


class _Track:
    def __init__(self, intervals: Iterable[Interval]) -> None:
        self.spans: list[Interval] = []
        for a, b in sorted(intervals):
            if self.spans and a <= self.spans[-1][1]:
                start, end = self.spans[-1]
                self.spans[-1] = (start, max(end, b))
            else:
                self.spans.append((a, b))
        self.ends = [b for _, b in self.spans]

    def overlap(self, a: int, b: int) -> int:
        total = 0
        for i in range(bisect_right(self.ends, a), len(self.spans)):
            start, end = self.spans[i]
            if start >= b:
                break
            total += min(b, end) - max(a, start)
        return total


def _invalid_clock(
    rows: Sequence[EvidenceRow], baseline_runs: Sequence[Sequence[BaselineSpan]], track: AnonymousTrack,
    config: SpeakerInclipRules,
) -> str | None:
    # The recognised audio is a few tens of milliseconds longer than the nominal clip (encoder frames).
    duration = track["duration_ms"] + config["clock_tolerance_ms"]
    for a, b, cluster in track["spans"]:
        if a == b:      # an empty segment says nothing about the clock
            continue
        if not 0 <= a < b <= duration:
            return f"cluster {cluster}: interval {a}..{b} outside {track['duration_ms']} ms"
    for row in rows:
        if not 0 <= row["a"] < row["b"] <= duration:
            return f"cue {row['i']}: interval {row['a']}..{row['b']} outside {track['duration_ms']} ms"
    for run in baseline_runs:
        for a, b, _ in run:
            if not 0 <= a < b <= duration:
                return f"old path: interval {a}..{b} outside {track['duration_ms']} ms"
    return None


def _cluster_tracks(track: AnonymousTrack) -> dict[str, _Track]:
    intervals: dict[str, list[Interval]] = defaultdict(list)
    for a, b, cluster in track["spans"]:
        intervals[cluster].append((a, b))
    return {cluster: _Track(spans) for cluster, spans in sorted(intervals.items())}


def _old_sides(
    rows: Sequence[EvidenceRow], runs: Sequence[Sequence[BaselineSpan]], config: SpeakerInclipRules,
) -> list[bool | None]:
    # The winning side in each old run is measured on its union of intervals.
    tracks = [
        (_Track((a, b) for a, b, side in run if side is True),
         _Track((a, b) for a, b, side in run if side is False))
        for run in runs
    ]
    result: list[bool | None] = []
    for row in rows:
        a, b = row["a"], row["b"]
        minimum = config["baseline_min_coverage"] * (b - a)
        votes: Counter[bool] = Counter()
        for host, other in tracks:
            host_ms, other_ms = host.overlap(a, b), other.overlap(a, b)
            if host_ms != other_ms and max(host_ms, other_ms) >= minimum:
                votes[host_ms > other_ms] += 1
        result.append(next((side for side, count in votes.items() if count * 2 > len(runs)), None))
    return result


def _strong_score(row: EvidenceRow, old: bool | None, config: SpeakerInclipRules) -> bool:
    p = row["p"]
    if p is None or old is None:
        return False
    midpoint, margin = config["score_midpoint"], config["margin"]
    if not old:
        return p <= midpoint - margin
    threshold = row["threshold"]
    if threshold == config["host_margin_v8_threshold"]:
        return p >= threshold + config["host_margin_v8"]
    return p >= midpoint + margin


def _has_opposite_split(
    a: int, b: int, old: bool, runs: Sequence[Sequence[BaselineSpan]], config: SpeakerInclipRules,
) -> bool:
    minimum = min(config["opposite_split_max_ms"], config["opposite_split_fraction"] * (b - a))
    return any(
        sum(max(0, min(b, end) - max(a, start)) for start, end, side in run if side is not None and side != old)
        >= minimum
        for run in runs
    )


def _anchors(
    rows: Sequence[EvidenceRow], runs: Sequence[Sequence[BaselineSpan]], clusters: Mapping[str, _Track],
    sides: Sequence[bool | None], anchor_eligible: Sequence[bool], config: SpeakerInclipRules,
) -> list[Anchor]:
    anchors: list[Anchor] = []
    for pos, (row, old, eligible) in enumerate(zip(rows, sides, anchor_eligible, strict=True)):
        p = row["p"]
        if not eligible or old is None or p is None:
            continue
        a, b = row["a"], row["b"]
        if _has_opposite_split(a, b, old, runs, config):
            continue
        if (pos > 0 and rows[pos - 1]["b"] > a) or (pos + 1 < len(rows) and rows[pos + 1]["a"] < b):
            continue
        coverage = sorted(((track.overlap(a, b), key) for key, track in clusters.items()), reverse=True)
        primary_ms, primary = coverage[0]
        if primary_ms < config["anchor_min_cluster_coverage"] * (b - a):
            continue
        if len(coverage) > 1 and coverage[1][0] > config["anchor_max_competing_coverage"] * (b - a):
            continue
        anchors.append({"i": row["i"], "cluster": primary, "host": old, "score": p, "threshold": row["threshold"]})
    return anchors


def _name_clusters(result: Prediction, config: SpeakerInclipRules) -> None:
    votes = result["votes"]
    names: dict[str, bool] = {}
    for cluster, counts in votes.items():
        total = counts["host"] + counts["other"]
        if total < config["min_anchors"]:
            result["insufficient_anchors"].append(cluster)
        elif counts["host"] / total >= config["purity"]:
            names[cluster] = True
        elif counts["other"] / total >= config["purity"]:
            names[cluster] = False
    if len(votes) - len(result["insufficient_anchors"]) < 2:
        result["fallback"] = "insufficient_anchors"
    elif sum(names.values()) != 1:
        result["fallback"] = "no_unique_host"
    elif False not in names.values():
        result["fallback"] = "no_reliable_other"
    else:
        result["names"] = names


def _cluster_vote(
    a: int, b: int, clusters: Mapping[str, _Track], names: Mapping[str, bool], config: SpeakerInclipRules,
) -> tuple[bool | None, bool, dict[str, int]]:
    durations = {key: track.overlap(a, b) for key, track in clusters.items()}
    present_min = min(config["cross_cluster_max_ms"], (b - a) * config["cross_cluster_min_fraction"])
    cross = sum(ms >= present_min for ms in durations.values()) > 1
    host = sum(ms for key, ms in durations.items() if names.get(key) is True)
    other = sum(ms for key, ms in durations.items() if names.get(key) is False)
    unknown = sum(ms for key, ms in durations.items() if key not in names)
    longer = max(host, other)
    winner = None
    if host != other and longer >= config["min_named_coverage"] * (b - a) and unknown < longer:
        winner = host > other
    return winner, cross, durations


def _classify(
    row: EvidenceRow, clusters: Mapping[str, _Track], names: Mapping[str, bool], config: SpeakerInclipRules,
) -> tuple[bool | None, bool, Method, dict[str, int]]:
    a, b = row["a"], row["b"]
    duration_side, cross, durations = _cluster_vote(a, b, clusters, names, config)
    words = row["words"]
    if cross and words:
        sides: list[bool] = []
        for timing in words:
            if timing is None:
                continue
            x, y = timing
            if a <= x < y <= b:
                side, _, _ = _cluster_vote(x, y, clusters, names, config)
                if side is not None:
                    sides.append(side)
        if len(sides) >= config["min_word_coverage"] * len(words):
            host = sum(sides)
            if host * 2 != len(sides):
                return host * 2 > len(sides), cross, "words", durations
    return duration_side, cross, "duration", durations


def predict(
    rows: Sequence[EvidenceRow], baseline_runs: Sequence[Sequence[BaselineSpan]], anonymous: AnonymousTrack | None,
    *, config: SpeakerInclipRules, protected: Mapping[int, str], clock_issue: str | None = None,
) -> Prediction:
    """Return side changes and evidence for ordered cues with clip-relative millisecond timings."""
    result: Prediction = {
        "fallback": None, "clock_issue": None, "names": {}, "anchors": [], "votes": {},
        "insufficient_anchors": [], "rows": [], "changed": [],
    }
    if not config["enabled"]:
        result["fallback"] = "disabled"
        return result
    if clock_issue is not None:
        result["fallback"], result["clock_issue"] = "wrong_clock", clock_issue
        return result
    if anonymous is None or not anonymous["spans"]:
        result["fallback"] = "no_cached_tracks"
        return result
    if (issue := _invalid_clock(rows, baseline_runs, anonymous, config)) is not None:
        result["fallback"], result["clock_issue"] = "wrong_clock", issue
        return result

    clusters = _cluster_tracks(anonymous)
    old_sides = _old_sides(rows, baseline_runs, config)
    char_counts = [sum(c.isalnum() for c in row["text"]) for row in rows]
    strong_scores = [_strong_score(row, old, config) for row, old in zip(rows, old_sides, strict=True)]
    anchor_eligible = [
        chars >= config["min_anchor_chars"] and strong
        for chars, strong in zip(char_counts, strong_scores, strict=True)
    ]
    result["anchors"] = _anchors(rows, baseline_runs, clusters, old_sides, anchor_eligible, config)
    result["votes"] = {key: {"host": 0, "other": 0} for key in clusters}
    for anchor in result["anchors"]:
        counts = result["votes"][anchor["cluster"]]
        if anchor["host"]:
            counts["host"] += 1
        else:
            counts["other"] += 1
    _name_clusters(result, config)

    for row, old, chars, strong in zip(rows, old_sides, char_counts, strong_scores, strict=True):
        i = row["i"]
        protection = protected.get(i)
        eligible = protection is None and old is not None and (chars <= config["max_short_chars"] or not strong)
        prediction: RowPrediction = {
            "i": i, "a": row["a"], "b": row["b"], "old": old, "override": None, "cross": False,
            "eligible": eligible, "method": "fallback", "cluster_ms": {}, "protection": protection,
        }
        if result["fallback"] is None:
            chosen, cross, method, durations = _classify(row, clusters, result["names"], config)
            prediction["cross"], prediction["method"], prediction["cluster_ms"] = cross, method, durations
            if eligible and chosen is not None and chosen != old:
                prediction["override"] = chosen
                result["changed"].append(i)
        result["rows"].append(prediction)
    return result
