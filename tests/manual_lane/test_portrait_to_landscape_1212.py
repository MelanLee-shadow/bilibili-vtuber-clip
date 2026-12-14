"""Every packaged video is 1920x1080 landscape, whatever shape the recording had (the channel's request).

12-10 stream: 720x1280 (a phone stream); the five clips cut from it were burned and packaged as 720x1280, because the manual lane's step 5
burns cut.mp4 at whatever size it is.  Step 5 now stages a cut narrower than 16:9 as 1920x1080 (the cover's own fit and blur: cover_stage.py)
before the subtitles are rendered and burned; the finished video is checked at step 5 and again at the package gate (FINAL_NOT_LANDSCAPE)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from assets.manual_lane.remote import cover_stage as tool

TOOL = Path(tool.__file__)
PHONE = (720, 1280)


def _clip(path: Path, size: tuple[int, int], seconds: int = 2) -> Path:
    """A small clip of that size: vertical stripes (the picture's own parts), a tone."""
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"color=c=0xc87850:s={size[0]}x{size[1]}:r=25:d={seconds},drawgrid=w=40:h={size[1]}:t=20:c=0x1e3cc8@1",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return path


def _size(path: Path) -> tuple[int, int]:
    return tool.probe_size(str(path))


def _frame(path: Path, t: float = 0.5) -> Image.Image:
    out = path.with_suffix(f".{t}.png")
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(t), "-i", str(path), "-frames:v", "1", str(out)], check=True)
    return Image.open(out).convert("RGB")


def test_a_portrait_cut_is_staged_as_1920x1080_with_its_sound_kept(tmp_path):
    cut = _clip(tmp_path / "cut.mp4", PHONE)
    stage = tmp_path / "stage.mp4"
    assert tool.stage_video(str(cut), str(stage)) == str(stage)
    assert _size(stage) == (1920, 1080)
    audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(stage)],
                           capture_output=True, text=True, check=True).stdout.split()
    assert audio == ["aac"]
    shown = _frame(stage)
    assert shown.size == (1920, 1080)
    assert len({shown.getpixel((x, 500)) for x in range(0, 600, 7)}) > 1            # the sides are her enlarged colours, not one plain colour
    assert shown.getpixel((700, 500)) != shown.getpixel((100, 500))                  # the picture stands in the middle (x0 = 656)


def test_the_video_is_staged_by_the_same_geometry_and_blur_as_the_cover_frame(tmp_path):
    """One definition: the staged video's frame is the staged image of the same frame (cover_stage.stage), to within encoding."""
    cut = _clip(tmp_path / "cut.mp4", PHONE)
    still = _frame(cut)
    expected = tool.stage(still)
    got = _frame(Path(tool.stage_video(str(cut), str(tmp_path / "stage.mp4"))))
    assert got.size == expected.size == (1920, 1080)
    diff = [abs(a - b) for pa, pb in zip(got.get_flattened_data(), expected.get_flattened_data(), strict=True) for a, b in zip(pa, pb, strict=True)]
    assert sum(diff) / len(diff) < 6                                                 # mean difference per channel, 0..255 (encoding, resampling)
    assert tool.geometry(*PHONE) == (1080 / 1280, 656)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (2560, 1080)])
def test_a_16_9_or_wider_cut_is_burned_as_it_is(tmp_path, size):
    cut = _clip(tmp_path / "cut.mp4", size, seconds=1)
    stage = tmp_path / "stage.mp4"
    stage.write_bytes(b"left over from an earlier, portrait cut")
    assert tool.stage_video(str(cut), str(stage)) == str(cut)
    assert not stage.exists()                                                        # a stale staging is never burned
    assert tool.video_filter(*size) is None


def test_the_staging_is_made_once_so_a_partial_reburn_keeps_its_stamp(tmp_path):
    cut = _clip(tmp_path / "cut.mp4", PHONE, seconds=1)
    stage = tmp_path / "stage.mp4"
    tool.stage_video(str(cut), str(stage))
    first = stage.stat().st_mtime_ns
    tool.stage_video(str(cut), str(stage))
    assert stage.stat().st_mtime_ns == first                                         # not made again for the same cut
    os.utime(cut, ns=(first + 10**9, first + 10**9))                                 # a new cut: staged again
    tool.stage_video(str(cut), str(stage))
    assert stage.stat().st_mtime_ns != first


