#!/usr/bin/env python3
"""Pre-listening screen evidence from a cut, rough transcript intervals and current pixels."""
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from PIL import Image

import ocr_frames
import pick_frame
import read_screen_subtitles
import screen_ocr
import spatial_reading

MAX_SCOUT_SAMPLES = 28
SCOUT_OUTPUT_TOKENS = 4096
SHOWINFO = re.compile(r"Parsed_showinfo[^\n]*\bn:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:([-0-9.e]+)")


def _player(ref):
    roi = ocr_frames.rect(ref.get("video_box"))
    regions = ref.get("subtitle_regions", [])
    if (not ref.get("ok") or not ref.get("video_playing") or not ref.get("has_burned_subtitles")
            or not roi or (roi[2]-roi[0]) * (roi[3]-roi[1]) > .85 or len(regions) not in (1, 2)):
        return None
    bands = [ocr_frames.rect(region.get("box")) for region in regions]
    if any(not b or not (roi[0] < b[0] < b[2] < roi[2] and roi[1] < b[1] < b[3] < roi[3]) for b in bands):
        return None
    if len(bands) == 1:
        return (roi, bands) if ref.get("subtitle_layout") == "single_centered" else None
    left, right = sorted(bands)
    dy = abs((left[1]+left[3])/2 - (right[1]+right[3])/2)
    if (right[0]-left[2] >= .04*(roi[2]-roi[0])
            and dy <= max(.024, .6*max(left[3]-left[1], right[3]-right[1]))):
        return roi, [left, right]
    return None


def _located_players(refs):
    typed = {r["id"]: p for r in refs if (p := _player(r))}
    proven = {}
    for ref in refs:
        if not (placement := typed.get(ref["id"])):
            continue
        _, bands = placement
        if len(bands) == 1 or any(_same_columns(ref, bands, other, typed[other["id"]][1])
                                 for other in refs if other["id"] in typed):
            proven[ref["id"]] = placement
    return proven


def _same_columns(a, left_right, b, peers):
    return (a["id"] != b["id"] and a.get("image_sha256") and b.get("image_sha256")
            and a["image_sha256"] != b["image_sha256"] and abs(a["t"]-b["t"]) >= .45
            and len(peers) == 2 and screen_ocr._same_box(a,b)
            and all(spatial_reading._lane_geometry(x,y) for x,y in zip(left_right, peers, strict=True)))


def _frame(t):
    return f"f{round(t * 1000)}"


def _picture(cut, directory, t):
    fid = _frame(t)
    path = directory / (fid+".jpg")
    if not path.is_file():
        pending = path.with_suffix(".tmp.jpg")
        try:
            pick_frame.extract(str(cut), t, str(pending))
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    return {"id": fid, "t": t, "path": str(path)}


def _batch_pictures(cut, directory, times):
    """Choose the first source frame at or after each request, with the normal JPEG encoder."""
    pending = sorted({t for t in times if not (directory / (_frame(t)+".jpg")).is_file()})
    groups = []
    for t in pending:
        if not groups or len(groups[-1]) >= 72 or t-groups[-1][-1] > 5 or t-groups[-1][0] > 45:
            groups.append([])
        groups[-1].append(t)
    for group in groups:
        _decode_group(cut, directory, group)


def _decode_group(cut, directory, times):
    origin = max(0, math.floor(times[0])-1)
    duration = times[-1]-origin+.20
    def reached(clock):
        return "+".join(f"gte({clock},{t-origin-.0000001:.7f})" for t in times)
    select = f"select='gt({reached('t')},if(isnan(prev_selected_t),0,{reached('prev_selected_t')}))'"
    vf = f"{select},showinfo,{pick_frame.FRAME_SIZE_FILTER}"
    with tempfile.TemporaryDirectory(prefix="decode-", dir=directory) as tmp:
        src = Path(tmp)
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info", "-y",
            "-threads", "1", "-ss", str(origin), "-t", str(duration), "-i", str(cut), "-an", "-sn", "-dn",
            "-filter_threads", "1", "-vf", vf, "-vsync", "0", "-q:v", "3", "-threads", "1",
            str(src / "%06d.jpg"),
        ], capture_output=True, text=True, check=True, timeout=min(180, 25+5*duration))
        emitted = [(int(i), origin+float(pts)) for i,pts in SHOWINFO.findall(result.stderr)]
        for t in times:
            chosen = next((i for i, pts in emitted if t-.00001 <= pts <= t+.12), None)
            if chosen is not None:
                os.link(src / f"{chosen+1:06d}.jpg", directory / (_frame(t)+".jpg"))
            # A missing source timestamp stays unverified. Never reuse a
            # different requested frame to make up the gap.


