"""Match cue pictures to screen-pass layouts, then keep likely burned-in dialogue in those windows."""
import math
import re
from collections import Counter

from PIL import Image

import ocr_frames

FULL = [0., 0., 1., 1.]
CHINESE = {"zh", "中文", "Chinese"}
ENGLISH = {"en", "英文", "英语", "English"}


def signature(image):
    top = image.convert("RGB").resize((32, 18), Image.Resampling.BILINEAR).crop((0, 0, 32, 2))
    return top.tobytes().hex()


def descriptors(image):
    return {"signature": signature(image),
            "luma": image.convert("L").resize((32, 24), Image.Resampling.BILINEAR).tobytes().hex()}


def is_black(luma, roi):
    image = Image.frombytes("L", (32, 24), bytes.fromhex(luma))
    # Measure the interior. A coarse pixel straddling the player's bright border
    # can otherwise hide a genuinely black window even at >95% black inside.
    x, y = min(31, math.ceil(roi[0] * 32)), min(23, math.ceil(roi[1] * 24))
    patch = image.crop((x, y, max(x + 1, int(roi[2] * 32)), max(y + 1, int(roi[3] * 24))))
    return sum(patch.histogram()[:20]) > .92 * patch.width * patch.height


def distance(a, b):
    x, y = bytes.fromhex(a), bytes.fromhex(b)
    return sum(abs(v - w) for v, w in zip(x, y, strict=True)) / (255 * len(x))


def tier(refs):
    langs = {r.get("ocr_language") or r.get("subtitle_language") for r in refs if r.get("video_playing")}
    langs -= {None, "", "无"}
    return "tiny" if langs and langs <= CHINESE | ENGLISH else "small"


def _same_window(a, b):
    if a["video_playing"] != b["video_playing"]:
        return False
    if a["video_playing"] and _caption_profile(a) != _caption_profile(b):
        return False
    return _same_box(a, b)


def _same_box(a, b):
    x, y = a.get("video_box"), b.get("video_box")
    if not x or not y:
        return x == y
    overlap = max(0, min(x[2], y[2]) - max(x[0], y[0])) * max(0, min(x[3], y[3]) - max(x[1], y[1]))
    area = (x[2]-x[0])*(x[3]-x[1]) + (y[2]-y[0])*(y[3]-y[1])
    return overlap >= .85 * (area - overlap)


def _resolve_tie(near, luma):
    """The player border can stay up over an idle black window. Compare its interior
    against the same window in *both* positive and negative screen references."""
    roi = next((box for _, _, _, r in near if r["video_playing"]
                and (box := ocr_frames.rect(r.get("video_box")))), None)
    if roi:
        black = is_black(luma, roi)
        if all(r.get("luma") for _, _, _, r in near):
            same = [m for m in near if is_black(m[3]["luma"], roi) == black]
            if same:
                near = same
    ref = min(near)[3]
    doubtful = any(not _same_window(ref, other) for _, _, _, other in near)
    return ref, doubtful



def _caption_profile(ref):
    if ref.get("has_burned_subtitles") is False:
        return None if ref.get("video_subtitle") else "none"
    if ref.get("subtitle_layout") == "single_centered":
        language = ref.get("ocr_language") or ref.get("subtitle_language")
        if language in CHINESE:
            return "zh"
        if language in ENGLISH:
            return "en"
    return None


def _idle_window(ref, refs, luma):
    """A negative screen frame can stand in only for a matching black watched window."""
    playing = [r for r in refs if r["video_playing"]]
    if not playing:
        return False
    roi = ocr_frames.rect(playing[0].get("video_box"))
    return bool(roi and ref.get("luma") and all(_same_box(playing[0], r) for r in playing)
                and is_black(ref["luma"], roi) and is_black(luma, roi))


