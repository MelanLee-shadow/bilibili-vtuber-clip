"""Is anyone but the host speaking in this stretch?  The one definition (维护者 2010-06-11, witness semantictalk_426670).

Whether another person speaks is decided by evidence that is in the session, never by how much of the voice does not
look like the host's.  She barks, shouts, sings, whispers and talks in a baby voice, and each of them scores "not the
host" (the witness: a lone 0.68 s 「嗯」 scored host_prob 0.013, MOSS had no cluster there, and the review kept it
because it "cannot establish identity").  A not-host-like voice is no evidence, and a voiceprint score on a sound
shorter than `min_voiceprint_s` is none either.

Evidence that someone else is present (`collect`, each with its time and source file):
  guest_known     the session lists a second participant (named, or the 连线 placeholder) or the day's record names a guest
  video_playing   the screen pass saw a video someone else made playing (step4_other_voices.video_playing)
  voice_cluster   MOSS's own diarization has a cluster whose voice is not the host's (cosine to the host voiceprint at
                  least `cluster_cos_gap` under the closest cluster: below that the clusters are one voice split in
                  two, as the witness's 0.641 and 0.619) and that is sustained (`cluster_min_s`, `cluster_min_segments`)
  owner_label     维护者 labelled this clip's speakers (his labels lock the whole clip, step4_speaker._speaker_clusters)
  broadcast       a line starts within `broadcast_lag_s` after an SC, gift or guard event of the recorded chat
                  (danmaku/lines.json): the room's voice broadcast reads it, and that voice is nobody on the call
A cluster that is another voice but not sustained is weak evidence (`voice_cluster_weak`).

A clip is suspicious when its non-host speech is small in two durations, not in lines or share: the total, and the
longest run of non-host lines with no host line between (`suspicious`; thresholds replayed in
scripts/presence_replay.py on 维护者's three speaker truth sets).  Only then is anything resolved (`assess`):
  strong evidence             someone is there: the labels stand
  no evidence                 nobody else is there: every non-host line is the host's, no model call
  weak evidence only          listen, choosing between a confirmed host sample and a confirmed guest sample; what
                              cannot be told apart is the host's
A non-host line that lines up with a broadcast keeps its label whatever else is found.  A clip that is not suspicious
keeps the labels step 4 gave it.  speaker/presence.json says what was found and which lines were reverted; step 9's
review materials and `host_alone` read it."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict, cast

from . import speaker_v8

if TYPE_CHECKING:
    from .config import SpeakerPeople

HOST = speaker_v8.HOST
PATH = "speaker/presence.json"
OTHERS_PRESENT, HOST_ONLY, AMBIGUOUS_LISTENED = "OTHERS_PRESENT", "HOST_ONLY", "AMBIGUOUS_LISTENED"
GUEST_KNOWN, VIDEO_PLAYING, VOICE_CLUSTER, VOICE_CLUSTER_WEAK, BROADCAST, OWNER_LABEL = (
    "guest_known", "video_playing", "voice_cluster", "voice_cluster_weak", "broadcast", "owner_label")
STRONG = (GUEST_KNOWN, VIDEO_PLAYING, VOICE_CLUSTER, OWNER_LABEL)
MOSS_FILES = ("speaker/moss-centroids.json", "speaker/moss-index.json", "speaker/moss-units.json")
SCREEN_FILE = "speaker/screen-readings.json"
CHAT_FILE = "danmaku/lines.json"
BROADCAST_EVENTS = ("sc", "gift", "guard")


@dataclass(frozen=True)
class Thresholds:
    """The numbers of this definition, in one place.  suspect_*: replayed on 维护者's three speaker truth sets
    (scripts/presence_replay.py): the real collab clips there have at least 36 s of non-host speech and a run of at
    least 10 s, the witness 0.68 s and 0.68 s.  cluster_*: the cosine gap is the repo's own mapping rule of 2009-11-15
    (only a top-second gap of 0.05 or more maps a cluster to a person); the sustained size and the broadcast window are
    starting values with no real clip to measure on yet."""
    suspect_total_s: float = 8.0       # non-host speech in the clip: at most this much ...
    suspect_run_s: float = 4.0         # ... and no run of it longer than this: the clip is suspicious
    run_gap_s: float = 2.0             # non-host lines this close, with no host line between, are one run
    min_voiceprint_s: float = 1.0      # a voiceprint score on a sound shorter than this is no evidence
    cluster_cos_gap: float = 0.05
    cluster_min_s: float = 8.0
    cluster_min_segments: int = 3
    broadcast_lag_s: float = 12.0      # a voice broadcast starts this long after its event at most (and one second before)


THRESHOLDS = Thresholds()


class Line(TypedDict):
    index: int          # 1-based: the cue's number in speaker.srt
    start_s: float
    end_s: float
    text: str
    speaker: str


class Evidence(TypedDict):
    kind: str
    start_s: float | None
    end_s: float | None
    source: str
    detail: str
    line: NotRequired[int]      # a line-level evidence (broadcast): the cue number it covers


class Reverted(TypedDict):
    index: int
    start_s: float
    end_s: float
    text: str
    original_label: str
    why: str


class Sample(TypedDict):
    start_s: float
    end_s: float


class Query(TypedDict):
    line: Line
    host_sample: Sample | None
    guest_sample: Sample | None


Listen = Callable[[Query], Literal["host", "guest"] | None]


class Listening(TypedDict):
    status: str                         # "heard" | "unavailable" | "no_sample"
    asked: list[int]                    # the cue numbers asked about
    answers: dict[str, str]


@dataclass
class Presence:
    verdict: str
    evidence: list[Evidence]
    nonhost_total_s: float
    nonhost_longest_run_s: float
    suspicious: bool
    reverted: list[Reverted]
    note: str
    listening: Listening | None = None


def measure(lines: Sequence[Line], th: Thresholds = THRESHOLDS) -> tuple[float, float]:
    """(seconds of non-host speech, the longest run of non-host lines in seconds): a run is non-host lines no more than
    `run_gap_s` apart with no host line between them, from the first one's start to the last one's end."""
    total = best = 0.0
    run_start: float | None = None
    run_end = 0.0
    for line in sorted(lines, key=lambda c: c["start_s"]):
        if line["speaker"] == HOST:
            run_start = None
            continue
        total += max(0.0, line["end_s"] - line["start_s"])
        if run_start is None or line["start_s"] - run_end > th.run_gap_s:
            run_start, run_end = line["start_s"], line["end_s"]
        else:
            run_end = max(run_end, line["end_s"])
        best = max(best, run_end - run_start)
    return round(total, 3), round(best, 3)


def suspicious(total_s: float, run_s: float, th: Thresholds = THRESHOLDS) -> bool:
    """Little non-host speech in both measures (and some: a clip with none has nothing to doubt)."""
    return 0 < total_s <= th.suspect_total_s and run_s <= th.suspect_run_s


# ----- the evidence --------------------------------------------------------------------------------------------------

def _read(clip_dir: Path, rel: str) -> object | None:
    path = clip_dir / rel
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def session_evidence(session: SpeakerPeople) -> list[Evidence]:
    """A second participant of the session (named, or the 连线 placeholder: step_io.linked_session) or a guest the day's
    record (collab_guests: session.guest_evidence) names."""
    found: list[Evidence] = []
    groups = [g for g in session.get("participants") or [] if g]
    if len(groups) >= 2:
        found.append({"kind": GUEST_KNOWN, "start_s": None, "end_s": None, "source": "clip state: session.participants",
                      "detail": "、".join(str(g[0]) for g in groups)})
    named = session.get("guest_evidence")
    guests = [str(g) for g in (named.get("guests") or [])] if isinstance(named, dict) else []
    if guests and len(groups) < 2:
        found.append({"kind": GUEST_KNOWN, "start_s": None, "end_s": None, "source": "clip state: session.guest_evidence",
                      "detail": "、".join(guests)})
    return found


def screen_evidence(clip_dir: Path) -> list[Evidence]:
    """The screen pass saw a video someone else made playing (the one definition: step4_other_voices.video_playing)."""
    from . import step4_other_voices as ov

    doc = _read(clip_dir, SCREEN_FILE)
    frames = cast("list[ov.FrameReading]", doc.get("frames") or []) if isinstance(doc, dict) else []
    if not ov.video_playing(frames):
        return []
    hits = [float(f["t"]) for f in frames if f["ok"] and f.get("video_playing")]
    return [{"kind": VIDEO_PLAYING, "start_s": min(hits), "end_s": max(hits), "source": SCREEN_FILE,
             "detail": f"{len(frames)} 帧里 {len(hits)} 帧画面在播放别人做的视频"}]


def cluster_evidence(clip_dir: Path, th: Thresholds = THRESHOLDS) -> list[Evidence]:
    """MOSS's clusters (named by the host voiceprint on OCI3: moss-centroids.json) other than the host's: the closest
    cluster to the host voiceprint is the host's; another counts only when its cosine is `cluster_cos_gap` under it
    (otherwise the diarizer split one voice), and as strong evidence only when it is sustained."""
    cents, index, units = (_read(clip_dir, rel) for rel in MOSS_FILES)
    if not isinstance(cents, dict) or len(cents) < 2 or not isinstance(index, list) or not isinstance(units, dict):
        return []
    top = max(float(c["cos"]) for c in cents.values())
    cluster_of = {str(r["id"]): str(r["cluster"]) for r in index}
    spans: dict[str, list[tuple[float, float]]] = {}
    for u in units.get("units") or []:
        spans.setdefault(cluster_of.get(str(u["id"]), ""), []).append((int(u["s"]) / 1000, int(u["e"]) / 1000))
    found: list[Evidence] = []
    for name, c in sorted(cents.items()):
        gap = top - float(c["cos"])
        mine = spans.get(name, [])
        if gap < th.cluster_cos_gap or not mine:
            continue
        seconds = sum(e - s for s, e in mine)
        strong = seconds >= th.cluster_min_s and len(mine) >= th.cluster_min_segments
        found.append({"kind": VOICE_CLUSTER if strong else VOICE_CLUSTER_WEAK, "start_s": min(s for s, _ in mine),
                      "end_s": max(e for _, e in mine), "source": MOSS_FILES[0],
                      "detail": f"MOSS 簇 {name}：与主播声纹余弦 {float(c['cos']):.3f}，比最近的一簇低 {gap:.3f}；"
                                f"{len(mine)} 段共 {seconds:.1f} 秒"})
    return found


def broadcast_evidence(clip_dir: Path, lines: Sequence[Line], th: Thresholds = THRESHOLDS) -> list[Evidence]:
    """The non-host lines that start from one second before to `broadcast_lag_s` after an SC, gift or guard event
    of the recorded chat: the room's voice broadcast reads it, and that voice is nobody on the call."""
    rows = _read(clip_dir, CHAT_FILE)
    events = [r for r in rows if isinstance(r, dict) and r.get("type") in BROADCAST_EVENTS] if isinstance(rows, list) else []
    found: list[Evidence] = []
    for line in lines:
        if line["speaker"] == HOST:
            continue
        for ev in events:
            sent = float(ev["t_s"])
            if sent - 1.0 <= line["start_s"] <= sent + th.broadcast_lag_s:
                found.append({"kind": BROADCAST, "start_s": line["start_s"], "end_s": line["end_s"], "source": CHAT_FILE,
                              "line": line["index"],
                              "detail": f"第 {line['index']} 句开始在 {ev['type']} 事件（{sent:.1f} 秒，{str(ev.get('sender') or '')}）后 "
                                        f"{line['start_s'] - sent:+.1f} 秒：直播间的语音播报"})
                break
    return found


