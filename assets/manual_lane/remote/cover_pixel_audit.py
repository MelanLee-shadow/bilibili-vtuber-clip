"""Repaint the skill's measured glyphs, outline and shadow onto the supplied background.

This is a local pixel check for the manual lane, not a CPA verdict or the portable package's independent audit.
"""

import hashlib
import json
import os

from PIL import Image, ImageChops, ImageFilter



def _sha_pixels(image):
    return hashlib.sha256(image.tobytes()).hexdigest()


def _used_font(rows, font):
    cand = rows[0].get("font") if (rows and isinstance(rows[0], dict)) else None
    if isinstance(cand, str) and cand and os.path.isfile(cand) and os.path.isfile(font):
        if os.path.dirname(os.path.abspath(cand)) == os.path.dirname(os.path.abspath(font)):
            return cand
    return font


def _check_emote(spec, mask):
    """Protect even lettering baked into an official subject outside its face box."""
    box = spec["emote_box"] if spec.get("fixed_corner") else spec.get("emote_subject")
    if box and mask.crop(tuple(box)).getbbox():
        raise ValueError("PIXEL_AUDIT_TEXT_ON_EMOTE")


def audit(renderer, spec, rows, font, result):
    """Return the background, full glyph/shadow mask and a receipt, or refuse inconsistent or unsafe pixels.  What the text
    may cover of a face is the skill's one definition (renderer.FACE, face_zones.py): the host's eyes and nose never, her whole
    face unless a text-block layout took the mouth and chin to keep its words big, other people's eyes and nose never; a
    line layout's check tolerates the slack of a measured box."""
    width, height = renderer.W, renderer.H
    font = _used_font(rows, font)
    if spec.get("blocks"):
        return _audit_blocks(renderer, spec, rows, font, result)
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
    _check_emote(spec, mask)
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
        if renderer.FACE.line_layout_covers(mask, face):
            raise ValueError("PIXEL_AUDIT_TEXT_ON_FACE")
    for item in spec.get("live_face_masks") or []:
        face = item["face"]
        with Image.open(item["path"]) as image:
            visible = image.convert("L")
        if visible.size != (width, height):
            raise ValueError("PIXEL_AUDIT_INVALID_FACE_MASK")
        overlap = ImageChops.multiply(mask, visible)
        pixels = width * height - overlap.histogram()[0]
        if pixels > (face[2] - face[0]) * (face[3] - face[1]) * renderer.FACE.SLACK_SHARE:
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


def _audit_blocks(renderer, spec, rows, font, result):
    font = _used_font(rows, font)
    """The same replay for a cover of text blocks: the blocks painted again from the record (renderer.BLOCKS.replay), the
    pixels equal to the render, inside the safe zone, and the faces by the one definition on the glyph mask itself."""
    width, height = renderer.W, renderer.H
    if result.size != (width, height) or not rows:
        raise ValueError("PIXEL_AUDIT_INPUT_MISMATCH")
    if rows[0].get("pan"):
        spec = renderer.BLOCKS.replay_spec(spec, rows[0]["pan"])
    rebuilt, mask = renderer.BLOCKS.replay(renderer, font, spec, rows)
    _check_emote(spec, mask)
    box = mask.getbbox()
    bx0, bx1 = getattr(renderer.BLOCKS, 'BLOCKS_SAFE_X0', renderer.SAFE_X0), getattr(renderer.BLOCKS, 'BLOCKS_SAFE_X1', renderer.SAFE_X1)
    if not box or box[0] < bx0 or box[2] > bx1:
        raise ValueError("PIXEL_AUDIT_OUTSIDE_SAFE_ZONE")
    if ImageChops.difference(rebuilt.convert("RGB"), result.convert("RGB")).getbbox() is not None:
        raise ValueError("PIXEL_AUDIT_RECOMPOSITION_MISMATCH")
    guests = [g["face"] for g in spec.get("block_guests") or []] + list(spec.get("live_faces") or [])
    faces = renderer.FACE.audit(mask, spec["face"], guests, lower_ok=bool(rows[0].get("lower_ok")))
    if not faces["ok"]:
        raise ValueError("PIXEL_AUDIT_TEXT_ON_FACE: " + json.dumps(faces))
    with open(font, "rb") as handle:
        font_sha256 = hashlib.sha256(handle.read()).hexdigest()
    return renderer.background(spec).convert("RGBA"), mask, {"status": "PASS", "canvas": [width, height], "text_pixel_bbox": list(box), "faces": faces,
                           "font_sha256": font_sha256, "mask_pixel_sha256": _sha_pixels(mask),
                           "final_rgb_sha256": _sha_pixels(result.convert("RGB")), "blocks": len(rows),
                           "scope": "manual-lane skill pixel replay of text blocks; not the portable package audit"}
