"""Read screen evidence for step 4 using the clip's cut.mp4 on OCI3.

The screen pass detects external video playback or a synchronized lyric panel. The cue pass samples each
final cue for its visible subtitles or lyrics, which the speaker review compares with the recognized words.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import Match, SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from src.autoslice.base._contracts import ensure

from . import channel
from . import text_overlap
from .adapters import RemoteResult, remote_python, root_script
from .collab_regime_core import is_played_media_frames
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
    synced_lyrics: NotRequired[bool]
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
    """The screen pass and per-cue pass for a clip with other voices."""
    screen: Readings
    cue: Readings
    screen_only: bool = False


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


_EMPTY_SUBTITLE_PLACEHOLDERS: frozenset[str] = frozenset(
    {"", "无", "暂无", "无字幕", "没有", "none", "null", "n/a", "na", "false", "no", "0", "-", "--"}
)


def _norm_placeholder(raw: str) -> str:
    return raw.strip().rstrip("。.,，!！?？").strip().lower()


def _has_frame_text(frame: Mapping[str, Any]) -> bool:
    """True iff a frame carries genuine burned video subtitle or real synced lyrics (ignoring VLM placeholders)."""
    sub = _norm_placeholder(str(frame.get("video_subtitle") or ""))
    if sub not in _EMPTY_SUBTITLE_PLACEHOLDERS:
        return True
    lyr = frame.get("synced_lyrics")
    if isinstance(lyr, bool):
        return lyr
    if isinstance(lyr, str):
        return _norm_placeholder(lyr) not in _EMPTY_SUBTITLE_PLACEHOLDERS
    return False


@ensure(
    lambda frames, result: (
        isinstance(result, bool)
        and (
            not (
                sum(1 for f in frames if f.get("ok") and f.get("video_playing")) <= 1
                and sum(
                    1
                    for f in frames
                    if f.get("ok") and f.get("video_playing") and _has_frame_text(f)
                ) == 0
            )
            or not result
        )
    )
)
def video_playing(frames: Sequence[FrameReading]) -> bool:
    """External playback or synchronized lyrics appeared with structured multi-frame or captioned confirmation."""
    ok_vp = [f for f in frames if f.get("ok") and f.get("video_playing")]
    ok_vp_with_text = sum(1 for f in ok_vp if _has_frame_text(f))
    min_hits = int(rules("other_voices")["screen_min_hits"])
    return is_played_media_frames(len(ok_vp), ok_vp_with_text, min_hits=min_hits)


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
                  "has_burned_subtitles", "signature", "luma", "ocr_language", "subtitle_layout", "subtitle_regions",
                  "synced_lyrics")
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
    if mode in {"screen", "cue"}:
        from . import screen_danmaku_ocr
        if (zones := screen_danmaku_ocr.load_zones(ctx.clip_dir)) is not None:
            request["screen_layout"] = zones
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
    ver = "ocr-v2-self" if purpose == "subtitle-frame" else "ocr-v1"
    stamp = hashlib.sha256(json.dumps([ver, ctx.remote_dir, cut, request, models, pins,
                                       [p.read_text(encoding="utf-8") for p in tools]],
                                      ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    reading_local = _local(ctx, f"speaker/{mode}-readings.json")
    try:
        earlier = json.loads(reading_local.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        earlier = None
    vision_model = models[0]
    if (earlier and earlier.get("stamp") == stamp and all(f["ok"] for f in earlier["frames"])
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
    from .step3_materials import hybrid_vision_command

    self_env = "export MANUAL_LANE_AGENT_SELF_VISION=1; " if purpose == "subtitle-frame" else ""
    run = (root_script(self_env + hybrid_vision_command(remote_python(f"{rd}/speaker/{script.name} {rd}/cut/cut.mp4 "
                                     f"{rd}/speaker/{mode}-frames {rd}/speaker/{mode}-frames.json {out_remote}"), rd),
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
    if mode == "cue" and ok < len(frames):
        # every cue frame is read (its text, or confirmed no subtitle): spatial_reading.settle; the rest is a failure
        return Readings(frames, calls, line, error=f"看图（cue）{len(frames) - ok} 帧没有结论（每帧须读出画面字幕或确认无字幕，"
                                                   f"重跑只补读这些帧）：{line}")
    if not ok:
        return Readings(frames, calls, line, error=f"看图（{mode}）{len(frames)} 帧一帧都没读出来：{line}")
    return Readings(frames, calls, line)


DEFERRED = "deferred"   # frame_batch.py: a frame not started within the round's budget


def is_unresolved(frame: FrameReading) -> bool:
    """A frame left without a reading.  Only readings recorded before carry it: the reader now sends such a
    frame to vision (spatial_reading.settle) and read_frames refuses a cue reading that still has one."""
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
                and (rec.get("run") == run_id or (rec["row"].get("ok") is True and not rec.get("fallback")))):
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
    """Confirmed lyrics or enough visible subtitles establish that the playback is captioned."""
    showing = [f for f in frames if f["ok"] and f.get("video_playing")]
    with_text = [f for f in showing if str(f.get("video_subtitle") or "").strip()]
    return any(f.get("synced_lyrics") for f in with_text) or (
        bool(showing) and len(with_text) / len(showing) >= float(rules("other_voices")["own_subtitles_share"]))


def _subtitle_parts(frame: FrameReading) -> list[str]:
    if frame.get("synced_lyrics") and (regions := frame.get("subtitle_regions")):
        return [region["text"].strip() for region in regions]
    return str(frame.get("video_subtitle") or "").split()


def _spoken_lines(frames: Sequence[FrameReading]) -> list[tuple[float, list[str]]]:
    """The visible spoken lines and the times they were sampled."""
    showing = [f for f in frames if f["ok"] and f.get("video_playing")]
    pieces = [_subtitle_parts(f) for f in showing]
    lyrics = {i for i, f in enumerate(showing) if f.get("synced_lyrics")}
    return [(float(frame["t"]), lines) for frame, lines in zip(showing, _nonstatic_lines(pieces, lyrics), strict=True)]


def _nonstatic_lines(pieces: Sequence[list[str]], lyrics: set[int]) -> list[list[str]]:
    """Discard annotations and repeated title/nameplate text. Located lyrics can hold for several samples."""
    seen: dict[str, int] = {}
    for i, row in enumerate(pieces):
        if i not in lyrics:
            for piece in set(row):
                seen[piece] = seen.get(piece, 0) + 1
    sampled = len(pieces) - len(lyrics)
    most = float(rules("other_voices")["static_text_share"]) * sampled
    return [[text_overlap.letters(x) for x in row if not x.startswith("*") and
             (i in lyrics or seen[x] < most or sampled < 4) and text_overlap.letters(x)]
            for i, row in enumerate(pieces)]


def confirmed_dialogue(frames: Sequence[FrameReading]) -> dict[int, list[tuple[float, list[str]]]]:
    """Frame-local OCR in a confirmed lane, or separately located dialogue from the vision reader."""
    bound, pieces, lyrics = [], [], set()
    for frame in frames:
        if not frame["ok"] or not frame.get("video_playing") or frame.get("has_burned_subtitles") is False:
            continue
        cue_frame = re.fullmatch(r"c(\d+)-\d+", frame["id"])
        if not cue_frame:
            continue
        if frame.get("source") == "local_ocr":
            lines = _subtitle_parts(frame)
        elif frame.get("source") == "vision":
            displayed = str(frame.get("video_subtitle") or "").split()
            spoken = text_overlap.letters(" ".join(part for part in displayed if not part.startswith("*")))
            labels = {text_overlap.letters(part) for part in displayed if part.startswith("*")}
            lines = [text for region in frame.get("subtitle_regions", []) if (text := region["text"].strip())
                     and (words := text_overlap.letters(text)) and words in spoken and words not in labels]
        else:
            continue
        if frame.get("synced_lyrics"):
            lyrics.add(len(pieces))
        bound.append((int(cue_frame[1]), frame["t"]))
        pieces.append(lines)
    out: dict[int, list[tuple[float, list[str]]]] = {}
    for (cue_id, t), lines in zip(bound, _nonstatic_lines(pieces, lyrics), strict=True):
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


def _display_runs(frames: Sequence[FrameReading]) -> list[tuple[str, float, float]]:
    """(line, first, last): every stretch over which one line of the watched video's own subtitle was read on a row of
    frames in a row (a frame that does not show it, or does not show the video, ends the stretch).  The line was on the
    screen from about `first` to about `last`: the frames only sample it."""
    reads = {t: lines for t, lines in _spoken_lines(frames)}
    out: list[tuple[str, float, float]] = []
    open_: dict[str, list[float]] = {}
    for frame in sorted(frames, key=lambda f: f["t"]):
        now = reads.get(float(frame["t"]), []) if frame["ok"] and frame.get("video_playing") else []
        for line in [line for line in open_ if line not in now]:
            out.append((line, *open_.pop(line)))
        for line in now:
            open_.setdefault(line, [float(frame["t"])] * 2)[1] = float(frame["t"])
    out.extend((line, *times) for line, times in open_.items())
    return out


def _on_screen_during(run: tuple[str, float, float], start_s: float, end_s: float) -> bool:
    """The line was on the screen at some moment of [start_s, end_s]: its stretch, widened by `display_slack_s` for the
    sampling of the frames and the recogniser's times, meets it."""
    slack = float(rules("other_voices")["display_slack_s"])
    return run[1] - slack <= end_s and start_s <= run[2] + slack