def layout(item, refs):
    with Image.open(item["path"]) as image:
        pixels = descriptors(image)
    sig, luma = pixels["signature"], pixels["luma"]
    matches = [(distance(sig, r["signature"]), abs(item["t"] - r["t"]), i, r)
               for i, r in enumerate(refs) if r.get("signature")]
    if matches:
        diff = min(matches)[0]
        ref, doubtful = _resolve_tie([m for m in matches if m[0] - diff < .008], luma)
        doubtful = doubtful or diff > .18
    else:
        ref = min(refs, key=lambda r: abs(item["t"] - r["t"]))
        doubtful = True
    video_box = ocr_frames.rect(ref.get("video_box"))
    roi = video_box or FULL
    idle = not doubtful and not ref["video_playing"] and _idle_window(ref, refs, luma)
    return {"ref": ref, "roi": roi, **pixels, "doubtful": doubtful, "black": is_black(luma, roi),
            "idle": idle, "caption_profile": _caption_profile(ref) if video_box else None}


def padded(roi):
    x, y, right, bottom = roi
    return [max(0, x - .015), max(0, y - .015), min(1, right + .015), min(1, bottom + .015)]


def _coords(box):
    x, y, right, bottom = box["box"]
    return (x + right) / 2, (y + bottom) / 2


def _key(box):
    x, y = _coords(box)
    return (ocr_frames.normalized(box["text"]), round(x / .04), round(y / .04))


def _candidates(row, roi, common, lines):
    left, top, right, bottom = roi
    out = []
    for box in row["boxes"]:
        x0, y0, x1, y1 = box["box"]
        x, y = _coords(box)
        if not (left <= x0 < x1 <= right and top <= y0 < y1 <= bottom):
            continue
        text = box["text"].strip()
        if not ocr_frames.normalized(text) or ocr_frames.player_chrome(text):
            continue
        if _key(box) in common or ocr_frames.matches_chat(text, lines, row["t"]):
            continue
        if .27 <= (x-left)/(right-left) <= .73 and .53 <= (y-top)/(bottom-top) <= .985:
            out.append(box)
    return sorted(out, key=lambda b: (round(_coords(b)[1] / .018), _coords(b)[0]))



def _centered_lines(boxes, roi):
    """Accept only complete-looking lines stacked in one confirmed subtitle lane."""
    if not 1 <= len(boxes) <= 2:
        return False
    left, _, right, _ = roi
    mid = (left + right) / 2
    if any(abs(_coords(b)[0] - mid) > .07 * (right - left) or b["score"] < .8 for b in boxes):
        return False
    # Adjacent pieces on the same line can be two speakers, UI or only fragments.
    return len(boxes) == 1 or boxes[0]["box"][3] <= boxes[1]["box"][1]


def _static(rows, layouts):
    counts, totals = {}, Counter()
    for row in rows:
        scene = layouts[row["id"]]
        if scene["ref"]["video_playing"] and not scene["black"] and not scene["doubtful"]:
            group = tuple(scene["roi"])
            totals[group] += 1
            counts.setdefault(group, Counter()).update({_key(b) for b in row["boxes"]})
    return {group: {key for key, n in seen.items() if totals[group] >= 4 and n >= .3 * totals[group]}
            for group, seen in counts.items()}


def local_row(row, ref, text=""):
    language = "无"
    if text:
        language = ref.get("subtitle_language")
        if language not in ("中文", "日文", "其他"):
            language = ("日文" if re.search(r"[ぁ-ヿ]", text) else
                        "中文" if re.search(r"[一-鿿]", text) else "其他")
    return {"id": row["id"], "t": row["t"], "ok": True, "source": "local_ocr",
            "video_playing": ref["video_playing"], "video_subtitle": text, "subtitle_language": language}


def decisions(rows, layouts, lines):
    """Return certain readings and sparse-confirmation candidates. Missing IDs go to vision."""
    common = _static(rows, layouts)
    certain, probes = {}, {}
    for row in rows:
        fid = row["id"]
        scene = layouts[fid]
        ref, roi = scene["ref"], scene["roi"]
        if scene["idle"]:
            certain[fid] = local_row(row, ref)
            continue
        profile = scene["caption_profile"]
        if not ref["video_playing"] or profile is None:
            continue
        boxes = _candidates(row, roi, common.get(tuple(roi), set()), lines)
        no_subs = profile == "none"
        if scene["doubtful"] or scene["black"] or (no_subs and boxes):
            if no_subs:
                probes[fid] = {k: scene[k] for k in ("signature", "luma", "black", "roi")}
                probes[fid]["words"] = [_key(b) for b in boxes]
            continue
        if not boxes and no_subs:
            certain[fid] = local_row(row, ref)
        elif not no_subs and _centered_lines(boxes, roi):
            certain[fid] = dict(local_row(row, ref, " ".join(b["text"] for b in boxes)),
                                subtitle_regions=[{"text": b["text"], "box": b["box"]} for b in boxes])
    return certain, probes


