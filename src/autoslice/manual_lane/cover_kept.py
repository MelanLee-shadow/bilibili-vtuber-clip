"""What a step-6 rerun keeps from an earlier pass of the same clip: the frame it worked on and the picture it paid for.

Admin 12-12 (h1212-v3-finish-4): a send-back changes the words, not whether a host face or a paid picture exists.  Two
replays (1587650, 213850) and production 1501240 lost their cover on a rerun.  The rerun asked for a new frame (the new
words moved the cover moment, and a reading the fallback model gave is never reused), and on that frame the host's face
was not confirmed.  The clip's one paid picture (维护者 11-18, U138: a screenshot or an emote first, one generated picture
only when none passes) was keyed by its prompt, which the new words change: it could be neither reused nor drawn again.

- The frame (`working_frame`, `frame_kept`): every pass records the frame it works on in `cover_retry.kept_frame` (the
  frame step's choice with its reading; the redo frame a cover or the paid picture was then made on, with that redo's own
  box reading).  While a rewind chain is open (`cover_retry.active`: the pair sent back, a composition rejected), the next
  pass takes that frame and asks nothing.  A pass that stops with a verdict on it (nothing fits, nothing eligible, the
  thumbnail unreadable: FRAME_VERDICTS) releases it (`release`): the run after such a stop picks afresh, so a frame on which
  nothing fits is not tried forever; a stop for a service (a model or a tool that did not answer) keeps it.  The next
  send-back or rewind keeps again.  The redo's other frames are the ones the frame step looked at.
- The picture (`remember`, `pictures`): it is recorded by handle when it is drawn (its file and sha256, the sha256 of the
  frame it was drawn on, the model).  A later pass whose picture budget is spent hands the media host that very picture
  (job `kept_pictures`, cover_candidates.kept_picture).  It is used only on the same frame bytes and is never drawn twice.

Neither gate moves: the frame is the one whose reading passed, and the picture budget stays one.  A manual
`redo --from title_cover` drops `cover_retry`, and every record with it: an explicit fresh start."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

KEPT_FRAME = "（本片重做封面：沿用前一遍选定并判读过的这一帧，未再调用；改的是字，不换画面）"
KEPT_REDO_FRAME = "（本片重做封面：沿用前一遍封面所在的换帧 {t:.2f}s，未再调用；改的是字，不换画面）"
FRAME_STEP_ONLY = ("host_face_search", "far_search", "base", "action")   # what the frame step read about its own choice
FRAME_KEYS = ("chosen", "boxes", "frame_size")                             # what _frame_choice needs of a frame record
PAID_KINDS = ("cutout", "ai_sticker")     # step6_cover.COVER_AI_ROUTES: the routes whose layer is a generated picture
HANDLE_KEYS = ("path", "sha256", "frame_sha256", "model", "reported_model")
# the stops that are a verdict on the frame the pass worked on (any renderer refusal, COVER_RENDER_FAILED_RC<n>, is one too);
# a model, a tool or an asset that did not answer (CPA_CALL_FAILED, COVER_TOOL_FAILED, GUEST_*, ...) says nothing about it
FRAME_VERDICTS = ("COVER_LAYOUTS_EXHAUSTED", "COVER_NO_ELIGIBLE_CANDIDATE", "COVER_TEXT_UNREADABLE", "COVER_LAYOUT_INAPPLICABLE")


def _retry(ctx: Any) -> dict[str, Any]:
    state = getattr(ctx, "state", None)       # a context without clip state (as remember_generated_picture allows) keeps nothing
    return (state.data.get("cover_retry") if state is not None else None) or {}


def _save(ctx: Any, key: str, value: object) -> None:
    state = getattr(ctx, "state", None)
    if state is None:
        return
    with state.lock:
        retry = state.data.setdefault("cover_retry", {})
        if retry.get(key) != value:
            retry[key] = value
            state.save()


def _frames(ctx: Any) -> dict[str, Any] | None:
    try:
        doc = json.loads((ctx.clip_dir / "cover/frames.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("chosen") is not None else None


def _same(a: object, b: object) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) < 0.01   # type: ignore[arg-type]


def note_frame(ctx: Any, doc: Mapping[str, Any]) -> None:
    """Record the frame a pass made its cover or its paid picture on (a frame record: chosen, boxes, frame_size)."""
    _save(ctx, "kept_frame", {k: doc.get(k) for k in FRAME_KEYS})


def working_frame(ctx: Any, t: float) -> list[float] | None:
    """The pass works on the frame `t`: record it (the frame step's choice; a redo frame already recorded at `t` stays), and
    return the frames the frame step looked at for the redo's alternates, or None when that record is not about `t`."""
    doc, kept = _frames(ctx), _retry(ctx).get("kept_frame") or {}
    if doc is not None and _same(doc["chosen"], t) and not _same(kept.get("chosen"), t):
        note_frame(ctx, doc)
    elif doc is None or not (_same(doc["chosen"], t) or _same(kept.get("chosen"), t)):
        return None
    times = doc.get("times")
    return [float(x) for x in times] if isinstance(times, list) and times else None


def frame_kept(ctx: Any, earlier: object) -> dict[str, Any] | None:
    """{doc, note} when the frame step keeps the frame (an open rewind chain, not released by a stop): `doc` is the record
    `_frame_choice` reads (the frame step's own, `earlier`, or a redo frame's); None when it picks afresh."""
    retry = _retry(ctx)
    if not (retry.get("active") and not retry.get("released") and isinstance(earlier, Mapping) and earlier.get("chosen") is not None):
        return None
    kept = retry.get("kept_frame") or {}
    if kept.get("chosen") is None or _same(kept["chosen"], earlier["chosen"]):
        return {"doc": earlier, "note": KEPT_FRAME}
    doc = {k: v for k, v in earlier.items() if k not in FRAME_STEP_ONLY}
    doc.update(kept)
    return {"doc": doc, "note": KEPT_REDO_FRAME.format(t=float(kept["chosen"]))}


def release(ctx: Any, reason: str) -> None:
    """Step 6 stopped with `reason` on the frame it worked on: a verdict on that frame (FRAME_VERDICTS, a renderer refusal) makes
    the next run pick afresh (a send-back or a rewind keeps again); a service failure keeps the frame for the next run."""
    if reason in FRAME_VERDICTS or reason.startswith("COVER_RENDER_FAILED_RC"):
        _save(ctx, "released", True)


def remember(ctx: Any, results: Sequence[Mapping[str, Any] | None], frame: Mapping[str, Any] | None = None) -> list[str]:
    """Record the paid picture the route jobs just drew (each tool result's `generations`, with the sha256 of the frame it was
    drawn on; `frame`: that frame's record when it is a redo frame, which then becomes the kept frame), and return the PROCESS
    lines of the pictures they used by handle instead."""
    lines = []
    for result in results:
        for kind, made in ((result or {}).get("generations") or {}).items():
            if kind not in PAID_KINDS or not isinstance(made, Mapping) or not made.get("sha256"):
                continue
            if made.get("kept"):
                lines.append(f"{kind}：沿用本片前一遍已出的那张 AI 图（{made.get('model') or '模型未记'}，"
                             f"sha256 {str(made['sha256'])[:12]}；每片只出 1 张，U138），未再生图")
            elif not made.get("reused"):
                frame_sha = (result or {}).get("frame_sha256")
                handle = dict(made, kind=kind, frame_sha256=frame_sha)
                _save(ctx, "paid_picture", {k: handle.get(k) for k in ("kind", *HANDLE_KEYS)})
                if frame is not None:
                    note_frame(ctx, frame)
    return lines


def pictures(ctx: Any) -> dict[str, dict[str, Any]]:
    """{kind: handle} of the clip's paid picture, for a job whose picture budget is spent."""
    handle = _retry(ctx).get("paid_picture")
    if not isinstance(handle, Mapping) or not all(handle.get(k) for k in ("kind", "path", "sha256", "frame_sha256")):
        return {}
    return {str(handle["kind"]): {k: handle.get(k) for k in HANDLE_KEYS}}
