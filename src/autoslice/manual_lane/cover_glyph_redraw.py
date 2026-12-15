"""A line-template cover candidate whose reader copied a Chinese character as another is drawn again with that character in the second
font and read again (70-cover 第 7 条; h1212-cover-glyph-sticker item 1).

The skill's glyph_twins.doubt switches such a character to the second font (COLLISION_SWITCH: the measure does not separate Chinese
look-alikes, 213850 「纱」 read as 「约」).  The blocks layout already redraws its own picture so (cover_blocks.try_blocks); a candidate of a
line template (213850's cover was one) only failed its thumbnail, and with every candidate failing the clip stopped with the frame let go
and the one paid picture lost over a glyph.  Here the candidate is drawn again from its own spec on the media host (cover_blocks_run.py
redraw, the style it was drawn in pinned), the redraw replaces the candidate's picture (here and there; the first one is kept as
<cid>.pre-glyph.png) and the post-render check reads it; its spec keeps `glyph_fonts`, so a later redraw of the same candidate keeps the
switch.  When the redraw is refused or reads wrong too, the candidate keeps its failing verdict."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .cover_blocks import _remote_run, switched_of

_DEFAULT_WHITE_STYLES = (
    "s1-blue-pink-t4-r70-white",
    "s5-pink-blue-t3-r85-white",
    "s6-blue-purple-tm2-r55-white",
)


def _excluded_styles_for_legibility(styles_path: object, *, multi_line: bool) -> list[str]:
    from src.autoslice import cover_style_rotation
    from . import channel

    candidates = [Path(str(styles_path))] if styles_path else []
    candidates.append(channel.asset("cover_style_rotation.json"))
    candidates.append(cover_style_rotation.REPO_TABLE)
    for cand_p in candidates:
        if not cand_p.is_file():
            continue
        try:
            doc = json.loads(cand_p.read_text(encoding="utf-8"))
            found = [
                str(s["style_id"])
                for s in doc.get("styles") or []
                if isinstance(s, dict)
                and s.get("style_id")
                and (s.get("stroke") == "white" or (multi_line and float(s.get("size_ratio") or 1.0) < 0.80))
            ]
            if found:
                return found
        except (OSError, ValueError, TypeError):
            pass
    return list(_DEFAULT_WHITE_STYLES)


def redraw(ctx: Any, job: Mapping[str, Any], row: dict[str, Any], verdict: Mapping[str, Any],
           check: Callable[[str | None], Mapping[str, Any]], process: list[str]) -> Mapping[str, Any]:
    """The verdict of candidate `row` after the redraw, or `verdict` as it was when nothing is redrawn.  `check(expect_sha)` is the
    post-render check of the candidate's picture (it reads <cid>.png on the media host)."""
    switch = switched_of(verdict)
    spec = row.get("spec")
    if verdict.get("status") != "FAIL" or not switch or not isinstance(spec, dict) or spec.get("glyph_fonts") or spec.get("blocks"):
        return verdict
    cid = str(row["id"])
    pinned = {**{k: v for k, v in spec.items() if k not in ("blur", "blur_src")}, "glyph_fonts": switch, "style_id": (row.get("render") or {}).get("style_id") or spec.get("style_id")}
    result = _remote_run(ctx, f"{cid}-glyph", {
        "op": "redraw", "renderer": job["renderer"], "styles": job["styles"], "font": job["font"], "out": f"{ctx.remote_dir}/cover/cand",
        "id": cid, "spec": pinned, "font_routing": job.get("font_routing", False), "recent_font_ids": job.get("recent_font_ids") or [],
        "recent_style_ids": job.get("recent_style_ids") or [], "content_sha256": job.get("content_sha256")})
    if result.get("status") != "RENDERED":
        process.append(f"封面字：{cid} 上 {'、'.join(switch)} 被读成别的字，改用第二字体重画没成（{result.get('code')}）；候选照旧不过")
        return verdict
    local = ctx.clip_dir / f"cover/cand/{cid}.png"
    sha = hashlib.sha256(local.read_bytes()).hexdigest()
    if sha != result.get("image_sha256"):
        raise ValueError(f"COVER_IMAGE_MISMATCH: the redraw of {cid} fetched is not the picture the tool reported")
    row.update(spec=pinned, image=result["image"], image_sha256=sha)
    again = check(sha)
    process.append(f"封面字：{cid} 上 {'、'.join(switch)} 被读成别的字（{str(verdict.get('reason', ''))[:100]}），改用第二字体重画再读："
                   f"{again.get('status')}")
    return again


def legibility_redraw(ctx: Any, job: Mapping[str, Any], row: dict[str, Any], verdict: Mapping[str, Any],
                      check: Callable[[str | None], Mapping[str, Any]], process: list[str]) -> Mapping[str, Any]:
    """Redraw a non-blocks candidate once with `sans_heavy` and white-stroke styles excluded when 180px readback still fails."""
    spec = row.get("spec")
    if (verdict.get("status") != "FAIL" or verdict.get("punch_legible") is not False
            or not isinstance(spec, dict) or spec.get("blocks") or spec.get("_legibility_redraw")
            or not all(k in job for k in ("renderer", "styles", "font"))):
        return verdict
    cid = str(row["id"])
    multi_line = len(spec.get("lines") or []) >= 2
    excluded_styles = _excluded_styles_for_legibility(job.get("styles"), multi_line=multi_line)
    clean_spec = {k: v for k, v in spec.items() if k not in ("style_id", "blur", "blur_src")} | {"font_id": "sans_heavy", "_legibility_redraw": True}
    recent_styles = list(dict.fromkeys([*(str(x) for x in (job.get("recent_style_ids") or ()) if x), *excluded_styles]))
    result = _remote_run(ctx, f"{cid}-legible", {
        "op": "redraw", "renderer": job["renderer"], "styles": job["styles"], "font": job["font"],
        "out": f"{ctx.remote_dir}/cover/cand", "id": cid, "spec": clean_spec, "font_routing": True,
        "recent_font_ids": [], "recent_style_ids": recent_styles, "content_sha256": job.get("content_sha256"),
    })
    if result.get("status") != "RENDERED":
        process.append(f"封面清晰度重画：{cid} 180px 盲读未过，切换思源黑体与深色描边重画未成（{result.get('code')}）；维持原判定")
        return verdict
    local = ctx.clip_dir / f"cover/cand/{cid}.png"
    sha = hashlib.sha256(local.read_bytes()).hexdigest()
    if sha != result.get("image_sha256"):
        raise ValueError(f"COVER_IMAGE_MISMATCH: the legibility redraw of {cid} fetched is not the picture the tool reported")
    row.update(spec=clean_spec, image=result["image"], image_sha256=sha)
    if isinstance(row.get("render"), dict) and result.get("style_id"):
        row["render"]["style_id"] = result["style_id"]
    again = check(sha)
    process.append(f"封面清晰度重画：{cid} 180px 盲读未过，改用思源黑体与深色描边样式（{result.get('style_id')}）免费重画再读：{again.get('status')}")
    return again