def reference_rows(doc):
    refs = [r for r in doc.get("screen_frames", []) if r.get("ok") and isinstance(r.get("video_playing"), bool)]
    return refs if any(r["video_playing"] and r.get("signature") and ocr_frames.rect(r.get("video_box"))
                       for r in refs) else []


def analyze(frames, refs, lines):
    model = tier(refs)
    layouts, local, request = {}, {}, []
    for frame in frames:
        try:
            scene = layout(frame, refs)
        except (OSError, ValueError):
            continue   # no usable visual reference for this frame: leave it to the original reader
        if scene["idle"]:
            local[frame["id"]] = local_row(frame, scene["ref"])
            continue
        profile = scene["caption_profile"]
        if profile is None or (profile != "none" and (scene["doubtful"] or scene["black"])):
            continue
        layouts[frame["id"]] = scene
        request.append(dict(frame, roi=padded(scene["roi"])))
    result = ocr_frames.read_batch(model, request) if request else None
    if result is None:
        return {"local": local, "probes": {}, "model": None}
    accepted, probes = decisions(result["frames"], layouts, lines)
    return {"local": local | accepted, "probes": probes, "model": model}


def survey_plan(frames):
    """Group similar sampled pictures for calibration; similarity never supplies a reading."""
    rows, roots, parents = {}, [], {}
    for frame in frames:
        fid = frame["id"]
        with Image.open(frame["path"]) as image:
            rows[fid] = {**frame, **descriptors(image)}
        for root in reversed(roots):
            if (distance(rows[fid]["signature"], rows[root]["signature"]) < .025 and
                    distance(rows[fid]["luma"], rows[root]["luma"]) < .045):
                parents[fid] = root
                break
        else:
            roots.append(fid)
    return {"rows": rows, "parents": parents}


def survey_subtitle(frame, ref, heard, chat):
    """Read this scout's own dialogue in a previously confirmed single-column player."""
    regions = ref.get("subtitle_regions") or []
    roi = ref.get("video_box")
    if (not ref.get("ok") or ref.get("fallback_from") or not ref.get("video_playing") or ref.get("subtitle_layout") != "single_centered"
            or len(regions) != 1 or not roi or is_black(frame["luma"], roi) or not heard):
        return None
    batch = ocr_frames.read_batch("tiny", [frame])
    if not batch:
        return None
    row = batch["frames"][0]
    anchor = regions[0]["box"]
    ax, ay = (anchor[0] + anchor[2])/2, (anchor[1] + anchor[3])/2
    h = anchor[3] - anchor[1]
    band = [b for b in row["boxes"] if roi[0] <= b["box"][0] < b["box"][2] <= roi[2]
            and abs(_coords(b)[1] - ay) <= h * .65]
    if len(band) != 1:
        return None
    b = band[0]
    x0, y0, x1, y1 = b["box"]
    word = ocr_frames.normalized(b["text"])
    if b["score"] < .9 or ocr_frames.player_chrome(b["text"]) or ocr_frames.matches_chat(b["text"], chat, row["t"]):
        return None
    transcript = ocr_frames.normalized("".join(heard))
    witnessed = word in transcript or (len(word) >= 10 and any(
        word[:i] + word[i + 1:] in transcript for i in range(len(word))))
    if (abs((x0+x1)/2 - ax) > .05 or not .65*h <= y1-y0 <= 1.5*h or
            not (roi[0] < x0 < x1 < roi[2] and roi[1] < y0 < y1 < roi[3]) or
            word == ocr_frames.normalized(regions[0]["text"]) or len(word) < 4 or not witnessed):
        return None
    # A different line at the same position, witnessed independently in the
    # current track and the current pixels. We never copy a previous frame's text.
    return {**local_row(row, ref, b["text"]), "signature": frame["signature"], "luma": frame["luma"],
            "video_box": roi, "ocr_language": ref.get("ocr_language", "unknown"), "has_burned_subtitles": True,
            "subtitle_layout": "single_centered", "subtitle_regions": [{"box": b["box"], "text": b["text"]}]}
