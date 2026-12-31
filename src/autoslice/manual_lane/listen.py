"""Listening queue for 维护者 (`listen-queue`) and import of his labels (`listen-import`).

Only doubts that are UNRESOLVED and affect meaning enter the queue.  Each item carries: a ±6 s mp3 cut from the
clip's cut.mp4 (cut on OCI3, fetched as a small file), the current subtitle, three cues either side, every
source's reading, and candidate texts.  The page is one static index.html: audio is muted and never autoplays.

The export keeps the family of live-20261030-pilot/review: {"labels": {...}, "exported_at", "cues_version"}.
Keys are "<cid>:<doubt_id>" because doubt ids are only unique within a clip.  Import validates every label
against the clip's doubts.json (cue id and current text) and writes nothing unless all labels are valid.
Stage 3 re-checks the anchors before using a label, so a renumbered cue fails closed.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from . import answer_context, chat_window, text_overlap
from .adapters import RemoteResult
from .doubt_policy import witness_family
from .gates import match_label_anchors
from .review_page import TrackSpec, render_doubts_page
from .stage_impl import REVIEWER_SOURCE, parse_srt
from .state import ClipState, utc_now

if TYPE_CHECKING:
    from .adapters import Remote
    from .doubt_policy import FinalDoubt
    from .gates import AnchorLabel
    from .srt_text import SrtCue, TimedText
    from .state import ClipInfo
    from .step3_evidence import MaintainerLabel

QUEUE_VERSION = "listen-queue-v1"
AUDIO_PAD_S = 6.0
CONTEXT_CUES = 3
MP3_BITRATE = "48k"
CHOICES = ("candidate", "custom")


class ListenError(ValueError):
    """A queue, export or import request that cannot be honoured (nothing is written)."""


class QueueCandidate(TypedDict):
    text: str
    sources: list[str]
    label: NotRequired[str]


class QueueContext(TypedDict):
    cue_id: int
    start_s: float
    text: str
    target: bool


class QueueItem(TypedDict):
    key: str
    cid: str
    doubt_id: str
    cue_id: int
    start_s: float
    end_s: float
    current: str
    abs_start_ms: int
    abs_end_ms: int
    reason_key: str
    cpa_state: str
    cpa_text: str | None
    readings: dict[str, str]
    burned: str
    candidates: list[QueueCandidate]
    context: list[QueueContext]
    danmaku: list[str]
    audio_file: str
    audio_start_s: float
    audio_dur_s: float


class QueueState(TypedDict):
    clip: ClipInfo


class QueuePlan(TypedDict):
    cid: str
    remote_dir: str
    cut_remote: str
    items: list[QueueItem]


class QueueSummary(TypedDict):
    page: str
    items: int
    per_clip: dict[str, int]
    audio_dir: str


class ExportLabel(TypedDict):
    cid: str
    doubt_id: str
    abs_start_ms: int
    abs_end_ms: int
    current: str
    text: str
    choice: str
    note: str


class LabelImportResult(TypedDict):
    export_sha256: str
    labels: int
    clips: dict[str, int]


def queue_key(cid: str, doubt_id: str) -> str:
    return f"{cid}:{doubt_id}"


def _audio_file(cid: str, doubt_id: str) -> str:
    return f"{cid}_{doubt_id}.mp3"


def _candidates(current: str, cpa_text: str | None, readings: Mapping[str, str]) -> list[QueueCandidate]:
    """Distinct readings by normalised text; the current subtitle comes first, then CPA's wording, then sources."""
    pool: list[tuple[str, str]] = [("现稿", current)]
    if cpa_text:
        pool.append(("CPA 裁决", cpa_text))
    pool.extend((src, txt) for src, txt in readings.items() if txt)
    merged: dict[str, QueueCandidate] = {}
    for source, text in pool:
        key = text_overlap.key(text)
        if not key:
            continue
        slot = merged.setdefault(key, {"text": text, "sources": []})
        if source not in slot["sources"]:
            slot["sources"].append(source)
    return list(merged.values())


def _final_text_at(final_cues: Sequence[TimedText], cue: TimedText) -> str:
    """The final subtitle text whose start falls inside this BCUT cue's span (one or more final cues)."""
    texts = [str(f["text"]).replace(chr(10), " ") for f in final_cues
             if float(cue["start_s"]) - 0.5 <= float(f["start_s"]) <= float(cue["end_s"]) + 0.5]
    return " ".join(texts).strip()


_SOURCE_NAME = {"asr:jianying": "剪映", "asr:local_xasr": "本地X-ASR", "asr:mai": "MAI", "asr:moss": "MOSS", "gemini": "Gemini"}


