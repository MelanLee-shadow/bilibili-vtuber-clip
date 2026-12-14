"""A frame narrower than 16:9 (a phone stream, 720x1280) staged as the 16:9 frame every cover tool expects (step 6, 70-cover).

Every layout works on a 16:9 window of the live frame. In a portrait frame the widest such window is the frame's own width,
so her face (268 px of 1280) fills two thirds of the window and no layout has room left for the words. The portrait is therefore
fitted by height into the middle of a 1920x1080 canvas and the sides are filled from the frame itself, blurred; the words go where
the sides are. The geometry is one definition (`geometry`): this tool paints with it, and the lane maps the measured boxes with it.
A 16:9 or wider frame is left byte for byte as it is. Run as `cover_stage.py FRAME.png`: the frame is replaced in place and
`{"size": [w, h], "staged": bool}` is printed (the frame's size before).

The finished video is staged by the same definition (`video_filter`: the same fit by height, the same blur), before the subtitles are
rendered and burned, so every packaged video is 1920x1080 (the channel owner; step 5):
 cover_stage.py --video CUT DEST prints the path of the video to burn: CUT when it is 16:9 or wider, else DEST (the staged copy,
 made when missing or older than CUT, so a partial re-burn keeps its stamp on the same file);
 cover_stage.py --check-video FILE exit 0 when FILE is 16:9 or wider, 4 when it is narrower (what the package gate refuses)."""
import json
import math
import os
import subprocess
import sys

from PIL import Image, ImageFilter

FRAME_W, FRAME_H = 1920, 1080
BLUR_RADIUS = 48
VIDEO_BLUR_DOWN = 4           # the video's blur is taken on a quarter-size copy (sigma / 4) and enlarged: the same blur, twice as fast to encode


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


def probe_size(path):
    """(width, height) of the first video stream of `path` (ffprobe)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", path],
                         capture_output=True, text=True, check=True).stdout
    stream = json.loads(out)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def video_filter(width, height):
    """The filter graph (input [0:v:0], output [v]) that stages a video of this size as `stage` stages an image: the same fit by height,
    the same blur.  None when the video is 16:9 or wider."""
    placed = geometry(width, height)
    if placed is None:
        return None
    _, x0 = placed
    small_w, small_h = FRAME_W // VIDEO_BLUR_DOWN, FRAME_H // VIDEO_BLUR_DOWN
    return (f"[0:v:0]split=2[bg][fg];"
            f"[bg]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,crop={small_w}:{small_h},"
            f"gblur=sigma={BLUR_RADIUS / VIDEO_BLUR_DOWN:g},scale={FRAME_W}:{FRAME_H}:flags=bilinear[b];"
            f"[fg]scale={round(width * FRAME_H / height)}:{FRAME_H}:flags=lanczos[f];"
            f"[b][f]overlay={x0}:0,setsar=1,format=yuv420p[v]")


def stage_video(cut, dest):
    """The video to burn: `cut` itself when it is 16:9 or wider (a stale `dest` is removed), else the staged copy `dest`."""
    graph = video_filter(*probe_size(cut))
    if graph is None:
        if os.path.exists(dest):
            os.remove(dest)
        return cut
    if os.path.exists(dest) and os.path.getmtime(dest) >= os.path.getmtime(cut):
        return dest
    temporary = f"{dest}.{os.getpid()}.tmp.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", cut, "-filter_complex", graph,
                    "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-c:a", "copy",
                    "-movflags", "+faststart", temporary], check=True)
    os.replace(temporary, dest)
    return dest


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
    if sys.argv[1] == "--video":
        print(stage_video(sys.argv[2], sys.argv[3]))
    elif sys.argv[1] == "--check-video":
        size = probe_size(sys.argv[2])
        print(f"{size[0]}x{size[1]}")
        sys.exit(4 if geometry(*size) else 0)
    else:
        size, staged = stage_file(sys.argv[1])
        print(json.dumps({"size": list(size), "staged": staged}))
