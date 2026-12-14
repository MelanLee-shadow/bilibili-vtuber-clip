"""FINAL_NOT_LANDSCAPE: every packaged video is 16:9 landscape (1920x1080), whatever shape the recording had.

A phone stream is recorded 720x1280; step 5 stages such a cut as 1920x1080 before it burns the subtitles (the same fit and blur as the
cover's staging: assets/manual_lane/remote/cover_stage.py, `--video`).  This is the lock behind it, asked of burn/final.mp4 itself
by two callers: step 5 right after the intro is joined, and the package gate (step 8, package_guards), so a clip whose burn
predates the staging, or any producer that leaves a narrower video, cannot be packaged or uploaded (the channel's request).  "Narrower than 16:9" is the tool's own `geometry` (one definition).
"""

from __future__ import annotations

from .adapters import remote_python
from .runner import Ctx, StepOutcome
from .step_io import REMOTE_TOOLS, _fail, _run_remote

FINAL_NOT_LANDSCAPE = "FINAL_NOT_LANDSCAPE"
STAGE_FAILED = "PORTRAIT_STAGE_FAILED"
NOT_LANDSCAPE_RC = 4        # cover_stage.py --check-video: the video is narrower than 16:9


def check_video_command(rd: str, relative: str) -> str:
    """The script line that prints the size of `rd`/`relative` and fails (rc 4) when it is narrower than 16:9."""
    return remote_python(f"{rd}/tools/cover_stage.py --check-video {rd}/{relative}")


def check(ctx: Ctx) -> tuple[StepOutcome | None, list[str]]:
    """(the failure that stops step 8, or None; PROCESS lines): burn/final.mp4 on the media host is 16:9 or wider."""
    rd = ctx.remote_dir
    ctx.adapters.remote.put(REMOTE_TOOLS / "cover_stage.py", f"{rd}/tools/cover_stage.py")
    run = _run_remote(ctx, "s8-final-frame", check_video_command(rd, "burn/final.mp4") + "\n", timeout=300)
    size = (run.stdout.strip().splitlines() or ["?"])[-1]
    if run.rc == NOT_LANDSCAPE_RC:
        return _fail(FINAL_NOT_LANDSCAPE, f"成片 burn/final.mp4 是 {size}，窄于 16:9，不是 1920×1080 横屏；重跑第 5 步（它会把竖屏转成横屏再烧字幕）"), []
    if run.rc != 0:
        return _fail(FINAL_NOT_LANDSCAPE, f"读不到成片 burn/final.mp4 的画面尺寸：rc={run.rc} {run.stderr[-300:]}"), []
    return None, [f"成片画面 {size}，不窄于 16:9"]