def _collapsed(text: str) -> str:
    """Normalised text with immediately repeated characters collapsed, so 对对 and 对 compare equal (display only)."""
    return re.sub(r"(.)\1+", r"\1", text_overlap.key(text))


def _focus_candidates(burned: str, before: str, readings: Mapping[str, str]) -> list[QueueCandidate]:
    """The two candidates of a doubt 维护者 was asked to hear explicitly: the text now burned in (现稿) and the reading
    that the maintained override replaced (判定前读法).  A source counts for a candidate when its reading matches the
    candidate after collapsing repeated characters.  This only labels the page; the choice stays with 维护者's ear."""
    out: list[QueueCandidate] = []
    seen: set[str] = set()
    for label, text in (("现稿", burned), ("判定前读法", before)):
        key = _collapsed(text)
        if not key or key in seen:
            continue
        seen.add(key)
        families: list[str] = []
        for source, reading in readings.items():
            family = witness_family(source)
            if family and reading and _collapsed(reading) == key and family not in families:
                families.append(family)
        names = [_SOURCE_NAME.get(f, f) for f in families]
        out.append({"text": text, "label": label, "sources": names or ["无独立来源"]})
    return out


def build_items(*, cid: str, doubts: Sequence[FinalDoubt], bcut_cues: Sequence[SrtCue],
                final_cues: Sequence[TimedText], cut_len: float,
                source_offset_s: float = 0.0, include: Iterable[str] = (),
                dev_low_confidence: bool = False, chat: Sequence[Mapping[str, object]] = ()) -> list[QueueItem]:
    """Queue items for one clip.  Pure: no I/O.  final_cues are the stage-3 subtitles in bcut order.
    `include` names doubt ids to queue even when their state is not UNRESOLVED (an explicit request only).
    `dev_low_confidence` (development only, TASK-5): also queue the doubts CPA marked 低把握; the final version does not.
    """
    # final.srt may have more cues than bcut (generation splits long cues), so the final text is matched by time
    position = {c["id"]: i for i, c in enumerate(bcut_cues)}
    answers = answer_context.Context(list(bcut_cues), chat)      # a doubt with no chat of its own shows its context's (`chat`: danmaku/lines.json)
    listed = {str(x) for x in include}
    found: set[str] = set()
    items: list[QueueItem] = []
    for doubt in doubts:
        explicit = str(doubt.get("id")) in listed
        if explicit:
            found.add(str(doubt.get("id")))
        elif not (doubt.get("state") == "UNRESOLVED" and doubt.get("affects_meaning")
                  or dev_low_confidence and doubt.get("confidence") == "低"):
            continue
        cue_id = int(doubt["cue_id"])
        if cue_id not in position:
            raise ListenError(f"{cid}: doubt {doubt.get('id')} points at cue {cue_id}, not in bcut")
        pos = position[cue_id]
        cue = bcut_cues[pos]
        a = max(0.0, float(cue["start_s"]) - AUDIO_PAD_S)
        b = min(cut_len, float(cue["end_s"]) + AUDIO_PAD_S)
        context: list[QueueContext] = [
            {"cue_id": bcut_cues[j]["id"], "start_s": float(bcut_cues[j]["start_s"]),
             "text": _final_text_at(final_cues, bcut_cues[j]), "target": j == pos}
            for j in range(max(0, pos - CONTEXT_CUES), min(len(bcut_cues), pos + CONTEXT_CUES + 1))
        ]
        readings = {str(k): str(v) for k, v in dict(doubt.get("readings") or {}).items()}
        current = str(doubt["current"])
        if explicit:
            applied = str(doubt.get("final_text") or "").strip() if doubt.get("state") in ("ADOPT", "FIT_CONTEXT", "KEEP") else ""
            burned = applied or current
            candidates = _focus_candidates(burned, current, readings)
        else:
            burned = current
            candidates = _candidates(current, doubt.get("final_text"), readings)
        items.append({
            "key": queue_key(cid, str(doubt["id"])), "cid": cid, "doubt_id": str(doubt["id"]), "cue_id": cue_id,
            "start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]), "current": str(doubt["current"]),
            "abs_start_ms": round((source_offset_s + float(cue["start_s"])) * 1000),
            "abs_end_ms": round((source_offset_s + float(cue["end_s"])) * 1000),
            "reason_key": str(doubt.get("reason_key") or ""), "cpa_state": str(doubt.get("state")),
            "cpa_text": doubt.get("final_text"), "readings": readings,
            "burned": burned, "candidates": candidates,
            "context": context, "danmaku": list(doubt.get("danmaku") or answers.chat_lines(pos))[:12],
            "audio_file": _audio_file(cid, str(doubt["id"])), "audio_start_s": round(a, 3),
            "audio_dur_s": round(b - a, 3),
        })
    missing = listed - found
    if missing:
        raise ListenError(f"{cid}: named doubt(s) not in doubts.json: {', '.join(sorted(missing))}")
    return items