def _sounds_at_center(windows):
    return {_frame(w["times"][len(w["times"])//2]): (w["times"][len(w["times"])//2], ocr_frames.normalized(w["text"]))
            for w in windows}


def _scouts(cut, directory, windows, lines):
    spots = sorted(_sounds_at_center(windows).items(), key=lambda item: item[1][0])
    if len(spots) > MAX_SCOUT_SAMPLES:
        spots = [spots[int((i + .5) * len(spots) / MAX_SCOUT_SAMPLES)] for i in range(MAX_SCOUT_SAMPLES)]
    expected = dict(spots)
    frames = [_picture(cut, directory, t) for t, _ in expected.values()]
    reading = ocr_frames.read_batch("tiny", frames)
    if reading is None:
        return [], "ocr_unavailable"
    frames = {f["id"]: f for f in frames}
    matches = []
    for row in reading["frames"]:
        wanted = expected[row["id"]][1]
        if len(wanted) < 4:
            continue
        with Image.open(frames[row["id"]]["path"]) as picture:
            signature = screen_ocr.signature(picture)
        for box in spatial_reading._box_strings(row, lines):
            x, y = screen_ocr._coords(box)
            if .18 <= x <= .82 and .55 <= y <= .92 and box["score"] >= .88 and ocr_frames.normalized(box["text"]) == wanted:
                matches.append((frames[row["id"]], wanted, box, signature))
    def rank(row):
        frame, word, box, sig = row
        peers = {text for other, text, candidate, other_sig in matches
                 if frame["id"] != other["id"] and text != word and abs(other["t"] - frame["t"]) <= 80
                 and spatial_reading._lane_geometry(box["box"], candidate["box"])
                 and screen_ocr.distance(sig, other_sig) <= .055}
        return len(peers), min(len(word), 18), box["score"], frame["t"]
    ids = set()
    choices = []
    for frame, _, _, _ in sorted(matches, key=rank, reverse=True):
        if frame["id"] not in ids:
            choices.append(frame)
            ids.add(frame["id"])
        if len(choices) == 2:
            break
    return choices, "scouts_found" if choices else "no_local_scout"


def _candidate_pictures(cut, directory, windows, refs, players):
    descriptors = {}
    def inspect(times):
        _batch_pictures(cut, directory, times)
        for t in times:
            fid = _frame(t)
            if fid in descriptors:
                continue
            path = directory / (fid+".jpg")
            descriptors[fid] = None
            if not path.is_file():
                continue
            frame = {"id": fid, "t": t, "path": str(path)}
            layout = screen_ocr.layout(frame, refs)
            ref = layout["ref"]
            if (layout["doubtful"] or layout["black"] or ref["id"] not in players
                    or screen_ocr.distance(layout["signature"], ref["signature"]) > .055):
                continue
            roi, bands = players[ref["id"]]
            descriptors[fid] = (dict(frame, roi=screen_ocr.padded(roi)), roi, bands)

    centers = {w["times"][len(w["times"])//2] for w in windows}
    inspect(centers)
    inspect({t for w in windows if descriptors[_frame(w["times"][len(w["times"])//2])] for t in w["times"]})
    return descriptors


def _matching_box(own_boxes, bands, wanted, crop):
    by_lane = {}
    for box in own_boxes:
        lanes = [i for i,b in enumerate(bands) if spatial_reading._in_lane(box,b)]
        if len(lanes) != 1 or lanes[0] in by_lane or spatial_reading._crop_clips(box, crop):
            return None
        by_lane[lanes[0]] = box
    hits = [i for i, b in by_lane.items() if ocr_frames.normalized(b["text"]) == wanted]
    if len(hits) != 1:
        return None
    column = hits[0]
    box = by_lane[column]
    if box["score"] < (.975 if len(wanted) <= 3 else .91):
        return None
    other = next((b for i,b in by_lane.items() if i != column), None)
    if other and other["score"] < .9:
        return None
    return box, column, ocr_frames.normalized(other["text"]) if other else ""


def read_intervals(cut, directory, windows, refs, lines):
    """Read every sample itself; emit only the interval bracketed by complete readings."""
    players = _located_players(refs)
    if not players:
        return [], "player_not_confirmed"
    placements = _candidate_pictures(cut, directory, windows, refs, players)
    request = [slot[0] for slot in placements.values() if slot]
    if not request:
        return [], "no_picture_matches_player"
    result = ocr_frames.read_batch(screen_ocr.tier(refs), request)
    if result is None:
        return [], "ocr_unavailable"
    rows = {row["id"]: spatial_reading._box_strings(row, lines) for row in result["frames"]}
    unrelated = defaultdict(set)
    for window in windows:
        wanted = ocr_frames.normalized(window["text"])
        for t in window["times"]:
            for box in rows.get(_frame(t), []):
                if ocr_frames.normalized(box["text"]) != wanted:
                    unrelated[screen_ocr._key(box)].add(wanted)
    static = {key for key, words in unrelated.items() if len(words) >= 3 and len(key[0]) >= 4}
    evidence = []
    for window in windows:
        wanted = ocr_frames.normalized(window["text"])
        seen, sense = [], None
        for t in window["times"]:
            fid = _frame(t)
            slot = placements.get(fid)
            if not slot:
                break
            frame, roi, bands = slot
            own_boxes = [b for b in rows[fid] if b["score"] >= .65
                         and roi[0] <= b["box"][0] < b["box"][2] <= roi[2]
                         and roi[1] + .52*(roi[3]-roi[1]) <= screen_ocr._coords(b)[1] <= roi[3]
                         and (screen_ocr._key(b) not in static or any(spatial_reading._in_lane(b, lane) for lane in bands))]
            reading = _matching_box(own_boxes, bands, wanted, frame["roi"])
            if not reading:
                break
            box, column, other = reading
            current = (len(bands), column, other, tuple(roi))
            if seen and (current != sense or not screen_ocr._same_box({"video_box": seen[-1]["box"]}, {"video_box": box["box"]})):
                break
            sense = current
            seen.append(box)
        if len(seen) == len(window["times"]):
            row = {"start": window["times"][0], "end": window["times"][-1],
                   "text": seen[len(seen)//2]["text"], "cue_ids": window["cue_ids"]}
            if sense[0] == 2:
                row["scope"] = "column"
            evidence.append(row)
    return evidence, "complete"


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _save(path, result):
    pending = path.with_suffix(".tmp")
    with pending.open("w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    pending.replace(path)


def _effects(effects_path, state):
    state["calls"] = [call for a in state["visual_attempts"] for call in a.get("calls", [])]
    state["cost_unknown"] = any(a["state"] == "pending" or any(not c.get("usage") for c in a.get("calls", []))
                                for a in state["visual_attempts"])
    if effects_path:
        _save(effects_path, state)


def _confirmation(cut, directory, item, request, state, effects_path):
    image_sha = _sha256(Path(item["path"]))
    prompt_sha = hashlib.sha256(read_screen_subtitles.QUESTION.encode()).hexdigest()
    request_sha = hashlib.sha256(json.dumps([image_sha, prompt_sha, item["t"], request["model"],
                                                SCOUT_OUTPUT_TOKENS, "low"]).encode()).hexdigest()
    current = directory / f"scout-{request_sha}.json"
    if current.is_file():
        old = json.loads(current.read_bytes())
        held = json.loads((effects_path.parent / old["effects"]).read_bytes())
        match = next(a for a in held["visual_attempts"] if a["request_sha256"] == request_sha)
        if match["state"] == "complete":
            return {**match["reading"], "scout_reused": True}
        return {"id": item["id"], "t": item["t"], "ok": False, "error": "prior_scout_"+match["state"]}
    if sum(1 for _ in directory.glob("scout-*.json")) >= 2:
        return {"id": item["id"], "t": item["t"], "ok": False, "error": "scout_limit_reached"}
    attempt = {"id": item["id"], "t": item["t"], "state": "pending", "image_sha256": image_sha,
               "prompt_sha256": prompt_sha, "request_sha256": request_sha}
    state["visual_attempts"].append(attempt)
    _effects(effects_path, state)
    _save(current, {"effects": effects_path.name})
    start = len(pick_frame.CALLS)
    try:
        reading = read_screen_subtitles.read_frame(str(cut), str(directory), item, prepared=True, screen=True)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        error = "scout_route_refused" if str(exc).startswith(("CPA_QUOTA_REFUSED:", "CPA_FALLBACK_FAILED:")) else type(exc).__name__
        reading = {"id": item["id"], "t": item["t"], "ok": False, "error": error}
    attempt.update(state="complete" if reading["ok"] else "failed", reading=reading, calls=pick_frame.CALLS[start:])
    _effects(effects_path, state)
    return reading


def run(cut, workspace, request, *, confirm=None):
    before = _snapshot(cut)
    digest = _sha256(cut)
    directory = workspace / digest
    directory.mkdir(exist_ok=True)
    cache = directory / "result.json"
    identity = {"stamp": request["stamp"], "cut_sha256": digest}
    effects_path = workspace / ("effects-"+request["run"]+".json") if "run" in request else None
    state = {**identity, "run": request.get("run"), "visual_attempts": []}
    _effects(effects_path, state)
    with (directory / ".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if _snapshot(cut) != before:
            return {**identity, "status": "cut_changed", "evidence": [], "calls": []}
        if cache.is_file():
            saved = json.loads(cache.read_bytes())
            if all(saved.get(k) == v for k, v in identity.items()) and _snapshot(cut) == before:
                return {**saved, "cached": True, "calls": []}
        windows, lines = request["windows"], request["danmaku"]
        scouts, status = _scouts(cut, directory, windows, lines)
        refs, evidence = [], []
        for item in scouts[:2]:
            if not request["model"] and confirm is None:
                status = "gemini_route_unavailable"
                break
            if confirm is None and (request["model"] != pick_frame.MODEL or "gemini" not in pick_frame.MODEL.lower()):
                status = "gemini_route_mismatch"
                break
            if confirm is not None:
                ref = confirm(item)
            else:
                ref = _confirmation(cut, directory, item, request, state, effects_path)
            refs.append({**ref, "image_sha256": _sha256(Path(item["path"])),
                         "prompt_sha256": hashlib.sha256(read_screen_subtitles.QUESTION.encode()).hexdigest()})
            if ref.get("error") in {"scout_route_refused", "prior_scout_pending", "prior_scout_failed", "scout_limit_reached"}:
                status = ref["error"]
                break
            if _player(ref):
                evidence, status = read_intervals(cut, directory, windows, refs, lines)
                if evidence or status == "ocr_unavailable":
                    break
            elif status != "complete":
                status = "player_not_confirmed"
        if _snapshot(cut) != before:
            evidence, status = [], "cut_changed"
        result = {**identity, "status": status, "evidence": evidence, "candidates": len(windows),
                  "scouts": [{"id": row["id"], "t": row["t"]} for row in scouts],
                  "references": refs, "calls": state["calls"], "cost_unknown": state["cost_unknown"], "cached": False}
        if status not in {"ocr_unavailable", "cut_changed"}:
            _save(cache, {**result, "calls": [], "cost_unknown": False})
        return result


def main(argv):
    cut, workspace, request, output = map(Path, argv[1:5])
    doc = json.loads(request.read_bytes())
    doc.setdefault("run", hashlib.sha256(str(output).encode()).hexdigest()[:24])
    # This worker makes only small layout probes: a small output budget for them, even on the fallback model.  The
    # fallback model itself is the ordinary one (lane_rules), asked on Antigravity first like the primary.
    pick_frame.FALLBACK_MIN_TOKENS = SCOUT_OUTPUT_TOKENS
    try:
        result = run(cut, workspace, doc)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"status": "unavailable", "diagnostic": type(exc).__name__, "stamp": doc["stamp"], "evidence": []}
    _save(output, result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
