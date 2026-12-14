"""Text blocks on a chosen cover picture (step 6, 70-cover; run on the media host beside cover_candidates.py).

usage: cover_blocks_run.py JOB.json
JOB: {"op": "capacity" | "render" | "redraw" | "glyph", "renderer": render_cover.py, "styles": table, "font": ttf, "out": dir, "id": "<route>-blocks",
      "spec": the chosen candidate's spec (its frame, crop, face, keep, guests' faces: the picture the blocks go on),
      "blocks": [...]  (render), "glyph_fonts": ["狗"]  (render: characters a reader doubted, drawn in the second font),
      "pairs": [["狗", "拘"]], "lines": [...]  (glyph),
      "recent_style_ids": [...], "content_sha256": "..."}

capacity: what each zone of the picture holds (rows x characters at the punchline floor and at the other blocks' floor),
          with the host's whole face clear and with her mouth and chin free, for the writer's prompt.
render:   the blocks laid out and painted by the skill renderer (render_cover.render, spec["blocks"]), replayed by the
          pixel audit; the picture is <out>/<id>.png (and .jpg, .pre-overlay.png, .title-mask.png).
Either writes <out>/<id>.result.json: {"status": "CAPACITY" | "RENDERED" | "REFUSED", ...}.  A refusal is an answer, not a
tool failure: its `code` is the renderer's (BLOCKS_NO_ROOM, BLOCKS_INVALID, PIXEL_AUDIT_FAILED).
redraw:   a line-template candidate drawn again from its own spec (no blocks) with `glyph_fonts`: a Chinese character the reader copied as
          another, in the second font (h1212-cover-glyph-sticker); the picture replaces <out>/<id>.png, the first one kept as <id>.pre-glyph.png.
glyph:    the skill's glyph_twins.doubt for each [shown, read_as] pair, measured on the glyphs as the renderer draws them in the
          cover font and the second font ({"status": "GLYPH", "doubts": [...]}); `lines` are the cover's texts (whether its 0s are slashed).
What the blocks may cover of a face is the skill's one definition (face_zones.py); nothing is decided here.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def refusal(message):
    code, _, rest = str(message).partition(":")
    return {"status": "REFUSED", "code": code.strip(), "message": str(message)[:600]}


def main(job_path):
    with open(job_path, encoding="utf-8") as handle:
        job = json.load(handle)
    fast = load(os.path.join(HERE, "cover_fast_text.py"), "cover_fast_text")
    audit = load(os.path.join(HERE, "cover_pixel_audit.py"), "cover_pixel_audit")
    fit = load(os.path.join(HERE, "cover_text_fit.py"), "cover_text_fit")
    renderer = fast.fast_renderer(load(job["renderer"], "render_cover"))
    renderer.install_table(renderer.load_styles(job["styles"]))
    if job["op"] == "glyph":
        os.makedirs(job["out"], exist_ok=True)
        chain, slash = renderer.font_chain(job["font"]), renderer.GLYPHS.wants_slash(job.get("lines") or [])
        result = {"status": "GLYPH", "zero_slash": slash, "doubts": [renderer.GLYPHS.doubt(chain, a, b, slash) for a, b in job["pairs"]]}
        with open(os.path.join(job["out"], f"{job['id']}.result.json"), "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=1)
        return 0
    spec, out, ident, font = dict(job["spec"]), job["out"], job["id"], job["font"]
    spec.update({k: job[k] for k in ("font_routing", "recent_font_ids") if job.get(k) is not None and k not in spec})
    if job["op"] != "redraw":
        spec["blocks"] = job.get("blocks") or [{"rows": ["字"], "zone": "head", "punch": True}]
    if job.get("glyph_fonts"):
        spec["glyph_fonts"] = list(job["glyph_fonts"])
    os.makedirs(out, exist_ok=True)
    result_path = os.path.join(out, f"{ident}.result.json")
    sha_job = job.get("content_sha256") or "0" * 16
    err = io.StringIO()
    if job["op"] == "capacity":
        style = fit.probe_style(renderer, sha_job, job.get("recent_style_ids") or ())
        scene = renderer.BLOCKS.Scene(renderer, spec, False)
        result = {"status": "CAPACITY", "zones": scene.zones(), "guests": [name for name, _ in scene.guests], "style_id": style["style_id"],
                  "capacity": renderer.BLOCKS.capacity(renderer, spec, (renderer.select_cover_font(spec, font, renderer.TABLE, sha_job, spec.get("recent_font_ids") or ())["font"] if hasattr(renderer, "select_cover_font") else font), style)}
    else:
        try:
            with contextlib.redirect_stderr(err):
                img, rec, selection = renderer.render(spec, font, recent_style_ids=job.get("recent_style_ids") or (),
                                                      content_sha256=job.get("content_sha256"))
            base, mask, receipt = audit.audit(renderer, spec, rec, font, img)
        except SystemExit as exc:
            result = refusal(exc)
        except ValueError as exc:
            result = {"status": "REFUSED", "code": "PIXEL_AUDIT_FAILED", "message": str(exc)[:600]}
        else:
            path = os.path.join(out, f"{ident}.png")
            if job["op"] == "redraw" and os.path.exists(path):
                os.replace(path, os.path.join(out, f"{ident}.pre-glyph.png"))
            base.save(os.path.join(out, f"{ident}.pre-overlay.png"))
            mask.save(os.path.join(out, f"{ident}.title-mask.png"))
            img.save(path)
            img.save(os.path.join(out, f"{ident}.jpg"), quality=90)
            punch = max((r for r in rec if r.get("punch", job["op"] == "redraw")), key=lambda r: r["size"])
            result = {"status": "RENDERED", "image": path, "image_sha256": sha(path), "blocks": rec,
                      "punch_font_size": int(punch["size"]),
                      "style_id": selection["style_id"], "face_audit": selection.get("face_audit"),       # (a redraw has no blocks)
                      "arrangements": selection.get("arrangements"), "pixel_audit": receipt, "blocks_schema": renderer.BLOCKS_SCHEMA,
                      "glyph": selection.get("glyph"), "font_id": selection.get("font_id"), "font_sha256": selection.get("font_sha256")}
    with open(result_path, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=1)
    print(result_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
