"""A frame narrower than 16:9 (a phone stream, 720x1280) staged as the 16:9 frame every cover tool expects (step 6, 70-cover).

Every layout works on a 16:9 window of the live frame.  In a portrait frame the widest such window is the frame's own width,
so her face (268 px of 1280) fills two thirds of the window and no layout has room left for the words.  The portrait is therefore
fitted by height into the middle of a 1920x1080 canvas and the sides are filled from the frame itself, blurred; the words go where
the sides are.  The geometry is one definition (`geometry`): this tool paints with it, and the lane maps the measured boxes with it.
A 16:9 or wider frame is left byte for byte as it is.  Run as `cover_stage.py FRAME.png`: the frame is replaced in place and
`{"size": [w, h], "staged": bool}` is printed (the frame's size before)."""
import json
import math
import os
import sys

from PIL import Image, ImageFilter

FRAME_W, FRAME_H = 1920, 1080
BLUR_RADIUS = 48


def geometry(width, height):
    """(scale, x_offset) of the frame inside the 1920x1080 stage, or None when the frame is 16:9 or wider (not staged)."""
    if width * FRAME_H >= height * FRAME_W:
        return None
    shown = round(width * FRAME_H / height)
    return FRAME_H / height, (FRAME_W - shown) // 2


def map_box(box, size):
    """`box` of a frame of `size` (w, h), in stage pixels; unchanged when the frame is not staged."""
    placed = geometry(*size)
    if placed is None:
        return list(box)
    scale, x0 = placed
    return [round(box[0] * scale) + x0, round(box[1] * scale), round(box[2] * scale) + x0, round(box[3] * scale)]


def map_boxes(boxes, size):
    return None if boxes is None else [map_box(box, size) for box in boxes]


def stage(image):
    """The 1920x1080 stage of a portrait image: the whole frame by height in the middle, the sides its own blurred enlargement."""
    width, height = image.size
    placed = geometry(width, height)
    if placed is None:
        return image
    _, x0 = placed
    image = image.convert("RGB")
    cover = max(FRAME_W / width, FRAME_H / height)
    big = image.resize((math.ceil(width * cover), math.ceil(height * cover)), Image.Resampling.BILINEAR)
    left, top = (big.width - FRAME_W) // 2, (big.height - FRAME_H) // 2
    canvas = big.crop((left, top, left + FRAME_W, top + FRAME_H)).filter(ImageFilter.GaussianBlur(BLUR_RADIUS))
    canvas.paste(image.resize((round(width * FRAME_H / height), FRAME_H), Image.Resampling.LANCZOS), (x0, 0))
    return canvas


def stage_file(path):
    """Replace the frame file by its stage; the frame's size before, and whether it was staged."""
    with Image.open(path) as opened:
        size = opened.size
        if geometry(*size) is None:
            return size, False
        staged = stage(opened)
    temporary = f"{path}.{os.getpid()}.tmp.png"
    staged.save(temporary)
    os.replace(temporary, path)
    return size, True


if __name__ == "__main__":
    size, staged = stage_file(sys.argv[1])
    print(json.dumps({"size": list(size), "staged": staged}))
