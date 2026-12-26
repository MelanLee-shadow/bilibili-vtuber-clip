"""Step 6 cover: scoring on the measured face, ranking all routes together, and the thumbnail-checked choice.

All routes' candidates are compared at once. The 25 % reference reads the live host's face carried through the actual
crop. An emote supplies that face as the sole subject of a mood cover or when the live host is confirmed absent. An unmeasured legacy candidate
keeps the judge's reading, marked `judge`, and ranks behind candidates whose host face was measured.

Ranking puts the live host ahead of the confirmed-absence emote exception; faces under the reference line follow larger
ones and are ordered by the host's measured height. Collaboration scoring retains the smallest-participant check.
The thumbnail verdict is recorded; the final small-face fallback keeps the largest eligible live-host face."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, cast

from src.autoslice.cover_layout_rotation import measured_layout

from .cover_thumb import ThumbVerdict
from .step6_cover_types import CoverCandidate, CoverVerdict

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonValue

FRAME_W, FRAME_H = 1920, 1080
# the measured facts the remote tool leaves on a row, carried into the scored row and choose.json unchanged
ROW_FACTS = ("image_sha256", "punch_ink_h", "punch_floor_px", "punch_below_floor", "text_plan", "crop_plan", "render_s", "phases_s", "background",
             "cover_layout", "cover_layout_note", "pixel_audit", "host_face_origin", "host_face_reason", "render")


def actual_template(chosen: Mapping[str, object]) -> str | None:
    """Canonical history entry for the actual text and people on the rendered cover."""
    is_blocks = chosen.get("layout") == "blocks" or chosen.get("template_id") == "blocks"
    layout = chosen.get("cover_layout")
    actual = layout.get("actual_layout") if isinstance(layout, Mapping) else None
    if not isinstance(actual, Mapping):
        return "blocks" if is_blocks else None
    text, rows = actual.get("text"), actual.get("rows")
    if not isinstance(text, str):
        return None
    if not is_blocks and text in ("left", "right") and rows in ("lines", "column", "stack"):
        return f"{'column' if rows == 'column' else 'side'}-{text}"
    if rows != "lines":
        return None
    pack = actual.get("pack_layout")
    if pack is None:
        render, composition_key = chosen.get("render"), chosen.get("composition_key")
        composition = render.get("composition") if isinstance(render, Mapping) else None
        if composition is None and isinstance(composition_key, list) and len(composition_key) == 3 and composition_key[0] in ("screenshot", "cutout"):
            composition = composition_key[-1]
        pack = measured_layout(actual, composition if isinstance(composition, str) else None).get("pack_layout")
    if pack == "split" and text in ("top", "bottom", "diagonal"):
        return f"panels-{text}"
    if pack == "bodies" and text in ("top", "bottom"):
        return f"collab-bodies-{text}"
    if pack in ("portraits", "stacked") and text == "top":
        return f"collab-{pack}"
    if is_blocks:
        return "blocks"
    return {"top": "top-two", "bottom": "bottom", "diagonal": "diagonal"}.get(text)


def source_host_box(boxes: Mapping | None, fallback: Sequence[int]) -> list[int]:
    """Use the body containing the selected live-host face, never the largest unrelated picture."""
    persons = list((boxes or {}).get("person") or [])
    faces = list((boxes or {}).get("face") or [])
    if len(faces) == 1:
        face = faces[0]
        cx, cy = (face[0] + face[2]) / 2, (face[1] + face[3]) / 2
        matches = [box for box in persons if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]]
        return list(min(matches, key=lambda box: (box[2] - box[0]) * (box[3] - box[1])) if matches else face)
    return list(persons[0] if len(persons) == 1 else fallback)


def valid_box(box: object) -> bool:
    return (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in box)
            and 0 <= box[0] < box[2] <= FRAME_W and 0 <= box[1] < box[3] <= FRAME_H)


def face_view(row: Mapping[str, object]) -> dict[str, object]:
    """The face a row is scored by: {face_status, face_source, face_px, face_frac, verdict}.  `verdict` is the row's
    judge verdict with its `face` replaced by the measured box (the judge's own reading kept as `face_judge`)."""
    verdict = row.get("verdict")
    verdict = dict(cast("Mapping[str, JsonValue]", verdict)) if isinstance(verdict, Mapping) else None
    measured, judged = row.get("face_measured"), (verdict or {}).get("face")
    if row.get("host_face_origin") == "unknown":
        measured, judged = None, None  # the judge may have seen the sticker; it cannot establish a live host face
    if valid_box(measured):
        status, source, face = "MEASURED", str(row.get("host_face_origin") or "source_picture"), cast("list[int]", measured)
    else:
        status, source, face = "UNMEASURED", ("judge" if valid_box(judged) else None), (judged if valid_box(judged) else None)
    if verdict is not None and status == "MEASURED":
        verdict["face_judge"] = judged
        verdict["face"] = list(cast("list[int]", face))
    if verdict is not None and isinstance(verdict.get("keep"), list):
        kept = list(verdict["keep"])
        guests = row.get("guest_faces_measured") or [row.get("guest_face_measured")]
        for guest in guests if isinstance(guests, list) else []:
            if valid_box(guest) and guest not in kept:
                kept.append(guest)
        verdict["keep"] = kept
    px = cast("list[int]", face)[3] - cast("list[int]", face)[1] if face else None
    host_px = px
    # a collaboration cover's official guests are protagonists as much as the host (REQUIREMENTS §6 「联动带上嘉宾，同等地位
    # 同大」, U608 行政 round portraits whose faces fall under the 25 % line rank last): the smallest face counts
    on_cover = row.get("guests_on_cover")
    guest_px = [g["face"][3] - g["face"][1] for g in on_cover if isinstance(g, Mapping) and valid_box(g.get("face"))] \
        if isinstance(on_cover, list) else []
    if px is not None and guest_px:
        px = min(px, *guest_px)
    return {"face_status": status, "face_source": source, "face_px": px, "host_face_px": host_px,
            "face_frac": round(px / FRAME_H, 3) if px else None, "verdict": cast("CoverVerdict | None", verdict)}


def below_floor(row: CoverCandidate, floor_px: int) -> bool:
    """The host's face (as the row is scored: measured, else the judge's reading) is under the 25 % reference line."""
    return row.get("face_px") is not None and cast("int", row["face_px"]) < floor_px


def rank(rows: Sequence[CoverCandidate], *, repeats: Callable[[CoverCandidate], bool], target_px: int, floor_px: int = 0
         ) -> list[CoverCandidate]:
    """The eligible candidates of every route, best first (see the module doc)."""
    def key(row: CoverCandidate) -> tuple[bool, bool, int, bool, bool, bool, int, int, int]:
        score = row["score"]
        return (row.get("face_source") != "emote_no_live_host", not below_floor(row, floor_px),
                cast("int", row.get("host_face_px") or row.get("face_px") or 0) if below_floor(row, floor_px) else 0,
                bool(row.get("on_action")), not repeats(row), not bool(score.get("advice")),
                score["total"], score["C"], min(cast("int", row.get("face_px") or 0), target_px))
    eligible = [r for r in rows if r["score"]["status"] == "ELIGIBLE"]
    # Preserve already-produced action records, which predate the live-host origin field; new candidates rank by subject.
    legacy_action = [r for r in eligible if r.get("on_action") and "host_face_origin" not in r and r.get("face_status") != "MEASURED"]
    remaining = [r for r in eligible if r not in legacy_action]
    pool = [r for r in remaining if r.get("face_status") == "MEASURED"] or remaining
    return legacy_action + sorted(pool, key=key, reverse=True)


def choose_checked(ranked: Sequence[CoverCandidate], check: Callable[[str], ThumbVerdict]
                   ) -> tuple[str, str, dict[str, ThumbVerdict]]:
    """(chosen id, why, thumbnail verdicts tried).  The first candidate whose thumbnail is not a FAIL; when every one
    fails, the best-ranked, with the verdicts left in the record."""
    tried: dict[str, ThumbVerdict] = {}
    for position, row in enumerate(ranked):
        tried[row["id"]] = check(row["id"])
        if tried[row["id"]]["status"] != "FAIL":
            lead = (f"排名第 {position + 1} 的 {row['id']}" if position else f"总分最高的 {row['id']}")
            skipped = (f"；前 {position} 名缩略图未过（{'、'.join(list(tried)[:-1])}）" if position else "")
            return row["id"], f"{lead}（{row['score']['total']} 分）缩略图{tried[row['id']]['status']}{skipped}", tried
    best = ranked[0]
    return best["id"], (f"全部 {len(ranked)} 个合格候选的缩略图都没过（非阻塞），取排名最高的 {best['id']}"
                        f"（{best['score']['total']} 分）"), tried


def candidate_record(row: CoverCandidate) -> dict[str, object]:
    """What choose.json keeps per candidate: route, the measured face and its share of the height, the punchline's
    size, every score term and veto, the thumbnail verdict, and why a route made nothing."""
    record: dict[str, object] = {"id": row["id"], "route": row["route"], "status": row["status"],
                                 "face_status": row.get("face_status"), "face_source": row.get("face_source"),
                                 "face_measured": row.get("face_measured"), "face_px": row.get("face_px"),
                                 "face_frac": row.get("face_frac"), "host_face_px": row.get("host_face_px"), "punch_px": row.get("punch_font_size"),
                                 "score": row["score"], "thumb": row.get("thumb"), "repeat": row.get("repeat"), "look_repeat": row.get("look_repeat"),
                                 "failure": row.get("failure")}
    record.update({k: row[k] for k in ROW_FACTS if k in row})      # type: ignore[literal-required]
    return record
