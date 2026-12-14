"""Step 3, the subtitle agent's `frame` tool: the picture at a moment of the cut.

A sentence often names something the picture shows (她头上的大墨镜, the plush in her hands, a word on the screen she
reads out).  The recognisers only hear it; the reviewer settles it by looking.  The agent asks
{"tool": "frame", "t": 51.5, "question": "她头上戴着什么"} (or "times": up to MAX_FRAMES moments) and gets, for
every moment, what the vision route saw: `seen` false means the picture does not show it, which is no evidence either
way.  The reading is step4_other_voices.read_frames with this tool's remote reader (look_at_frames.py, the cover
step's vision client); the same question at the same moments is read once and reused.  Its paid calls go to `pay`
and stand in the tool result (`cpa`), so a resumed conversation counts them again (`paid`).
"""
from __future__ import annotations

import hashlib
import json
import threading
import weakref
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from typing import Any, TypedDict

from . import step4_other_voices as ov
from .runner import Ctx
from .step_io import REMOTE_TOOLS, raise_if_vision_unavailable

TOOL = "frame"
SCRIPT = REMOTE_TOOLS / "look_at_frames.py"
PURPOSE = "subtitle-frame"
MAX_FRAMES = 3
MAX_QUESTION = 200
NOTE = "画面读数来自文字识别或视觉模型，也会看错：只是证据。seen 为 false 表示画面上看不出，不算正反证据；与各来源的音对不上就不套。"
SELF_NOTE = "本地OCR未单独定案，已将该刻画面原图随本轮消息直接发给你自己查看（如有本地OCR预扫文字已一并附上）；请结合语音与上下文亲眼看图判断，看不出就按未知处理，与音对不上不套。"
MAX_ATTACHED_IMAGES = 6


class TextRead(TypedDict):
    roi: list[float]
    anchors: list[str]


class TextFrameRequest(ov.FrameRequest):
    read_text: TextRead


def _times(req: dict[str, Any], cut_len: float) -> list[float]:
    raw = req.get("times", [req.get("t")] if "t" in req else None)
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_FRAMES:
        raise ValueError(f"frame needs t, or times with 1–{MAX_FRAMES} moments")
    if any(type(t) not in (int, float) or not 0 <= t <= cut_len for t in raw):
        raise ValueError(f"frame times must lie in the cut (0–{cut_len:.1f} s)")
    return [round(float(t), 2) for t in raw]


def _question(req: dict[str, Any]) -> tuple[str, TextRead | None]:
    if "read_text" not in req:
        question = req.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION:
            raise ValueError(f"frame needs a question about the picture (at most {MAX_QUESTION} characters)")
        return question.strip(), None
    spec = req["read_text"]
    if "question" in req or not isinstance(spec, dict) or spec.keys() != {"roi", "anchors"}:
        raise ValueError("frame read_text needs roi and anchors, without a separate question")
    roi, anchors = spec["roi"], spec["anchors"]
    if (not isinstance(roi, list) or len(roi) != 4 or any(type(x) not in (int, float) or not 0 <= x <= 1 for x in roi)
            or not (roi[0] < roi[2] and roi[1] < roi[3]) or (roi[2] - roi[0]) * (roi[3] - roi[1]) > .5):
        raise ValueError("frame read_text roi must select a bounded region of the full frame")
    if (not isinstance(anchors, list) or not 1 <= len(anchors) <= 4
            or any(not isinstance(x, str) or len(x) > 32 or sum(c.isalnum() for c in x) < 2
                   or any(c in x for c in "\r\n") for x in anchors)):
        raise ValueError("frame read_text needs 1–4 short visible text anchors")
    return f"在画面区域 {roi} 原样读含锚点 {anchors} 的一行字", {"roi": roi, "anchors": [x.strip() for x in anchors]}


_LOCK = threading.Lock()
_CLIP_LOCKS: weakref.WeakValueDictionary[Path, threading.Lock] = weakref.WeakValueDictionary()
_IN_FLIGHT: dict[tuple[Path, str], Future[ov.Readings]] = {}


