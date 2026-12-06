#!/usr/bin/env python3
"""read_banner.py CUT.mp4 OUT_DIR T_SECONDS

Read the midpoint picture with offline OCR. A clear fixed bar or a uniform blank picture
needs no vision call. For ambiguous pictures the normal screen_banner.md vision question
also considers player titles and recognisable works. banner.json carries the source,
raw answer and, for vision, the original call receipt.
"""
import base64
import json
import os
import re
import subprocess
import sys

import ocr_frames
import pick_frame

QUESTION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screen_banner.md")
FRAME_WIDTH = 1280
MAX_TOKENS = 200


def frame(cut, t, path):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", cut,
                    "-frames:v", "1", "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "3", path], check=True)
    with open(path, "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


PREFIX = re.compile(r"^(?:正在(?:观看|播放|游玩|看|玩)|(?:正在|今日|今天)\s*[：:])\s*[：:]?\s*(.+?)\s*$")


def local_banner(path, t, lines):
    batch = ocr_frames.read_batch("small", [{"id": "banner", "path": path, "t": t}])
    if batch is None:
        return None
    row = batch["frames"][0]
    if not row["boxes"] and row.get("uniform"):
        return {"banner": "", "work": "", "from": ""}
    candidates = [(b, m) for b in row["boxes"] if (m := PREFIX.fullmatch(b["text"].strip()))]
    if len(candidates) != 1:
        return None
    box, match = candidates[0]
    _, top, _, bottom = box["box"]
    if box["score"] < .92 or not (bottom <= .25 or top >= .78) or ocr_frames.matches_chat(box["text"], lines, t):
        return None
    work = match[1].strip(" 《》「」")
    return {"banner": box["text"].strip(), "work": work, "from": "banner"} if work else None


def main(argv):
    cut, out_dir, t = argv[1], argv[2], float(argv[3])
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "banner.jpg")
    try:
        image = frame(cut, t, path)
        lines = []
        if len(argv) > 4:
            with open(argv[4], encoding="utf-8") as fh:
                lines = json.load(fh)
        local = local_banner(path, t, lines)
        if local is None:
            with open(QUESTION_FILE, encoding="utf-8") as fh:
                question = fh.read().strip()
            base, key = os.environ.get("CPA_BASE_URL", "").rstrip("/"), os.environ.get("CPA_API_KEY", "")
            answer = pick_frame.ask(base, key, image, question, max_tokens=MAX_TOKENS, kind="banner", t=t)
            call = pick_frame.CALLS[-1]
            doc = {k: call[k] for k in ("model", "usage", "elapsed_s", "rc", "fallback_from", "fallback_reason",
                                        "fallback_note", "transport", "agy_model", "route_attempts") if k in call}
            doc.update(source="vision", answer=answer)
        else:
            doc = {"source": "local_ocr", "ocr_model": "small", "answer": json.dumps(local, ensure_ascii=False)}
    except Exception as exc:  # any failure is the tool's failure: reason on stderr, non-zero exit
        raise SystemExit(f"read_banner failed: {type(exc).__name__}: {str(exc)[:300]}") from exc
    with open(os.path.join(out_dir, "banner.json"), "w", encoding="utf-8") as fh:
        json.dump({"t": t, **doc}, fh, ensure_ascii=False, indent=1)
    print(f"{out_dir}/banner.json: {doc['source']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