def clip_queue(*, cid: str, state_data: QueueState, clip_dir: Path,
               include: Iterable[str] = (), dev_low_confidence: bool = False) -> QueuePlan | None:
    """Queue plan for one clip, or None when the clip has no stage-3 doubts on disk yet."""
    from .lane_rules import primary_asr_srt_path

    subs = clip_dir / "subs"
    bcut_path = primary_asr_srt_path(clip_dir)
    if not (subs / "doubts.json").exists() or not (subs / "final.srt").exists() or not bcut_path.exists():
        return None
    clip = state_data["clip"]
    if not (clip_dir / "cut" / "probe.json").exists():
        return None   # the cut step has not produced its product yet
    cut_len = (int(clip["end_ms"]) - int(clip["start_ms"])) / 1000
    items = build_items(cid=cid, doubts=cast("list[FinalDoubt]", json.loads((subs / "doubts.json").read_text(encoding="utf-8"))),
                        bcut_cues=parse_srt(bcut_path.read_text(encoding="utf-8")),
                        final_cues=parse_srt((subs / "final.srt").read_text(encoding="utf-8")), cut_len=cut_len,
                        source_offset_s=float(clip["start_ms"]) / 1000, include=include,
                        dev_low_confidence=dev_low_confidence, chat=chat_window.rows(clip_dir))
    return {"cid": cid, "remote_dir": clip["remote_dir"], "cut_remote": f"{clip['remote_dir']}/cut/cut.mp4",
            "items": items}


def cut_audio(remote: Remote, plan: QueuePlan, audio_dir: Path) -> None:
    """One remote script cuts every excerpt of the clip to mp3 on OCI3; the small files are then fetched."""
    items = list(plan["items"])
    if not items:
        return
    rd, cut, cid = plan["remote_dir"], plan["cut_remote"], plan["cid"]
    lines = [f"mkdir -p {rd}/listen-queue", "rc=0"]
    lines.extend(
        f"ffmpeg -hide_banner -loglevel error -y -ss {it['audio_start_s']:.3f} "
        f"-t {it['audio_dur_s']:.3f} -i {cut} -vn -ac 1 -ar 22050 -b:a {MP3_BITRATE} "
        f"{rd}/listen-queue/{it['audio_file']} || rc=1"
        for it in items
    )
    lines += ["echo AUDIO_DONE", "exit $rc"]
    res: RemoteResult = remote.run_script(name=f"listen-queue-{cid}", body="\n".join(lines) + "\n", timeout=1800)
    if res.rc != 0 or "AUDIO_DONE" not in res.stdout:
        raise ListenError(f"{cid}: audio cut failed rc={res.rc}: {res.stderr[-200:]}")
    audio_dir.mkdir(parents=True, exist_ok=True)
    for it in items:
        remote.get(f"{rd}/listen-queue/{it['audio_file']}", audio_dir / it["audio_file"])


# ----- page -------------------------------------------------------------------------------
def render_page(
    items: Sequence[QueueItem],
    *,
    generated_at: str,
    tracks: Sequence[TrackSpec] = (),
) -> str:
    """Render the stage-3 word-doubt listening queue via the unified review page template."""
    return render_doubts_page(
        items,
        generated_at=generated_at,
        version=QUEUE_VERSION,
        tracks=tracks,
    )


def write_queue(out_dir: Path, plans: Sequence[QueuePlan], *, remote_for: Callable[[QueuePlan], Remote],
                generated_at: str | None = None) -> QueueSummary:
    """Cut audio for every plan (fresh audio dir), then write index.html.  Returns a summary for the CLI."""
    out_dir = Path(out_dir)
    audio_dir = out_dir / "audio"
    if audio_dir.exists():
        shutil.rmtree(audio_dir)
    audio_dir.mkdir(parents=True, exist_ok=True)
    items: list[QueueItem] = []
    for plan in plans:
        cut_audio(remote_for(plan), plan, audio_dir)
        items.extend(plan["items"])
    page = out_dir / "index.html"
    page.write_text(render_page(items, generated_at=generated_at or utc_now()), encoding="utf-8")
    per_clip: dict[str, int] = {}
    for it in items:
        per_clip[it["cid"]] = per_clip.get(it["cid"], 0) + 1
    return {"page": str(page), "items": len(items), "per_clip": per_clip, "audio_dir": str(audio_dir)}


