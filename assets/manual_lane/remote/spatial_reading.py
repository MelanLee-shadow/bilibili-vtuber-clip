"""Locate each subtitle via its own OCR boxes and a bounded number of scene references."""
from collections import Counter
from difflib import SequenceMatcher

from PIL import Image

import ocr_frames
import screen_ocr

UNRESOLVED = "spatial_unresolved"


def unresolved(item, reason):
    return {"id": item["id"], "t": item["t"], "ok": False, "source": "unresolved",
            "error": UNRESOLVED, "reason": reason}


def _tiles(image):
    # Small changes concentrated in one tile still count as layout-change evidence.
    small = image.convert("L").resize((96, 54), Image.Resampling.BILINEAR)
    return [small.crop((x, y, x+12, y+9)).tobytes()
            for y in range(0, 54, 9) for x in range(0, 96, 12)]


def _change(a, b):
    return max(sum(abs(x-y) for x, y in zip(u, v, strict=True))/(255*len(u))
               for u, v in zip(a, b, strict=True))


def _known_player(scene):
    if not scene or scene["doubtful"]:
        return None
    ref = scene["ref"]
    if not ref.get("video_playing"):
        return "outside"
    return ref if ocr_frames.rect(ref.get("video_box")) else None


def _same_player(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return screen_ocr._same_window(a, b)
    return a == b


def _lane_geometry(a, b):
    """Match height and baseline first, then centered or left-aligned placement."""
    ac, ay = screen_ocr._coords({"box": a})
    bc, by = screen_ocr._coords({"box": b})
    h = max(_height(a), _height(b))
    overlap = min(a[2], b[2]) - max(a[0], b[0])
    narrower = min(a[2]-a[0], b[2]-b[0])
    return (min(_height(a), _height(b)) >= .50*h and abs(ay-by) <= max(.018, .75*h)
            and (abs(ac-bc) <= .065 or abs(a[0]-b[0]) <= .04 or overlap >= .65*narrower))


def _frame_tracks(boxes, cue):
    """The cue may nominate boxes for a motion track but cannot provide reading text."""
    if not cue:
        return []
    return [b["box"] for b in boxes if b["score"] >= .75 and _track_text(b["text"], cue)
            and .57 <= screen_ocr._coords(b)[1] <= .92]


def _track_text(text, cue):
    if _matching_text(text, cue):
        return True
    # A subtitle fused with neighbouring UI can still reveal its baseline.
    # Partial agreement here never qualifies that box as a reading.
    text = ocr_frames.normalized(text)
    part = SequenceMatcher(None, text, cue, autojunk=False).find_longest_match()
    return part.a == 0 and part.size >= max(7, .65*len(text))


def _track_changed(old, new, following):
    if not old or not new or not following:
        return False
    # Require a second observation of the new position. A single popup or
    # a missed/short line is not a new subtitle layout.
    new_stable = [b for b in new if any(_lane_geometry(b, c) for c in following)]
    return bool(new_stable) and not any(_lane_geometry(a, b) for a in old for b in new_stable)


def split_windows(frames, scenes=None, tracks=None):
    """Group by observed player/line geometry, independent of elapsed scene length."""
    scenes, tracks = scenes or {}, tracks or {}
    ordered = sorted(frames, key=lambda f: (f["t"], f["id"]))
    shots, tiles = [], None
    for item in ordered:
        with Image.open(item["path"]) as image:
            now = _tiles(image)
            signature = screen_ocr.signature(image)
        shots.append(dict(item, signature=signature, motion=_change(now, tiles) if tiles else 0))
        tiles = now

    windows, previous_player, previous_track = [], None, []
    for i, item in enumerate(shots):
        player = _known_player(scenes.get(item["id"]))
        track = tracks.get(item["id"], [])
        following = shots[i+1] if i+1 < len(shots) else None
        next_player = _known_player(scenes.get(following["id"])) if following else None
        next_track = tracks.get(following["id"], []) if following else []
        player_switch = (player is not None and previous_player is not None and
                         not _same_player(player, previous_player) and _same_player(player, next_player))
        lane_switch = _track_changed(previous_track, track, next_track)
        if not windows or player_switch or lane_switch:
            windows.append([])
            previous_track = []
        windows[-1].append(item)
        if player is not None and _same_player(player, next_player):
            previous_player = player
        if track and (not previous_track or any(_lane_geometry(a, b) for a in previous_track for b in track)):
            previous_track = track
    return windows


def _box_strings(frame, lines):
    return [b for b in frame.get("boxes", []) if _dialogue_box(b)
            and not ocr_frames.player_chrome(b["text"]) and not ocr_frames.matches_chat(b["text"], lines, frame["t"])]


def _dialogue_box(box):
    return ocr_frames.normalized(box["text"]) and not box["text"].lstrip().startswith(("*", "＊"))


def _height(box):
    return box[3]-box[1]


def _matching_text(a, b):
    a, b = ocr_frames.normalized(a), ocr_frames.normalized(b)
    if not a or not b:
        return False
    if a == b or (len(a) >= 3 and a in b):
        return True
    if len(a) < 5 or len(b) < 5:
        return False
    best = max(SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()[:-1],
               key=lambda block: block.size, default=None)
    if not best or best.size < 2:
        return False
    start = best.b - best.a
    for dl, dr in ((0, 0), (0, 1), (0, -1), (1, 0), (-1, 0)):
        sub = b[max(0, start + dl):min(len(b), start + len(a) + dr)]
        matcher = SequenceMatcher(None, a, sub, autojunk=False)
        matched = sum(block.size for block in matcher.get_matching_blocks())
        if len(a) - matched <= 2 and matcher.ratio() >= .83:
            return True
    return False


def _anchors(ref, row, lines):
    if not ref.get("ok") or not ref.get("video_playing"):
        return []
    direct = [segment["box"] for segment in ref.get("subtitle_regions", [])]
    if direct:
        return direct
    # Legacy references can locate a lane if their exact dialogue occurs in that
    # very picture's detections. Ignore upper titles and edge UI in those rows.
    roi = ocr_frames.rect(ref.get("video_box")) or screen_ocr.FULL
    left, top, right, bottom = roi
    text = [line for line in ref.get("video_subtitle", "").split() if not line.startswith("*")]
    return [b["box"] for b in _box_strings(row, lines)
            if left <= b["box"][0] and b["box"][2] <= right and b["box"][3] <= bottom
            and screen_ocr._coords(b)[1] >= top + .53*(bottom-top)
            and b["score"] >= .8 and any(_matching_text(b["text"], segment) for segment in text)]


def _mono_anchor(ref):
    areas = ref.get("subtitle_regions") or []
    if (ref.get("ok") and ref.get("video_playing") and ref.get("subtitle_layout") == "single_centered"
            and ocr_frames.rect(ref.get("video_box")) and len(areas) == 1):
        return areas[0]["box"]
    return None


def _in_lane(box, anchor):
    x, y = screen_ocr._coords(box)
    ax, ay = screen_ocr._coords({"box": anchor})
    h = _height(anchor)
    return (.45*h <= _height(box["box"]) <= 2.2*h and
            abs(y-ay) <= max(.016, h*.65) and
            (abs(x-ax) <= .085 or abs(box["box"][0]-anchor[0]) <= .025))


def _crop_clips(box, crop):
    """A cut-off glyph is not evidence that the rest of the subtitle is absent."""
    left, top, right, bottom = box["box"]
    # Keep a quarter glyph of clearance; OCR rectangles can sit a few pixels
    # inside a crop even when the first or last character has been cut.
    dx = (right-left) / max(1, len(ocr_frames.normalized(box["text"]))) / 4
    dy = (bottom-top) / 4
    return (left < crop[0]+dx or right > crop[2]-dx or
            top < crop[1]+dy or bottom > crop[3]-dy)


def _box_text(boxes):
    return " ".join(b["text"] for b in boxes)


def _with_regions(reading, boxes):
    return dict(reading, subtitle_regions=[{"text": b["text"], "box": list(b["box"])} for b in boxes])


def _distinct_lanes(a, b, anchors):
    return any(_in_lane(a, first) and _in_lane(b, second)
               and abs(screen_ocr._coords({"box": first})[0]-screen_ocr._coords({"box": second})[0]) >= .09
               and abs(screen_ocr._coords({"box": first})[1]-screen_ocr._coords({"box": second})[1]) <= .025
               for first in anchors for second in anchors)


def _local_boxes(row, anchors, common, lines):
    if not anchors:
        return []
    matches = [b for b in _box_strings(row, lines) if screen_ocr._key(b) not in common
               and any(_in_lane(b, anchor) for anchor in anchors)]
    if not matches or len(matches) > 3 or any(b["score"] < .8 for b in matches):
        return []
    crop = ocr_frames.rect(row.get("crop"))
    if crop and any(_crop_clips(box, crop) for box in matches):
        # Reject the whole reading, including a clean second column. resolve()
        # can still use this frame's uncropped evidence or keep it unknown.
        return []
    matches.sort(key=lambda b: (round(screen_ocr._coords(b)[1]/.025), screen_ocr._coords(b)[0]))
    for i, a in enumerate(matches):
        for b in matches[i+1:]:
            ax, ay = screen_ocr._coords(a)
            bx, by = screen_ocr._coords(b)
            # Adjacent glyph fragments can be one line. A gap larger than
            # a small glyph requires two separately observed columns.
            gap = b["box"][0] - a["box"][2]
            if abs(ay-by) < .018 and -.007 <= gap <= .014:
                continue
            if abs(ay-by) < .018 and (abs(ax-bx) < .05 or not _distinct_lanes(a, b, anchors)):
                return []
    return matches


def _cue_parts(frame, boxes, scene, wanted, local):
    words = [b for b in boxes if .60 <= screen_ocr._coords(b)[1] <= .9
             and .18 <= screen_ocr._coords(b)[0] <= .76]
    coherent = bool(scene and scene["ref"]["video_playing"] and not scene["doubtful"])
    keys = [ocr_frames.normalized(b["text"]) for b in words]
    short = 0 < len(wanted) < 3 and wanted not in keys
    good = [k for k in keys if len(k) >= 2 and _matching_text(k, wanted)]
    close = max((SequenceMatcher(None, wanted, k, autojunk=False).ratio() for k in keys), default=0)
    anchors = (int(coherent), min(10, max(map(len, good), default=0)), int(not local), frame["motion"])
    risk = (int(coherent) * 2 + int(short and bool(keys)) * 5 + int(.25 < close < .94) * 3 + int(not local),
            int(bool(good)), close, frame["motion"])
    return anchors, risk


def plan(frames, refs, lines, cues, screen_pictures):
    scenes = {f["id"]: screen_ocr.layout(f, refs) for f in frames} if refs else {}
    request = []
    for f in frames:
        scene = scenes.get(f["id"])
        bounded = scene and scene["ref"]["video_playing"] and not scene["doubtful"] and scene["ref"].get("video_box")
        request.append(dict(f, roi=screen_ocr.padded(scene["roi"])) if bounded else f)
    # Reference JPEGs live beside the cue batch. Use only those from this request.
    req_refs = [{"id": r["id"], "t": r["t"], "path": screen_pictures[r["id"]]}
                for r in refs if r["video_playing"] and r["id"] in screen_pictures]
    model = screen_ocr.tier(refs)
    batch = ocr_frames.read_batch(model, request + req_refs) if request else None
    rows = {row["id"]: row for row in batch["frames"]} if batch else {}
    eligible = _eligible_rows(rows, scenes)
    accepted, _ = screen_ocr.decisions(eligible, scenes, lines)
    local = {fid: r for fid, r in accepted.items() if r["video_subtitle"]}
    return plan_from_boxes(frames, refs, lines, cues, scenes, rows, local, model if batch else None)


def _eligible_rows(rows, scenes):
    return [dict(rows[fid], boxes=[b for b in rows[fid]["boxes"] if _dialogue_box(b)]) for fid, scene in scenes.items()
            if fid in rows and scene["caption_profile"] and not scene["black"] and not scene["doubtful"]]


def _positioned_initial(local, rows, scenes, lines):
    """Keep only initial readings whose own observed boxes certify the same text."""
    if not local:
        return {}
    eligible = _eligible_rows(rows, scenes)
    static = screen_ocr._static(eligible, scenes) if any(not r.get("subtitle_regions") for r in local.values()) else {}
    positioned = {}
    for row in eligible:
        fid = row["id"]
        if fid not in local:
            continue
        roi = scenes[fid]["roi"]
        crop = screen_ocr.padded(roi)
        boxes = local[fid].get("subtitle_regions") or screen_ocr._candidates(row, roi, static.get(tuple(roi), set()), lines)
        if (boxes and _box_text(boxes) == local[fid]["video_subtitle"]
                and not any(_crop_clips(b, crop) for b in boxes)):
            positioned[fid] = _with_regions(local[fid], boxes)
    return positioned


def _cue_intervals(frames, cue_keys):
    grouped = {}
    for frame in sorted(frames, key=lambda f: f["t"]):
        grouped.setdefault(cue_keys[frame["id"]], []).append(frame)
    intervals = {}
    for key, group in grouped.items():
        start, end = group[0]["t"], group[-1]["t"]
        # The controller samples at the center of each equal slice. When
        # the roster is intact, restore the unsampled half-slice at each end.
        extension = ((end-start)/(2*(len(group)-1)) if len(group) > 1 and all(
            f["id"] == f"{key}-{index}" for index, f in enumerate(group)) else 0)
        intervals[key] = start-extension, end+extension
    return intervals


def plan_from_boxes(frames, refs, lines, cues, scenes, rows, local, model):
    """Plan representative passes from already recognized boxes on these JPEGs."""
    out = []
    normalized_cues = {key: ocr_frames.normalized(value) for key, value in cues.items()}
    local = _positioned_initial(local, rows, scenes, lines)
    cue_keys = {f["id"]: f["id"].split("-")[0] for f in frames}
    cue_intervals = _cue_intervals(frames, cue_keys)
    detected = {fid: _box_strings(row, lines) for fid, row in rows.items()}
    tracks = {fid: _frame_tracks(detected.get(fid, []), normalized_cues.get(key, ""))
              for fid, key in cue_keys.items()}
    for window in split_windows(frames, scenes, tracks):
        sample, rank, seed, single_lanes, plausible = [], [], [], [], set()
        typed_seed = False
        for f in window:
            fid = f["id"]
            scene = scenes.get(fid)
            wanted = normalized_cues.get(cue_keys[fid], "")
            nearby = {normalized_cues.get(key, "") for key, (start, end) in cue_intervals.items()
                      if start-4 <= f["t"] <= end+4}
            boxes = detected.get(fid, [])
            sample.append({"id": fid, "t": f["t"], "boxes": boxes, "wanted": wanted,
                           "nearby": sorted(nearby - {""})})
            if fid not in local:
                ranks = _cue_parts(f, boxes, scene, wanted, False)
                rank.append((*ranks, fid))
                if tracks[fid] or isinstance(_known_player(scene), dict):
                    plausible.add(fid)
        for ref in refs:
            nearby = window[0]["t"] - 6 <= ref["t"] <= window[-1]["t"] + 6
            matched_player = (ref.get("video_box") and any(
                isinstance(known := _known_player(scenes.get(frame["id"])), dict) and _same_player(known, ref)
                for frame in window))
            if (nearby or matched_player) and ref.get("signature") and any(
                    screen_ocr.distance(ref["signature"], f["signature"]) <= (.07 if nearby else .025) for f in window):
                seed.extend(_anchors(ref, rows.get(ref["id"], ref), lines))
                typed_seed = typed_seed or bool(ref.get("subtitle_regions"))
                if lane := _mono_anchor(ref):
                    single_lanes.append(lane)
        choices = []
        if seed and typed_seed:
            common = _common_boxes(sample)
            unresolved_ids = {r["id"] for r in sample if not _reading(r, seed, common, lines)}
            rank = [r for r in rank if r[2] in unresolved_ids and r[2] in plausible]
        if rank:
            _, _, first = max(rank)
            _, _, second = max(rank, key=lambda item: item[1])
            choices = [first, second] if first != second else [first]
            if len(choices) == 1 and len(rank) > 1:
                choices.append(max((item for item in rank if item[2] != first), key=lambda item: item[1])[2])
        out.append({"rows": sample, "ask": choices, "seed": seed, "single_lanes": single_lanes,
                    "plausible_probes": [fid for fid in choices if fid in plausible]})
    return {"windows": out, "local": local, "model": model}


def _window_anchors(window, confirmed, lines):
    return window["seed"] + [box for row in window["rows"] if row["id"] in confirmed
                             for box in _anchors(confirmed[row["id"]], row, lines)]


def _focus(anchors):
    """Crop close enough to retain both columns and raise OCR input resolution."""
    left = min(b[0] for b in anchors)
    top = min(b[1] for b in anchors)
    right = max(b[2] for b in anchors)
    bottom = max(b[3] for b in anchors)
    if bottom - top > .23:
        return None
    center = (left + right) / 2
    return [max(0, min(left-.045, center-.17)), max(0, top-.045),
            min(1, max(right+.045, center+.17)), min(1, bottom+.055)]


def _reading(reading, anchors, common, lines):
    boxes = _local_boxes(reading, anchors, common, lines)
    # Cue text corroborates OCR boxes without supplying glyphs.
    text = _box_text(boxes)
    cues = reading["nearby"]
    if not boxes:
        return None
    if not cues or any(_matching_text(text, cue) for cue in cues):
        return boxes
    matched = [b for b in boxes if any(_matching_text(b["text"], cue) for cue in cues)]
    # A nearby nameplate does not become dialogue just because a different
    # box matches. The exception is a separately confirmed parallel lane.
    if matched and all(b in matched or any(_distinct_lanes(b, a, anchors) for a in matched) for b in boxes):
        return boxes
    return None


def _independent_reading(row, focused, anchors, single_lanes, common, lines):
    if not focused or not single_lanes:
        return None
    full = _local_boxes(row, anchors, common, lines)
    closer = _local_boxes(dict(row, **focused), anchors, common, lines)
    if len(full) != 1 or len(closer) != 1:
        return None
    a, b = full[0], closer[0]
    text = ocr_frames.normalized(b["text"])
    if (len(text) >= 4 and text == ocr_frames.normalized(a["text"]) and min(a["score"], b["score"]) >= .95
            and screen_ocr._same_box({"video_box": a["box"]}, {"video_box": b["box"]})
            and any(_in_lane(b, lane) for lane in single_lanes)):
        return closer
    return None


def needs_second(window, confirmed, lines):
    """Keep a second probe for competing evidence, not simply for an unread image."""
    first, second = window["ask"]
    answer = confirmed[first]
    if not answer["ok"] or "plausible_probes" not in window:
        return True
    if not answer.get("video_playing"):
        return second in window["plausible_probes"]
    anchors = _window_anchors(window, confirmed, lines)
    row = next(row for row in window["rows"] if row["id"] == second)
    boxes = _reading(row, anchors, _common_boxes(window["rows"]), lines)
    return not _answers_probe(row, _box_text(boxes or []))


def _answers_probe(row, text):
    if not text:
        return False
    wanted = row.get("wanted", "")
    return not (0 < len(wanted) < 3) or wanted in {ocr_frames.normalized(term) for term in text.split()}


def _common_boxes(rows):
    counts = Counter(key for row in rows for key in {screen_ocr._key(b) for b in row["boxes"]})
    common = {key for key, n in counts.items() if len(rows) >= 6 and n >= .55*len(rows)}
    repeated_with_speech = {}
    for row in rows:
        wanted = row.get("wanted", "")
        if len(wanted) < 4:
            continue
        spoken = [b for b in row["boxes"] if b["score"] >= .8 and _matching_text(b["text"], wanted)]
        for box in row["boxes"]:
            key = screen_ocr._key(box)
            if len(key[0]) >= 3 and not _matching_text(box["text"], wanted) and any(
                    abs(screen_ocr._coords(box)[1]-screen_ocr._coords(b)[1]) >= .022 for b in spoken):
                repeated_with_speech.setdefault(key, set()).add(wanted)
    return common | {key for key, evidence in repeated_with_speech.items() if len(evidence) >= 3}


def _left_aligned(rows, anchors):
    if any(not _lane_geometry(anchors[0], b) for b in anchors[1:]):
        return False
    left = min(b[0] for b in anchors)
    ends = {b["box"][2] for row in rows for b in row["boxes"]
            if abs(b["box"][0]-left) <= .018 and b["score"] >= .8
            and _in_lane(b, anchors[0]) and any(_matching_text(b["text"], cue) for cue in row["nearby"])}
    return len(ends) >= 4 and max(ends)-min(ends) >= .09


def _refocus(window, known, anchors, lines, jpeg_dir, model):
    roi = _focus(anchors) if anchors else None
    if not roi or not jpeg_dir or not model:
        return {}
    if _left_aligned(window["rows"], anchors):
        # Keep space after a long left-aligned line. A tight crop across its
        # tail can merge it with an adjacent logo or truncate its final glyph.
        roi = [max(0, roi[0]-.015), roi[1], min(1, roi[2]+.04), min(1, roi[3]+.035)]
        model = "small"
    request = [{"id": row["id"], "t": row["t"], "roi": roi, "path": str(jpeg_dir / (row["id"] + ".jpg"))}
               for row in window["rows"] if row["id"] not in known]
    if not request:
        return {}
    batch = ocr_frames.read_batch(model, request)
    return {r["id"]: {"boxes": _box_strings(r, lines), "crop": roi}
            for r in batch["frames"]} if batch else {}


def resolve(window, initial, confirmed, lines, *, jpeg_dir=None, model=None):
    """Use only each frame's own text. Explicit unknowns are kept for speaker review."""
    rows = window["rows"]
    anchors = _window_anchors(window, confirmed, lines)
    common = _common_boxes(rows)
    single_lanes = window.get("single_lanes", []) + [lane for ref in confirmed.values() if (lane := _mono_anchor(ref))]
    resolved = initial | confirmed
    focused = _refocus(window, resolved, anchors, lines, jpeg_dir, model)
    for row in rows:
        fid = row["id"]
        if fid in resolved:
            continue
        options = ([dict(row, **focused[fid]), row] if fid in focused else [row])
        boxes = None
        for reading in options:
            if boxes := _reading(reading, anchors, common, lines):
                break
        boxes = boxes or _independent_reading(row, focused.get(fid), anchors, single_lanes, common, lines)
        if boxes:
            local = screen_ocr.local_row(row, {"video_playing": True}, _box_text(boxes))
            resolved[fid] = _with_regions(local, boxes)
        else:
            resolved[fid] = unresolved(row, "subtitle_position_or_playback_unknown" if not anchors else
                                       "no_reliable_text_in_confirmed_position")
    return resolved


def settle(resolved, confirm):
    """The reader's exit: a frame its own OCR could not read goes to the vision reading (`confirm`), so every frame
    leaves the reader as a reading (text, or confirmed no subtitle) or as a failed request; none stays unresolved."""
    return {fid: confirm(fid) if row.get("source") == "unresolved" else row for fid, row in resolved.items()}


def scene(window, initial, lines, confirm, *, jpeg_dir=None, model=None):
    """Read the proven position locally before spending a scene confirmation.  Frames OCR cannot read are left for
    `settle`, which the pass applies frame by frame, so a long window keeps its readings as they come."""
    planned = window["ask"]
    preliminary = None
    if window["seed"] and planned:
        preliminary = resolve(window, initial, {}, lines, jpeg_dir=jpeg_dir, model=model)
        candidates = {row["id"]: row for row in window["rows"] if row["id"] in planned}
        planned = [fid for fid in planned if not _answers_probe(candidates[fid], preliminary[fid].get("video_subtitle"))]
        if not planned:
            return preliminary
        window = dict(window, ask=planned)

    confirmed = {}
    for fid in planned:
        if confirmed and not needs_second(window, confirmed, lines):
            break
        confirmed[fid] = confirm(fid)

    # A newly seen column needs another look at both columns. With the same
    # geometry, keep only preliminary rows read from their own visible text.
    if preliminary is not None and all(any(_lane_geometry(box, seed) for seed in window["seed"])
                                     for box in _window_anchors(window, confirmed, lines)):
        initial = {fid: row for fid, row in preliminary.items() if row["ok"]}
    return resolve(window, initial, confirmed, lines, jpeg_dir=jpeg_dir, model=model)


def read_scene(window, initial, lines, confirm, *, jpeg_dir=None, model=None):
    """A whole window read: its scene, then every frame settled."""
    return settle(scene(window, initial, lines, confirm, jpeg_dir=jpeg_dir, model=model), confirm)
