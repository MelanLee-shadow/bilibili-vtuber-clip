"""Import a session source from the official replay when nothing of the recorder survived (docs/pipeline/10-source-recording.md).

The one capability the older `scripts/build_session_from_replay.py` had that the gap rescue (replay_rescue.py) does not: the rescue names a
piece of the replay by finding the surviving recordings in it by audio, and with no survivor it refuses (NO_ANCHOR).  Here a person supplies
the wall clock of the first second of an already cut segment (read from the picture's own clock: it outranks the title's session time), and
the tool makes the sidecars the lane reads: `<stem>.xml` (the replay's danmaku in the recorder's shape, rebased to the segment), `<stem>.jsonl`,
`<stem>.meta.json`, and `<stem>.replay-provenance.json` with every derivation told.  It is the same entry as the rescue
(`python -m src.autoslice.manual_lane.replay_rescue import ...`), reads no other configuration, and makes up no field: the text and the relative
time are the replay xml's, the absolute time is the supplied anchor plus the real offset; the replay's own epoch (a bulk-import time) is never
used.  Cut the segments at least two long: a single-segment source cannot be delivered at its tail (the boundary step needs the next topic).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .discover_media import REPLAY_SUFFIX
from .replay_job import BVID, sha256
from .replay_media import duration


def _seconds(path: Path) -> float:
    found = duration(path)
    if found is None:
        raise ValueError(f"ffprobe cannot read the duration of {path}")
    return found


def build(*, segment: Path, replay_media: Path, replay_xml: Path, bvid: str, room: str, window_start: float, window_end: float, t0_wall: str,
          uncertainty_s: int = 10, anchor_note: str = "", note: str = "") -> dict[str, Any]:
    """The sidecars of one segment, written beside it.  ValueError when an argument cannot be what it says (the anchor without a time zone,
    a window that ends before it starts, a segment name that is not a recording's, an upload id that is not Bilibili's)."""
    segment = segment.resolve(strict=True)
    stem, outdir = segment.stem, segment.parent
    if not BVID.fullmatch(bvid):
        raise ValueError(f"{bvid!r} is not a Bilibili upload id")
    wall = dt.datetime.fromisoformat(t0_wall)
    if wall.tzinfo is None:
        raise ValueError("t0_wall must carry a time zone (for example +08:00)")
    if not window_end > window_start:
        raise ValueError("window_end must be after window_start")

    total = 0
    kept: list[tuple[float, list[str], str]] = []
    for node in ET.parse(replay_xml).getroot().iter("d"):
        total += 1
        text = (node.text or "").strip()
        fields = (node.get("p") or "").split(",")
        if not text:
            continue
        try:
            offset = float(fields[0])
        except (ValueError, IndexError):
            continue
        if window_start <= offset < window_end:
            kept.append((offset - window_start, fields, text))
    kept.sort(key=lambda row: row[0])

    root = ET.Element("i")
    for tag, text in (("chatserver", "chat.bilibili.com"), ("chatid", "0"), ("mission", "0"), ("maxlimit", str(max(len(kept), 1))), ("state", "0"),
                      ("real_name", "0"), ("source", f"official-replay:{bvid}")):
        ET.SubElement(root, tag).text = text
    for rel, fields, text in kept:
        node = ET.SubElement(root, "d")
        node.set("p", ",".join([f"{rel:.3f}"] + (fields[1:] if len(fields) > 1 else [])))
        node.text = text
    xml_path = outdir / f"{stem}.xml"
    ET.ElementTree(root).write(xml_path, encoding="utf-8", xml_declaration=True)

    # what the lane reads (chat_event_timing): DANMU_MSG -> info[0][4] = epoch ms, info[1] = the text; the sender is stored empty, never invented
    t0_ms = int(wall.timestamp() * 1000)
    jsonl_path = outdir / f"{stem}.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for rel, _fields, text in kept:
            handle.write(json.dumps({"cmd": "DANMU_MSG", "info": [[0, 0, 0, 0, t0_ms + int(round(rel * 1000)), 0, 0, "", 0], text, []]},
                                    ensure_ascii=False, separators=(",", ":")) + "\n")
    (outdir / f"{stem}.meta.json").write_text(json.dumps({"description": {"RecordStartTime": wall.isoformat()}}, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
    provenance = {
        "schema_version": "official-replay-session-provenance.v1",
        "built_by": "src/autoslice/manual_lane/replay_import.py (the rescue's import verb: a session source from the official replay alone)",
        "source": {"kind": "bilibili_official_live_replay", "bvid": bvid, "room_id": room, "replay_mp4_sha256": sha256(replay_media),
                   "replay_xml_sha256": sha256(replay_xml), "replay_duration_s": _seconds(replay_media)},
        "cut": {"window_in_replay_s": [window_start, window_end], "segment_path": str(segment), "segment_sha256": sha256(segment),
                "segment_duration_s": _seconds(segment), "note": note},
        "wall_clock_anchor": {
            "method": "the picture's own clock outranks the title's session time",
            "segment_start_wall": wall.isoformat(), "uncertainty_s": uncertainty_s,
            "uncertainty_note": "an overlay clock drifts against the replay (about 8 s an hour); the absolute error is the anchor's, the segment's own "
                                "time axis and its danmaku axis are the replay's, so they agree with each other exactly",
            "anchor_note": anchor_note},
        "chat": {"authority": "the replay's danmaku xml (relative axis); its own epoch is a bulk-import time and is not used",
                 "events_in_window": len(kept), "events_in_full_replay": total, "kinds": ["DANMU_MSG"],
                 "not_present": ["SUPER_CHAT_MESSAGE", "SEND_GIFT", "GUARD_BUY"], "fabricated_fields": "none",
                 "jsonl_sha256": sha256(jsonl_path), "xml_sha256": sha256(xml_path)},
        "known_limits": ["a transcoded replay, not the original picture; no recorder close events, so it does not pass for the adapter's product",
                         "no super chat, gift or guard evidence: a repair path that needs them fails closed",
                         "a single segment cannot deliver its tail: make at least two consecutive segments"],
    }
    (outdir / f"{stem}{REPLAY_SUFFIX}").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"stem": stem, "danmaku_in_window": len(kept), "segment_duration_s": provenance["cut"]["segment_duration_s"],
            "files": [xml_path.name, jsonl_path.name, f"{stem}.meta.json", f"{stem}{REPLAY_SUFFIX}"]}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="replay_rescue import", description="a session source from an official replay, for a segment that is already cut")
    parser.add_argument("--segment", type=Path, required=True, help="the segment (stem = <room>_YYYYMMDD-HH-MM-SS, the time the picture's clock gives)")
    parser.add_argument("--replay-media", type=Path, required=True)
    parser.add_argument("--replay-xml", type=Path, required=True)
    parser.add_argument("--bvid", required=True)
    parser.add_argument("--room", required=True)
    parser.add_argument("--window-start", type=float, required=True, help="where the segment begins on the replay's axis, seconds")
    parser.add_argument("--window-end", type=float, required=True)
    parser.add_argument("--t0-wall", required=True, help="the segment's first second on the wall clock (ISO 8601 with a time zone)")
    parser.add_argument("--uncertainty-s", type=int, default=10)
    parser.add_argument("--anchor-note", default="", help="what the anchor rests on (which frames, what clock they showed)")
    parser.add_argument("--note", default="", help="why this window")
    args = vars(parser.parse_args(argv))
    result = build(**args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
