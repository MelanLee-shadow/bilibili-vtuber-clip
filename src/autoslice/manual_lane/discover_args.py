"""The command-line arguments of `discover` (cli.py builds the sub-parser and calls `add_discover_arguments`)."""

from __future__ import annotations

import argparse


def add_discover_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--task-dir", required=True)
    p.add_argument("--date", action="append", default=None, metavar="YYYY-MM-DD",
                   help="a recording date to process (repeatable).  Without it: the newest dates of the archive that are "
                        "recorded (newest recording last written longer ago than lane_rules discover.settle_minutes) and "
                        "have no completed record")
    p.add_argument("--rescue-now", action="store_true",
                   help="with --date: start the recording-gap rescue of those days now (the round's own rescue, no waiting for the stream to settle or "
                        "the retry clock, a new budget of attempts; never while the room is live).  A day an ordinary round would not process again is not prepared or selected again")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
