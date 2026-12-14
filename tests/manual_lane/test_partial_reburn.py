"""Keyframe-aligned stitchable partial subtitle reburn (`REBURN-COST`, census #118):
when Step 9 edits a minority of subtitle lines and rewinds to Step 5, `burn_subtitles.py` re-encodes only the affected
keyframe GOPs from `cut.mp4`, losslessly stream-copies untouched GOPs from `main_burned.mp4`, muxes `cut.mp4` audio,
and verifies exact frame count, stream contract, duration, and zero-error full decode; any mismatch or broad change
falls back cleanly to a full burn."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from fakes import FakeCpa, FakeRemote, make_ctx
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step5_burn import step5_burn

HELPER = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote/burn_subtitles.py"

ASS_HEADER = (
    "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 180\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
    "Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,DejaVu Sans,26,&H0000FFFF,&H000000FF,&H00000000,&H00000000,"
    "-1,0,0,0,100,100,0,0,1,2,0,2,10,10,12,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


def _load_tool():
    spec = importlib.util.spec_from_file_location("burn_subtitles_tool", HELPER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_cut_and_initial_burn(tmp_path: Path, ass_text: str) -> tuple[Path, Path, Path]:
    cut = tmp_path / "cut.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=12",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=12",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
            str(cut),
        ],
        check=True,
    )
    ass1 = tmp_path / "prev.ass"
    ass1.write_text(ass_text, encoding="utf-8")
    main_burned = tmp_path / "main_burned.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(cut), "-vf", f"subtitles='{ass1}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-g", "60", "-sc_threshold", "0", "-x264-params", "stitchable=1",
            "-c:a", "copy", "-movflags", "+faststart", str(main_burned),
        ],
        check=True,
    )
    _load_tool().write_stamp(cut, ass1, main_burned)
    return cut, ass1, main_burned


def _decode_rgb_frames(path: Path) -> list[bytes]:
    raw = subprocess.check_output(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    )
    frame_bytes = 320 * 180 * 3
    assert len(raw) % frame_bytes == 0
    return [raw[i : i + frame_bytes] for i in range(0, len(raw), frame_bytes)]


def _mean_abs_diff(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def test_partial_reburn_updates_dirty_middle_gop_and_keeps_untouched_gops_bit_identical(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tool = _load_tool()
    ass1_text = ASS_HEADER + (
        "Dialogue: 0,0:00:00.40,0:00:01.60,Default,,0,0,0,,HEAD LINE UNCHANGED\n"
        "Dialogue: 0,0:00:04.40,0:00:05.60,Default,,0,0,0,,OLD WRONG LINE\n"
        "Dialogue: 0,0:00:10.40,0:00:11.60,Default,,0,0,0,,TAIL LINE UNCHANGED\n"
    )
    ass2_text = ass1_text.replace("OLD WRONG LINE", "████████████████████")
    cut, prev_ass, main_burned = _make_cut_and_initial_burn(tmp_path, ass1_text)
    before_frames = _decode_rgb_frames(main_burned)
    assert len(before_frames) == 360

    final_ass = tmp_path / "final.ass"
    final_ass.write_text(ass2_text, encoding="utf-8")

    # Reference full reburn with ass2
    full_ref = tmp_path / "full_ref.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(cut), "-vf", f"subtitles='{final_ass}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-g", "60", "-sc_threshold", "0", "-x264-params", "stitchable=1",
            "-c:a", "copy", "-movflags", "+faststart", str(full_ref),
        ],
        check=True,
    )
    ref_frames = _decode_rgb_frames(full_ref)

    rc = tool.partial_reburn(cut, final_ass, None, main_burned, prev_ass)
    assert rc == 0
    out = capsys.readouterr().out
    assert "PARTIAL_REBURN_OK dirty_frames=60 total_frames=360 dirty_runs=1" in out

    after_frames = _decode_rgb_frames(main_burned)
    assert len(after_frames) == 360
    # Untouched GOPs [0..120) and [180..360) are bit-for-bit identical to the initial burn
    assert after_frames[:120] == before_frames[:120]
    assert after_frames[180:] == before_frames[180:]
    # Reburned GOP [120..180) matches the new full burn at t=5.0s (frame 150) and differs from the old burn
    assert _mean_abs_diff(after_frames[150], ref_frames[150]) < 1.5
    assert _mean_abs_diff(after_frames[150], before_frames[150]) > 2.0


def test_partial_reburn_handles_two_disjoint_dirty_gops_and_noop_rerun(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tool = _load_tool()
    ass1_text = ASS_HEADER + (
        "Dialogue: 0,0:00:00.40,0:00:01.40,Default,,0,0,0,,HEAD V1\n"
        "Dialogue: 0,0:00:04.40,0:00:07.40,Default,,0,0,0,,MIDDLE STAYS untouched\n"
        "Dialogue: 0,0:00:10.40,0:00:11.40,Default,,0,0,0,,TAIL V1\n"
    )
    ass2_text = ass1_text.replace("HEAD V1", "HEAD V2 ██████").replace("TAIL V1", "TAIL V2 ██████")
    cut, prev_ass, main_burned = _make_cut_and_initial_burn(tmp_path, ass1_text)
    before_frames = _decode_rgb_frames(main_burned)

    final_ass = tmp_path / "final.ass"
    final_ass.write_text(ass2_text, encoding="utf-8")

    assert tool.partial_reburn(cut, final_ass, None, main_burned, prev_ass) == 0
    assert "PARTIAL_REBURN_OK dirty_frames=120 total_frames=360 dirty_runs=2" in capsys.readouterr().out
    after_frames = _decode_rgb_frames(main_burned)
    assert len(after_frames) == 360
    # Middle GOPs [60..300) were stream-copied bit-identically
    assert after_frames[60:300] == before_frames[60:300]

    # A second run with identical ASS is a 0-frame no-op
    prev_ass.write_text(ass2_text, encoding="utf-8")
    assert tool.partial_reburn(cut, final_ass, None, main_burned, prev_ass) == 0
    assert "PARTIAL_REBURN_NOOP dirty_frames=0" in capsys.readouterr().out


@pytest.mark.parametrize("reason", ["no_stamp", "cut_changed", "style_changed", "mostly_dirty", "stale_prev_ass"])
def test_partial_reburn_refuses_unsafe_or_unprofitable_cases_for_clean_full_fallback(tmp_path: Path, reason: str) -> None:
    tool = _load_tool()
    ass1_text = ASS_HEADER + (
        "Dialogue: 0,0:00:00.40,0:00:03.60,Default,,0,0,0,,A\n"
        "Dialogue: 0,0:00:04.40,0:00:07.60,Default,,0,0,0,,B\n"
        "Dialogue: 0,0:00:08.40,0:00:11.60,Default,,0,0,0,,C\n"
    )
    cut, prev_ass, main_burned = _make_cut_and_initial_burn(tmp_path, ass1_text)
    original_bytes = main_burned.read_bytes()
    final_ass = tmp_path / "final.ass"
    final_ass.write_text(ass1_text.replace(",0,0,0,,B", ",0,0,0,,B_NEW"), encoding="utf-8")

    if reason == "no_stamp":
        tool.meta_path(main_burned).unlink()
    elif reason == "cut_changed":
        cut.write_bytes(cut.read_bytes() + b"\x00")
    elif reason == "style_changed":
        final_ass.write_text(final_ass.read_text(encoding="utf-8").replace("26", "30", 1), encoding="utf-8")
    elif reason == "mostly_dirty":
        final_ass.write_text(
            ass1_text.replace(",0,0,0,,A", ",0,0,0,,A2").replace(",0,0,0,,B", ",0,0,0,,B2").replace(",0,0,0,,C", ",0,0,0,,C2"),
            encoding="utf-8",
        )
    elif reason == "stale_prev_ass":
        prev_ass.write_text(ass1_text + "Dialogue: 0,0:00:02.00,0:00:02.50,Default,,0,0,0,,DRIFT\n", encoding="utf-8")

    assert tool.partial_reburn(cut, final_ass, None, main_burned, prev_ass) == tool.EXIT_FALLBACK
    assert main_burned.read_bytes() == original_bytes


def test_step5_burn_uploads_helper_and_records_partial_reburn_note(tmp_path: Path) -> None:
    def run(name: str, body: str, remote: FakeRemote) -> RemoteResult:
        if name == "s5-burn":
            remote.files["/r/clip/burn/intro_result.json"] = json.dumps(
                {"status": "PREPENDED", "intro_id": "Z1", "intro_offset_ms": 1000}
            ).encode()
            return RemoteResult(0, "PARTIAL_REBURN_OK dirty_frames=120 total_frames=1800 dirty_runs=1\n", "")
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=run)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]))
    speaker = ctx.clip_dir / "speaker/speaker.srt"
    speaker.parent.mkdir(parents=True)
    speaker.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    out = step5_burn(ctx)
    assert out.ok
    assert "/r/clip/tools/burn_subtitles.py" in remote.files
    script = remote.scripts[-1][1]
    assert 'burn_subtitles.py "$SRC" /r/clip/burn/final.ass' in script      # SRC is cut.mp4 itself for a 16:9 cut (test_portrait_to_landscape_1212)
    assert "-x264-params stitchable=1" in script
    assert any("局部重烧" in line and "120/1800" in line for line in out.process)
