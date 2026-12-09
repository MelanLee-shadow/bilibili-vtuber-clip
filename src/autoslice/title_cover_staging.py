"""Normal non-song title/cover candidate producer; no audio/ASR calls."""

from __future__ import annotations


from pathlib import Path

from PIL import Image


def _render_spec(
    row: dict, geometry: dict, assets: dict, lines: list[str], generated: Path | None
) -> dict:
    """Translate whitelisted source IDs; never execute model supplied file paths."""
    spec = {
        "face": geometry["face"],
        "keep": geometry.get("keep", []),
        "layout": geometry.get("layout", "auto"),
        "lines": [
            {"text": text, "color": "blue" if i == 0 and len(lines) == 2 else "pink"}
            for i, text in enumerate(lines)
        ],
    }
    route = row["route"]
    spec["frame"] = str(assets["frame"]["path"])
    if generated is not None:
        spec["foreground_image"] = str(generated)
        return spec
    source_ids = row["source_ids"]
    if route == "screenshot":
        source = assets[source_ids[0]]
        spec.update(frame=str(source["path"]), crop=geometry["crop"])
        if geometry.get("inset"):
            spec["inset"] = geometry["inset"]
        return spec
    stickers = geometry.get("stickers")
    if not isinstance(stickers, list) or not stickers:
        raise ValueError("COVER_COMPOSITION_STICKERS_REQUIRED")
    selected = []
    for sticker in stickers:
        if not isinstance(sticker, dict) or set(sticker) - {"source_id", "x", "y", "h", "crop", "cutout"}:
            raise ValueError("COVER_COMPOSITION_STICKER_FIELDS_INVALID")
        key = sticker.get("source_id")
        if key not in source_ids or key not in assets:
            raise ValueError("COVER_COMPOSITION_UNKNOWN_SOURCE")
        source = assets[key]
        from .title_cover_composition import sticker_cutout

        record = {
            "src": str(source["path"]),
            "x": sticker["x"],
            "y": sticker["y"],
            "h": sticker["h"],
            "cutout": sticker_cutout(source, sticker.get("cutout")),
        }
        if sticker.get("crop"):
            crop = sticker["crop"]
            with Image.open(source["path"]) as im:
                if not isinstance(crop, list) or len(crop) != 4 or any(type(v) is not int for v in crop) or not (
                    0 <= crop[0] < crop[2] <= im.width and 0 <= crop[1] < crop[3] <= im.height
                ):
                    raise ValueError("COVER_SOURCE_CROP_INVALID")
            record["crop"] = crop
        if (
            any(type(record[k]) is not int for k in ("x", "y", "h"))
            or not 0 <= record["x"] < 1920
            or not 0 <= record["y"] < 1080
            or not 100 <= record["h"] <= 1080
        ):
            raise ValueError("COVER_STICKER_GEOMETRY_INVALID")
        if route == "emote" and "live_faces" in geometry and key == (row.get("main_emote") or source_ids[0]):
            from .cover_layout_rotation import corner_emote
            from .cover_style import cutout

            with Image.open(source["path"]) as raw:
                layer = cutout(raw, record["cutout"])
            if record.get("crop"):
                layer = layer.crop(tuple(record["crop"]))
            painted = layer.getchannel("A").getbbox()
            if not painted:
                raise ValueError("COVER_EMOTE_EMPTY")
            visible = geometry.get("live_faces", [])
            x, y, _, h = corner_emote(painted[2]-painted[0], painted[3]-painted[1],
                                      spec["layout"], [*visible, *spec["keep"]])
            # The planner measured the emote face in its proposed placement (default outline pad is 16).
            scale = h / record["h"]
            emote_face = [round((y if i%2 else x) + (v-record["y" if i%2 else "x"]-16)*scale)
                          for i, v in enumerate(geometry["face"])]
            spec["face"] = emote_face
            spec["keep"] = [*spec["keep"], *visible]
            record.update(x=x, y=y, h=h, outline=0)
        selected.append(record)
    if {sticker["source_id"] for sticker in stickers} != set(source_ids):
        raise ValueError("COVER_COMPOSITION_DROPPED_SOURCE")
    spec["stickers"] = selected
    return spec
