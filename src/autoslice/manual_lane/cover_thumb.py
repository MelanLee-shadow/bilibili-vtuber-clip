"""Step 6 cover: the thumbnail check (70-cover; the approved batch was looked at at 180 px wide).

The chosen picture is shrunk to `cover.thumb_width_px` on the media host and a CPA vision reading says whether the host's
face is still recognisable and whether the punchline is still legible.  A reading that says no is asked twice more there
and an axis fails only when most readings fail it (the tool's `settle`): one reading of a borderline picture must not
send a usable free candidate away.  A tool or answer problem is `UNJUDGED` (recorded, never blocking).

`post_render` is the ONE check every cover image passes after it is drawn, whichever layout drew it (the lines of a template, the
text blocks, a step 9 review's re-render): it reads the image file that becomes the cover (its sha256 is the check's identity), has the
thumbnail judge read that same picture, and answers the judge's one kind of doubt that is not a defect of the picture: "the character X
is written as Y" while X is what the cover says.  That is a doubt that X cannot be read at this size, and the one glyph definition
(the skill's glyph_twins.doubt, measured on the glyphs as drawn) settles it: a pair measured distinct is not a veto (the judge's FAIL
for it is dropped, every other finding stands); a pair measured alike is returned in `glyph_doubts` for the path that drew the
picture to redraw with that character in the second font.  `write_cover` is the only place a cover.png is written: it refuses bytes
that are not the ones `post_render` read (tests/manual_lane/test_cover_post_render_entry.py enumerates the writers)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from .adapters import remote_python, root_script
from .step_io import REMOTE_TOOLS, _local, _render, _run_remote, raise_if_vision_unavailable, vision_models

if TYPE_CHECKING:
    from .runner import Ctx
    from .state import CpaEvent

THUMB_TOOL = REMOTE_TOOLS / "cover_thumb.py"


class ThumbVerdict(TypedDict, total=False):
    status: str                    # PASS | FAIL | UNJUDGED
    face_recognizable: bool | None
    punch_legible: bool | None
    reason: str
    width_px: int
    elapsed_s: float | None
    readings: int
    doubts: list[list[str]]        # [shown, read_as] pairs every failing reading of the punchline doubts (doubts_of)
    glyph_doubts: list[dict[str, object]]   # glyph_twins.doubt's answer for each of them (post_render)
    image_sha256: str | None       # the sha256 of the picture the verdict is about (post_render)
    cid: str                       # the candidate id the verdict is about (a redraw gets its own)


def read_thumb(result: dict[str, object] | None, rc: int, width: int) -> ThumbVerdict:
    """The verdict of one thumb.result.json: both readings must be present and boolean to be judged."""
    verdict = (result or {}).get("verdict")
    out: ThumbVerdict = {"status": "UNJUDGED", "face_recognizable": None, "punch_legible": None, "width_px": width}
    if rc != 0 or not isinstance(verdict, dict):
        out["reason"] = f"缩略图判定没有得到可读的答案（rc={rc}）"
        return out
    axes = {k: verdict.get(k) for k in ("face_recognizable", "punch_legible")}
    if not all(isinstance(a, dict) and isinstance(a.get("pass"), bool) for a in axes.values()):
        out["reason"] = "缩略图判定的答案缺项或不是布尔值"
        return out
    face, punch = (cast("dict[str, object]", axes[k]) for k in ("face_recognizable", "punch_legible"))
    out.update(face_recognizable=cast(bool, face["pass"]), punch_legible=cast(bool, punch["pass"]),
               status="PASS" if punch["pass"] else "FAIL",
               reason=f"脸：{face.get('reason')}；笑点字：{punch.get('reason')}")
    return out


_QUOTED_CHAR = re.compile(r"[“\"「『‘']([^“”\"「」『』‘’']{1})[”\"」』’']")


def doubts_of(reason: str, text: str) -> list[tuple[str, str]]:
    """What one reading's words doubt: [(X, Y)] for each character X the cover text holds that the reading says is written as a
    character Y the text does not hold (both quoted alone, 「“狗”字被写成了“拘”」).  [] when it says no such thing."""
    singles = list(dict.fromkeys(_QUOTED_CHAR.findall(reason)))
    return [(x, y) for x in singles if x in text for y in singles if y not in text]


def reading_doubts(readings: Sequence[object], lines: Sequence[str]) -> list[list[str]]:
    """The doubts every failing reading of the punchline shares: [] unless each of them names the same pair (a reading that fails
    the picture for another reason leaves the verdict a FAIL)."""
    text = "".join(lines)
    failing = []
    for reading in readings:
        verdict = (reading.get("verdict") if isinstance(reading, dict) else None) or {}
        punch = verdict.get("punch_legible") if isinstance(verdict, dict) else None
        if isinstance(punch, dict) and punch.get("pass") is False:
            failing.append(set(doubts_of(str(punch.get("reason") or ""), text)))
    common = set.intersection(*failing) if failing else set()
    return [list(pair) for pair in sorted(common)] if failing and all(failing) else []


def check_thumb(ctx: Ctx, cid: str, *, width: int, lines: list[str], identity: str, out: str | None = None
                ) -> tuple[ThumbVerdict, list[CpaEvent]]:
    """Shrink candidate `cid` on the media host and read it.  Returns the verdict and one cpa record per reading.  `out`: the
    media-host directory holding <cid>.png (default the candidates' directory)."""
    rd = ctx.remote_dir
    remote_out = out or f"{rd}/cover/cand"
    vision_model, fb_model, fb_effort = vision_models()
    job = {"out": remote_out, "id": cid, "width": width, "judge_model": vision_model,
           "fallback_model": fb_model, "fallback_effort": fb_effort,
           "question": _render("cover_thumb.md", lines=" / ".join(lines), identity=identity)}
    local_job = _local(ctx, f"cover/thumb-{cid}.job.json")
    local_job.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx.adapters.remote.put(THUMB_TOOL, f"{rd}/cover/cover_thumb.py")
    ctx.adapters.remote.put(local_job, f"{rd}/cover/thumb-{cid}.job.json")
    res = _run_remote(ctx, f"s6-cover-thumb-{cid}", root_script(
        remote_python(f"{rd}/cover/cover_thumb.py {rd}/cover/thumb-{cid}.job.json"), env=["cpa"],
        owned=f"{rd}/cover", recursive=True), timeout=900)
    raise_if_vision_unavailable(res.stdout + "\n" + res.stderr)
    result: dict[str, object] | None = None
    try:
        path = _local(ctx, f"cover/cand/{cid}.thumb.result.json")
        ctx.adapters.remote.get(f"{remote_out}/{cid}.thumb.result.json", path)
        result = json.loads(path.read_text(encoding="utf-8"))
        ctx.adapters.remote.get(f"{remote_out}/{cid}.thumb.png", _local(ctx, f"cover/cand/{cid}.thumb.png"))
    except (RuntimeError, OSError, ValueError):
        pass
    verdict = read_thumb(result, res.rc, width)
    if verdict.get("punch_legible") is False:
        verdict["doubts"] = reading_doubts(cast("list[object]", (result or {}).get("readings") or []), lines)
    calls = cast("list[dict[str, object]]", (result or {}).get("calls") or [])
    if fb_notes := list(dict.fromkeys(str(c["fallback_note"]) for c in calls if c.get("fallback_note"))):
        verdict["reason"] = f"{verdict.get('reason', '')}（{'；'.join(fb_notes)}）".lstrip("；")
    spent = [cast(float, c["elapsed_s"]) for c in calls if isinstance(c.get("elapsed_s"), (int, float))]
    verdict["elapsed_s"] = round(sum(spent), 1) if spent else None
    verdict["readings"] = len(cast("list[object]", (result or {}).get("readings") or [])) or len(calls)
    records = [cast("CpaEvent", {"call_id": f"cover-thumb-{cid}" + (f"-{n}" if n > 1 else ""), "kind": "vision",
                                 "model": c.get("model") or vision_model, "rc": c.get("rc", res.rc),
                                 "elapsed_s": c.get("elapsed_s"), "usage": c.get("usage"),
                                 **({k: c[k] for k in ("fallback_from", "fallback_reason", "fallback_note") if k in c})})
               for n, c in enumerate(calls, 1)]
    return verdict, records or [cast("CpaEvent", {"call_id": f"cover-thumb-{cid}", "kind": "vision", "model": vision_model,
                                                  "rc": res.rc, "elapsed_s": None, "usage": None})]


def post_render(ctx: Ctx, cid: str, *, image: Path | None, lines: Sequence[str], identity: str, width: int,
                measure: Callable[[list[list[str]]], list[dict[str, object]] | None] | None = None,
                out: str | None = None, expect_sha: str | None = None) -> tuple[ThumbVerdict, list[CpaEvent]]:
    """THE check after a cover is drawn (module docstring): `image` is the file that becomes the cover (its sha256 is recorded;
    `expect_sha` is the sha256 the drawing tool reported for it, a different file is refused), the judge reads `cid` on the media host.
    `measure(pairs)` answers glyph_twins.doubt for each [shown, read_as] pair (None when it cannot): a FAIL whose only cause is
    such pairs, every one measured distinct, becomes a PASS with the measurements recorded; a pair measured alike stays a FAIL with
    `glyph_doubts` for the drawing path to answer by redrawing that character in the second font."""
    sha = hashlib.sha256(image.read_bytes()).hexdigest() if image is not None and image.is_file() else None
    if expect_sha and sha and sha != expect_sha:
        raise ValueError(f"COVER_IMAGE_MISMATCH: {cid} on disk is not the picture the drawing tool reported")
    verdict, calls = check_thumb(ctx, cid, width=width, lines=list(lines), identity=identity, out=out)
    verdict["image_sha256"], verdict["cid"] = sha, cid
    if verdict["status"] == "FAIL" and verdict.get("punch_legible") is False and (pairs := verdict.get("doubts")):
        found = measure(pairs) if measure else None
        if found is None or any(d.get("status") == "UNMEASURED" for d in found):
            verdict["glyph_doubts"] = [{"status": "UNMEASURED", "shown": p[0], "read_as": p[1]} for p in pairs]
        else:
            verdict["glyph_doubts"] = found
            if all(d.get("status") == "DISTINCT" for d in found):
                verdict.update(status="PASS", punch_legible=True)
                verdict["reason"] = (f"{verdict.get('reason', '')}（判官存疑的字形按实际画出的字量过："
                                     + "；".join(f"「{d['shown']}」与「{d['read_as']}」差 {d.get('gap')}（容差 {d.get('side')}）" for d in found)
                                     + "，不撞，不当作否决）")
    return verdict, calls


def write_cover(path: Path, data: bytes, verdict: ThumbVerdict | None) -> None:
    """The only place a cover.png is written: `data` must be the very picture `post_render` read (`verdict["image_sha256"]`)."""
    if verdict is None or not verdict.get("image_sha256"):
        raise ValueError("COVER_NOT_CHECKED: the picture was never read by the post-render check")
    if hashlib.sha256(data).hexdigest() != verdict["image_sha256"]:
        raise ValueError("COVER_IMAGE_MISMATCH: the bytes written are not the picture the post-render check read")
    path.write_bytes(data)