def collect(clip_dir: Path, session: SpeakerPeople, lines: Sequence[Line], th: Thresholds = THRESHOLDS) -> list[Evidence]:
    return [*session_evidence(session), *screen_evidence(clip_dir), *cluster_evidence(clip_dir, th),
            *broadcast_evidence(clip_dir, lines, th)]


# ----- the verdict ---------------------------------------------------------------------------------------------------

def _revert(line: Line, why: str) -> Reverted:
    return {"index": line["index"], "start_s": line["start_s"], "end_s": line["end_s"], "text": line["text"],
            "original_label": line["speaker"], "why": why}


def _samples(lines: Sequence[Line], evidence: Sequence[Evidence], th: Thresholds) -> tuple[Sample | None, Sample | None]:
    """A confirmed host sample: the longest host line (host lines are the labels the voiceprint and the clusters agree
    on, not the mid band: the caller passes only what it confirmed) at least `min_voiceprint_s` long; a guest sample:
    the weak cluster's own stretch, none when there is no such cluster."""
    host = [c for c in lines if c["speaker"] == HOST and c["end_s"] - c["start_s"] >= th.min_voiceprint_s]
    best = max(host, key=lambda c: c["end_s"] - c["start_s"], default=None)
    weak = next((e for e in evidence if e["kind"] == VOICE_CLUSTER_WEAK and e["start_s"] is not None), None)
    return ({"start_s": best["start_s"], "end_s": best["end_s"]} if best else None,
            {"start_s": cast(float, weak["start_s"]), "end_s": cast(float, weak["end_s"])} if weak else None)


