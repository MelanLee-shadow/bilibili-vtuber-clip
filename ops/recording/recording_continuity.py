"""Whether a recording file is one continuous take: the one definition every consumer reuses.

When a slow stream stalls, the recorder repairs the timestamps and squeezes the skipped stretch out of the file, so the
file's media offset `t` is no longer `FileOpenTime + t`.  The recorder's own FileClosed event says how much was squeezed
out: its `Duration` (media seconds) against the wall-clock seconds between `FileOpenTime` and `FileCloseTime`.  A
continuous file has a ratio of about 1: of the 247 closed files in the OCI3 event history (2010-01-05 to 12-06) 200 are
between 0.99 and 1.01, none other that lasted a minute is below 0.97 or above 1.02, and the three slow-stream files of 12-05
are 0.18, 0.12 and 0.11.  A file that lost less than `FRAGMENTED_MIN_LOST_SECONDS` of wall clock lost no stretch worth a gap
whatever its ratio (a 0.5 s connection stub of 08-20 has 0.047).

  FRAGMENTED   ratio below `FRAGMENTED_MAX_RATIO`: media offset and wall clock are not one linear map.
  CONTINUOUS   ratio at or above it.
  UNKNOWN      no usable FileClosed evidence (a file copied in from elsewhere, an old file, a stub with no wall time):
               it is treated as it always was, never newly excluded.

A file that is still open has no FileClosed yet; `live` asks the same `classify` with the media the recorder's own
`durationRatio` says it has by now.

Standard library only: the recording health audit runs this module standalone on the recorder host.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

FRAGMENTED_MAX_RATIO = 0.9
FRAGMENTED_MIN_LOST_SECONDS = 60.0
CONTINUOUS, FRAGMENTED, UNKNOWN = "CONTINUOUS", "FRAGMENTED", "UNKNOWN"
_TIME = re.compile(r"(?P<head>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?P<fraction>\.\d{1,7})?(?P<zone>Z|[+-]\d{2}:\d{2})")


@dataclass(frozen=True)
class Continuity:
    verdict: str
    ratio: float | None
    duration_seconds: float | None
    wall_seconds: float | None
    opened: datetime | None
    closed: datetime | None

    @property
    def fragmented(self) -> bool:
        return self.verdict == FRAGMENTED

    def record(self) -> dict[str, Any]:
        """What the ledger and the audit keep of the verdict."""
        return {"verdict": self.verdict, "ratio": None if self.ratio is None else round(self.ratio, 3),
                "duration_seconds": self.duration_seconds, "wall_seconds": None if self.wall_seconds is None
                else round(self.wall_seconds, 3),
                "opened": None if self.opened is None else self.opened.isoformat(timespec="milliseconds"),
                "closed": None if self.closed is None else self.closed.isoformat(timespec="milliseconds")}


def parse_time(value: object) -> datetime | None:
    """A recorder timestamp (.NET DateTimeOffset: up to seven fractional digits, `Z` or an offset); None when it is not one."""
    found = _TIME.fullmatch(str(value or ""))
    if found is None:
        return None
    fraction = "." + found["fraction"][1:7].ljust(6, "0") if found["fraction"] else ""
    return datetime.fromisoformat(f"{found['head']}{fraction}{'+00:00' if found['zone'] == 'Z' else found['zone']}")


def classify(duration: object, opened: object, closed: object) -> Continuity:
    """The verdict from a closed file's media `Duration` and its open and close wall-clock times."""
    start, end = parse_time(opened), parse_time(closed)
    try:
        seconds = float(duration)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        seconds = math.nan
    wall = None if start is None or end is None else (end - start).total_seconds()
    if not math.isfinite(seconds) or seconds < 0 or wall is None or wall <= 0:
        return Continuity(UNKNOWN, None, None if not math.isfinite(seconds) else seconds, wall, start, end)
    ratio = seconds / wall
    squeezed = ratio < FRAGMENTED_MAX_RATIO and wall - seconds >= FRAGMENTED_MIN_LOST_SECONDS
    return Continuity(FRAGMENTED if squeezed else CONTINUOUS, ratio, seconds, wall, start, end)


def live(ratio: object, opened: object, now: datetime) -> Continuity:
    """The verdict of a file that is still open: `ratio` is the recorder's `durationRatio` (media seconds per wall-clock
    second), `opened` its FileOpenTime; it has `ratio * (now - opened)` seconds of media by `now`."""
    start = parse_time(opened)
    try:
        value = float(ratio)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = math.nan
    if start is None or not math.isfinite(value) or value < 0:
        return Continuity(UNKNOWN, None, None, None, start, None)
    return classify(value * (now - start).total_seconds(), opened, now.isoformat())


def stem_of(relative_path: object) -> str:
    return PurePosixPath(str(relative_path or "")).stem


def from_state_row(row: object) -> Continuity:
    """The verdict of one `webhook_files` row of the adapter's state (an OPEN row has no close evidence: UNKNOWN)."""
    if not isinstance(row, Mapping) or row.get("status") != "CLOSED":
        return Continuity(UNKNOWN, None, None, None, None, None)
    return classify(row.get("duration"), row.get("file_open_time"), row.get("file_close_time"))


def closed_files(lines: Iterable[str], room: str) -> dict[str, Continuity]:
    """File stem -> verdict, from the webhook journal's lines.  Lines that are not this room's FileClosed events are
    skipped.  A stem closed twice with different evidence is UNKNOWN: the file's identity is not settled."""
    found: dict[str, Continuity] = {}
    for line in lines:
        try:
            event = json.loads(line)
            data = event["EventData"]
            if event["EventType"] != "FileClosed" or str(data["RoomId"]) != room:
                continue
            verdict = classify(data["Duration"], data["FileOpenTime"], data["FileCloseTime"])
            stem = stem_of(data["RelativePath"])
        except (KeyError, TypeError, ValueError):
            continue
        if stem and stem in found and found[stem] != verdict:
            verdict = Continuity(UNKNOWN, None, None, None, None, None)
        if stem:
            found[stem] = verdict
    return found