def _lines_during(start_s: float, end_s: float, frames: Sequence[FrameReading]) -> list[tuple[str, float, float]]:
    """The lines of the video's own subtitles that were on the screen while the cue was spoken (the cue's own time:
    926880 「我不想和你谈恋爱」, a line gone from the screen before she said it again, is not 'on the screen' then)."""
    return [run for run in _display_runs(frames) if len(run[0]) >= 2 and _on_screen_during(run, start_s, end_s)]


def _when(start_s: float, end_s: float, size: int, a: int, b: int) -> tuple[float, float]:
    """When letters a..b of a cue of `size` letters were said: spread over the cue's own time by position."""
    return start_s + (end_s - start_s) * a / size, start_s + (end_s - start_s) * b / size


def _in_line(text: str, line: str) -> list[Match]:
    """The runs of two letters or more of `text` found, in order, in one line."""
    return [m for m in SequenceMatcher(None, text, line, autojunk=False).get_matching_blocks() if m.size >= 2]


def _cut_head(text: str, line: str, before: str, start_s: float, end_s: float, run: tuple[str, float, float]) -> int:
    """How many letters at the front of the cue are the end of `line`, a line whose front is the end of the cue
    before (a recogniser splits the video's sentence where the host's voice breaks in: 926880 「那那有点太恐怖了这件事情」,
    the cue after her 「那，那有点太恐怖了」 begins 「这件事情」, and her 「为什么」 follows); 0 when it is not."""
    cfg = rules("other_voices")
    least, longest = float(cfg["on_screen_min"]), int(cfg["unshown_min_letters"])
    for k in range(min(len(line) - 1, len(text)), longest - 1, -1):
        if text[:k] != line[-k:]:
            continue
        front = line[:-k]
        held = sum(m.size for m in _in_line(before[-(len(front) + 2):], front))
        if len(front) >= 2 and held >= least * len(front) and _on_screen_during(run, *_when(start_s, end_s, len(text), 0, k)):
            return k
    return 0


