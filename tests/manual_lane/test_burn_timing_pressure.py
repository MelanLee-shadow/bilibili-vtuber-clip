"""Freed-time release for a shortened burned line: guards from the 2010-06-08 text ablation.

Across nine independent agent fixes of this behaviour, 6/9 missed the release on a
different text and minute and 3/9 treated a prefix one track already showed at the old
boundary as new evidence. Mock clip inputs, real SRT writer.
"""

import json
from pathlib import Path
from types import SimpleNamespace

from src.autoslice.manual_lane import step5_burn
from src.autoslice.manual_lane.speaker_v8 import HOST
from src.autoslice.manual_lane.srt_text import format_srt, parse_srt


SHOWN = "屋顶上写着欢迎。"
KEPT = "灯下还留着一张旧卡片。"
NEXT = "后面海风把窗吹开。"
OLD_BOUNDARY = 69.604
RELEASED_BOUNDARY = 67.824
NEXT_END = 70.951


def _write_srt(path: Path, rows: list[tuple[float, float, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_srt([
        {"start_s": start, "end_s": end, "text": text} for start, end, text in rows
    ]), encoding="utf-8")


def _write_clip(clip_dir: Path, *, bcut_prefix_end: float, video_subtitled: bool = True) -> None:
    _write_srt(clip_dir / "speaker/speaker.srt", [
        (65.123, OLD_BOUNDARY, f"[{HOST}] {SHOWN}{KEPT}"),
        (OLD_BOUNDARY, 71.233, f"[{HOST}] {NEXT}"),
    ])
    (clip_dir / "speaker/decision.json").write_text(json.dumps({
        "video_subtitled": video_subtitled,
        "cues": [{
            "start_ms": 65123,
            "end_ms": 69604,
            "speaker": HOST,
            "burned_from": f"{SHOWN}{KEPT}",
            "burned_text": KEPT,
        }],
    }), encoding="utf-8")
    for track, prefix_end in [("jianying", 68.990), ("bcut", bcut_prefix_end)]:
        _write_srt(clip_dir / f"asr/{track}.srt", [
            (65.534, RELEASED_BOUNDARY, KEPT),
            (67.629, prefix_end, "后面海风"),
            (69.840, NEXT_END, "把窗吹开"),
        ])


def test_agreeing_tracks_recover_timing_on_a_different_text_and_minute(tmp_path: Path) -> None:
    clip_dir = tmp_path
    _write_clip(clip_dir, bcut_prefix_end=69.180)
    inputs = {path: path.read_bytes() for path in clip_dir.rglob("*") if path.is_file()}
    ctx = SimpleNamespace(clip_dir=clip_dir)

    burned = step5_burn._burned_lines(ctx)

    assert burned == clip_dir / "burn/speaker.burned.srt"
    cues = parse_srt(burned.read_text(encoding="utf-8"))
    assert [(cue["start_s"], cue["end_s"], cue["text"]) for cue in cues] == [
        (65.534, RELEASED_BOUNDARY, f"[{HOST}] {KEPT}"),
        (RELEASED_BOUNDARY, NEXT_END, f"[{HOST}] {NEXT}"),
    ]
    assert {path: path.read_bytes() for path in inputs} == inputs
    assert step5_burn.burned_member(ctx)["cues"] == [
        {"start_ms": 65534, "end_ms": 67824, "text": f"[{HOST}] {KEPT}"},
        {"start_ms": 67824, "end_ms": 70951, "text": f"[{HOST}] {NEXT}"},
    ]


def test_prefix_already_visible_to_one_track_at_the_old_boundary_is_not_new_evidence(tmp_path: Path) -> None:
    clip_dir = tmp_path
    _write_clip(clip_dir, bcut_prefix_end=69.810)

    burned = step5_burn._burned_lines(SimpleNamespace(clip_dir=clip_dir))

    previous, later = parse_srt(burned.read_text(encoding="utf-8"))
    assert previous["end_s"] == RELEASED_BOUNDARY
    assert later["start_s"] == OLD_BOUNDARY
    assert later["text"] == f"[{HOST}] {NEXT}"


def test_ordinary_clip_keeps_the_source_srt_bytes(tmp_path: Path) -> None:
    clip_dir = tmp_path
    _write_clip(clip_dir, bcut_prefix_end=69.180, video_subtitled=False)
    source = clip_dir / "speaker/speaker.srt"
    original = source.read_bytes().replace(b"\n", b"\r\n")
    source.write_bytes(original)

    output = step5_burn._burned_lines(SimpleNamespace(clip_dir=clip_dir))

    assert output == source
    assert source.read_bytes() == original
    assert not (clip_dir / "burn").exists()
