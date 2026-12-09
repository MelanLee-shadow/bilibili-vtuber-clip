#!/usr/bin/env python3
"""Replay presence.py's suspicion thresholds on 维护者's speaker truth sets (the pages `speaker_label_page.py` built).

For each page (its cues.json): the label each line had (the pipeline's, from the page's own `basis`: 「流水线标为「…」」;
a page that prefilled 维护者's earlier labels instead has no such text, then the prefill is the label) and 维护者's truth
(the newest `assets/lidousha/speaker_truth/*owner*` row that overlaps the line most; for the 11-24 page, whose lines
he has not labelled, the weak `arrival-high` truth).  Per candidate thresholds (total, run): the clips that would be
suspicious, the non-host lines in them that would be flipped to the host (what presence does when nothing in the
session is evidence: the worst case, since every one of these sessions is a registered collab and would keep its
labels), and of those the flips that are right (truth: the host's), wrong (truth: a guest's) and unjudged (no truth).

    scripts/presence_replay.py PAGE_DIR [PAGE_DIR ...]            a table per page
    scripts/presence_replay.py --witness SPEAKER_SRT --host 13    a clip whose lines 维护者 said are the host's (semantictalk_426670: 13)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.autoslice.manual_lane import presence

HOST = presence.HOST
TRUTH = ROOT / "assets/lidousha/speaker_truth"
OWNER_FILES = ("2010-05-24.owner-20100527.json", "2010-05-24.owner-20100524.json")     # newest first
WEAK_FILES = ("2010-05-26.arrival-high.json", "2010-05-24.arrival-high.json")
CANDIDATES = ((4.0, 2.0), (8.0, 4.0), (16.0, 8.0))             # the chosen thresholds and two neighbours
STRESS = ((32.0, 10.0), (40.0, 12.0), (60.0, 20.0))            # beyond the neighbours: where the real clips would start to flip


def truth_rows() -> list[tuple[str, list[dict]]]:
    out = []
    for name in (*OWNER_FILES, *WEAK_FILES):
        path = TRUTH / name
        if path.is_file():
            out.append((name, json.loads(path.read_text(encoding="utf-8"))["rows"]))
    return out


def truth_of(cue: dict, tables: list[tuple[str, list[dict]]]) -> tuple[str | None, str]:
    """(truth is the host: True/False/None, the file it came from) for a page cue: the table row of the same clip that
    overlaps it most (over half of the cue), tables in order of authority."""
    a, b = cue["seg_start_ms"], cue["seg_end_ms"]
    for name, rows in tables:
        best, over = None, 0
        for r in rows:
            if r["clip"] != cue["seg"]:
                continue
            o = min(b, r["end_ms"]) - max(a, r["start_ms"])
            if o > over:
                best, over = r, o
        if best is not None and over > 0.5 * (b - a):
            return best["speaker"] == HOST, name
    return None, ""


def label_of(cue: dict) -> str:
    m = re.search(r"流水线标为「([^」]*)」", cue.get("basis", ""))
    return m.group(1) if m else cue["speaker"]


def clip_lines(cues: list[dict]) -> dict[str, list[presence.Line]]:
    by_clip: dict[str, list[presence.Line]] = defaultdict(list)
    for i, c in enumerate(sorted(cues, key=lambda c: c["start_ms"]), 1):
        by_clip[c["seg"]].append({"index": i, "start_s": c["start_ms"] / 1000, "end_s": c["end_ms"] / 1000, "text": c["text"],
                                  "speaker": HOST if label_of(c) == HOST else "非主播"})
    return by_clip


def replay(page: Path) -> list[str]:
    cues = json.loads((page / "cues.json").read_text(encoding="utf-8"))["cues"]
    tables = truth_rows()
    by_cue = {i: c for i, c in enumerate(sorted(cues, key=lambda c: c["start_ms"]), 1)}
    clips = clip_lines(cues)
    out = [f"## {page.name}: {len(cues)} lines, {len(clips)} clips"]
    out.append("| clip | lines | non-host lines | non-host total s | longest run s |")
    out.append("|---|---|---|---|---|")
    stats = {}
    for cid, lines in clips.items():
        total, run = presence.measure(lines)
        stats[cid] = (total, run)
        out.append(f"| {cid} | {len(lines)} | {sum(1 for x in lines if x['speaker'] != HOST)} | {total:.1f} | {run:.1f} |")
    out += ["", "| thresholds (total s, run s) | clips suspicious | lines flipped | right (truth: host) | wrong (truth: guest) | no truth |",
            "|---|---|---|---|---|---|"]
    for label, grid in (("", CANDIDATES), ("stress ", STRESS)):
        for total_s, run_s in grid:
            th = replace(presence.THRESHOLDS, suspect_total_s=total_s, suspect_run_s=run_s)
            flagged = [cid for cid, (t, r) in stats.items() if presence.suspicious(t, r, th)]
            flips = [x for cid in flagged for x in clips[cid] if x["speaker"] != HOST]
            verdicts = [truth_of(by_cue[x["index"]], tables)[0] for x in flips]
            out.append(f"| {label}{total_s:g}, {run_s:g}{' (chosen)' if (total_s, run_s) == (presence.THRESHOLDS.suspect_total_s, presence.THRESHOLDS.suspect_run_s) else ''} "
                       f"| {len(flagged)} of {len(clips)} | {len(flips)} | {sum(v is True for v in verdicts)} | "
                       f"{sum(v is False for v in verdicts)} | {sum(v is None for v in verdicts)} |")
    return out + [""]


def replay_witness(srt: Path, host_lines: set[int]) -> list[str]:
    """One clip (its speaker.srt) in which the lines `host_lines` (cue numbers) are, as 维护者 says, the host's."""
    from src.autoslice.manual_lane.subtitle_track import parse_blocks

    lines: list[presence.Line] = [{"index": i, "start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"],
                                   "speaker": c["speaker"] or HOST} for i, c in enumerate(parse_blocks(srt.read_text(encoding="utf-8")), 1)]
    total, run = presence.measure(lines)
    out = [f"## witness {srt}: {len(lines)} lines, non-host total {total:.2f} s, longest run {run:.2f} s",
           "| thresholds (total s, run s) | suspicious | lines flipped | right (truth: host) | wrong (truth: guest) |", "|---|---|---|---|---|"]
    flips = [x["index"] for x in lines if x["speaker"] != HOST]
    for total_s, run_s in (*CANDIDATES, *STRESS):
        th = replace(presence.THRESHOLDS, suspect_total_s=total_s, suspect_run_s=run_s)
        hit = presence.suspicious(total, run, th)
        n = len(flips) if hit else 0
        right = sum(1 for i in flips if i in host_lines) if hit else 0
        out.append(f"| {total_s:g}, {run_s:g} | {hit} | {n} | {right} | {n - right} |")
    return out + [""]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pages", nargs="*", type=Path)
    ap.add_argument("--witness", type=Path)
    ap.add_argument("--host", default="", help="cue numbers of the witness clip that are the host's, comma separated")
    args = ap.parse_args(argv)
    for page in args.pages:
        print("\n".join(replay(page)))
    if args.witness:
        print("\n".join(replay_witness(args.witness, {int(x) for x in args.host.split(",") if x})))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