def _shown(cue_text: str, start_s: float, end_s: float, frames: Sequence[FrameReading],
           before: str = "") -> tuple[str, list[bool], float]:
    """(the cue's letters, which of them the watched video's own subtitles show while they were said, the most of the
    cue any one line holds).  Every line of the video is compared with the cue by itself (runs of two letters or more,
    in order); pieces of different lines are never added up (926880: 「这件事情。为什么？」 was 100% 'on the screen'
    from the tail of one line and the middle of another, and her own 「为什么」 went with it).  A run of the cue is the
    video's only if that line was on the screen when the run was said (`_when`, `_on_screen_during`): a line already
    gone from the screen and said again is her own saying (926880: 「我不想和你谈恋爱」 repeated 2 s after the line
    left).  A line shows its words in the cue when the cue holds nearly all of the line (`on_screen_min`; as many
    times as the cue holds it whole); what is left of the cue, in runs of `unshown_min_letters` letters or more, is
    shown when nearly all of such a run is in one line (a recogniser drops a letter of a line: 851360 「那双忧郁的眼睛」
    for the line 「那一双忧郁的眼睛」).  The front of the cue is also the video's when it is the end of a line whose
    front is the end of `before`, the cue before (`_cut_head`)."""
    cfg = rules("other_voices")
    text = text_overlap.letters(cue_text)
    shown, best = [False] * len(text), 0.0
    least, longest = float(cfg["on_screen_min"]), int(cfg["unshown_min_letters"])
    runs = _lines_during(start_s, end_s, frames)
    lines = list(dict.fromkeys(run[0] for run in runs))

    def during(line: str, a: int, b: int) -> bool:
        when = _when(start_s, end_s, max(len(text), 1), a, b)
        return any(_on_screen_during(run, *when) for run in runs if run[0] == line)

    for line in lines:
        rest = list(text)                                         # the letters this line has not yet been found in
        while True:
            blocks = [m for m in _in_line("".join(rest), line) if during(line, m.a, m.a + m.size)]
            found = sum(m.size for m in blocks)
            best = max(best, (rest.count("\0") + found) / len(text))
            if found < least * len(line):
                break
            for m in blocks:
                shown[m.a:m.a + m.size] = [True] * m.size
                rest[m.a:m.a + m.size] = ["\0"] * m.size
            for at, edge in ((blocks[0].a - 1, blocks[0].b), (blocks[-1].a + blocks[-1].size,
                                                               len(line) - blocks[-1].b - blocks[-1].size)):
                if edge and 0 <= at < len(text) and not shown[at]:      # a letter the recogniser put where the line has its own
                    shown[at], rest[at] = True, "\0"                    # edge letters (926880: 「我感觉」 for the line 「怎么感觉」)
    prior = text_overlap.letters(before)
    for run in runs:
        k = _cut_head(text, run[0], prior, start_s, end_s, run) if prior and not any(shown[:longest]) else 0
        if k:
            shown[:k] = [True] * k
            best = max(best, sum(shown) / len(text))
    at = 0
    while at < len(text):                                       # what is left, a run at a time, against one line each
        if shown[at]:
            at += 1
            continue
        end = next((k for k in range(at, len(text)) if shown[k]), len(text))
        if end - at >= longest:
            for line in lines:
                blocks = [m for m in _in_line(text[at:end], line) if during(line, at + m.a, at + m.a + m.size)]
                if sum(m.size for m in blocks) >= least * (end - at):
                    for m in blocks:
                        shown[at + m.a:at + m.a + m.size] = [True] * m.size
                    break
        at = end
    return text, shown, best


