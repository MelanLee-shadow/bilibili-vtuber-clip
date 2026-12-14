"""The package review's material about the cover picture: the post-render verdict on the picture that IS cover.png (70-cover).

Step 6 and step 9 record the verdict of the picture they wrote together with its sha256 (`choose.json["cover"]`, cover_thumb.write_cover).
Before this, the review was shown the chosen candidate's verdict, which describes another picture once a blocks cover was written
(clips 258250, 1060170: cover.png was the blocks picture, the candidate's row was the free-layout picture)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def optional_json_object(path: Path) -> dict[str, Any]:
    """Historical cover evidence may be absent or unreadable; report that, without inventing a verdict."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def cover_record(data: bytes, source: str, file: str, verdict: dict[str, Any] | None, glyph: dict[str, Any] | None) -> dict[str, Any]:
    """`choose.json["cover"]`, the record of the picture that IS cover.png: step 6 and step 9 both write it through this one definition, with the
    post-render verdict on this picture and the renderer's own record of the glyphs it drew (render.json glyph), which the package review reads."""
    out: dict[str, Any] = {"image_sha256": hashlib.sha256(data).hexdigest(), "source": source, "file": file, "verdict": dict(verdict or {})}
    if glyph:
        out["glyph"] = dict(glyph)
    return out


def glyph_notice(glyph: Any, verdict: Any = None) -> dict[str, Any] | None:
    """What the review is told when the renderer ended COVER_GLYPH_AMBIGUOUS (a lone 0 that no font draws apart from its look-alikes, or two
    characters of the text drawn alike), or when the thumbnail reader took a Latin letter or a digit for another character the cover font draws alike
    (the post-render `verdict`'s glyph_doubts; admin 12-12: such a character is not moved to another font): the status and reasons, the pairs, and each
    lone 0 that ended ambiguous with the line it stands in, so the judge looks at that character itself.  Neither blocks; the judge decides.  None for a
    clean or unrecorded cover."""
    from .cover_layout_feedback import GLYPH_AMBIGUOUS

    glyph = glyph if isinstance(glyph, dict) and glyph.get("status") == GLYPH_AMBIGUOUS else {}
    read = [d for d in (verdict.get("glyph_doubts") or [] if isinstance(verdict, dict) else []) if isinstance(d, dict) and d.get("status") == GLYPH_AMBIGUOUS]
    if not glyph and not read:
        return None
    zeros = [{"字符": "0", "所在行": z.get("text"), "位置": z.get("index"), "画在": z.get("font"), "原因": z.get("reason")}
             for z in glyph.get("zeros") or [] if isinstance(z, dict) and z.get("status") == GLYPH_AMBIGUOUS]
    reasons = "；".join(filter(None, [glyph.get("reason"), *(d.get("reason") for d in read)]))
    pairs = [*(glyph.get("pairs") or []), *([d.get("shown"), d.get("read_as")] for d in read)]
    return {"状态": GLYPH_AMBIGUOUS, "原因": reasons, "易混字符对": pairs, "画不清的单独0": zeros,
            "请": "在成图（缩略图大小）上单独看这些字符，能否读成它本来的字符"}


def written_cover_review(clip_dir: Path) -> str:
    """The post-render verdict on the picture that is cover.png, never on another picture: step 6 and step 9 record the verdict with the
    sha256 of what they wrote (`choose.json["cover"]`); a record that predates that falls back to the chosen candidate's row only when
    no blocks picture was applied and cover.png is that candidate's own file; otherwise the material says nothing is known."""
    none = "未提供（没有可用的选中图片判读记录）"
    try:
        cover: bytes | None = (clip_dir / "cover/cover.png").read_bytes()
    except OSError:
        cover = None
    choose = optional_json_object(clip_dir / "cover/cand/choose.json")
    record = choose.get("cover") if isinstance(choose.get("cover"), dict) else {}
    if cover is not None and record.get("image_sha256") == hashlib.sha256(cover).hexdigest():
        verdict = record.get("verdict")
        notice = glyph_notice(record.get("glyph"), record.get("verdict"))
        return (json.dumps({"written": record.get("source"), "file": record.get("file"), "verdict": verdict, **({"glyph_ambiguous": notice} if notice else {})},
                           ensure_ascii=False, indent=1)
                if isinstance(verdict, dict) and verdict else none + "：记录了写出的图，但没有它的判读")
    selected, rows = choose.get("chosen"), choose.get("rows")
    try:
        candidate = (clip_dir / f"cover/cand/{selected}.png").read_bytes() if isinstance(selected, str) and selected else None
    except OSError:
        candidate = None
    blocks = (choose.get("cover_blocks") or {}) if isinstance(choose.get("cover_blocks"), dict) else {}
    if blocks.get("applied") or (cover is not None and (candidate is None or candidate != cover)):
        return none + "：记录里没有说明 cover.png 是哪一张图的判读，不拿别的图的判读代替"
    matches = [r for r in rows if isinstance(r, dict) and r.get("id") == selected] if isinstance(rows, list) else []
    verdict = matches[0].get("verdict") if len(matches) == 1 else None
    return (json.dumps({"chosen": selected, "verdict": verdict}, ensure_ascii=False, indent=1)
            if isinstance(verdict, dict) and verdict else none)
