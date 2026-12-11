"""Step 9's cover: the layout is chosen again for changed words, and the drawn picture passes the one post-render check (70-cover).

公开规则, clip 426670: step 9 changed the cover words 「kmx大声狂吠」 to 「流浪小狗」 and drew them again on the layout step 6 had
chosen, never choosing it again, although the blocks layout he had chosen the 120 version of was open to this picture; the picture
was also written as the cover without the thumbnail check that every step 6 picture passes. `choose_and_check` is the one entry for
a step 9 cover: the layouts new to the picture first (the text blocks: step6_cover_round.rechoose_layout, the same writer, renderer, face
rule and check as step 6), else the layout the picture has (`host._render`), then cover_thumb.post_render on the picture that is
returned, which review_cover._apply writes with cover_thumb.write_cover.

`host` is review_cover (its picture lookup, its in-place render and its refusals: this module only orders them)."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from .cover_blocks import switched_of
from .cover_thumb import post_render


def choose_and_check(host, ctx, lines, *, allow_soft=False, title=None, cpa_calls=None):
    """(choice, rendered, image) for the changed words; `rendered["_checked"]` is the post-render verdict of `image`.  A thumbnail
    the words cannot be read in is the same refusal as a title too big (the words are mended)."""
    choice, rendered, image = rechoose(host, ctx, lines, title, cpa_calls) or host._render(
        ctx, lines, allow_soft=allow_soft, title=title, cpa_calls=cpa_calls)
    if "_checked" not in rendered:
        rendered["_checked"] = post_render_of(ctx, image, lines, cpa_calls)
    if (switch := switched_of(rendered["_checked"])) and rendered.get("layout") != "blocks" and "_recompose" not in rendered:
        ctx._review_glyph_fonts = switch      # the judge read a character as another and the glyph measure agrees: drawn again in the second font
        try:
            choice, rendered, image = host._render(ctx, lines, allow_soft=allow_soft, title=title, cpa_calls=cpa_calls)
        finally:
            ctx._review_glyph_fonts = None
        rendered["_checked"] = dict(post_render_of(ctx, image, lines, cpa_calls), glyph_switched=switch)
    if (verdict := rendered["_checked"]).get("status") == "FAIL":
        raise host.CoverTitleTooSmall(f"缩略图上字读不清：{str(verdict.get('reason'))[:200]}")
    return choice, rendered, image


def post_render_of(ctx, image, lines, cpa_calls):
    """cover_thumb.post_render of a drawn picture that is on this machine only: it is put on the media host and the judge reads that file."""
    from src.autoslice.profile.cover_profile_assets import profile_asset_text

    from .lane_rules import rules
    from .step6_cover_round import Rechoice
    from .step_io import _local
    rd, here = ctx.remote_dir, _local(ctx, "cover/review-render/review-final.png")
    here.write_bytes(image)
    ctx.adapters.remote.put(here, f"{rd}/cover/review-render/review-final.png")
    job = json.loads((ctx.clip_dir / "cover/job.json").read_text(encoding="utf-8"))
    verdict, made = post_render(ctx, "review-final", image=here, lines=lines, identity=profile_asset_text("cover_identity_prompt").strip(),
                                width=rules("cover")["thumb_width_px"], out=f"{rd}/cover/review-render",
                                measure=lambda pairs: Rechoice(ctx, job, cpa_calls).glyph(pairs, lines))
    cpa_calls.extend(made)
    return verdict


def rechoose(host, ctx, lines, title, cpa_calls):
    """The blocks layout for the changed words, as a step 9 render (the shape `host._render` returns), or None when the blocks do not
    apply to this picture or these words (the reason is a PROCESS line; the caller keeps the layout it had)."""
    if title is None or cpa_calls is None or not (ctx.clip_dir / "cover/job.json").is_file():
        return None
    tried = ctx.__dict__.setdefault("_review_blocks", {})
    if (key := tuple(lines)) in tried:
        return tried[key]
    tried[key] = None
    from src.autoslice.profile.cover_profile_assets import profile_asset_text

    from .step6_cover_round import rechoose_layout
    from .step_io import _local
    choice, row = host._chosen_input(ctx)
    tag = "-review-" + hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:8]
    outcome = rechoose_layout(ctx, {**row, "id": choice["chosen"]}, lines, title=title, identity=profile_asset_text("cover_identity_prompt").strip(),
                              names=host.participant_names(ctx.session), calls=cpa_calls, tag=tag)
    ctx.__dict__.setdefault("_review_blocks_notes", []).extend(outcome.process or [f"多块字：复审改字后留现行版式：{outcome.reason}"])
    if not outcome.applied:
        return None
    cid, rd, cand = Path(outcome.image).stem, ctx.remote_dir, ctx.clip_dir / "cover/cand"
    for suffix, name in ((".png", "cover.png"), (".jpg", "cover.jpg"), (".pre-overlay.png", "pre-overlay.png"), (".title-mask.png", "title-mask.png")):
        if suffix not in (".png", ".jpg"):
            ctx.adapters.remote.get(f"{rd}/cover/cand/{cid}{suffix}", cand / f"{cid}{suffix}")
        shutil.copyfile(cand / f"{cid}{suffix}", _local(ctx, f"cover/review-render/{name}"))
    image = (cand / f"{cid}.png").read_bytes()
    result, spec = outcome.result, row["spec"]
    base_job = json.loads((ctx.clip_dir / "cover/job.json").read_text(encoding="utf-8"))
    template = (row.get("render") or {}).get("template_id") or (row.get("cover_layout") or {}).get("template_id")
    rendered = {"lines": lines, "image_sha256": result["image_sha256"], "pixel_audit": result["pixel_audit"], "spec": spec,
                "selection": {"style_id": result["style_id"]}, "template_id": template,
                "rendered": [{"size": r["size"], "layout": r["layout"], "text": r["text"]} for r in result["blocks"]],
                "punch_floor_px": row.get("punch_floor_px") or base_job["rules"]["punch_floor_px"], "protected_faces": host._protected_faces(row, spec),
                "face_measured": row.get("face_measured"), "guest_faces_measured": [g for g in (row.get("guest_faces_measured") or [row.get("guest_face_measured")]) if g],
                "route": row.get("route") or choice["chosen"], "layout": "blocks", "blocks": result["blocks"], "blocks_result": result, "glyph": result.get("glyph"),
                "source_image_sha256": row.get("source_image_sha256") or (row.get("recomposition") or {}).get("source_image_sha256") or row["image_sha256"],
                "_checked": outcome.verdict}
    return choice, rendered, image
