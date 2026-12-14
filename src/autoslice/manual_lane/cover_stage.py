"""A portrait frame (a phone stream) staged as a 16:9 frame before any cover tool sees it (70-cover 多块字版式之后的「竖屏底图」).

The painting and the geometry are the media-host tool's (`cover_stage.py` in the remote tools: one definition); this module cuts the
frame with it and carries the boxes the frame step measured on the portrait frame over to the stage."""
from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from functools import cache
from types import ModuleType
from typing import cast

from .adapters import remote_python
from .step_io import REMOTE_TOOLS


@cache
def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("manual_lane_cover_stage", REMOTE_TOOLS / "cover_stage.py")
    module = importlib.util.module_from_spec(spec)             # type: ignore[arg-type]
    spec.loader.exec_module(module)                            # type: ignore[union-attr]
    return module


def cut_frame(rd: str, t: float, frame: str) -> str:
    """The script lines that cut the frame at `t` seconds and stage it when it is narrower than 16:9 (a 16:9 frame stays as cut)."""
    return (f"ffmpeg -hide_banner -loglevel error -y -ss {t:.3f} -i {rd}/cut/cut.mp4 -frames:v 1 {frame} || exit 22\n"
            f"{remote_python(f'{rd}/cover/cover_stage.py {frame}')} > /dev/null || exit 22\n")


def stage_boxes(boxes: Mapping[str, list[list[int]] | None], size: tuple[int, int]) -> dict[str, list[list[int]] | None]:
    """The measured boxes of a frame of `size` in the pixels of its stage (unchanged for a frame that is not staged)."""
    tool = _tool()
    return {key: cast("list[list[int]] | None", tool.map_boxes(value, size)) for key, value in boxes.items()}
