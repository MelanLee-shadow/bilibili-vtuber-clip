"""Step 4, a single-participant clip with other voices (the streamer watching a video or an animation): the picture
evidence.  Nothing here decides who speaks; it reads frames with the cover step's CPA vision client and computes the
facts the CPA speaker review is given (lane_rules other_voices, assets/manual_lane/remote/read_screen_subtitles.py).

Two readings of the same kind, both on OCI3 against the clip's own cut.mp4:
  screen  a few frames spread over the clip: is a video someone else made playing at all?  (the signal that sends the
          clip to the other-voices route; a clip that shows none keeps uniform host)
  cue     frames inside each final cue: the video's own burned-in subtitle at that moment, which the review compares
          with the cue's recognised text.

Split out of step4_speaker.py; stage_impl re-exports the names.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from . import channel
from . import text_overlap
from .adapters import RemoteResult, remote_python, root_script
from .lane_rules import rules
from .runner import Ctx
from .srt_text import SrtCue, parse_srt
from .step_io import REMOTE_TOOLS, _local, _run_remote, put_pick_frame, vision_fatal_detail, vision_models

if TYPE_CHECKING:
    from .state import CpaEvent

SCREEN_TOOL = REMOTE_TOOLS / "read_screen_subtitles.py"
VISION_EFFORT = "low"                              # pick_frame.ask's reasoning effort (the cover step's tier)
SCREEN_PURPOSE = "speaker-screen"
# A reading pass runs on the host in rounds (frame_batch.py): a round starts no new frame after RUN_BUDGET_S, and a
# frame already started may still take its whole route (Antigravity wait and turn, CPA, the fallback model) within
# IN_FLIGHT_S.  Rounds go on while each keeps more frames than the last, so any number of frames is read at whatever
# pace the route allows; only a round that keeps nothing new stops the pass (926880_m: 286 frames, one
# fixed 1800 s run, all lost).
RUN_BUDGET_S = 1200
IN_FLIGHT_S = 1500


class SubtitleRegion(TypedDict):
    text: str
    box: list[float]


class FrameReading(TypedDict):
    id: str
    t: float
    ok: bool
    video_playing: NotRequired[bool]
    video_subtitle: NotRequired[str]
    subtitle_language: NotRequired[str]
    video_box: NotRequired[list[float] | None]
    has_burned_subtitles: NotRequired[bool]
    signature: NotRequired[str]
    luma: NotRequired[str]
    ocr_language: NotRequired[str]
    subtitle_layout: NotRequired[str]
    subtitle_regions: NotRequired[list[SubtitleRegion]]
    verified_subtitle_absence: NotRequired[bool]
    reason: NotRequired[str]
    source: NotRequired[str]
    seen: NotRequired[bool]
    answer: NotRequired[str]
    error: NotRequired[str]


class FrameRequest(TypedDict):
    id: str
    t: float


@dataclass
class Readings:
    """One reading pass: the frames (in request order), the paid calls to record, one PROCESS line, and `error`
    when the pass produced no usable reading at all (a tool failure: the caller stops the step)."""
    frames: list[FrameReading] = field(default_factory=list)
    calls: list[CpaEvent] = field(default_factory=list)
    line: str = ""
    error: str = ""


@dataclass
class VideoEvidence:
    """The picture evidence of one clip with other voices: the screen pass and the per-cue pass."""
    screen: Readings
    cue: Readings


def screen_requests(cues: Sequence[SrtCue]) -> list[FrameRequest]:
    """`screen_frames` frames spread evenly over the span the final cues cover (none when the rule is 0)."""
    n = int(rules("other_voices")["screen_frames"])
    if n <= 0 or not cues:
        return []
    start, end = float(cues[0]["start_s"]), float(cues[-1]["end_s"])
    return [{"id": f"s{i}", "t": round(start + (end - start) * (i + 0.5) / n, 3)} for i in range(n)]


def cue_requests(cues: Sequence[SrtCue]) -> list[FrameRequest]:
    """Frames inside each final cue: one, plus one for every `cue_frame_every_s` seconds of the cue (at most
    `cue_frames_max`), spread evenly within it.  Ids are c<cue index>-<k>."""
    cfg = rules("other_voices")
    every, most = float(cfg["cue_frame_every_s"]), int(cfg["cue_frames_max"])
    out: list[FrameRequest] = []
    for i, cue in enumerate(cues):
        start, end = float(cue["start_s"]), float(cue["end_s"])
        n = max(1, min(most, 1 + int((end - start) // every)))
        out.extend({"id": f"c{i}-{k}", "t": round(start + (end - start) * (k + 0.5) / n, 3)} for k in range(n))
    return out


def video_playing(frames: Sequence[FrameReading]) -> bool:
    """The screen pass saw a video someone else made playing in at least `screen_min_hits` readable frames."""
    hits = sum(1 for f in frames if f["ok"] and f.get("video_playing"))
    return hits >= int(rules("other_voices")["screen_min_hits"])


class ChatLine(TypedDict):
    t_s: float
    text: str


class ScreenRequest(TypedDict, total=False):
    frames: list[FrameRequest]
    question: str
    mode: str
    screen_frames: list[FrameReading]
    danmaku: list[ChatLine]
    cue_texts: dict[str, str]
    screen_cues: dict[str, list[str]]


def _request(ctx: Ctx, mode: str, requests: Sequence[FrameRequest], question: str,
             screen_frames: Sequence[FrameReading]) -> ScreenRequest:
    request: ScreenRequest = {"frames": list(requests)}
    if question:
        request["question"] = question
    else:
        request["mode"] = mode
    if mode == "cue":
        fields = ("id", "t", "ok", "video_playing", "video_box", "video_subtitle", "subtitle_language",
                  "has_burned_subtitles", "signature", "luma", "ocr_language", "subtitle_layout", "subtitle_regions")
        request["screen_frames"] = [cast(FrameReading, {k: v for k, v in f.items() if k in fields})
                                    for f in screen_frames]
        final = ctx.clip_dir / "subs/final.srt"
        if final.is_file():
            request["cue_texts"] = {f"c{i}": cue["text"] for i, cue in
                                    enumerate(parse_srt(final.read_text(encoding="utf-8")))}
    if mode == "screen" and not question and (ctx.clip_dir / "subs/final.srt").is_file():
        cues = parse_srt((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
        width = float(rules("other_voices")["screen_window_s"])
        request["screen_cues"] = {r["id"]: [c["text"] for c in cues
                                            if c["start_s"] - width <= r["t"] <= c["end_s"] + width] for r in requests}
    lines = ctx.clip_dir / "danmaku/lines.json"
    if mode in {"screen", "cue"} or question:
        rows = json.loads(lines.read_bytes()) if lines.is_file() else []
        if rows or mode == "cue":
            request["danmaku"] = [{"t_s": r["t_s"], "text": r["text"]} for r in rows if isinstance(r.get("text"), str)]
    return request


def read_frames(ctx: Ctx, mode: str, requests: Sequence[FrameRequest], *, script: Path = SCREEN_TOOL,
                question: str = "", purpose: str = SCREEN_PURPOSE, screen_frames: Sequence[FrameReading] = ()) -> Readings:
    """Read `requests` on OCI3 (mode names the pass: files speaker/<mode>-*).  The same frames asked the same question
    are read from the earlier reading when it was complete: nothing is asked again.  A tool failure or a pass in which
    no frame could be read returns `error`.  `script` is the remote reader (this step's, or agent_frame's, which is
    handed `question`); `purpose` names its paid calls."""
    rd = ctx.remote_dir
    request = _request(ctx, mode, requests, question, screen_frames)
    tools = [REMOTE_TOOLS / "frame_batch.py", REMOTE_TOOLS / "ocr_frames.py", script]
    if script == SCREEN_TOOL:
        tools.extend((REMOTE_TOOLS / "screen_ocr.py", REMOTE_TOOLS / "spatial_reading.py"))
    # Include routing/filter code, screen references, recorded chat, and vision configuration in both caches.
    models = vision_models()
    clip = ctx.state.data["clip"]
    cut = [clip.get(k) for k in ("source_dir", "source_name", "start_ms", "end_ms")]
    pins = (REMOTE_TOOLS / "requirements-ocr.txt").read_text(encoding="utf-8")
    stamp = hashlib.sha256(json.dumps(["ocr-v1", ctx.remote_dir, cut, request, models, pins,
                                       [p.read_text(encoding="utf-8") for p in tools]],
                                      ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    reading_local = _local(ctx, f"speaker/{mode}-readings.json")
    try:
        earlier = json.loads(reading_local.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        earlier = None
    vision_model = models[0]
    if (earlier and earlier.get("stamp") == stamp and all(f["ok"] or (mode == "cue" and is_unresolved(f)) for f in earlier["frames"])
            and earlier.get("model") in (None, vision_model)
            and not any(isinstance(c, dict) and c.get("fallback_from") for c in (earlier.get("calls") or []))):
        return Readings(cast("list[FrameReading]", earlier["frames"]), [],
                        f"看图 {len(requests)} 帧（{mode}）沿用上次同一批帧的读数，未再调用" + _sources(mode, earlier["frames"]))
    frames_local = _local(ctx, f"speaker/{mode}-frames.json")
    run_id = uuid.uuid4().hex   # this call's rounds; another call reuses only frames read cleanly (frame_batch.py)
    kept_key = f"{stamp}:{vision_model}"   # a frame kept on the host answers only the same request to the same model
    frames_local.write_text(json.dumps({**request, "stamp": kept_key, "run": run_id, "budget_s": RUN_BUDGET_S},
                                       ensure_ascii=False), encoding="utf-8")
    out_remote = f"{rd}/speaker/{mode}-out.json"
    put_pick_frame(ctx, f"{rd}/speaker")   # the vision client the tool imports (same directory on the host)
    for tool_path in tools:
        ctx.adapters.remote.put(tool_path, f"{rd}/speaker/{tool_path.name}")
    ctx.adapters.remote.put(frames_local, f"{rd}/speaker/{mode}-frames.json")
    run = (root_script(remote_python(f"{rd}/speaker/{script.name} {rd}/cut/cut.mp4 "
                                     f"{rd}/speaker/{mode}-frames {rd}/speaker/{mode}-frames.json {out_remote}"),
                       env=["cpa"], owned=f"{rd}/speaker/{mode}-frames {out_remote} {out_remote}.rows.jsonl",
                       recursive=True))
    calls: list[dict[str, Any]] = []
    notes: list[str] = []
    kept, rounds, doc = 0, 0, None
    while True:
        rounds += 1
        try:
            res = _run_remote(ctx, f"s4-screen-{mode}", f"rm -f {out_remote}\nmkdir -p {rd}/speaker/{mode}-frames\n{run}",
                              timeout=RUN_BUDGET_S + IN_FLIGHT_S)
        except subprocess.TimeoutExpired as exc:
            res = RemoteResult(124, str(exc.output or ""), str(exc.stderr or ""))
            notes.append(f"第 {rounds} 轮超过 {RUN_BUDGET_S + IN_FLIGHT_S} 秒被停，已读的帧保留，本轮付费调用数未知")
        doc = _fetch_json(ctx, out_remote, reading_local)
        if doc is not None:
            calls += doc.get("calls") or []
        now = _kept_rows(ctx, f"{out_remote}.rows.jsonl", kept_key, run_id)
        if doc is not None and not any(f.get("error") == DEFERRED for f in doc["frames"]):
            break
        if now <= kept:
            detail = vision_fatal_detail(res.stdout + "\n" + res.stderr) or res.stderr[-300:]
            reading_local.unlink(missing_ok=True)
            return Readings(error=f"看图（{mode}）没有结果：第 {rounds} 轮没有读出新的帧（已读 {now}/{len(requests)}）"
                                  f"，rc={res.rc} {detail}")
        kept = now
    doc["calls"] = calls
    frames = cast("list[FrameReading]", doc["frames"])
    calls = call_records(mode, doc.get("calls") or [], purpose)
    doc["stamp"] = stamp
    reading_local.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for f in frames if f["ok"])
    line = (f"看图 {len(frames)} 帧（{mode}，CPA 视觉 {doc.get('model')}，思考档 {VISION_EFFORT}，视觉请求 {len(calls)} 次"
            + _sources(mode, frames) + (f"，分 {rounds} 轮读完" if rounds > 1 else "") + f"）：可读 {ok} 帧"
            + (f"，失败 {len(frames) - ok} 帧（{'、'.join(sorted({str(f.get('error')) for f in frames if not f['ok']}))}）"
               if ok < len(frames) else "") + "".join(f"；{n}" for n in notes))
    if not ok and (mode != "cue" or not any(is_unresolved(f) for f in frames)):
        return Readings(frames, calls, line, error=f"看图（{mode}）{len(frames)} 帧一帧都没读出来：{line}")
    return Readings(frames, calls, line)


DEFERRED = "deferred"   # frame_batch.py: a frame not started within the round's budget


def is_unresolved(frame: FrameReading) -> bool:
    return frame.get("source") == "unresolved" and frame.get("error") == "spatial_unresolved"


def unresolved_near(start_s: float, end_s: float, frames: Sequence[FrameReading]) -> bool:
    window = float(rules("other_voices")["screen_window_s"])
    return any(is_unresolved(f) and start_s - window <= f["t"] <= end_s + window for f in frames)


def _sources(mode: str, frames: Sequence[FrameReading]) -> str:
    if any("source" in f for f in frames):
        local = sum(f.get("source") == "local_ocr" for f in frames)
        vision = sum(f.get("source") == "vision" for f in frames)
        route = "视觉初筛" if mode == "screen" else "视觉升级"
        unknown = sum(is_unresolved(f) for f in frames)
        return f"，本地 OCR {local} 帧，{route} {vision} 帧" + (f"，{unknown} 帧视觉未决" if unknown else "")
    return ""


def _fetch_json(ctx: Ctx, remote: str, local: Path) -> dict[str, Any] | None:
    try:
        ctx.adapters.remote.get(remote, local)
        doc = json.loads(local.read_text(encoding="utf-8"))
    except (RuntimeError, OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("frames"), list) else None


def _kept_rows(ctx: Ctx, remote: str, stamp: str, run_id: str) -> int:
    """How many frames the host has kept that answer this run (frame_batch.py's rows file and reuse rule)."""
    local = _local(ctx, f"speaker/.{Path(remote).name}")
    try:
        ctx.adapters.remote.get(remote, local)
        lines = local.read_text(encoding="utf-8").splitlines()
    except (RuntimeError, OSError):
        return 0
    finally:
        local.unlink(missing_ok=True)
    ids = set()
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if (isinstance(rec, dict) and rec.get("stamp") == stamp and isinstance(rec.get("row"), dict)
                and (rec.get("run") == run_id or ((rec["row"].get("ok") is True or is_unresolved(rec["row"])) and not rec.get("fallback")))):
            ids.add(str(rec["row"].get("id")))
    return len(ids)


def call_records(mode: str, calls: Sequence[dict[str, object]], purpose: str = SCREEN_PURPOSE) -> list[CpaEvent]:
    """The vision requests the tool made (it calls CPA directly, not through _ask_cpa) as cpa records for the state
    and PROCESS: every paid call of a step is in its record (TASK-9), as cover_vision_calls does."""
    return [cast("CpaEvent", {"call_id": f"speaker-{mode}-{i}", "model": c.get("model"),
                              "effort": str(c.get("effort") or VISION_EFFORT),
                              "purpose": purpose, "rc": c.get("rc"), "elapsed_s": c.get("elapsed_s"),
                              "kind": "vision", "usage": c.get("usage"),
                              **({k: c[k] for k in ("fallback_from", "fallback_reason", "fallback_note", "transport",
                                                    "agy_model") if k in c})})
            for i, c in enumerate(calls, 1)]


# ----- facts for the review ------------------------------------------------------------------------------

_MARK_RUN = re.compile(r"([，。！？、；：,.!?])(?:\s*[，。！？、；：,.!?])+")     # marks left side by side by a removed line: the first stays


def coverage(cue_text: str, subtitle: str) -> float:
    """The share of the cue's characters that appear, in order, in the screen subtitle (0 to 1).  Text comparison only."""
    return text_overlap.share(text_overlap.letters(cue_text), text_overlap.letters(subtitle), empty=0.0)


def own_subtitles(frames: Sequence[FrameReading]) -> bool:
    """The watched video carries its own subtitles: of the frames that show it, at least `own_subtitles_share` show one."""
    showing = [f for f in frames if f["ok"] and f.get("video_playing")]
    with_text = sum(1 for f in showing if str(f.get("video_subtitle") or "").strip())
    return bool(showing) and with_text / len(showing) >= float(rules("other_voices")["own_subtitles_share"])


def _spoken_lines(frames: Sequence[FrameReading]) -> list[tuple[float, list[str]]]:
    """(time, lines) of what each frame shows of the watched video's own subtitle, as spoken lines (letters only): without
    the pieces the reader marked as captions (a leading *) and without a piece that stays on the screen through the
    video (a title or a name plate: in `static_text_share` of the frames or more), which is not a line anybody says."""
    showing = [f for f in frames if f["ok"] and f.get("video_playing")]
    pieces = [str(f.get("video_subtitle") or "").split() for f in showing]
    return [(float(frame["t"]), lines) for frame, lines in zip(showing, _nonstatic_lines(pieces), strict=True)]


def _nonstatic_lines(pieces: Sequence[list[str]]) -> list[list[str]]:
    pieces = [[x for x in row if not x.startswith("*")] for row in pieces]
    seen: dict[str, int] = {}
    for row in pieces:
        for piece in set(row):
            seen[piece] = seen.get(piece, 0) + 1
    most = float(rules("other_voices")["static_text_share"]) * len(pieces)
    return [[text_overlap.letters(x) for x in row
             if (seen[x] < most or len(pieces) < 4) and text_overlap.letters(x)] for row in pieces]


def confirmed_dialogue(frames: Sequence[FrameReading]) -> dict[int, list[tuple[float, list[str]]]]:
    """Frame-local OCR in a confirmed lane, or separately located dialogue from the vision reader."""
    bound, pieces = [], []
    for frame in frames:
        if not frame["ok"] or not frame.get("video_playing") or frame.get("has_burned_subtitles") is False:
            continue
        cue_frame = re.fullmatch(r"c(\d+)-\d+", frame["id"])
        if not cue_frame:
            continue
        if frame.get("source") == "local_ocr":
            lines = str(frame.get("video_subtitle") or "").split()
        elif frame.get("source") == "vision":
            displayed = str(frame.get("video_subtitle") or "").split()
            spoken = text_overlap.letters(" ".join(part for part in displayed if not part.startswith("*")))
            labels = {text_overlap.letters(part) for part in displayed if part.startswith("*")}
            lines = [text for region in frame.get("subtitle_regions", []) if (text := region["text"].strip())
                     and (words := text_overlap.letters(text)) and words in spoken and words not in labels]
        else:
            continue
        bound.append((int(cue_frame[1]), frame["t"]))
        pieces.append(lines)
    out: dict[int, list[tuple[float, list[str]]]] = {}
    for (cue_id, t), lines in zip(bound, _nonstatic_lines(pieces), strict=True):
        if lines:
            out.setdefault(cue_id, []).append((t, lines))
    return out


def completely_read_cues(cues: Sequence[SrtCue], frames: Sequence[FrameReading],
                         confirmed: dict[int, list[tuple[float, list[str]]]],
                         extra_absence: Callable[[FrameReading], bool] | None = None) -> set[int]:
    """Every requested sample must match the cue clock and have positive or explicitly verified empty evidence."""
    def reliable(frame: FrameReading, present: set[float]) -> bool:
        if frame.get("verified_subtitle_absence") is True:
            return (frame["ok"] and frame.get("source") == "local_ocr" and frame.get("video_playing") is True
                    and frame.get("video_subtitle") == "")
        return frame["t"] in present or bool(extra_absence and extra_absence(frame))

    expected: dict[int, dict[str, float]] = {}
    for request in cue_requests(cues):
        index = int(request["id"][1:].split("-")[0])
        expected.setdefault(index, {})[request["id"]] = request["t"]
    observed: dict[int, list[FrameReading]] = {}
    for frame in frames:
        if match := re.fullmatch(r"c(\d+)-\d+", frame["id"]):
            observed.setdefault(int(match[1]), []).append(frame)
    complete = set()
    for index, roster in expected.items():
        readings = observed.get(index, [])
        if (len(set(roster.values())) < 2 or len(readings) != len(roster)
                or {frame["id"]: frame["t"] for frame in readings} != roster):
            continue
        present = {t for t, _ in confirmed.get(index, ())}
        if all(reliable(frame, present) for frame in readings):
            complete.add(index)
    return complete


def positioned_short_dialogue(frames: Sequence[FrameReading], readings: Sequence[tuple[float, list[str]]]) -> set[str]:
    """A two-character line can be used by a complete cue only with a frame-local dialogue box."""
    at = {t: set(lines) for t, lines in readings}
    located = set()
    for frame in frames:
        if not frame["id"].startswith("c") or frame["t"] not in at:
            continue
        for region in frame.get("subtitle_regions", ()):
            text = text_overlap.letters(region["text"])
            box = region["box"]
            if (len(text) == 2 and text in at[frame["t"]] and len(box) == 4
                    and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
                located.add(text)
    return located


def _near(start_s: float, end_s: float, frames: Sequence[FrameReading]) -> list[str]:
    """The spoken lines the video's own subtitles show within `screen_window_s` of a cue.  A sentence and the frames
    that show its words seldom share a boundary, so the neighbouring frames are read with the cue's own."""
    window = float(rules("other_voices")["screen_window_s"])
    return [line for t, lines in _spoken_lines(frames) if start_s - window <= t <= end_s + window for line in lines]


def shown_on_screen(cue_text: str, start_s: float, end_s: float, frames: Sequence[FrameReading]) -> float:
    """The share of the cue's letters that the watched video's own subtitles show around the cue: runs of two or more
    letters found in the lines read there, or the whole of a one-letter cue."""
    text, lines = text_overlap.letters(cue_text), _near(start_s, end_s, frames)
    if not text or not lines:
        return 0.0
    if len(text) < 2:
        return float(text in lines)
    return text_overlap.share(text, " ".join(lines), min_run=2)


def without_shown(cue_text: str, start_s: float, end_s: float, frames: Sequence[FrameReading]) -> str:
    """The cue's text without the lines the video's own subtitles show (what is left is what only the host said).  A
    line is taken out only when the cue holds nearly all of it (`on_screen_min` of its letters): two letters a sentence
    happens to share with another line of the video stay.  Punctuation left at the front goes with what was removed."""
    text = text_overlap.letters(cue_text)
    gone = [False] * len(text)
    least = float(rules("other_voices")["on_screen_min"])
    for line in dict.fromkeys(_near(start_s, end_s, frames)):
        blocks = [m for m in SequenceMatcher(None, text, line, autojunk=False).get_matching_blocks() if m.size >= 2]
        if len(line) >= 2 and sum(m.size for m in blocks) >= least * len(line):
            for m in blocks:
                gone[m.a:m.a + m.size] = [True] * m.size
    out, at = [], 0                               # `at`: how many letters of the cue have been passed
    for ch in cue_text:
        if ch.isalnum():
            if not gone[at]:
                out.append(ch)
            at += 1
        else:
            out.append(ch)
    left = "".join(out)
    while left and not left[0].isalnum():
        left = left[1:]
    if any(gone):          # a stray syllable left in front of the first mark (the tail of a removed line) goes too
        head = next((i for i, ch in enumerate(left) if not ch.isalnum() and not ch.isspace()), len(left))
        if sum(ch.isalnum() for ch in left[:head]) < 2 and head < len(left):
            left = left[head:]
            while left and not left[0].isalnum():
                left = left[1:]
    return " ".join(_MARK_RUN.sub(r"\1", left).split())


def host_part(unshown: str, quoted: object) -> str:
    """The part of a cue's unshown words the review says the host speaks, when it really is a run of those words (the
    same letters in a row); otherwise all of them.  A recogniser mishears the video's speech, so a line of the video
    can stay among the unshown words under another spelling: the review, which reads the screen, says which are hers."""
    want = text_overlap.letters(quoted)
    at = text_overlap.letters(unshown).find(want) if want else -1
    if at < 0:
        return unshown
    start = end = None
    seen = 0
    for i, ch in enumerate(unshown):
        if ch.isalnum():
            if seen == at:
                start = i
            seen += 1
            if seen == at + len(want):
                end = i + 1
                break
    tail = unshown[end:]                                  # the mark that closes her words stays with them
    return (unshown[start:end] + (tail[0] if tail and not tail[0].isalnum() and not tail[0].isspace() else "")).strip()


def by_cue(frames: Sequence[FrameReading]) -> dict[int, list[FrameReading]]:
    """The cue-pass readings grouped by cue index (frame ids are c<cue>-<k>)."""
    out: dict[int, list[FrameReading]] = {}
    for f in frames:
        out.setdefault(int(f["id"][1:].split("-")[0]), []).append(f)
    return out


def best_match(cue_text: str, frames: Sequence[FrameReading]) -> tuple[float, str]:
    """(coverage, subtitle) of the cue's best matching readable screen subtitle; (0, "") when none was read."""
    best, text = 0.0, ""
    for f in frames:
        sub = str(f.get("video_subtitle") or "") if f["ok"] and f.get("video_playing") else ""
        if sub and (score := coverage(cue_text, sub)) > best:
            best, text = score, sub
    return best, text


def quote_in_readings(quote: str, frames: Sequence[FrameReading]) -> bool:
    """The review's cited screen-subtitle words really were read from one of this cue's frames."""
    q = text_overlap.letters(quote)
    return bool(q) and any(q in text_overlap.letters(f.get("video_subtitle") or "") for f in frames if f["ok"])


def verified_no_caption(frame: FrameReading) -> bool:
    if not (frame["ok"] and frame.get("video_playing") is True and frame.get("video_subtitle") == ""):
        return False
    return ((frame.get("source") == "local_ocr" and frame.get("verified_subtitle_absence") is True)
            or (frame.get("source") == "vision" and frame.get("has_burned_subtitles") is False))


def frame_line(f: FrameReading) -> str:
    if is_unresolved(f):
        return f"{f['t']:.1f}s 画面未决，不能据此否定画面字幕"
    if not f["ok"]:
        return f"{f['t']:.1f}s 读取失败"
    if not f.get("video_playing"):
        return f"{f['t']:.1f}s 无被看视频画面"
    if verified_no_caption(f):
        return f"{f['t']:.1f}s 被看视频画面，已确认此帧没有可见对白字幕"
    sub, lang = str(f.get("video_subtitle") or ""), str(f.get("subtitle_language") or "")
    return f"{f['t']:.1f}s 被看视频画面，" + (f"字幕（{lang}）「{sub}」" if sub else "没有读到字幕")


def evidence_line(index: int, cue_text: str, frames: Sequence[FrameReading], host_prob: float | None, voice: str,
                  unshown: str = "") -> str:
    """One cue's evidence row for the review prompt: voiceprint, screen readings, text coverage.  `unshown`: the words
    of this cue that a video with its own subtitles does not show; the voiceprint then gives no direction and its
    number is not printed (a number the review reads is a number it follows)."""
    voiceprint = ("声纹被视频的声音盖住，不给方向" if unshown else
                  "声纹无可用证据" if host_prob is None else f"声纹{channel.HOST}概率 {host_prob:.2f}（{voice}）")
    screen = "；".join(frame_line(f) for f in frames) or "没有取帧"
    score, _ = best_match(cue_text, frames)
    percent = (f"已确认画面字幕至少吻合 {round(score * 100)}%" if any(is_unresolved(f) for f in frames)
               else f"与画面字幕吻合度 {round(score * 100)}%")
    n = len(text_overlap.letters(cue_text))
    note = f"；本句仅 {n} 字，吻合度参考价值低" if n < 3 else ""
    rest = f"；视频自带字幕，本句不在画面字幕里的字：「{unshown}」" if unshown else ""
    return f"{index + 1}「{cue_text}」：{voiceprint}；画面字幕：{screen}；{percent}{note}{rest}"
