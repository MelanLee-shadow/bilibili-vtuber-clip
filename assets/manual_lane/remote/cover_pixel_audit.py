"""Repaint the skill's measured glyphs, outline and shadow onto the supplied background.

This is a local pixel check for the manual lane, not a CPA verdict or the portable package's independent audit.
"""

import hashlib

from PIL import Image, ImageChops, ImageFilter

FACE_MARGIN = 10  # the renderer's existing top/bottom clearance in output pixels
FACE_COVER_MAX_SHARE = 0.05  # the existing measured-face edge tolerance (70-cover-layout)


def _sha_pixels(image):
    return hashlib.sha256(image.tobytes()).hexdigest()


def audit(renderer, spec, rows, font, result):
    """Return the background, full glyph/shadow mask and a receipt, or refuse inconsistent or unsafe pixels."""
    width, height = renderer.W, renderer.H
    if result.size != (width, height) or len(rows) != len(spec["lines"]) or not rows:
        raise ValueError("PIXEL_AUDIT_INPUT_MISMATCH")
    background = renderer.background(spec).convert("RGBA")
    rebuilt = background.copy()
    text_layer = Image.new("RGBA", (width, height))
    for source, row in zip(spec["lines"], rows, strict=True):
        if source["text"] != row["text"]:
            raise ValueError("PIXEL_AUDIT_TEXT_MISMATCH")
        glyph = renderer.line_layer(font, row["text"], row["size"], row["color"], row["stroke"])
        glyph = glyph.rotate(row["tilt"], resample=Image.Resampling.BICUBIC, expand=True)
        ink = glyph.getbbox()
        if not ink or [ink[2] - ink[0], ink[3] - ink[1]] != [row["w"], row["h"]]:
            raise ValueError("PIXEL_AUDIT_GLYPH_MISMATCH")
        x, y = row["x"] - ink[0], row["y"] - ink[1]
        shadow = Image.new("RGBA", glyph.size)
        shadow.putalpha(glyph.getchannel("A").point(lambda a: int(a * 0.4)))
        shadow = shadow.filter(ImageFilter.GaussianBlur(10))
        for part, px, py in ((glyph, x, y), (shadow, x + 9, y + 13)):
            left, top, right, bottom = part.getbbox()
            if px + left < 0 or py + top < 0 or px + right > width or py + bottom > height:
                raise ValueError("PIXEL_AUDIT_OUTSIDE_CANVAS")
        for canvas in (rebuilt, text_layer):
            canvas.alpha_composite(shadow, (x + 9, y + 13))
            canvas.alpha_composite(glyph, (x, y))
    mask = text_layer.getchannel("A")
    box = mask.getbbox()
    if not box or box[0] < renderer.SAFE_X0 or box[2] > renderer.SAFE_X1:
        raise ValueError("PIXEL_AUDIT_OUTSIDE_SAFE_ZONE")
    if ImageChops.difference(rebuilt.convert("RGB"), result.convert("RGB")).getbbox() is not None:
        raise ValueError("PIXEL_AUDIT_RECOMPOSITION_MISMATCH")
    faces = [spec.get("main_face") or spec.get("face"), *(spec.get("live_faces") or [])]
    for face in faces:
        if face is None:
            continue
        if not (isinstance(face, (list, tuple)) and len(face) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in face)):
            raise ValueError("PIXEL_AUDIT_INVALID_FACE")
        x0, y0, x1, y1 = (int(round(v)) for v in face)
        box_face = (max(0, x0 - FACE_MARGIN), max(0, y0 - FACE_MARGIN),
                    min(width, x1 + FACE_MARGIN), min(height, y1 + FACE_MARGIN))
        if box_face[0] < box_face[2] and box_face[1] < box_face[3]:
            covered = mask.crop(box_face)
            pixels = covered.width * covered.height - covered.histogram()[0]
            if pixels > max(0, x1 - x0) * max(0, y1 - y0) * FACE_COVER_MAX_SHARE:
                raise ValueError("PIXEL_AUDIT_TEXT_ON_FACE")
    for item in spec.get("live_face_masks") or []:
        face = item["face"]
        with Image.open(item["path"]) as image:
            visible = image.convert("L")
        if visible.size != (width, height):
            raise ValueError("PIXEL_AUDIT_INVALID_FACE_MASK")
        overlap = ImageChops.multiply(mask, visible)
        pixels = width * height - overlap.histogram()[0]
        if pixels > (face[2] - face[0]) * (face[3] - face[1]) * FACE_COVER_MAX_SHARE:
            raise ValueError("PIXEL_AUDIT_TEXT_ON_FACE")
    regions = spec.get("unverified_face_regions") or []
    if regions:
        visible = mask
        if spec.get("stickers"):
            layers = Image.new("RGBA", (width, height))
            for sticker in spec["stickers"]:
                renderer.paste_sticker(layers, sticker)
            visible = ImageChops.multiply(mask, ImageChops.invert(layers.getchannel("A")))
        if any(visible.crop(tuple(box)).getbbox() for box in regions):
            raise ValueError("PIXEL_AUDIT_TEXT_ON_FACE: GUEST_FACE_UNVERIFIED")
    for item in spec.get("unverified_face_masks") or []:
        with Image.open(item["path"]) as image:
            visible = image.convert("L")
        if visible.size != (width, height):
            raise ValueError("PIXEL_AUDIT_INVALID_FACE_MASK")
        if ImageChops.multiply(mask, visible).getbbox():
            raise ValueError("PIXEL_AUDIT_TEXT_ON_FACE: GUEST_FACE_UNVERIFIED")
    with open(font, "rb") as handle:
        font_sha256 = hashlib.sha256(handle.read()).hexdigest()
    return background, mask, {"status": "PASS", "canvas": [width, height], "text_pixel_bbox": list(box),
                              "protected_faces": [face for face in faces if face is not None],
                              "unverified_face_regions": regions, "unverified_face_masks": len(spec.get("unverified_face_masks") or []),
                              "font_sha256": font_sha256, "background_rgb_sha256": _sha_pixels(background.convert("RGB")),
                              "mask_pixel_sha256": _sha_pixels(mask), "final_rgb_sha256": _sha_pixels(result.convert("RGB")),
                              "scope": "manual-lane skill pixel replay; not the portable package audit"}
