from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageFont

from src.autoslice.cover_title_rendering import CoverTitleRenderError, _basic_layout_engine, _image_resampling_filter, LAYOUT_ENGINE_BASIC, SCHEMA_VERSION, render_title_layer, sha256_file


ROOT = Path(__file__).resolve().parents[2]
FONT = ROOT / "assets/lidousha/fonts/ZCOOLKuaiLe-Regular.ttf"


def _spec(text: str = "真实标题") -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "layout_engine": LAYOUT_ENGINE_BASIC,
        "font_file_name": FONT.name,
        "font_file_sha256": sha256_file(FONT),
        "font_face_index": 0,
        "layer_size": [1000, 300],
        "rendered_layer_size": [1000, 300],
        "angle_degrees": 0,
        "lines": [
            {
                "x": 30,
                "y": 30,
                "font_size": 180,
                "segment_pad": 15,
                "segments": [
                    {"text": text, "fill": [255, 198, 41]}
                ],
                "outlines": [
                    {"width": 15, "color": [18, 36, 79]},
                    {"width": 8, "color": [255, 255, 255]},
                ],
            }
        ],
    }


def test_basic_layout_and_resampling_support_legacy_pillow_api() -> None:
    class LegacyImageFont:
        LAYOUT_BASIC = 0

    class LegacyImage:
        BICUBIC = 3
        LANCZOS = 1

    assert _basic_layout_engine(LegacyImageFont) == 0
    assert _basic_layout_engine() == ImageFont.Layout.BASIC
    assert _image_resampling_filter("BICUBIC", LegacyImage) == 3
    assert _image_resampling_filter("LANCZOS", LegacyImage) == 1
    assert _image_resampling_filter("BICUBIC") == Image.Resampling.BICUBIC


def test_declared_basic_layout_rejects_conflicting_override() -> None:
    with pytest.raises(
        CoverTitleRenderError,
        match="COVER_TITLE_RENDER_LAYOUT_ENGINE_MISMATCH",
    ):
        render_title_layer(
            _spec(),
            font_path=FONT,
            layout_engine=ImageFont.Layout.RAQM,
        )


def test_nonfinite_and_clipped_glyph_specs_fail_closed() -> None:
    infinite = _spec()
    infinite["lines"][0]["y"] = float("inf")
    with pytest.raises(CoverTitleRenderError):
        render_title_layer(infinite, font_path=FONT)

    clipped = _spec()
    clipped["lines"][0]["x"] = -670
    with pytest.raises(
        CoverTitleRenderError, match="COVER_TITLE_RENDER_GLYPH_CLIPPED"
    ):
        render_title_layer(clipped, font_path=FONT)


def test_untrusted_invisible_palette_is_rejected() -> None:
    invisible = _spec()
    invisible["lines"][0]["segments"][0]["fill"] = [230, 220, 200]
    invisible["lines"][0]["outlines"] = [
        {"width": 15, "color": [230, 220, 200]},
        {"width": 8, "color": [230, 220, 200]},
    ]
    with pytest.raises(
        CoverTitleRenderError,
        match="COVER_TITLE_RENDER_OUTLINE_POLICY_INVALID",
    ):
        render_title_layer(invisible, font_path=FONT)
