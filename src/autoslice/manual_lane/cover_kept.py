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
- The refused frames (`passed`, `tried`, `refuse`, `refused`): every frame a pass works on is recorded (`pass_frames`: the frame
  step's choice, the frames the redo and the same-pass swap moved to); the stop that releases the frame writes them all into
  `refused_frames`, and a frame every composition refused (cover_layout_feedback.settle_frames) is written the moment it is left.
  The list lives as long as `cover_retry` does (a send-back does not clear it).
  Every way of choosing a frame then avoids it and the frames within REFUSED_NEAR_S of it: the frame step's own reuse (the
  avoid table changes, so the old reading is not used), its signature-move, near, host-face-search, far and fallback frames
  (pick_frame.py, through avoid.json), the kept frame (`frame_kept`) and the redo's alternates (`alternates`).  No frame left:
  the pass goes on as before and says why (`refused_note`).
- The picture (`remember`, `pictures`): it is recorded by handle when it is drawn (its file and sha256, the sha256 of the
  frame it was drawn on, the model).  A later pass whose picture budget is spent hands the media host that very picture
  (job `kept_pictures`, cover_candidates.kept_picture).  It is used only on the same frame bytes and is never drawn twice.

Neither gate moves: the frame is the one whose reading passed, and the picture budget stays one.  A manual
`redo --from title_cover` drops `cover_retry`, and every record with it: an explicit fresh start."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

_Choice = TypeVar("_Choice", bound=tuple[Any, ...])
REFUSED = "REFUSED"       # frame_reads.REFUSED: the verdict of a frame row pick_frame passed over for it
KEPT_FRAME = "（本片重做封面：沿用前一遍选定并判读过的这一帧，未再调用；改的是字，不换画面）"
KEPT_REDO_FRAME = "（本片重做封面：沿用前一遍封面所在的换帧 {t:.2f}s，未再调用；改的是字，不换画面）"
FRAME_STEP_ONLY = ("host_face_search", "far_search", "base", "action")   # what the frame step read about its own choice
FRAME_KEYS = ("chosen", "boxes", "frame_size")                             # what _frame_choice needs of a frame record
PAID_KINDS = ("cutout", "ai_sticker")     # step6_cover.COVER_AI_ROUTES: the routes whose layer is a generated picture
HANDLE_KEYS = ("path", "sha256", "frame_sha256", "model", "reported_model")
# A frame refused for the host's head cut off or a face that cannot be measured stays refused for as long as she holds the pose.  The
# candidate frames are 4 s apart (step6_cover.FRAME_OFFSETS_S) and the signature-move frames 2 s (pick_frame.ACTION_STEP_S): 3 s
# takes out the refused frame and its neighbour on the move's grid and leaves the other candidates.  Not SAME_TIME_S (15 s): that
# is for covers that look alike, and would take out every candidate near the moment (1219: of 16 moments only one cut her head).
REFUSED_NEAR_S = 3.0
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


def refused(ctx: Any) -> list[float]:
    """The frames (seconds into the cut) a pass of this clip stopped on."""
    return [float(t) for t in _retry(ctx).get("refused_frames") or []]


def is_refused(ctx: Any, t: float) -> bool:
    return any(abs(t - r) < REFUSED_NEAR_S for r in refused(ctx))


def avoid_refused(ctx: Any) -> dict[str, Any]:
    """The part of pick_frame's avoid table that names the refused frames (nothing when there are none: the table, and a reading
    made on it, stay as they were)."""
    times = refused(ctx)
    return {"refused": {"times": times, "within_s": REFUSED_NEAR_S}} if times else {}


def passed(ctx: Any, choice: _Choice) -> _Choice:
    """The frame step's answer `choice` = (time, note, boxes): the pass works on that time, which a verdict stop then refuses."""
    _save(ctx, "pass_frames", [choice[0]])
    return choice


def tried(ctx: Any, t: float) -> None:
    """The pass moves to the frame `t` (the redo's other frame, a same-pass swap): a verdict stop refuses it too."""
    frames = [float(x) for x in _retry(ctx).get("pass_frames") or []]
    if not any(_same(t, x) for x in frames):
        _save(ctx, "pass_frames", [*frames, float(t)])


def refuse(ctx: Any, t: float) -> None:
    """Every composition refused the frame `t` (or the pass stopped on it): no way of choosing a frame takes it again."""
    if not any(_same(t, r) for r in refused(ctx)):
        _save(ctx, "refused_frames", [*refused(ctx), float(t)])


def alternates(ctx: Any, times: list[float]) -> list[float]:
    """The frames the redo may move to: those the frame step looked at, less the refused ones."""
    return [t for t in times if not is_refused(ctx, t)]


def looked_at(ctx: Any) -> list[float]:
    """The frames the frame step looked at (frames.json `times`) less the refused ones: where the same-pass swap moves to."""
    times = (_frames(ctx) or {}).get("times")
    return alternates(ctx, [float(x) for x in times] if isinstance(times, list) else [])


def refused_note(doc: Mapping[str, Any]) -> str:
    """The PROCESS words on the frames pick_frame passed over because an earlier pass stopped on them."""
    rows = [c for c in doc.get("checked") or [] if c.get("verdict") == REFUSED]
    return "；上一遍因这一带的帧停下，不再取：" + "、".join(f"{float(c['t']):.1f}s" for c in rows) if rows else ""


def frame_kept(ctx: Any, earlier: object) -> dict[str, Any] | None:
    """{doc, note} when the frame step keeps the frame (an open rewind chain, not released by a stop, the frame not refused):
    `doc` is the record `_frame_choice` reads (the frame step's own, `earlier`, or a redo frame's); None when it picks afresh."""
    retry = _retry(ctx)
    if not (retry.get("active") and not retry.get("released") and isinstance(earlier, Mapping) and earlier.get("chosen") is not None):
        return None
    kept = retry.get("kept_frame") or {}
    if is_refused(ctx, float(earlier["chosen"] if kept.get("chosen") is None else kept["chosen"])):
        return None      # a send-back after the stop that released it: the frame is still the one nothing fit on
    if kept.get("chosen") is None or _same(kept["chosen"], earlier["chosen"]):
        return {"doc": earlier, "note": KEPT_FRAME}
    doc = {k: v for k, v in earlier.items() if k not in FRAME_STEP_ONLY}
    doc.update(kept)
    return {"doc": doc, "note": KEPT_REDO_FRAME.format(t=float(kept["chosen"]))}


def release(ctx: Any, reason: str) -> None:
    """Step 6 stopped with `reason` on the frame it worked on: a verdict on that frame (FRAME_VERDICTS, a renderer refusal) makes
    the next run pick afresh, and not that frame again (`refused`; a send-back or a rewind keeps the frame it then works on); a
    service failure keeps the frame for the next run."""
    if reason in FRAME_VERDICTS or reason.startswith("COVER_RENDER_FAILED_RC"):
        _save(ctx, "released", True)
        for t in _retry(ctx).get("pass_frames") or []:
            refuse(ctx, t)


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
