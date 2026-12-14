#!/usr/bin/env python3
"""Offline RapidOCR worker. stdin is one batch JSON or one batch per JSONL line.

Each batch has model=tiny|small and frames=[{id,t,path,roi?}], with an optional
batch-wide roi. Rectangles on both sides of the protocol use full-frame 0..1
coordinates. Importing the client in the lane does not import any OCR packages.
"""
import contextlib
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import unicodedata
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path


def ocr_python():
    override = os.environ.get("AUTOSLICE_OCR_PYTHON")
    if override is not None:
        return override
    # remote_python supplies the channel's runtime base. Standalone runs use the sibling of venv-main.
    base = Path(os.environ.get("AUTOSLICE_BASE") or Path(sys.prefix).parent)
    dedicated = base / "venv-ocr/bin/python"
    if dedicated.is_file() and os.access(dedicated, os.X_OK):
        return str(dedicated)
    if (Path(sys.prefix) / "models" / "PP-OCRv6_det_tiny.onnx").is_file():
        return sys.executable
    return str(dedicated)


def rect(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in value):
        return None
    return list(value) if value[0] < value[2] and value[1] < value[3] else None


UI = re.compile(r"(?:\d{3,4}p|准高清|超清|高清|标清|倍速|comments?|songlist|\d{1,2}:\d{2}(?::\d{2})?)+", re.I)


def player_chrome(text):
    token = "".join(unicodedata.normalize("NFKC", text).split())
    # The uppercase T in the player label COMMENTS can be recognised as I.
    return token == "COMMENIS" or UI.fullmatch(token) is not None


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def matches_chat(text, lines, t):
    value = normalized(text)
    if not value:
        return False
    for line in lines:
        if t - 10 <= line["t_s"] <= t + 2:
            msg = normalized(line["text"])
            if msg == value or (len(msg) >= 4 and msg in value) or (
                    len(value) >= 4 and value in msg and len(value) >= .8 * len(msg)):
                return True
    return False


def ocr_available():
    python = ocr_python()
    return os.path.isabs(python) and os.path.isfile(python) and os.access(python, os.X_OK)


def read_batch(model, frames, roi=None):
    """None is an unavailable/failed batch. A successful empty detection is a frame with boxes=[]."""
    if not frames or not ocr_available():
        return None
    command = [ocr_python(), "-I", "-B", os.path.abspath(__file__)]
    env = {"PATH": os.defpath, "HOME": "/nonexistent", "OMP_NUM_THREADS": "2", "ORT_INTRA_OP_NUM_THREADS": "2"}
    try:
        result = subprocess.run(command, input=json.dumps({"model": model, "frames": frames, "roi": roi}),
                                env=env, capture_output=True, text=True, check=True, timeout=30 + 5 * len(frames))
        doc = json.loads(result.stdout)
        if doc["engine"]["model"] != model or [(r["id"], r["t"]) for r in doc["frames"]] != [(f["id"], f["t"]) for f in frames]:
            return None
        for row in doc["frames"]:
            if not isinstance(row["boxes"], list) or any(not rect(b["box"]) or not isinstance(b["text"], str)
                    or type(b["score"]) not in (int, float) or not 0 <= b["score"] <= 1 for b in row["boxes"]):
                return None
        return doc
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


@lru_cache(maxsize=2)
def _engine(tier):
    import cv2
    import onnxruntime
    from rapidocr import ModelType, RapidOCR

    if tier not in ("small", "tiny"):
        raise ValueError("unknown OCR model")
    onnxruntime.disable_telemetry_events()
    cv2.setNumThreads(1)
    models = Path(sys.prefix) / "models"
    paths = [(models / f"PP-OCRv6_{task}_{tier}.onnx").resolve(strict=True) for task in ("det", "rec")]
    return RapidOCR(params={"Det.model_type": ModelType(tier), "Rec.model_type": ModelType(tier),
                            "Det.model_path": str(paths[0]), "Rec.model_path": str(paths[1]),
                            "Global.use_cls": False, "Global.log_level": "error", "Global.text_score": 0.0,
                            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                            "Det.limit_side_len": 960, "Det.limit_type": "max"})


def _recognize(engine, frame, roi):
    from PIL import Image

    started = time.monotonic()
    region = frame.get("roi", roi)
    region = [0, 0, 1, 1] if region is None else rect(region)
    if region is None:
        raise ValueError("invalid ROI")
    with Image.open(frame["path"]) as src:
        w, h = src.size
        x, y = int(region[0] * w), int(region[1] * h)
        cropped = src.crop((x, y, math.ceil(region[2] * w), math.ceil(region[3] * h))).convert("RGB")
        result = engine(cropped, use_cls=False)
        blank = all(hi - lo <= 3 for lo, hi in cropped.getextrema())
    boxes = []
    if result.txts:
        for quad, text, score in zip(result.boxes, result.txts, result.scores, strict=True):
            xs, ys = zip(*quad, strict=True)
            box = [max(0., (x + min(xs)) / w), max(0., (y + min(ys)) / h),
                   min(1., (x + max(xs)) / w), min(1., (y + max(ys)) / h)]
            if box[0] < box[2] and box[1] < box[3]:
                boxes.append({"box": [float(v) for v in box], "text": text, "score": float(score)})
    return {"id": frame["id"], "t": frame["t"], "boxes": boxes, "uniform": blank,
            "elapsed_s": round(time.monotonic() - started, 4)}


def _offline(event, args):
    # urllib3 probes IPv6 loopback while importing RapidOCR's download utilities.
    # Stop it before the kernel opens a socket, even on a host with active networking.
    if event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6):
        raise OSError("network disabled in OCR worker")
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise OSError("network disabled in OCR worker")


def _batch(request):
    start = time.monotonic()
    model = request["model"]
    engine = _engine(model)
    frames = [_recognize(engine, frame, request.get("roi")) for frame in request["frames"]]
    return {"engine": {"name": "PP-OCRv6", "model": model, "rapidocr": version("rapidocr"),
                       "onnxruntime": version("onnxruntime"), "intra_threads": 2},
            "elapsed_s": round(time.monotonic() - start, 4), "frames": frames}


def main():
    # ORT 1.32 starts its native telemetry worker at import; the Python toggle
    # alone is too late to prevent its delayed network probe on a long batch.
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    sys.addaudithook(_offline)
    with contextlib.suppress(PermissionError):
        os.nice(15)
    data = sys.stdin.read()
    try:
        requests = [json.loads(data)]
    except json.JSONDecodeError:
        requests = [json.loads(line) for line in data.splitlines() if line.strip()]
    for request in requests:
        with contextlib.redirect_stdout(sys.stderr):
            result = _batch(request)
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