# ----- export and import -------------------------------------------------------------------
def parse_export(obj: Any) -> list[ExportLabel]:
    """Validate an export and return normalised label rows.  Any malformed row raises ListenError."""
    if not isinstance(obj, dict) or not isinstance(obj.get("labels"), dict):
        raise ListenError("export must carry a labels object")
    if obj.get("cues_version") != QUEUE_VERSION:
        raise ListenError(f"export cues_version must be {QUEUE_VERSION!r}, got {obj.get('cues_version')!r}")
    rows: list[ExportLabel] = []
    for key, row in obj["labels"].items():
        if not isinstance(row, dict):
            raise ListenError(f"{key}: label is not an object")
        cid, doubt_id = str(row.get("cid") or ""), str(row.get("doubt_id") or "")
        if not cid or not doubt_id or key != queue_key(cid, doubt_id):
            raise ListenError(f"label key {key!r} does not match cid/doubt_id")
        try:
            abs_start_ms, abs_end_ms = int(row["abs_start_ms"]), int(row["abs_end_ms"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ListenError(f"{key}: abs_start_ms/abs_end_ms missing or invalid ({exc})") from exc
        if abs_end_ms <= abs_start_ms:
            raise ListenError(f"{key}: abs_end_ms must be after abs_start_ms")
        current = row.get("current")
        if not isinstance(current, str):
            raise ListenError(f"{key}: current text missing")
        text = str(row.get("text") or "").strip()
        if not text:
            raise ListenError(f"{key}: empty label text")
        if row.get("choice") not in CHOICES:
            raise ListenError(f"{key}: choice must be one of {CHOICES}")
        rows.append({"cid": cid, "doubt_id": doubt_id, "abs_start_ms": abs_start_ms, "abs_end_ms": abs_end_ms,
                     "current": current, "text": text, "choice": row["choice"],
                     "note": str(row.get("note") or "").strip()})
    return rows


def import_labels(task_dir: Path, export_path: Path) -> LabelImportResult:
    """Validate every label against the clip's current doubts, then store them in each clip's state.

    All-or-nothing: if any label fails validation, no state file is written.  A clip's label set is replaced
    as a whole by the labels for that clip in this export; clips absent from the export are untouched."""
    task_dir, export_path = Path(task_dir), Path(export_path)
    raw = export_path.read_bytes()
    rows = parse_export(json.loads(raw.decode("utf-8")))
    digest = hashlib.sha256(raw).hexdigest()
    by_cid: dict[str, list[ExportLabel]] = {}
    for row in rows:
        by_cid.setdefault(row["cid"], []).append(row)
    plans: dict[str, tuple[Path, list[ExportLabel]]] = {}
    for cid, group in sorted(by_cid.items()):
        state_path = task_dir / "state" / f"{cid}.json"
        doubts_path = task_dir / "clips" / cid / "subs" / "doubts.json"
        if not state_path.exists():
            raise ListenError(f"{cid}: no state file")
        if not doubts_path.exists():
            raise ListenError(f"{cid}: no doubts.json; stage 3 has not produced doubts for this clip")
        doubts = {str(d["id"]): d for d in json.loads(doubts_path.read_text(encoding="utf-8"))}
        for row in group:
            doubt = doubts.get(row["doubt_id"])
            if doubt is None or doubt.get("current") != row["current"]:
                raise ListenError(f"{cid}:{row['doubt_id']} no longer matches doubts.json "
                                  "(current text changed); rebuild the queue and listen again")
            from .lane_rules import primary_asr_srt_path

            # the label's absolute anchor must still hold in the clip's current subtitles (same rule as the stage gate)
            bcut_path = primary_asr_srt_path(task_dir / "clips" / cid)
            if not bcut_path.exists():
                raise ListenError(f"{cid}: no ASR subtitles on disk to anchor the label")
            clip_start_s = float(ClipState.load(state_path).data["clip"]["start_ms"]) / 1000
            try:
                match_label_anchors([cast("AnchorLabel", row)], parse_srt(bcut_path.read_text(encoding="utf-8")),
                                    source_offset_s=clip_start_s)
            except KeyError as exc:
                raise ListenError(f"{cid}:{row['doubt_id']} anchor (source time + text) no longer holds: {exc}") from exc
        plans[cid] = (state_path, group)
    for state_path, group in plans.values():
        state = ClipState.load(state_path)
        state.data["reviewer_labels"] = {
            "source": REVIEWER_SOURCE, "export_file": str(export_path), "export_sha256": digest,
            "imported_at": utc_now(), "labels": cast("list[MaintainerLabel]", sorted(group, key=lambda r: r["abs_start_ms"])),
        }
        state.save()
    return {"export_sha256": digest, "labels": len(rows), "clips": {cid: len(g) for cid, (_, g) in plans.items()}}