def assess(lines: Sequence[Line], evidence: Sequence[Evidence], *, listen: Listen | None = None,
           th: Thresholds = THRESHOLDS) -> Presence:
    """The verdict of one clip on its labelled lines and the evidence collected for them (see the module doc)."""
    total, run = measure(lines, th)
    nonhost = [c for c in lines if c["speaker"] != HOST]
    strong = [e for e in evidence if e["kind"] in STRONG]
    weak = [e for e in evidence if e["kind"] == VOICE_CLUSTER_WEAK]
    aligned = {e["line"] for e in evidence if e["kind"] == BROADCAST and "line" in e}
    sus = suspicious(total, run, th)
    if not nonhost:
        return Presence(HOST_ONLY, list(evidence), total, run, False, [], "没有一句标成主播以外的人")
    if not sus:
        return Presence(OTHERS_PRESENT, list(evidence), total, run, False, [],
                        f"非主播话语 {total:.1f} 秒（最长连续 {run:.1f} 秒）多于零星听错（总共不超过 {th.suspect_total_s:g} 秒且"
                        f"最长连续不超过 {th.suspect_run_s:g} 秒才起疑）：标签照旧")
    if strong:
        return Presence(OTHERS_PRESENT, list(evidence), total, run, True, [],
                        "非主播话语很少，但场内有他人的证据：" + "、".join(sorted({e["kind"] for e in strong})))
    pending = [c for c in nonhost if c["index"] not in aligned]
    if not pending:
        return Presence(OTHERS_PRESENT, list(evidence), total, run, True, [],
                        "非主播话语很少，每一句都对得上直播间的语音播报")
    why = f"非主播话语只有 {total:.1f} 秒（最长连续 {run:.1f} 秒），场内没有他人在的证据"
    if not weak:
        return Presence(HOST_ONLY, list(evidence), total, run, True, [_revert(c, why) for c in pending],
                        "场内没有他人：这些句是主播的，机械改回，没问模型")
    host_sample, guest_sample = _samples(lines, evidence, th)
    heard: dict[str, str] = {}
    keep: list[Line] = []
    if listen is None or host_sample is None or guest_sample is None:
        status = "unavailable" if listen is None else "no_sample"
    else:
        status = "heard"
        for c in pending:
            answer = listen({"line": c, "host_sample": host_sample, "guest_sample": guest_sample})
            heard[str(c["index"])] = answer or "undecided"
            if answer == "guest":
                keep.append(c)
    done = [c for c in pending if c not in keep]
    return Presence(AMBIGUOUS_LISTENED, list(evidence), total, run, True,
                    [_revert(c, why + "；" + ("听音判为主播" if status == "heard" and heard[str(c["index"])] == "host"
                                              else "听音分不出和主播是两个人，按主播")) for c in done],
                    "场内有另一个声音但太少、站不住，" + {"heard": "已听音", "unavailable": "没有可用的听音通道", "no_sample": "缺主播或嘉宾样本"}[status] + "：分不出的按主播",
                    {"status": status, "asked": [c["index"] for c in pending] if status == "heard" else [], "answers": heard})