def test_subtitles_burned_on_the_staged_video_are_laid_out_for_1920x1080(tmp_path):
    """The ASS is 1920x1080 (PlayRes); burned on the staged 1920x1080 video it is drawn at its own size, in the lower part of the frame."""
    from src.autoslice.subtitle_rendering import _write_sapphire_ass_from_srt

    srt = tmp_path / "s.srt"
    srt.write_text("1\n00:00:00,200 --> 00:00:01,800\n[李豆沙] 竖屏变横屏，字幕按 1080p 排\n", encoding="utf-8")
    ass = tmp_path / "s.ass"
    _write_sapphire_ass_from_srt(srt, ass)
    assert "PlayResX: 1920" in ass.read_text(encoding="utf-8") and "PlayResY: 1080" in ass.read_text(encoding="utf-8")
    stage = Path(tool.stage_video(str(_clip(tmp_path / "cut.mp4", PHONE)), str(tmp_path / "stage.mp4")))
    burned = tmp_path / "burned.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(stage), "-vf", f"subtitles='{ass}'",
                    "-c:v", "libx264", "-c:a", "copy", str(burned)], check=True)
    assert _size(burned) == (1920, 1080)
    plain, drawn = _frame(stage, 1.0), _frame(burned, 1.0)

    def changed(box):          # pixels the burn changed by more than encoding noise
        return sum(max(abs(a - b) for a, b in zip(pa, pb, strict=True)) > 60 for pa, pb in zip(plain.crop(box).get_flattened_data(), drawn.crop(box).get_flattened_data(), strict=True))

    top, bottom = changed((0, 0, 1920, 700)), changed((0, 700, 1920, 1080))
    assert bottom > 1500 and bottom > 20 * top


def test_the_check_tool_refuses_a_video_narrower_than_16_9(tmp_path):
    def check(path):
        return subprocess.run([sys.executable, str(TOOL), "--check-video", str(path)], capture_output=True, text=True, check=False)

    narrow = check(_clip(tmp_path / "p.mp4", PHONE, seconds=1))
    assert (narrow.returncode, narrow.stdout.strip()) == (4, "720x1280")
    wide = check(_clip(tmp_path / "l.mp4", (1920, 1080), seconds=1))
    assert (wide.returncode, wide.stdout.strip()) == (0, "1920x1080")


# ----- the lane: step 5 and the package gate ------------------------------------------------------------------------------

def _step5(tmp_path, rc=0, stdout=""):
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.step5_burn import step5_burn

    def run(name, _body, remote):
        if name == "s5-burn" and rc == 0:
            remote.files["/r/clip/burn/intro_result.json"] = json.dumps({"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 1000}).encode()
        return RemoteResult(rc, stdout, "")

    remote = FakeRemote(on_script=run)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]))
    speaker = ctx.clip_dir / "speaker/speaker.srt"
    speaker.parent.mkdir(parents=True)
    speaker.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    return step5_burn(ctx), remote


def test_step5_stages_the_cut_before_the_subtitles_are_burned_and_checks_the_finished_video(tmp_path):
    out, remote = _step5(tmp_path)
    assert out.ok
    assert "/r/clip/tools/cover_stage.py" in remote.files
    script = remote.scripts[-1][1]
    stage = script.index("cover_stage.py --video /r/clip/cut/cut.mp4 /r/clip/burn/stage.mp4")
    assert script.index("render_ass.py") < stage < script.index("burn_subtitles.py")
    line_start, line_end = script.rfind("\n", 0, stage) + 1, script.index("\n", stage)
    assert script[line_start:line_end].startswith("SRC=$(") and script[line_start:line_end].endswith(") || exit 14")   # the whole staging line, however long the env prefix is
    assert "cut/cut.mp4" not in script[script.index("burn_subtitles.py"):]               # everything after burns "$SRC", never cut.mp4 itself
    assert script.count('"$SRC"') == 3                                                    # partial reburn, the full burn, its stamp
    assert script.index("prepend_intro.py") < script.index("cover_stage.py --check-video /r/clip/burn/final.mp4") and script.rstrip().endswith("|| exit 15")


def test_step5_names_a_staging_failure_and_a_finished_video_that_is_still_narrow(tmp_path):
    out, _ = _step5(tmp_path / "a", rc=14, stdout="")
    assert not out.ok and out.reason == "PORTRAIT_STAGE_FAILED"
    out, _ = _step5(tmp_path / "b", rc=15, stdout="720x1280\n")
    assert not out.ok and out.reason == "FINAL_NOT_LANDSCAPE" and "720x1280" in out.note


def test_the_package_gate_refuses_a_final_video_narrower_than_16_9(tmp_path):
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane import package_frame

    remote = FakeRemote()
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]))
    remote.final_size = PHONE
    refused, notes = package_frame.check(ctx)
    assert refused is not None and refused.reason == "FINAL_NOT_LANDSCAPE" and "720x1280" in refused.note and notes == []
    remote.final_size = (1920, 1080)
    refused, notes = package_frame.check(ctx)
    assert refused is None and notes == ["成片画面 1920x1080，不窄于 16:9"]
    remote.final_size = (1280, 720)
    assert package_frame.check(ctx)[0] is None


def test_the_package_guards_run_the_landscape_check(tmp_path, monkeypatch):
    """package_guards.check stops on it (step 8 builds nothing from a portrait final.mp4)."""
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane import package_audio, package_frame, package_guards
    from src.autoslice.manual_lane.step_io import _fail

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    monkeypatch.setattr(package_audio, "check", lambda _ctx: (None, []))
    monkeypatch.setattr(package_frame, "check", lambda _ctx: (_fail("FINAL_NOT_LANDSCAPE", "x"), []))
    refused, _ = package_guards.check(ctx, tmp_path / "old_package")
    assert refused is not None and refused.reason == "FINAL_NOT_LANDSCAPE"