def _shared_read(ctx: Ctx, key: str, frames: Sequence[ov.FrameRequest], question: str) -> ov.Readings:
    slot = (ctx.clip_dir.resolve(), key)
    with _LOCK:
        existing = _IN_FLIGHT.get(slot)
        if existing is None:
            future: Future[ov.Readings] = Future()
            _IN_FLIGHT[slot] = future
            clip_lock = _CLIP_LOCKS.setdefault(slot[0], threading.Lock())
    if existing is not None:
        return replace(existing.result(), calls=[])
    try:
        # Different questions in this clip upload into the same remote tools directory.
        with clip_lock:
            got = ov.read_frames(ctx, f"look-{key}", frames, script=SCRIPT, question=question, purpose=PURPOSE)
        future.set_result(got)
        return got
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _LOCK:
            del _IN_FLIGHT[slot]


def look(ctx: Ctx, req: dict[str, Any], cut_len: float, tag: str, pay: Callable[[dict[str, Any]], object]) -> dict[str, Any]:
    del tag  # the caller's pass label has no bearing on a picture reading
    question, spec = _question(req)
    times = _times(req, cut_len)
    frames: Sequence[ov.FrameRequest]
    if spec is None:
        frames = [{"id": f"f{i}", "t": t} for i, t in enumerate(times)]
    else:
        frames = [TextFrameRequest(id=f"f{i}", t=t, read_text=spec) for i, t in enumerate(times)]
    material = [question, times] if spec is None else [question, times, spec]
    key = hashlib.sha256(json.dumps(material, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    got = _shared_read(ctx, key, frames, question)
    for call in got.calls:
        pay(dict(call))
    spent = {"cpa": list(got.calls)} if got.calls else {}
    if got.error:       # unknown, not absent; what it cost is still counted (unless both vision routes are unavailable)
        raise_if_vision_unavailable(got.error)
        return {"question": question, "error": f"读取失败，结果未知（不是没有）：{got.error}"[:400], **spent}
    rendered: list[dict[str, Any]] = []
    attached: list[dict[str, str]] = []
    for idx, f in enumerate(got.frames):
        if f.get("deferred_to_agent") and f.get("remote_image"):
            rpath = str(f["remote_image"])
            sha = str(f.get("image_sha256") or "")
            try:
                local_copy = ctx.clip_dir / f"subs/frames/{key}_f{idx}.jpg"
                if not local_copy.is_file():
                    ctx.adapters.remote.get(rpath, local_copy)
            except (OSError, RuntimeError, KeyError):
                pass
            attached.append({"label": f"t={f['t']}s ({question})", "remote_path": rpath, "sha256": sha})
            rendered.append({"t": f["t"], "attached_to_agent": True, "source": "agent_self_vision",
                             **({"ocr_hint": str(f["ocr_hint"])} if f.get("ocr_hint") else {})})
        else:
            rendered.append({k: v for k, v in f.items() if k in ("t", "seen", "answer", "error", "source")})
    if attached:
        return {"question": question, "frames": rendered, "attached_images": attached, "note": SELF_NOTE, **spent}
    return {"question": question, "frames": rendered, "note": NOTE, **spent}


def paid(request: object, result: object) -> list[dict[str, Any]]:
    """The paid calls a recorded `frame` tool result made (for a resumed conversation's count)."""
    if not (isinstance(request, dict) and request.get("tool") == TOOL and isinstance(result, dict)):
        return []
    return [r for r in result.get("cpa") or [] if isinstance(r, dict)]


def images_of(events: Sequence[Any]) -> list[dict[str, str]]:
    """Collect deduplicated frame attachments requested so far in a Subtitle Agent trace for multimodal self-vision."""
    seen: set[tuple[str, str]] = set()
    found: list[dict[str, str]] = []
    for e in events:
        if not isinstance(e, dict) or e.get("event") != "tool_result":
            continue
        res = e.get("result")
        if not isinstance(res, dict):
            continue
        for item in res.get("attached_images") or ():
            if not isinstance(item, dict) or not item.get("remote_path"):
                continue
            ident = (str(item["remote_path"]), str(item.get("sha256") or ""))
            if ident not in seen:
                seen.add(ident)
                found.append({"label": str(item.get("label") or ""), "remote_path": ident[0], "sha256": ident[1]})
    return found[-MAX_ATTACHED_IMAGES:]