def settle(clip_dir: Path, session: SpeakerPeople, lines: Sequence[Line], *, listen: Listen | None = None,
           extra: Sequence[Evidence] = (), th: Thresholds = THRESHOLDS) -> Presence:
    """Collect the evidence (and what the caller's route already shows: `extra`), assess, write speaker/presence.json."""
    verdict = assess(lines, [*extra, *collect(clip_dir, session, lines, th)], listen=listen, th=th)
    write(clip_dir, verdict)
    return verdict


def write(clip_dir: Path, p: Presence) -> None:
    doc = {"verdict": p.verdict, "evidence": p.evidence, "nonhost_total_s": p.nonhost_total_s,
           "nonhost_longest_run_s": p.nonhost_longest_run_s, "suspicious": p.suspicious, "reverted": p.reverted,
           "note": p.note, **({"listening": p.listening} if p.listening else {})}
    out = clip_dir / PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def host_alone(clip_dir: Path, host_label: str = HOST) -> bool:
    """Nobody but the host is there: every line of speaker.srt is hers, and either step 4's verdict says so (HOST_ONLY:
    the evidence found no one, or what it found was too little to stand on) or the voiceprint found no voice at all
    that does not sound like her (subs/voices.json, step 3).  The consumers that need "is anyone else here" (the
    sound-event attribution) read this, never a share of not-host-like voice."""
    spk, voices = clip_dir / "speaker/speaker.srt", _read(clip_dir, "subs/voices.json")
    doc = _read(clip_dir, PATH)
    if not spk.is_file() or not ((isinstance(doc, dict) and doc.get("verdict") == HOST_ONLY)
                                 or (isinstance(voices, dict) and voices.get("others") is False)):
        return False
    from .subtitle_track import parse_blocks

    return all(c.get("speaker") == host_label for c in parse_blocks(spk.read_text(encoding="utf-8")))


