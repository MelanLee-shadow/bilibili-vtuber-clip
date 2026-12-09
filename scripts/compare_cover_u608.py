#!/usr/bin/env python3
"""Compare 10–15 manual-lane covers using saved artifacts. Run on OCI3 with Python and Pillow.

The input JSON is a list of {"id": "label", "old": "task/clips/cid",
"new": "isolated-task/clips/cid"} objects. Old paths are relative to
--production-root and new paths to --scratch-root. For a local replay of the
old composition, omit `new` and supply --renderer and --font.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
from html import escape
import importlib.util
import io
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SAFE_ID = re.compile(r"[A-Za-z0-9_-]+\Z")
IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def object_json(data: bytes) -> dict:
    obj = json.loads(data)
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


def relative_path(value: object) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("expected a nonempty relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"invalid relative path: {value}")
    return path


def within(path: Path, roots: tuple[Path, ...]) -> Path:
    resolved = path.resolve(strict=True)
    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError(f"input escapes its allowed directory: {path}")
    return resolved


def directory(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError(f"expected directory: {path}")
    return resolved


def read_file(path: Path, roots: tuple[Path, ...]) -> bytes:
    resolved = within(path, roots)
    if not resolved.is_file():
        raise ValueError(f"expected regular file: {path}")
    return resolved.read_bytes()


def load_manifest(path: Path) -> list[dict]:
    rows = json.loads(path.read_bytes())
    if not isinstance(rows, list) or not 10 <= len(rows) <= 15:
        raise ValueError("manifest must list 10–15 clips")
    ids, old_paths, new_paths = set(), set(), set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"id", "old", "new"}:
            raise ValueError("each clip needs id and old, with optional new")
        if not isinstance(row.get("id"), str) or not row["id"].strip() or row["id"] in ids:
            raise ValueError("clip IDs must be nonempty and unique")
        old = relative_path(row.get("old"))
        if old in old_paths:
            raise ValueError(f"duplicate production clip: {old}")
        if "new" in row:
            new = relative_path(row["new"])
            if new in new_paths or old.name != new.name:
                raise ValueError(f"new clip must be unique and keep the original clip ID: {new}")
            new_paths.add(new)
        ids.add(row["id"])
        old_paths.add(old)
    return rows


def decode_image(data: bytes, *, formats=IMAGE_FORMATS) -> Image.Image:
    with Image.open(io.BytesIO(data), formats=formats) as image:
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("cover input must be a single static image")
        image.load()
        return image.copy()


def cover_snapshot(clip: Path, *, workflow_root: Path | None = None) -> tuple[dict, dict, bytes, Image.Image]:
    roots = (clip,)
    srt = read_file(clip / "subs/final.srt", roots)
    if not srt.strip():
        raise ValueError("empty subs/final.srt")
    cover_path = clip / "cover/cover.png"
    choice_path = clip / "cover/cand/choose.json"
    choice_data = read_file(choice_path, roots)
    choice = object_json(choice_data)
    chosen = choice.get("chosen")
    if not isinstance(chosen, str) or not SAFE_ID.fullmatch(chosen):
        raise ValueError("no valid selected candidate in cover/cand/choose.json")
    cover = read_file(cover_path, roots)
    digest = sha(cover)
    selected = {}
    if choice.get("source") == "imported":
        if workflow_root is not None:
            raise ValueError("scratch choose.json records an imported cover")
        if choice.get("png_sha256") != digest:
            raise ValueError("imported cover differs from recorded SHA-256")
    else:
        from src.autoslice.manual_lane.cover_blocks import is_written_cover     # the one predicate step 9 uses: the picture step 6 recorded it wrote
        if not is_written_cover(choice, cover, read_file(clip / f"cover/cand/{chosen}.png", roots)):
            raise ValueError("cover.png is not the picture the cover step recorded it wrote")
        rows = choice.get("rows")
        matches = [r for r in rows if isinstance(r, dict) and r.get("id") == chosen] if isinstance(rows, list) else []
        if len(matches) != 1:
            raise ValueError("no unique selected row in choose.json")
        selected = matches[0]
    image = decode_image(cover, formats=("PNG",)).convert("RGB")
    rgb_sha = sha(image.tobytes())
    workflow = {}
    if workflow_root is not None:
        audit = selected.get("pixel_audit") or {}
        if selected.get("status") != "RENDERED" or image.size != (1920, 1080) or (
            audit.get("status"), audit.get("final_rgb_sha256")
        ) != ("PASS", rgb_sha):
            raise ValueError("scratch cover lacks a selected pixel audit matching its actual pixels")
        job_path = clip / "cover/job.json"
        job_data = read_file(job_path, roots)
        job = object_json(job_data)
        remote_out = Path(job["out"])
        if not remote_out.is_absolute() or not remote_out.resolve().is_relative_to(workflow_root):
            raise ValueError("saved cover job's output path is outside scratch")
        if job.get("content_sha256") != sha(srt):
            raise ValueError("scratch cover job is bound to different final subtitles")
        if clip.parent.name != "clips":
            raise ValueError("scratch clip must be under a task's clips directory")
        state_path = clip.parent.parent / "state" / f"{clip.name}.json"
        state_data = read_file(state_path, (workflow_root,))
        state = object_json(state_data)
        step = (state.get("steps") or {}).get("title_cover") or {}
        products = step.get("products") or {}
        if state.get("clip", {}).get("cid") != clip.name or step.get("status") != "DONE":
            raise ValueError("scratch clip lacks a completed title_cover state")
        for key, expected in (("cover", cover_path), ("choose", choice_path),
                              ("candidates", clip / "title/candidates.json")):
            product = products.get(key)
            if not isinstance(product, str) or Path(product).resolve() != expected.resolve():
                raise ValueError(f"scratch title_cover product {key} does not bind the selected file")
            read_file(expected, roots)
        candidate_doc = object_json(read_file(clip / "title/candidates.json", roots))
        route = candidate_doc.get("cover_route") or {}
        selected_route = route.get("chosen") or {}
        if (route.get("method") != "skill.candidates" or selected_route.get("id") != chosen
                or selected_route.get("template_id") != (selected.get("cover_layout") or {}).get("template_id")):
            raise ValueError("scratch candidate record does not bind the selected composition")
        workflow = {"job_source": str(job_path), "job_sha256": sha(job_data), "job_output": str(remote_out),
                    "state_source": str(state_path), "state_sha256": sha(state_data),
                    "step_at": step.get("at"), "source_version": "unverified"}
    title = clip / "title/title.txt"
    return {
        "cover_source": str(cover_path), "cover_sha256": digest, "rgb_sha256": rgb_sha,
        "choose_source": str(choice_path), "choose_sha256": sha(choice_data), "chosen": chosen,
        "subtitle_sha256": sha(srt), "cover_lines": choice.get("cover_lines"),
        "title": read_file(title, roots).decode().strip() if title.exists() else None,
        "punch_px": selected.get("punch_px"), "template_target_px": selected.get("punch_floor_px"),
        "cover_layout": selected.get("cover_layout"), "material_flag": choice.get("material_flag"),
        **workflow,
    }, choice, cover, image


def selected_render(clip: Path, choice: dict, cover_sha256: str) -> tuple[dict, dict]:
    prior = choice.get("review_render") or {}
    if prior.get("image_sha256") == cover_sha256 and prior.get("spec") and prior.get("pixel_audit"):
        return prior, {"path": "cover/cand/choose.json", "record": "review_render"}
    matches = []
    for path in sorted((clip / "cover/cand").glob("result-*.json")):
        data = read_file(path, (clip,))
        result = object_json(data)
        matches.extend((row, {"path": str(path), "sha256": sha(data)}) for row in result.get("rows", [])
                       if row.get("image_sha256") == cover_sha256 and row.get("spec") and row.get("pixel_audit"))
    if len(matches) != 1:
        raise ValueError(f"expected one saved render spec matching old cover SHA-256, found {len(matches)}")
    return matches[0]


def snapshot_spec(spec: dict, clip: Path, allowed: tuple[Path, ...], out: Path) -> tuple[dict, list[dict]]:
    """Relocate only the image references supported by the manual-lane renderer."""
    copied = deepcopy(spec)
    if copied.get("foreground_image"):
        raise ValueError("saved foreground_image is outside the manual-lane render-spec format")
    snapshots = {}

    def save(value: str) -> str:
        if not isinstance(value, str) or not value or ".." in Path(value).parts:
            raise ValueError("invalid image path in saved render spec")
        path = Path(value)
        resolved = within(path if path.is_absolute() else clip / path, allowed)
        if resolved.suffix.lower() not in {".png", ".jpeg", ".jpg", ".webp"}:
            raise ValueError(f"unsupported image source: {resolved}")
        if resolved not in snapshots:
            data = read_file(resolved, allowed)
            decode_image(data)
            local = out / f"{len(snapshots) + 1:02d}{resolved.suffix.lower()}"
            local.write_bytes(data)
            snapshots[resolved] = {"source": str(resolved), "file": str(local), "sha256": sha(data)}
        return snapshots[resolved]["file"]

    out.mkdir()
    copied["frame"] = save(copied["frame"])
    for sticker in copied.get("stickers") or []:
        sticker["src"] = save(sticker["src"])
        if sticker.get("cutout", "").startswith("mask:"):
            sticker["cutout"] = "mask:" + save(sticker["cutout"][5:])
    return copied, list(snapshots.values())


def replay_cover(args, clip: Path, choice: dict, old: dict, out: Path) -> tuple[dict, Image.Image]:
    if choice.get("source") == "imported":
        raise ValueError("the imported old cover has no manual-lane render spec")
    saved, receipt = selected_render(clip, choice, old["cover_sha256"])
    job_data = read_file(clip / "cover/job.json", (clip,))
    content_sha = object_json(job_data).get("content_sha256")
    if not isinstance(content_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", content_sha):
        raise ValueError("cover/job.json lacks the original step-6 content SHA-256")
    font_sha = sha(args.font.read_bytes())
    if saved["pixel_audit"].get("font_sha256") != font_sha:
        raise ValueError("supplied font differs from the saved render's bound font")
    spec, sources = snapshot_spec(saved["spec"], clip, (clip, args.media_root), out / "sources")
    style = saved.get("render") or {}
    if not style.get("style_id") or not (spec.get("layout") or style.get("layout")):
        raise ValueError("saved render is missing its selected layout or style")
    spec["style_id"] = style["style_id"]
    if spec.get("layout") in (None, "auto") and style.get("layout"):
        spec["layout"] = style["layout"]

    from assets.manual_lane.remote import cover_fast_text, cover_pixel_audit

    loader = importlib.util.spec_from_file_location("u608_cover_renderer", args.renderer)
    if loader is None or loader.loader is None:
        raise ValueError("renderer must be the installed title-cover skill's Python source")
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer = cover_fast_text.fast_renderer(renderer)
    renderer.install_table(renderer.load_styles(args.styles))
    texts = [row["text"] for row in spec["lines"]]
    if any(renderer.GLYPHS.confusable(str(args.font), text) for text in texts):
        # The skill normally takes the second font from the environment, which may point outside this run's inputs.
        if not args.latin_font.is_file():
            raise ValueError(f"Latin cover font missing: {args.latin_font}")
        renderer.latin_font = lambda _font: str(args.latin_font)
        latin_sha = sha(args.latin_font.read_bytes()) if renderer.second_font_used(str(args.font), texts) else None
    else:
        latin_sha = None
    image, rows, selection = renderer.render(spec, str(args.font), content_sha256=content_sha)
    _, _, audit = cover_pixel_audit.audit(renderer, spec, rows, str(args.font), image)
    if audit["background_rgb_sha256"] != saved["pixel_audit"].get("background_rgb_sha256"):
        raise ValueError("replayed background differs from the saved composition")
    punch = max(int(row["size"]) for row in rows)
    table_data = args.layouts.read_bytes()
    floor = object_json(table_data)["punch_floor_px"]
    return {
        "render_source": receipt, "job_sha256": sha(job_data), "content_sha256": content_sha,
        "renderer": str(args.renderer), "renderer_sha256": sha(args.renderer.read_bytes()),
        "styles_sha256": sha(args.styles.read_bytes()), "layouts_sha256": sha(table_data),
        "font_sha256": font_sha, "latin_font_sha256": latin_sha, "sources": sources,
        "style": selection["style_id"], "punch_px": punch, "template_target_px": floor,
        "meets_current_template_target": punch >= floor, "pixel_audit": audit,
        "title": old["title"],
        "rgb_sha256": audit["final_rgb_sha256"],
    }, image


def save_panel(out: Path, name: str, image: Image.Image, *, cover: bytes | None = None) -> dict:
    full = out / f"{name}.png"
    thumb = out / f"{name}-180.png"
    if cover is None:
        image.save(full)
    else:
        full.write_bytes(cover)
    image.resize((180, 101), Image.Resampling.LANCZOS).save(thumb)
    return {"image": str(full.relative_to(out.parent)), "thumbnail": str(thumb.relative_to(out.parent)),
            "cover_sha256": sha(full.read_bytes())}


def compare(args, item: dict, out: Path) -> dict:
    out.mkdir()
    row = {"id": item["id"], "old_path": item["old"], "new_path": item.get("new"), "status": "FAILED"}
    phase = "读取旧封面"
    try:
        clip = directory(within(args.production_root / item["old"], (args.production_root,)))
        old, choice, cover, image = cover_snapshot(clip)
        row["old"] = {**old, **save_panel(out, "old", image, cover=cover)}
        if "new" in item:
            phase = "读取 scratch 新流水线封面"
            new_clip = directory(within(args.scratch_root / item["new"], (args.scratch_root,)))
            new, _, cover, image = cover_snapshot(new_clip, workflow_root=args.scratch_root)
            if new["subtitle_sha256"] != old["subtitle_sha256"]:
                raise ValueError("old and new subs/final.srt SHA-256 differ")
            row["new"] = {**new, **save_panel(out, "new", image, cover=cover)}
            row["status"] = "WORKFLOW_PAIR"
        else:
            phase = "确定性重放旧版画面"
            if args.renderer is None:
                raise ValueError("no isolated new output and local replay needs --renderer and --font")
            new, image = replay_cover(args, clip, choice, old, out)
            row["new"] = {**new, **save_panel(out, "replay", image)}
            row["status"] = "REPLAY_PAIR"
        row["same_rgb"] = old["rgb_sha256"] == row["new"]["rgb_sha256"]
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, SystemExit,
            Image.DecompressionBombError) as exc:
        row["failure"] = {"phase": phase, "detail": str(exc)}
    return row


def html_report(report: dict) -> str:
    def panel(title: str, row: dict) -> str:
        url = escape(row["image"], quote=True)
        thumb = escape(row["thumbnail"], quote=True)
        label = escape(row.get("title") or "")
        punch = row.get("punch_px")
        caption = f"<p>梗字 {punch} px</p>" if type(punch) is int else ""
        return (f'<figure><figcaption>{title}</figcaption><a href="{url}"><img class="full" src="{url}" '
                f'alt="{title}"></a><img class="thumb" src="{thumb}" alt="180 像素缩略图">'
                f'<p>{label}</p>{caption}</figure>')

    rows = []
    for row in report["clips"]:
        panels = panel("旧封面", row["old"]) if "old" in row else ""
        if "new" in row:
            label = "scratch 中的封面（代码版本待核）" if row["status"] == "WORKFLOW_PAIR" else "确定性重放旧版画面"
            panels += panel(label, row["new"])
        details = json.dumps(row, ensure_ascii=False, indent=2)
        reason = row.get("failure")
        failure = f'<p class="failure">{escape(reason["phase"])}　{escape(reason["detail"])}</p>' if reason else ""
        pixels = '<p>两张图的 RGB 像素完全相同。</p>' if row.get("same_rgb") else ""
        rows.append(f'<section><h2>{escape(row["id"])}</h2>{failure}{pixels}<div class="pair">{panels}</div>'
                    f'<details><summary>来源与记录</summary><pre>{escape(details)}</pre></details></section>')
    counts = report["counts"]
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'">
<title>U608 封面对照</title><style>
body{font:16px system-ui,sans-serif;color:#252729;margin:2rem auto;max-width:1120px;padding:0 1rem}
section{border-top:1px solid #ccc;padding:1rem 0}.pair{display:grid;gap:1rem;grid-template-columns:repeat(2,minmax(0,1fr))}
figure{margin:0}figcaption{font-weight:650;margin-bottom:.5rem}.full{display:block;width:100%;height:auto}
.thumb{width:180px;max-width:100%;margin-top:.5rem}.failure{color:#9d2525}
pre{white-space:pre-wrap;overflow-wrap:anywhere}@media(max-width:600px){.pair{grid-template-columns:1fr}}
</style><h1>U608 封面对照</h1>""" + (
        f'<p>{counts["WORKFLOW_PAIR"]} 条新流水线配对 · {counts["REPLAY_PAIR"]} 条旧画面重放 · '
        f'{counts["FAILED"]} 条未完成</p>'
        '<p>确定性重放沿用旧封面的构图和文字。scratch 封面已核对步骤回执和像素，代码版本仍须另行核实。</p>'
        + "\n".join(rows)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--production-root", required=True, type=Path, help="read-only manual-lane task root")
    parser.add_argument("--media-root", type=Path, help="additional read-only media root for absolute saved image paths")
    parser.add_argument("--scratch-root", required=True, type=Path, help="existing directory separate from production")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--run-name", required=True, help="new directory name under scratch root")
    parser.add_argument("--renderer", type=Path, help="trusted installed skill's render_cover.py for local replay")
    parser.add_argument("--font", type=Path, help="production cover font for local replay")
    parser.add_argument("--latin-font", type=Path, default=ROOT / "assets/lidousha/fonts/ZCOOLKuaiLe-Regular.ttf")
    parser.add_argument("--styles", type=Path, default=ROOT / "assets/lidousha/cover_style_rotation.json")
    parser.add_argument("--layouts", type=Path, default=ROOT / "assets/lidousha/cover_layout_templates.json",
                        help="current layout table, used to report the current punchline target")
    args = parser.parse_args(argv)
    try:
        args.production_root = directory(args.production_root)
        args.scratch_root = directory(args.scratch_root)
        args.media_root = directory(args.media_root) if args.media_root is not None else args.production_root
        for source in (args.production_root, args.media_root):
            if args.scratch_root.is_relative_to(source) or source.is_relative_to(args.scratch_root):
                raise ValueError("scratch and production/media directories must be separate trees")
        if bool(args.renderer) != bool(args.font):
            raise ValueError("supply both --renderer and --font for local replay")
        if not SAFE_ID.fullmatch(args.run_name):
            raise ValueError("run name must be a single component using letters, digits, _ or -")
        manifest = load_manifest(args.manifest)
        out = args.scratch_root / args.run_name
        if any("new" in item and (args.scratch_root / item["new"]).is_relative_to(out)
               for item in manifest):
            raise ValueError("new workflow inputs and comparison output must be separate")
        out.mkdir(mode=0o700)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))

    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    try:
        clips = [compare(args, item, out / f"{index:02d}") for index, item in enumerate(manifest, start=1)]
    finally:
        sys.path.remove(str(ROOT))
        sys.dont_write_bytecode = previous
    counts = {key: sum(row["status"] == key for row in clips) for key in ("WORKFLOW_PAIR", "REPLAY_PAIR", "FAILED")}
    report = {"counts": counts, "production_root": str(args.production_root), "scratch_root": str(args.scratch_root),
              "media_root": str(args.media_root), "new_workflow_started": False, "clips": clips}
    (out / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "index.html").write_text(html_report(report), encoding="utf-8")
    print(out / "index.html")
    return 1 if counts["FAILED"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
