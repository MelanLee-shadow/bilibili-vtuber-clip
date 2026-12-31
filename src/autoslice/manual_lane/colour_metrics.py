"""Zero-dependency colourimetry SSOT for subtitle outline contrast and CIE76 Lab distance."""

from __future__ import annotations

import math




OUTLINE_MIN_CONTRAST = 2.0


def srgb_linear(v: int) -> float:
    """Convert an 8-bit sRGB channel (0..255) to linear light (IEC 61966-2-1 / WCAG 2.x)."""
    c = v / 255.0
    return c / 12.92 if c <= 0.04045 else float(((c + 0.055) / 1.055) ** 2.4)


def hex_to_rgb(hex_colour: str) -> tuple[int, int, int]:
    """Parse `#RRGGBB` (or `RRGGBB`) into an `(r, g, b)` tuple."""
    c = hex_colour.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    """Format `(r, g, b)` clamped to `0..255` as uppercase `#RRGGBB`."""
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def rel_luminance(rgb: tuple[int, int, int]) -> float:
    """WCAG 2.x relative luminance for an 8-bit sRGB tuple."""
    r, g, b = rgb
    return 0.2126 * srgb_linear(r) + 0.7152 * srgb_linear(g) + 0.0722 * srgb_linear(b)


def contrast_ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    """WCAG 2.x luminance contrast ratio between two 8-bit sRGB tuples."""
    l1, l2 = rel_luminance(c1), rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def contrast_with_white(hex_colour: str) -> float:
    """WCAG 2.x luminance contrast ratio of `#RRGGBB` outline against white text."""
    lum = rel_luminance(hex_to_rgb(hex_colour))
    return 1.05 / (lum + 0.05)


def rgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """Convert an 8-bit sRGB tuple to CIE L*a*b* (D65)."""
    r, g, b = (srgb_linear(v) for v in rgb)
    xyz = (
        (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047,
        0.2126 * r + 0.7152 * g + 0.0722 * b,
        (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883,
    )
    fx, fy, fz = (t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 16.0 / 116.0 for t in xyz)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def lab_distance(hex_a: str, hex_b: str) -> float:
    """CIE76 L*a*b* Euclidean distance between two `#RRGGBB` colours."""
    la, lb = rgb_to_lab(hex_to_rgb(hex_a)), rgb_to_lab(hex_to_rgb(hex_b))
    return math.sqrt((la[0] - lb[0]) ** 2 + (la[1] - lb[1]) ** 2 + (la[2] - lb[2]) ** 2)
