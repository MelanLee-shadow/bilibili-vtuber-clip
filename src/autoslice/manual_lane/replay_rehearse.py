"""A read-only rehearsal of the replay rescue on a real day, before `replay_rescue.enabled` is switched on (docs/pipeline/10-source-recording.md).

It runs the real series listing, the real choice of the replay, the configured downloader and the three gates, and the real keyframe cuts,
into a scratch directory the person names, and prints the three things the code cannot know from synthetic media:

1. the series listing: which way its pages run by their own dates, which fields an entry has, whether the replay is among them;
2. where a stream-copy cut really begins when it asks for a keyframe's printed time (the rescue's own ask: does ffmpeg start one whole GOP early
   when the printed time rounds below the keyframe?) and when it asks for the middle of a GOP (the rescue names a piece by where it really begins);
3. whether a keyframe-to-keyframe cut is as long as the gate expects (`last - first packet`, within a second).

It lands nothing and writes nothing outside `--scratch` (every output is first asserted to lie in it); it opens no cookie file and calls no model.

    python -m src.autoslice.manual_lane.replay_rescue rehearse --date 2010-06-09 --start 20:00 --scratch /a/new/empty/directory
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import replay_rescue as rr
from .discover_media import BEIJING
from .layout import layout
from .replay_job import Job
from .replay_media import GateFailed, cut_copy, duration, first_timestamp, gates, keyframes
from .replay_rescue_config import load_host_config, load_rules


def rehearse(*, date: str, start: str, scratch: Path, lister: rr.Lister | None = None, downloader: rr.Downloader | None = None,
             room: str | None = None, cuts: int = 3) -> dict[str, Any]:
    """Run the rehearsal and return what it found (also what `main` prints)."""
    config, rules = load_host_config(), load_rules()
    if config is None or config.series is None:
        raise ValueError("replay_rescue.series is not configured (profile manual_lane.json, MANUAL_LANE_REPLAY_RESCUE_SERIES_MID/_ID): nothing to list")
    began = dt.datetime.fromisoformat(f"{date}T{start}:00").replace(tzinfo=BEIJING).timestamp()
    scratch.mkdir(parents=True, exist_ok=True)
    if any(scratch.iterdir()):
        raise ValueError(f"{scratch} is not empty: the rehearsal writes only into a new, empty directory")
    job = Job(job_id=f"rehearsal-{date}", date=date, room=room or str(layout().room_id), landing_dir=str(scratch / "never-landed"),
              work_dir=str(scratch / "work"), targets=((began, began + 60.0),), stream=(began, None), min_gap_seconds=30.0, recordings=(),
              config=config, rules=rules)
    job.work.mkdir()
    out: dict[str, Any] = {"landed": 0}

    # 1. the listing
    listing = (lister or rr.list_series)(config.series, began)
    parsed = rr.parse_replays(listing.entries)
    times = [t for t in map(rr._entry_time, listing.entries) if t is not None]
    out["listing"] = {"entries": len(listing.entries), "complete": listing.complete, "order_by_its_own_dates": rr._direction(listing.entries),
                      "fields_of_an_entry": sorted(listing.entries[0]) if listing.entries else [], "dated_entries": len(times),
                      "newest": None if not times else dt.datetime.fromtimestamp(max(times), BEIJING).isoformat(timespec="seconds"),
                      "oldest": None if not times else dt.datetime.fromtimestamp(min(times), BEIJING).isoformat(timespec="seconds"),
                      "titles_read": len(parsed.replays), "titles_not_read": [o["title"] for o in parsed.unrecognized][:5],
                      "durations_given": sum(1 for r in parsed.replays if r.seconds is not None)}
    chosen, short = rr.choose_replay(parsed.replays, stream_start=began, need_end=began, slack=rules.duration_slack_s)      # no gap in view: the session by its label
    out["chosen"] = None if chosen is None else {"bvid": chosen.bvid, "title": chosen.title, "seconds": chosen.seconds}
    out["too_short"] = [r.bvid for r in short]
    if chosen is None:
        return out

    # 2 and 3. the download, its gates, and cuts that ask for the middle of a GOP
    media = (downloader or rr.download)(job, chosen, job.work / "dl" / chosen.bvid)
    seconds = duration(media)
    try:
        out["gates"] = gates(media, min_bytes=rules.min_replay_bytes_per_second * (chosen.seconds or seconds or 0.0) , min_seconds=(chosen.seconds or seconds or 0.0) - rules.duration_slack_s,
                             max_seconds=(chosen.seconds or seconds or 0.0) + rules.duration_slack_s, rules=rules)
    except GateFailed as exc:
        out["gates"] = {"refused": f"{exc.gate}: {exc.detail}"}
    marks = keyframes(media)
    steps = [b - a for a, b in zip(marks, marks[1:], strict=False)]
    out["keyframes"] = {"count": len(marks), "gop_seconds": {"min": round(min(steps), 3), "median": round(statistics.median(steps), 3), "max": round(max(steps), 3)}} if steps else {"count": len(marks)}
    stage = job.work / "stage"
    stage.mkdir()
    rows = []
    for number in range(cuts):
        index = max(1, (len(marks) * (number + 1)) // (cuts + 1))
        if index + 3 >= len(marks):
            break
        gop = marks[index + 1] - marks[index]
        for kind, asked in (("at a keyframe's printed time", marks[index]), ("in the middle of a GOP", marks[index] + gop / 2)):
            last = next((k for k in marks if k >= asked + 20.0), marks[-1])
            real = first_timestamp(media, asked)
            made = cut_copy(media, asked, last, stage / f"cut{number}-{'k' if asked == marks[index] else 'm'}.flv", work=job.work)
            rows.append({"asked": kind, "at": round(asked, 3), "first_packet": round(real, 3), "starts_early_by": round(asked - real, 3), "gop": round(gop, 3),
                         "expected_seconds": round(last - real, 3), "cut_seconds": round(made, 3), "off_by": round(made - (last - real), 3),
                         "inside_the_gates_second": abs(made - (last - real)) <= 1.0})
    out["cuts"] = rows
    at_keyframe = [r["starts_early_by"] for r in rows if r["asked"].startswith("at a keyframe")]
    out["facts"] = {"listing_order": out["listing"]["order_by_its_own_dates"],
                    "a_seek_to_a_printed_keyframe_starts_early_by_at_most": max(at_keyframe, default=None),
                    "cut_length_matches_the_gate": all(r["inside_the_gates_second"] for r in rows) if rows else None}
    return out


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="replay_rescue rehearse", description=__doc__.split("\n\n")[0])
    parser.add_argument("--date", required=True, help="the live date, YYYY-MM-DD")
    parser.add_argument("--start", required=True, help="the stream's start, HH:MM (Beijing time)")
    parser.add_argument("--scratch", type=Path, required=True, help="a new, empty directory: everything the rehearsal writes is in it")
    parser.add_argument("--cuts", type=int, default=3)
    args = parser.parse_args(argv)
    print(json.dumps(rehearse(date=args.date, start=args.start, scratch=args.scratch, cuts=args.cuts), ensure_ascii=False, indent=2))
    return 0