def shown_on_screen(cue_text: str, start_s: float, end_s: float, frames: Sequence[FrameReading],
                    before: str = "") -> float:
    """The share of the cue's letters that the watched video's own subtitles show while they were said: the most that
    one line of the video holds (`_shown`), or for a one-letter cue whether that letter is a whole line."""
    text, shown, best = _shown(cue_text, start_s, end_s, frames, before)
    if not text:
        return 0.0
    if len(text) < 2:
        return float(any(run[0] == text and _on_screen_during(run, start_s, end_s) for run in _display_runs(frames)))
    return max(best, sum(shown) / len(text))


def without_shown(cue_text: str, start_s: float, end_s: float, frames: Sequence[FrameReading],
                  before: str = "") -> str:
    """The cue's text without the lines the video's own subtitles show (what is left is what only the host said): the
    letters `_shown` marks, so two letters a sentence happens to share with another line stay."""
    return _without(cue_text, _shown(cue_text, start_s, end_s, frames, before)[1])


def without_lines(cue_text: str, lines: Sequence[str]) -> str:
    """The cue's text without the words of the given screen lines (the lines the review quoted): the letters of the
    cue that sit in one of them, in order (`_in_line`).  What is left is what no quoted line covers."""
    text = text_overlap.letters(cue_text)
    gone = [False] * len(text)
    for line in lines:
        for m in _in_line(text, text_overlap.letters(line)):
            gone[m.a:m.a + m.size] = [True] * m.size
    return _without(cue_text, gone)


def _without(cue_text: str, gone: Sequence[bool]) -> str:
    """The cue's text without the letters marked in `gone` (one flag per letter).  Punctuation left at the front goes
    with what was removed."""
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
    lines = [ln.strip() for ln in quote.splitlines() if text_overlap.letters(ln)]
    if not lines:
        return False
    if len(lines) == 1:
        q = text_overlap.letters(lines[0])
        return any(q in text_overlap.letters(f.get("video_subtitle") or "") for f in frames if f["ok"])
    readings = [text_overlap.letters(f.get("video_subtitle") or "") for f in frames if f["ok"]]
    return all(any(text_overlap.letters(ln) in sub for sub in readings) for ln in lines)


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
    if f.get("synced_lyrics"):
        return f"{f['t']:.1f}s 同步歌词栏，字幕（{lang}）「{sub}」"
    return f"{f['t']:.1f}s 被看视频画面，" + (f"字幕（{lang}）「{sub}」" if sub else "没有读到字幕")


def evidence_line(index: int, cue_text: str, frames: Sequence[FrameReading], host_prob: float | None, voice: str,
                  unshown: str = "", moss_note: str = "") -> str:
    """One cue's evidence row for the review prompt: voiceprint, screen readings, text coverage.  `unshown`: the words
    of this cue that a video with its own subtitles does not show; the voiceprint then gives no direction and its
    number is not printed (a number the review reads is a number it follows)."""
    voiceprint = ("声纹被视频的声音盖住，不给方向" if unshown else
                  "声纹无可用证据" if host_prob is None else f"声纹{channel.HOST}概率 {host_prob:.2f}（{voice}）")
    if moss_note:
        voiceprint = f"{voiceprint}；{moss_note}"
    screen = "；".join(frame_line(f) for f in frames) or "没有取帧"
    score, _ = best_match(cue_text, frames)
    percent = (f"已确认画面字幕至少吻合 {round(score * 100)}%" if any(is_unresolved(f) for f in frames)
               else f"与画面字幕吻合度 {round(score * 100)}%")
    n = len(text_overlap.letters(cue_text))
    note = f"；本句仅 {n} 字，吻合度参考价值低" if n < 3 else ""
    rest = f"；视频自带字幕，本句不在画面字幕里的字：「{unshown}」" if unshown else ""
    return f"{index + 1}「{cue_text}」：{voiceprint}；画面字幕：{screen}；{percent}{note}{rest}"
