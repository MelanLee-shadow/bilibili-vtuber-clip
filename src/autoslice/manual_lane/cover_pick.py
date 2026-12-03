"""Step 6 cover: scoring on the measured face, ranking all routes together, and the thumbnail-checked choice.

All routes' candidates are compared at once.  The 25 % face floor reads the face box MEASURED on the picture the host comes
from (cover_candidates.py: one vision reading of the source picture, carried through the layout's own geometry), never a
number written into a spec and never the fixed default box.  A candidate whose face could not be measured is degraded, not
vetoed: it keeps the judge's own reading of the finished picture (a vision reading, marked `judge`) for the score and
ranks behind every candidate whose face was measured.

Ranking (best first): the host's face at least at the 25 % reference line (lane_rules cover.face_floor_frac; U608 admin
12-02: 人物占主体, a face below it ranks after every other; on a collaboration cover with official guests the smallest
of all their faces, U608 admin 12-03), not repeating this session's look, total score, the realism
axis C, then the face height up to the target; a candidate without a measured face is left out while a measured one is
eligible.  The first candidate whose 180 px thumbnail passes is chosen; when none passes, the best by that
ranking is chosen and the thumbnail verdicts are recorded (non-blocking)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, cast

from .cover_thumb import ThumbVerdict
from .step6_cover_types import CoverCandidate, CoverVerdict

if TYPE_CHECKING:
    from src.autoslice.cpa_gemini_client import JsonValue

FRAME_W, FRAME_H = 1920, 1080
# the measured facts the remote tool leaves on a row, carried into the scored row and choose.json unchanged
ROW_FACTS = ("punch_ink_h", "punch_floor_px", "punch_below_floor", "text_plan", "crop_plan", "render_s", "phases_s", "background",
             "cover_layout", "cover_layout_note", "pixel_audit")


def valid_box(box: object) -> bool:
    return (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in box)
            and 0 <= box[0] < box[2] <= FRAME_W and 0 <= box[1] < box[3] <= FRAME_H)


def face_view(row: Mapping[str, object]) -> dict[str, object]:
    """The face a row is scored by: {face_status, face_source, face_px, face_frac, verdict}.  `verdict` is the row's
    judge verdict with its `face` replaced by the measured box (the judge's own reading kept as `face_judge`)."""
    verdict = row.get("verdict")
    verdict = dict(cast("Mapping[str, JsonValue]", verdict)) if isinstance(verdict, Mapping) else None
    measured, judged = row.get("face_measured"), (verdict or {}).get("face")
    if valid_box(measured):
        status, source, face = "MEASURED", "source_picture", cast("list[int]", measured)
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
    # a collaboration cover's official guests are protagonists as much as the host (REQUIREMENTS §6 「联动带上嘉宾，同等地位
    # 同大」, U608 行政 round portraits whose faces fall under the 25 % line rank last): the smallest face counts
    on_cover = row.get("guests_on_cover")
    guest_px = [g["face"][3] - g["face"][1] for g in on_cover if isinstance(g, Mapping) and valid_box(g.get("face"))] \
        if isinstance(on_cover, list) else []
    if px is not None and guest_px:
        px = min(px, *guest_px)
    return {"face_status": status, "face_source": source, "face_px": px,
            "face_frac": round(px / FRAME_H, 3) if px else None, "verdict": cast("CoverVerdict | None", verdict)}


def below_floor(row: CoverCandidate, floor_px: int) -> bool:
    """The host's face (as the row is scored: measured, else the judge's reading) is under the 25 % reference line."""
    return row.get("face_px") is not None and cast("int", row["face_px"]) < floor_px


def rank(rows: Sequence[CoverCandidate], *, repeats: Callable[[CoverCandidate], bool], target_px: int, floor_px: int = 0
         ) -> list[CoverCandidate]:
    """The eligible candidates of every route, best first (see the module doc)."""
    def key(row: CoverCandidate) -> tuple[bool, bool, bool, bool, int, int, int]:
        score = row["score"]
        return (not below_floor(row, floor_px), not repeats(row), row.get("face_status") == "MEASURED",
                not bool(score.get("advice")), score["total"], score["C"], min(cast("int", row.get("face_px") or 0), target_px))
    eligible = [r for r in rows if r["score"]["status"] == "ELIGIBLE"]
    # a screenshot of the host's signature move goes first when it passed (owner 片中有经典动作优先截它);
    # her hands may cover the face there, so it is not held to a measured face
    first = [r for r in eligible if r.get("on_action")]
    # a candidate whose host face could not be measured (no face in the picture to lay out or to judge) is not chosen
    # while any candidate with a measured face is eligible
    rest = [r for r in eligible if not r.get("on_action")]
    pool = [r for r in rest if r.get("face_status") == "MEASURED"] or rest
    return first + sorted(pool, key=key, reverse=True)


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
                                 "face_frac": row.get("face_frac"), "punch_px": row.get("punch_font_size"),
                                 "score": row["score"], "thumb": row.get("thumb"), "repeat": row.get("repeat"), "look_repeat": row.get("look_repeat"),
                                 "failure": row.get("failure")}
    record.update({k: row[k] for k in ROW_FACTS if k in row})      # type: ignore[literal-required]
    return record
