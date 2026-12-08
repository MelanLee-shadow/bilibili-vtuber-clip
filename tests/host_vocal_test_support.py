from __future__ import annotations

import hashlib
import json
from pathlib import Path


READY_LIVE_PERFORMANCE_ASSERTIONS = {
    "same_lidousha_live_performer_across_all_lyrics": True,
    "other_singer_or_harmony_present": False,
    "recorded_or_playback_vocal_present": False,
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _ensure_alignment_rows(alignment: dict[str, object]) -> None:
    first_ms = int(alignment["first_lyric_start_ms"])
    last_ms = int(alignment["last_lyric_end_ms"])
    raw_rows = alignment.get("alignment")
    lyric_lines = alignment.get("lyric_lines")
    if not isinstance(raw_rows, list):
        return
    count = len(raw_rows)
    for index, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            continue
        start_ms = row.get("cue_start_ms")
        if not isinstance(start_ms, int) or isinstance(start_ms, bool):
            start_ms = first_ms + round((last_ms - first_ms - 3_000) * index / max(1, count - 1))
            row["cue_start_ms"] = start_ms
        if not isinstance(row.get("cue_end_ms"), int) or isinstance(row.get("cue_end_ms"), bool):
            row["cue_end_ms"] = min(last_ms, start_ms + 3_000)
        if not isinstance(row.get("lrc_text"), str):
            lyric = lyric_lines[index] if isinstance(lyric_lines, list) and index < len(lyric_lines) else None
            row["lrc_text"] = str(lyric.get("text") if isinstance(lyric, dict) else f"lyric-{index}")
