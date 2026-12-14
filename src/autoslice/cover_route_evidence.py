"""Auditable cover-route decisions shared by staging and delivery gates.

Version 1 route documents only recorded the selected treatment and one reason.
Version 2 records the decision inputs, every considered treatment, and the
actual execution outcome so a screenshot failure cannot be mistaken for
authorization to generate a different cover.
"""

from __future__ import annotations

import re
from typing import Mapping


from src.autoslice.cover_title_rendering import (
    FEED_SAFE_X0,
    FEED_SAFE_X1,
    render_spec_sha256,
)


RENDERED_TEXT_PIXEL_SCHEMA = "lidousha-cover-rendered-text-pixels.v3"
TITLE_RENDER_SPEC_SCHEMA = "lidousha-cover-title-render-spec.v1"
_SHA256_RX = re.compile(r"sha256:[0-9a-f]{64}")


def _valid_box(value: object) -> bool:
    return bool(
        isinstance(value, list)
        and len(value) == 4
        and all(
            isinstance(part, int) and not isinstance(part, bool)
            for part in value
        )
        and value[0] >= 0
        and value[1] >= 0
        and value[2] > value[0]
        and value[3] > value[1]
        and value[2] <= 1920
        and value[3] <= 1080
    )


def validate_rendered_text_pixel_evidence(
    cover_generation: Mapping[str, object],
) -> bool:
    """Validate renderer-produced glyph bounds against the final cover hash."""

    evidence = cover_generation.get("rendered_text_pixels")
    if not isinstance(evidence, Mapping):
        return False
    bbox = evidence.get("text_pixel_bbox")
    canvas = evidence.get("canvas_size")
    width = evidence.get("text_pixel_width")
    height = evidence.get("text_pixel_height")
    rendered_lines = cover_generation.get("rendered_lines")
    rendered_text = (
        "".join(str(value) for value in rendered_lines)
        if isinstance(rendered_lines, list)
        else ""
    )
    render_spec = evidence.get("render_spec")
    overlay_position = evidence.get("overlay_position")
    generation_position = cover_generation.get("overlay_position")
    font_selection = cover_generation.get("font_selection")
    font_size = evidence.get("font_size")
    render_lines = (
        render_spec.get("lines")
        if isinstance(render_spec, Mapping)
        else None
    )
    render_lines_valid = bool(
        isinstance(render_lines, list)
        and render_lines
        and all(
            isinstance(line, Mapping)
            and isinstance(line.get("font_size"), int)
            and not isinstance(line.get("font_size"), bool)
            and isinstance(line.get("segments"), list)
            and bool(line.get("segments"))
            and all(
                isinstance(segment, Mapping)
                and isinstance(segment.get("text"), str)
                and bool(segment.get("text"))
                for segment in line.get("segments")
            )
            for line in render_lines
        )
    )
    render_font_sizes = (
        [line["font_size"] for line in render_lines]
        if render_lines_valid
        else []
    )
    spec_text = (
        "".join(
            segment["text"]
            for line in render_lines
            for segment in line["segments"]
        )
        if render_lines_valid
        else ""
    )
    mask_nonzero = evidence.get("mask_nonzero_pixels")
    changed_count = evidence.get("changed_pixel_count")
    changed_ratio = evidence.get("changed_pixel_ratio")
    return bool(
        evidence.get("schema_version") == RENDERED_TEXT_PIXEL_SCHEMA
        and evidence.get("status") == "PASS"
        and evidence.get("final_cover_sha256")
        == cover_generation.get("final_cover_sha256")
        and canvas == [1920, 1080]
        and _valid_box(bbox)
        and isinstance(width, int)
        and not isinstance(width, bool)
        and isinstance(height, int)
        and not isinstance(height, bool)
        and isinstance(bbox, list)
        and bbox[0] >= FEED_SAFE_X0
        and bbox[2] <= FEED_SAFE_X1
        and width == bbox[2] - bbox[0]
        and height == bbox[3] - bbox[1]
        and width > 0
        and height > 0
        and isinstance(font_size, int)
        and not isinstance(font_size, bool)
        and font_size == cover_generation.get("font_size")
        and isinstance(mask_nonzero, int)
        and not isinstance(mask_nonzero, bool)
        and mask_nonzero >= 100
        and isinstance(changed_count, int)
        and not isinstance(changed_count, bool)
        and changed_count >= 100
        and isinstance(changed_ratio, (int, float))
        and not isinstance(changed_ratio, bool)
        and 0.10 <= float(changed_ratio) <= 1.0
        and _SHA256_RX.fullmatch(str(evidence.get("mask_sha256") or ""))
        is not None
        and _SHA256_RX.fullmatch(
            str(evidence.get("pre_overlay_sha256") or "")
        )
        is not None
        and _SHA256_RX.fullmatch(
            str(evidence.get("font_file_sha256") or "")
        )
        is not None
        and _SHA256_RX.fullmatch(
            str(evidence.get("render_spec_sha256") or "")
        )
        is not None
        and isinstance(evidence.get("font_file_name"), str)
        and bool(evidence.get("font_file_name"))
        and isinstance(font_selection, Mapping)
        and font_selection.get("glyph_risk") == []
        and isinstance(font_selection.get("font"), str)
        and str(font_selection.get("font")).split("#", 1)[0]
        == evidence.get("font_file_name")
        and isinstance(render_spec, Mapping)
        and render_spec.get("schema_version") == TITLE_RENDER_SPEC_SCHEMA
        and evidence.get("render_spec_sha256")
        == render_spec_sha256(render_spec)
        and render_spec.get("font_file_name")
        == evidence.get("font_file_name")
        and render_spec.get("font_file_sha256")
        == evidence.get("font_file_sha256")
        and render_spec.get("angle_degrees")
        == cover_generation.get("angle_degrees")
        and render_lines_valid
        and bool(render_font_sizes)
        and max(render_font_sizes) == font_size
        and isinstance(overlay_position, Mapping)
        and overlay_position == generation_position
        and str(evidence.get("rendered_text") or "") == rendered_text
        and spec_text == rendered_text
    )