def refuse_guest_line(clip_dir: Path, start_s: float, end_s: float) -> str:
    """Why a stage after step 4 (step 9's review) may not turn the host line at start_s..end_s into a guest line; "" when it may.

    Refused only where this clip's own presence.json says HOST_ONLY (presence found no one else; a clip without the file,
    an imported one, is not judged here) and none of what it found counts for a guest line: the evidence kinds in STRONG
    stand for the whole clip, a broadcast only for the line it lined up with.  The verdict is read from the file, not
    from speaker.srt, so an earlier adopted change cannot lift the refusal for a later one."""
    doc = _read(clip_dir, PATH)
    if not isinstance(doc, dict) or doc.get("verdict") != HOST_ONLY:
        return ""
    if any(e.get("kind") in STRONG or (e.get("kind") == BROADCAST and e.get("start_s") is not None
                                       and e["start_s"] < end_s and start_s < e["end_s"]) for e in doc.get("evidence") or []):
        return ""
    return (f"speaker/presence.json 判这片只有主播（verdict {HOST_ONLY}：{doc.get('note')}；非主播话语 {doc.get('nonhost_total_s')} 秒、"
            f"最长连续 {doc.get('nonhost_longest_run_s')} 秒），没有他人在场的证据（当天嘉宾、在播的别人的视频、声纹确实不同的另一人、"
            "直播间语音播报、频道主标注）；这句保持第 4 步定的主播")


def unlinked_unconfirmed_guest(clip_dir: Path, start_s: float, end_s: float) -> bool:
    """In a session that registered only the host, whether a non-host label at start_s..end_s rests only on acoustic
    clustering (no guest_known, video_playing, owner_label, or overlapping broadcast in presence.json)."""
    doc = _read(clip_dir, PATH)
    if not isinstance(doc, dict):
        return False
    for e in doc.get("evidence") or []:
        kind = e.get("kind")
        if kind in (GUEST_KNOWN, VIDEO_PLAYING, OWNER_LABEL):
            return False
        if (kind == BROADCAST and e.get("start_s") is not None and e.get("end_s") is not None
                and e["start_s"] < end_s and start_s < e["end_s"]):
            return False
    return True


def solo_review_header(names: str, host: str, channel_host: str, guest: str, kinds: tuple[str, ...]) -> tuple[str, str]:
    """(session_line, speaker_item) for an unlinked solo clip whose step-4 track still carries non-host cues."""
    joined = "」或「".join(kinds)
    session_line = (f"本场只登记了主播一人（{names}），但第 4 步标出了 [{guest}] 句子并按该标签分色烧录。"
                    f"最终字幕每句前写着说话人：[{host}] 是{channel_host}本人，[{guest}] 是非主播样式。"
                    "请结合全片异常面与上下文核对这些非主播句是否实为主播本人（如唱歌、变声、戏腔），误标时写进 fixes.speakers。")
    speaker_item = (f"2. 说话人：单人场次出现 [{guest}] 时，若没有在播视频或直播间播报且上下文确认是主播本人，"
                    f"写进 fixes.speakers 改回 {host}（evidence 写「{joined}」，quote 摘出本句原文）；有在播视频等外部发声源时仍须本句明确内容证据才改。")
    return session_line, speaker_item


def solo_speaker_refusal(clip_dir: Path, linked: bool, current: str | None, target: str, start_s: float, end_s: float) -> tuple[str, bool]:
    """(refusal_reason, needs_content_evidence) for changing `current` -> `target` on one cue."""
    if target != HOST and current == HOST:
        if why := refuse_guest_line(clip_dir, start_s, end_s):
            return why, True
        if not linked and unlinked_unconfirmed_guest(clip_dir, start_s, end_s):
            return f"单人场无在播视频或嘉宾证据，不把主播句改为{target}", True
    skip_content = (not linked and target == HOST and current != HOST
                    and unlinked_unconfirmed_guest(clip_dir, start_s, end_s))
    return "", not skip_content
