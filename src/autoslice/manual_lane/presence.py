"""Speaker presence, five-regime subsegment settlement, call-in nickname guard, and Step 9 refusal policy."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict, cast

from src.autoslice.manual_lane import speaker_v8
from src.autoslice.manual_lane.presence_regime import (
    RESERVED_ROLE_WORDS as RESERVED_ROLE_WORDS,
    VALID_REGIMES as VALID_REGIMES,
    Regime as Regime,
    ensure,
    oracle_evaluate as oracle_evaluate,
    require,
    sanitize_callin_nick as sanitize_callin_nick,
    settle_piece_regime as settle_piece_regime,
)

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

_SELF_INTRO_RE = re.compile(r"(?:我是|我叫|叫我)([\u4e00-\u9fffA-Za-z0-9_]{2,10})")
_SELF_INTRO_CONT_RE = re.compile(r"^(?:听得到|能听到|听得见|在吗|你好|哈喽|hello|hi|喂喂|(?:呀|啊|哦|喔|嘛|呢|啦|吧)$)")
_HOST_CALL_RE = re.compile(r"(?:接通|欢迎|连麦|有请|你好|喂)[\s，,：:]*([\u4e00-\u9fffA-Za-z0-9_]{2,10})(?:的连麦|上麦|你好|呀|吗|？|\?|！|!|，|,|。|$)")
_HOST_CALL_CONT_RE = re.compile(r"^(?:(?:的连麦|连麦|上麦|你好|哈喽|hello|hi|听得到|能听到|听得见|在吗)|[呀啊吗哦喔呢吧啦])+$")
_HOST_QUESTION_RE = re.compile(r"[？?]|吗[？?！!。]?$|听得到|你好|喂喂|欢迎|请问|叫什么")


@dataclass(frozen=True)
class Thresholds:
    suspect_total_s: float = 8.0
    suspect_run_s: float = 4.0
    run_gap_s: float = 2.0
    min_voiceprint_s: float = 1.0
    cluster_cos_gap: float = 0.05
    cluster_min_s: float = 8.0
    cluster_min_segments: int = 3
    broadcast_lag_s: float = 12.0


THRESHOLDS = Thresholds()


class Line(TypedDict):
    index: int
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
    line: NotRequired[int]


class Reverted(TypedDict):
    index: int
    start_s: float
    end_s: float
    text: str
    original_label: str
    why: str


class PiecePresence(TypedDict):
    index: int
    start_s: float
    end_s: float
    regime: Regime
    verdict: str
    nonhost_total_s: float
    nonhost_longest_run_s: float
    suspicious: bool
    reverted: list[Reverted]


class Sample(TypedDict):
    start_s: float
    end_s: float


class Query(TypedDict):
    line: Line
    host_sample: Sample | None
    guest_sample: Sample | None


Listen = Callable[[Query], Literal["host", "guest"] | None]


class Listening(TypedDict):
    status: str
    asked: list[int]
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
    regime: Regime = "HOST_ONLY"
    segments: list[PiecePresence] = field(default_factory=list)


def measure(lines: Sequence[Line], th: Thresholds = THRESHOLDS) -> tuple[float, float]:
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
    return 0 < total_s <= th.suspect_total_s and run_s <= th.suspect_run_s


def _read(clip_dir: Path, rel: str) -> object | None:
    path = clip_dir / rel
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def session_evidence(session: SpeakerPeople) -> list[Evidence]:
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
    if not found:
        ge_multi = isinstance(named, dict) and bool(named.get("is_multi_state") or named.get("collab_multi_state"))
        if bool(session.get("collab_multi_state")) or ge_multi:
            regime_label = (
                str(named.get("interaction_regime") or named.get("collab_regime") or "")
                if isinstance(named, dict)
                else ""
            )
            found.append({
                "kind": GUEST_KNOWN,
                "start_s": None,
                "end_s": None,
                "source": "clip state: session.collab_multi_state",
                "detail": f"开放集多人联动（{regime_label or 'COLLEAGUE_COLLAB_OPEN'}）",
            })
    return found


def screen_evidence(clip_dir: Path) -> list[Evidence]:
    from . import step4_other_voices as ov

    doc = _read(clip_dir, SCREEN_FILE)
    frames = cast("list[ov.FrameReading]", doc.get("frames") or []) if isinstance(doc, dict) else []
    if not ov.video_playing(frames):
        return []
    hits = [float(f["t"]) for f in frames if f["ok"] and f.get("video_playing")]
    return [{"kind": VIDEO_PLAYING, "start_s": min(hits), "end_s": max(hits), "source": SCREEN_FILE,
             "detail": f"{len(frames)} 帧里 {len(hits)} 帧画面在播放别人做的视频"}]


def _load_moss_clusters(clip_dir: Path) -> tuple[float, dict[str, tuple[float, list[tuple[float, float]]]]] | None:
    cents, index, units = (_read(clip_dir, rel) for rel in MOSS_FILES)
    if not isinstance(cents, dict) or len(cents) < 2 or not isinstance(index, list) or not isinstance(units, dict):
        return None
    top = max(float(c["cos"]) for c in cents.values())
    cluster_of = {str(r["id"]): str(r["cluster"]) for r in index}
    spans: dict[str, list[tuple[float, float]]] = {}
    for u in units.get("units") or []:
        spans.setdefault(cluster_of.get(str(u["id"]), ""), []).append((int(u["s"]) / 1000.0, int(u["e"]) / 1000.0))
    return top, {name: (float(c["cos"]), spans.get(name, [])) for name, c in sorted(cents.items())}


def cluster_evidence(clip_dir: Path, th: Thresholds = THRESHOLDS) -> list[Evidence]:
    loaded = _load_moss_clusters(clip_dir)
    if loaded is None:
        return []
    top, by_name = loaded
    found: list[Evidence] = []
    for name, (cos_val, mine) in by_name.items():
        gap = top - cos_val
        if gap < th.cluster_cos_gap or not mine:
            continue
        seconds = sum(max(0.0, e - s) for s, e in mine)
        strong = seconds >= th.cluster_min_s
        found.append({"kind": VOICE_CLUSTER if strong else VOICE_CLUSTER_WEAK, "start_s": min(s for s, _ in mine),
                      "end_s": max(e for _, e in mine), "source": MOSS_FILES[0],
                      "detail": f"MOSS 簇 {name}：与主播声纹余弦 {cos_val:.3f}，比最近的一簇低 {gap:.3f}；"
                                f"{len(mine)} 段共 {seconds:.1f} 秒"})
    return found


def broadcast_evidence(clip_dir: Path, lines: Sequence[Line], th: Thresholds = THRESHOLDS) -> list[Evidence]:
    rows = _read(clip_dir, CHAT_FILE)
    events = [
        (r, str(r.get("type") or r.get("kind") or ""))
        for r in rows
        if isinstance(r, dict) and (r.get("type") or r.get("kind")) in BROADCAST_EVENTS
    ] if isinstance(rows, list) else []
    found: list[Evidence] = []
    for line in lines:
        if line["speaker"] == HOST:
            continue
        for ev, ev_type in events:
            sent = float(ev["t_s"])
            if sent - 1.0 <= line["start_s"] <= sent + th.broadcast_lag_s:
                found.append({"kind": BROADCAST, "start_s": line["start_s"], "end_s": line["end_s"], "source": CHAT_FILE,
                              "line": line["index"],
                              "detail": f"第 {line['index']} 句开始在 {ev_type} 事件（{sent:.1f} 秒，{str(ev.get('sender') or '')}）后 "
                                        f"{line['start_s'] - sent:+.1f} 秒：直播间的语音播报"})
                break
    return found


def collect(clip_dir: Path, session: SpeakerPeople, lines: Sequence[Line], th: Thresholds = THRESHOLDS) -> list[Evidence]:
    return [*session_evidence(session), *screen_evidence(clip_dir), *cluster_evidence(clip_dir, th),
            *broadcast_evidence(clip_dir, lines, th)]


def sanitize_callin_pill(
    raw_nick: str | None,
    host_names: Collection[str] = (),
    peer_names: Collection[str] = (),
) -> str:
    """Sanitize and shorten a LIVE_CALLIN viewer nickname; re-checks host/peer/reserved bans after shortening."""
    from .subtitle_visual_ass import short_pill_name

    exp_host = {str(x).strip() for x in host_names if str(x).strip()}
    exp_host |= {short_pill_name(x) for x in list(exp_host)}
    exp_peer = {str(x).strip() for x in peer_names if str(x).strip()}
    exp_peer |= {short_pill_name(x) for x in list(exp_peer)}
    first = sanitize_callin_nick(raw_nick, exp_host, exp_peer)
    if first == "连线":
        return "连线"
    return sanitize_callin_nick(short_pill_name(first), exp_host, exp_peer)


def _chat_corroboration_index(
    clip_dir: Path, a_s: float, b_s: float, host_names: Collection[str], peer_names: Collection[str],
) -> list[tuple[str, str]]:
    from .subtitle_visual_ass import short_pill_name

    chat_rows = _read(clip_dir, CHAT_FILE)
    chat_senders: set[str] = set()
    if isinstance(chat_rows, list):
        for r in chat_rows:
            if isinstance(r, Mapping) and a_s - 5.0 <= float(r.get("t_s") or -1e9) <= b_s + 10.0:
                if s := str(r.get("sender") or "").strip():
                    chat_senders.add(s)
    sender_keys: list[tuple[str, str]] = []
    for s in sorted(chat_senders):
        pill_s = sanitize_callin_pill(s, host_names, peer_names)
        if pill_s == "连线" or len(pill_s) < 2:
            continue
        s_low = s.lower()
        if len(s_low) >= 2:
            sender_keys.append((s_low, pill_s))
        sp_s = short_pill_name(s).lower()
        if len(sp_s) >= 2 and sp_s != s_low:
            sender_keys.append((sp_s, pill_s))
    sender_keys.sort(key=lambda kv: -len(kv[0]))
    return sender_keys


def verify_callin_nickname(
    clip_dir: Path, span_s: tuple[float, float], burned_cues: Sequence[Mapping[str, Any]],
    host_names: Collection[str], peer_names: Collection[str], th: Thresholds = THRESHOLDS,
) -> str | None:
    """Zero-LLM unique viewer nickname verifier inside a LIVE_CALLIN piece; None falls back to '连线'."""
    a_s, b_s = float(span_s[0]), float(span_s[1])
    loaded = _load_moss_clusters(clip_dir)
    if loaded is not None:
        top, by_name = loaded
        if sum(1 for cv, sp in by_name.values() if (top - cv) >= th.cluster_cos_gap and any(max(s, a_s) < min(e, b_s) for s, e in sp)) >= 2:
            return None
    piece_cues = [c for c in burned_cues if float(c["end_s"]) > a_s and float(c["start_s"]) < b_s]
    guest_prefix, host_prefix = f"[{speaker_v8.GUEST_LABEL}]", f"[{HOST}]"
    sender_keys = _chat_corroboration_index(clip_dir, a_s, b_s, host_names, peer_names)

    def _match_corroborated(raw_cand: str, *, cont_re: re.Pattern[str]) -> str | None:
        rl = raw_cand.strip().lower()
        if len(rl) < 2:
            return None
        for key, pill_s in sender_keys:
            if rl == key:
                return pill_s
            if rl.startswith(key) and cont_re.match(rl[len(key):]):
                return pill_s
        return None

    found: set[str] = set()
    for i, c in enumerate(piece_cues):
        raw_t = str(c.get("text") or "")
        if raw_t.startswith(guest_prefix):
            matches, cont_re = _SELF_INTRO_RE.finditer(raw_t.removeprefix(guest_prefix).strip()), _SELF_INTRO_CONT_RE
        elif raw_t.startswith(host_prefix) and any(str(piece_cues[j].get("text") or "").startswith(guest_prefix) for j in range(i + 1, min(len(piece_cues), i + 3))):
            matches, cont_re = _HOST_CALL_RE.finditer(raw_t.removeprefix(host_prefix).strip()), _HOST_CALL_CONT_RE
        else:
            continue
        for m in matches:
            if (matched := _match_corroborated(m.group(1), cont_re=cont_re)) is not None:
                found.add(matched)
    return next(iter(found)) if len(found) == 1 else None


def clip_pieces_s(clip_dir: Path, lines: Sequence[Line]) -> list[tuple[float, float]]:
    from . import compilation

    manifest = compilation.load_manifest(clip_dir)
    if manifest and manifest.get("pieces"):
        return [(float(p["compiled_start_ms"]) / 1000.0, float(p["compiled_end_ms"]) / 1000.0) for p in manifest["pieces"]]
    return [(0.0, max((float(line["end_s"]) for line in lines), default=0.0))]


def _owner_piece_idx(start_s: float, end_s: float, pieces: Sequence[tuple[float, float]]) -> int:
    if len(pieces) <= 1:
        return 0
    best_idx, best_ov = 0, -1.0
    for idx, (a, b) in enumerate(pieces):
        ov = min(end_s, b) - max(start_s, a)
        if ov > best_ov:
            best_ov, best_idx = ov, idx
    if best_ov > 0.0:
        return best_idx
    mid = (start_s + end_s) / 2.0
    return min(range(len(pieces)), key=lambda i: abs(mid - (pieces[i][0] + pieces[i][1]) / 2.0))


def dialogic_anchor_lines(lines_r: Sequence[Line]) -> set[int]:
    anchors: set[int] = set()
    ordered = sorted(lines_r, key=lambda c: (c["start_s"], c["index"]))
    for i, line in enumerate(ordered):
        if line["speaker"] == HOST:
            continue
        cleaned = str(line.get("text") or "").replace("我们", "").replace("咱们", "")
        if not any(tok in cleaned for tok in speaker_v8.FIRST_PERSON if tok not in ("我们", "咱们")):
            continue
        if any(ordered[j]["speaker"] == HOST and _HOST_QUESTION_RE.search(str(ordered[j].get("text") or ""))
               for j in range(max(0, i - 2), min(len(ordered), i + 3)) if j != i):
            anchors.add(line["index"])
    return anchors


def _revert(line: Line, why: str) -> Reverted:
    return {"index": line["index"], "start_s": line["start_s"], "end_s": line["end_s"], "text": line["text"],
            "original_label": line["speaker"], "why": why}


def _samples(lines: Sequence[Line], evidence: Sequence[Evidence], th: Thresholds) -> tuple[Sample | None, Sample | None]:
    host = [c for c in lines if c["speaker"] == HOST and c["end_s"] - c["start_s"] >= th.min_voiceprint_s]
    best = max(host, key=lambda c: c["end_s"] - c["start_s"], default=None)
    weak = next((e for e in evidence if e["kind"] == VOICE_CLUSTER_WEAK and e["start_s"] is not None), None)
    return ({"start_s": best["start_s"], "end_s": best["end_s"]} if best else None,
            {"start_s": cast(float, weak["start_s"]), "end_s": cast(float, weak["end_s"])} if weak else None)


def assess(lines: Sequence[Line], evidence: Sequence[Evidence], *, listen: Listen | None = None,
           th: Thresholds = THRESHOLDS) -> Presence:
    total, run = measure(lines, th)
    nonhost = [c for c in lines if c["speaker"] != HOST]
    strong = [e for e in evidence if e["kind"] in STRONG]
    weak = [e for e in evidence if e["kind"] == VOICE_CLUSTER_WEAK]
    aligned = {e["line"] for e in evidence if e["kind"] == BROADCAST and "line" in e}
    sus = suspicious(total, run, th)
    if not nonhost:
        return Presence(HOST_ONLY, list(evidence), total, run, False, [], "没有一句标成主播以外的人", regime="HOST_ONLY")
    if not sus:
        reg: Regime = ("LINKED_COLLAB" if any(e["kind"] == GUEST_KNOWN for e in strong)
                       else "PLAYED_MEDIA" if any(e["kind"] == VIDEO_PLAYING for e in strong) else "LIVE_CALLIN")
        return Presence(OTHERS_PRESENT, list(evidence), total, run, False, [],
                        f"非主播话语 {total:.1f} 秒（最长连续 {run:.1f} 秒）多于零星听错（总共不超过 {th.suspect_total_s:g} 秒且"
                        f"最长连续不超过 {th.suspect_run_s:g} 秒才起疑）：标签照旧", regime=reg)
    if strong:
        reg = ("LINKED_COLLAB" if any(e["kind"] == GUEST_KNOWN for e in strong)
               else "PLAYED_MEDIA" if any(e["kind"] == VIDEO_PLAYING for e in strong) else "LIVE_CALLIN")
        return Presence(OTHERS_PRESENT, list(evidence), total, run, True, [],
                        "非主播话语很少，但场内有他人的证据：" + "、".join(sorted({e["kind"] for e in strong})), regime=reg)
    pending = [c for c in nonhost if c["index"] not in aligned]
    if not pending:
        return Presence(OTHERS_PRESENT, list(evidence), total, run, True, [],
                        "非主播话语很少，每一句都对得上直播间的语音播报", regime="BROADCAST_ONLY")
    why = f"非主播话语只有 {total:.1f} 秒（最长连续 {run:.1f} 秒），场内没有他人在的证据"
    if not weak:
        return Presence(HOST_ONLY, list(evidence), total, run, True, [_revert(c, why) for c in pending],
                        "场内没有他人：这些句是主播的，机械改回，没问模型", regime="HOST_ONLY")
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
                    {"status": status, "asked": [c["index"] for c in pending] if status == "heard" else [], "answers": heard},
                    regime="LIVE_CALLIN" if keep else "HOST_ONLY")


def _piece_moss_obs(
    loaded_moss: tuple[float, dict[str, tuple[float, list[tuple[float, float]]]]] | None,
    span: tuple[float, float], th: Thresholds,
) -> tuple[Literal["none", "same_voice_split", "distinct_cluster"], int, int, tuple[float, float] | None]:
    if loaded_moss is None:
        return "none", 0, 0, None
    a_s, b_s = span
    top, by_name = loaded_moss
    best_dist_ms = best_dist_gap = 0
    best_dist_span: tuple[float, float] | None = None
    best_close_gap = -1
    for _name, (cos_v, spans) in by_name.items():
        ov_spans = [(max(s, a_s), min(e, b_s)) for s, e in spans if max(s, a_s) < min(e, b_s)]
        if not ov_spans:
            continue
        gap = top - cos_v
        gap_bp = int(round(gap * 10000.0))
        dur_ms = int(round(sum(e - s for s, e in ov_spans) * 1000.0))
        if gap >= th.cluster_cos_gap:
            if dur_ms > best_dist_ms or (dur_ms == best_dist_ms and gap_bp > best_dist_gap):
                best_dist_ms, best_dist_gap = dur_ms, gap_bp
                best_dist_span = (min(s for s, _ in ov_spans), max(e for _, e in ov_spans))
        elif gap > 1e-6:
            best_close_gap = max(best_close_gap, gap_bp)
    if best_dist_ms > 0:
        return "distinct_cluster", best_dist_gap, best_dist_ms, best_dist_span
    if best_close_gap >= 0:
        return "same_voice_split", best_close_gap, 0, None
    return "none", 0, 0, None


def settle(
    clip_dir: Path, session: SpeakerPeople, lines: Sequence[Line], *,
    listen: Listen | None = None, extra: Sequence[Evidence] = (),
    pieces: Sequence[tuple[float, float]] | None = None, media_cues: Collection[int] = (),
    dialogic_anchors: Collection[int] | None = None, th: Thresholds = THRESHOLDS,
) -> Presence:
    """Settle speaker presence per compilation piece and persist `speaker/presence.json` (with `regime` & `segments`)."""
    all_ev = [*extra, *collect(clip_dir, session, lines, th)]
    piece_spans = list(pieces) if pieces is not None else clip_pieces_s(clip_dir, lines)
    is_collab = bool(session_evidence(session))
    owner_evs = [e for e in all_ev if e["kind"] == OWNER_LABEL]
    media_set = {int(c) for c in media_cues}
    aligned_all = {int(e["line"]) for e in all_ev if e["kind"] == BROADCAST and "line" in e}
    video_evs = [e for e in all_ev if e["kind"] == VIDEO_PLAYING]
    loaded_moss = _load_moss_clusters(clip_dir)

    by_piece: list[list[Line]] = [[] for _ in piece_spans]
    for ln in lines:
        by_piece[_owner_piece_idx(float(ln["start_s"]), float(ln["end_s"]), piece_spans)].append(ln)

    segments: list[PiecePresence] = []
    all_reverted: list[Reverted] = []
    asked_all: list[int] = []
    answers_all: dict[str, str] = {}
    listen_status: str | None = None

    for idx, ((a_s, b_s), p_lines) in enumerate(zip(piece_spans, by_piece, strict=True)):
        p_tot, p_run = measure(p_lines, th)
        p_sus = suspicious(p_tot, p_run, th)
        p_nonhost = [c for c in p_lines if c["speaker"] != HOST]
        p_aligned = {c["index"] for c in p_nonhost if c["index"] in aligned_all}
        p_pending = [c for c in p_nonhost if c["index"] not in p_aligned]
        p_has_video = any(e["start_s"] is None or (float(e["start_s"]) < b_s and a_s < float(e["end_s"] or e["start_s"] + 1e-3)) for e in video_evs)
        p_is_media = bool(p_nonhost) and (p_has_video or any(c["index"] in media_set for c in p_nonhost))
        p_all_bcast = bool(p_nonhost) and not p_pending
        p_owner_ext = any(
            (e["start_s"] is not None and float(e["start_s"]) < b_s and a_s < float(e["end_s"] or e["start_s"] + 1e-3))
            or (
                e["start_s"] is None
                and (len(piece_spans) == 1 or (bool(p_nonhost) and not p_is_media and not p_all_bcast and not p_sus))
            )
            for e in owner_evs
        )
        moss_kind, gap_bp, dur_ms, weak_span = _piece_moss_obs(loaded_moss, (a_s, b_s), th)

        anchors = set(dialogic_anchors) if dialogic_anchors is not None else dialogic_anchor_lines(p_lines)
        weak_confirmed = False
        p_reverted: list[Reverted] = []
        is_weak_moss = moss_kind == "distinct_cluster" and dur_ms < int(round(th.cluster_min_s * 1000)) and p_sus
        if not is_collab and not p_owner_ext and p_nonhost and not p_is_media and not p_all_bcast and is_weak_moss:
            if any(c["index"] in anchors for c in p_pending):
                weak_confirmed = True
            else:
                host_lines = [c for c in p_lines if c["speaker"] == HOST and c["end_s"] - c["start_s"] >= th.min_voiceprint_s]
                best_h = max(host_lines, key=lambda c: c["end_s"] - c["start_s"], default=None)
                h_sample = {"start_s": best_h["start_s"], "end_s": best_h["end_s"]} if best_h else None
                g_sample = {"start_s": weak_span[0], "end_s": weak_span[1]} if weak_span else None
                kept_p: list[Line] = []
                if listen is None or h_sample is None or g_sample is None:
                    listen_status = listen_status or ("unavailable" if listen is None else "no_sample")
                else:
                    listen_status = "heard"
                    for c in p_pending:
                        ans = listen({"line": c, "host_sample": h_sample, "guest_sample": g_sample})
                        asked_all.append(c["index"])
                        answers_all[str(c["index"])] = ans or "undecided"
                        if ans == "guest":
                            kept_p.append(c)
                if kept_p:
                    weak_confirmed = True
                why_w = f"非主播话语只有 {p_tot:.1f} 秒（最长连续 {p_run:.1f} 秒），场内没有他人在的证据"
                p_reverted = [_revert(c, why_w + "；听音分不出和主播是两个人，按主播") for c in p_pending if c not in kept_p]

        reg = settle_piece_regime(
            is_colleague_collab=is_collab, has_nonhost_cue=bool(p_nonhost), owner_external=p_owner_ext,
            has_peer_known_or_voice=False, is_played_media=p_is_media, all_aligned_broadcast=p_all_bcast,
            total_s=p_tot, run_s=p_run, moss_kind=moss_kind, moss_cos_gap_bp=gap_bp,
            moss_cluster_dur_ms=dur_ms, weak_confirmed=weak_confirmed,
        )
        if reg == "HOST_ONLY":
            if not p_reverted and p_pending:
                why_h = f"非主播话语只有 {p_tot:.1f} 秒（最长连续 {p_run:.1f} 秒），场内没有他人在的证据"
                p_reverted = [_revert(c, why_h) for c in p_pending]
            p_verdict = AMBIGUOUS_LISTENED if (is_weak_moss and listen_status == "heard") else HOST_ONLY
        else:
            p_verdict = OTHERS_PRESENT
        all_reverted.extend(p_reverted)
        segments.append({
            "index": idx, "start_s": round(a_s, 3), "end_s": round(b_s, 3), "regime": reg, "verdict": p_verdict,
            "nonhost_total_s": p_tot, "nonhost_longest_run_s": p_run, "suspicious": p_sus, "reverted": p_reverted,
        })

    tot_all, run_all = measure(lines, th)
    sus_all = suspicious(tot_all, run_all, th)
    reg_set = {s["regime"] for s in segments}
    top_regime: Regime = (
        "LINKED_COLLAB" if "LINKED_COLLAB" in reg_set else "LIVE_CALLIN" if "LIVE_CALLIN" in reg_set
        else "PLAYED_MEDIA" if "PLAYED_MEDIA" in reg_set else "BROADCAST_ONLY" if "BROADCAST_ONLY" in reg_set else "HOST_ONLY"
    )
    if top_regime != "HOST_ONLY":
        top_verdict, note = OTHERS_PRESENT, f"子段体制：{'/'.join(s['regime'] for s in segments)}"
    elif any(s["verdict"] == AMBIGUOUS_LISTENED for s in segments):
        top_verdict, note = AMBIGUOUS_LISTENED, "场内有另一个声音但太少、站不住，已听音：分不出的按主播"
    else:
        top_verdict, note = HOST_ONLY, "场内没有他人：这些句是主播的，机械改回，没问模型" if all_reverted else "没有一句标成主播以外的人"
    listening = {"status": listen_status, "asked": asked_all, "answers": answers_all} if listen_status is not None else None
    verdict = Presence(top_verdict, all_ev, tot_all, run_all, sus_all, all_reverted, note, listening, regime=top_regime, segments=segments)
    write(clip_dir, verdict)
    return verdict


def write(clip_dir: Path, p: Presence) -> None:
    doc: dict[str, Any] = {
        "verdict": p.verdict, "regime": p.regime, "evidence": p.evidence,
        "nonhost_total_s": p.nonhost_total_s, "nonhost_longest_run_s": p.nonhost_longest_run_s,
        "suspicious": p.suspicious, "reverted": p.reverted, "note": p.note,
        **({"listening": p.listening} if p.listening else {}),
        **({"segments": p.segments} if p.segments else {}),
    }
    out = clip_dir / PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def regime_at(clip_dir: Path, start_s: float, end_s: float) -> Regime | None:
    doc = _read(clip_dir, PATH)
    if not isinstance(doc, dict):
        return None
    segs = doc.get("segments")
    if isinstance(segs, list) and segs:
        spans = [(float(s.get("start_s", 0.0)), float(s.get("end_s", 0.0))) for s in segs]
        reg = segs[_owner_piece_idx(start_s, end_s, spans)].get("regime")
        if reg in VALID_REGIMES:
            return cast(Regime, reg)
    if doc.get("regime") in VALID_REGIMES and (doc.get("verdict") != HOST_ONLY and not (doc.get("regime") == "HOST_ONLY" and doc.get("verdict") == OTHERS_PRESENT)):
        return cast(Regime, doc["regime"])
    evs = [e for e in doc.get("evidence") or () if isinstance(e, Mapping)]
    kinds = {e.get("kind") for e in evs}
    if doc.get("verdict") == HOST_ONLY:
        if GUEST_KNOWN in kinds:
            return "LINKED_COLLAB"
        if VOICE_CLUSTER in kinds or OWNER_LABEL in kinds:
            return "LIVE_CALLIN"
        if VIDEO_PLAYING in kinds:
            return "PLAYED_MEDIA"
        return "HOST_ONLY"
    if GUEST_KNOWN in kinds:
        return "LINKED_COLLAB"
    if VIDEO_PLAYING in kinds:
        return "PLAYED_MEDIA"
    if VOICE_CLUSTER in kinds or OWNER_LABEL in kinds or not kinds:
        return "LIVE_CALLIN"
    if any(e.get("kind") == BROADCAST and e.get("start_s") is not None
           and float(e["start_s"]) < end_s and start_s < float(e["end_s"]) for e in evs):
        return "BROADCAST_ONLY"
    return "HOST_ONLY"


def is_callin_clip(clip_dir: Path) -> bool:
    """Clip-level predicate: True when `speaker/presence.json` explicitly marks the clip (or any piece)
    as LIVE_CALLIN and the clip is not LINKED_COLLAB."""
    doc = _read(clip_dir, PATH)
    if not isinstance(doc, Mapping):
        return False
    top_regime = doc.get("regime")
    if top_regime == "LINKED_COLLAB":
        return False
    segs = doc.get("segments")
    if isinstance(segs, list) and segs:
        if any(isinstance(s, Mapping) and s.get("regime") == "LINKED_COLLAB" for s in segs):
            return False
        if any(isinstance(s, Mapping) and s.get("regime") == "LIVE_CALLIN" for s in segs):
            return True
        return top_regime == "LIVE_CALLIN"
    return top_regime == "LIVE_CALLIN"


def host_alone(clip_dir: Path, host_label: str = HOST) -> bool:
    spk, voices = clip_dir / "speaker/speaker.srt", _read(clip_dir, "subs/voices.json")
    doc = _read(clip_dir, PATH)
    if not spk.is_file() or not ((isinstance(doc, dict) and doc.get("verdict") == HOST_ONLY)
                                 or (isinstance(voices, dict) and voices.get("others") is False)):
        return False
    from .subtitle_track import parse_blocks

    return all(c.get("speaker") == host_label for c in parse_blocks(spk.read_text(encoding="utf-8")))


def _has_overlapping_broadcast(doc: Mapping[str, Any], start_s: float, end_s: float) -> bool:
    return any(isinstance(e, Mapping) and e.get("kind") == BROADCAST and e.get("start_s") is not None
               and float(e["start_s"]) < end_s and start_s < float(e["end_s"]) for e in doc.get("evidence") or ())


def refuse_guest_line(clip_dir: Path, start_s: float, end_s: float) -> str:
    doc = _read(clip_dir, PATH)
    if not isinstance(doc, dict):
        return ""
    reg = regime_at(clip_dir, start_s, end_s)
    if reg in ("LIVE_CALLIN", "LINKED_COLLAB"):
        return ""
    if doc.get("verdict") != HOST_ONLY and reg != "HOST_ONLY":
        return ""
    if _has_overlapping_broadcast(doc, start_s, end_s):
        return ""
    if not doc.get("segments") and any(e.get("kind") in STRONG for e in doc.get("evidence") or ()):
        return ""
    return (f"speaker/presence.json 判这片只有主播（verdict {HOST_ONLY}：{doc.get('note')}；非主播话语 {doc.get('nonhost_total_s')} 秒、"
            f"最长连续 {doc.get('nonhost_longest_run_s')} 秒），没有他人在场的证据（当天嘉宾、在播的别人的视频、声纹确实不同的另一人、"
            "直播间语音播报、频道主标注）；这句保持第 4 步定的主播")


def unlinked_unconfirmed_guest(clip_dir: Path, start_s: float, end_s: float) -> bool:
    reg = regime_at(clip_dir, start_s, end_s)
    if reg in ("LIVE_CALLIN", "LINKED_COLLAB", "PLAYED_MEDIA", "BROADCAST_ONLY"):
        return False
    doc = _read(clip_dir, PATH)
    return isinstance(doc, dict) and not _has_overlapping_broadcast(doc, start_s, end_s)


def solo_review_header(names: str, host: str, channel_host: str, guest: str, kinds: tuple[str, ...]) -> tuple[str, str]:
    joined = "」或「".join(kinds)
    session_line = (f"本场只登记了主播一人（{names}），但第 4 步标出了 [{guest}] 句子并按该标签分色烧录。"
                    f"最终字幕每句前写着说话人：[{host}] 是{channel_host}本人，[{guest}] 是非主播样式。"
                    "请结合全片异常面与上下文核对这些非主播句是否实为主播本人（如唱歌、变声、戏腔），误标时写进 fixes.speakers。")
    speaker_item = (f"2. 说话人：单人场次出现 [{guest}] 时，若没有在播视频或直播间播报且上下文确认是主播本人，"
                    f"写进 fixes.speakers 改回 {host}（evidence 写「{joined}」，quote 摘出本句原文）；有在播视频等外部发声源时仍须本句明确内容证据才改。")
    return session_line, speaker_item


def unlinked_review_header(
    clip_dir: Path, names: str, host: str, channel_host: str, guest: str, kinds: tuple[str, ...],
) -> tuple[str, str]:
    doc = _read(clip_dir, PATH)
    segs = doc.get("segments") if isinstance(doc, dict) else None
    has_live = is_callin_clip(clip_dir) or (
        isinstance(doc, dict)
        and doc.get("regime") not in VALID_REGIMES
        and not (isinstance(segs, list) and segs)
        and regime_at(clip_dir, 0.0, 1e9) == "LIVE_CALLIN"
    )
    if not has_live:
        return solo_review_header(names, host, channel_host, guest, kinds)
    joined = "」或「".join(kinds)
    seg_note = (
        " 各子段体制：" + "；".join(f"{s['start_s']:.1f}-{s['end_s']:.1f}s={s['regime']}" for s in segs if isinstance(s, Mapping)) + "。"
        if isinstance(segs, list) and len(segs) > 1 else ""
    )
    session_line = (f"本场虽只登记了主播（{names}），但第 4 步经声纹确认存在实时观众连麦（[{guest}]）。"
                    f"最终字幕每句前写着说话人：[{host}] 是{channel_host}本人，[{guest}] 是连麦对象。{seg_note}")
    speaker_item = (f"2. 说话人：实时连麦子段内对 [{host}] <-> [{guest}] 双向修订均须本句明确内容证据"
                    f"（evidence 写「{joined}」，quote 逐字摘出说话人自指原文）；非连麦单人/媒体子段不将 [{host}] 改为 [{guest}]。")
    return session_line, speaker_item


def _valid_callin_alias(lbl: str, host_names: Collection[str]) -> bool:
    return bool(lbl) and lbl not in host_names and lbl != "嘉宾" and (lbl == "连线" or lbl not in RESERVED_ROLE_WORDS)


def _callin_piece_bounds_ms(clip_dir: Path, doc: Mapping[str, Any], start_s: float, end_s: float) -> tuple[int, int, bool, bool]:
    raw_pieces = doc.get("piece_spans") if isinstance(doc.get("piece_spans"), list) else []
    p_doc = _read(clip_dir, PATH)
    segs = p_doc.get("segments") if isinstance(p_doc, Mapping) and isinstance(p_doc.get("segments"), list) else []
    has_collab = any(isinstance(p, Mapping) and str(p.get("regime") or "") == "LINKED_COLLAB" for p in raw_pieces) or any(
        isinstance(s, Mapping) and s.get("regime") == "LINKED_COLLAB" for s in segs
    )
    multi_live = (
        sum(1 for p in raw_pieces if isinstance(p, Mapping) and str(p.get("regime") or "") == "LIVE_CALLIN") > 1
        or sum(1 for s in segs if isinstance(s, Mapping) and s.get("regime") == "LIVE_CALLIN") > 1
    )
    if raw_pieces:
        spans_s = [(int(p["start_ms"]) / 1000.0, int(p["end_ms"]) / 1000.0) for p in raw_pieces if isinstance(p, Mapping)]
        if spans_s:
            cur_p = raw_pieces[_owner_piece_idx(start_s, end_s, spans_s)]
            if isinstance(cur_p, Mapping) and str(cur_p.get("regime") or "") == "LIVE_CALLIN":
                return int(cur_p["start_ms"]), int(cur_p["end_ms"]), has_collab, multi_live
    if segs:
        spans_s = [(float(s.get("start_s", 0.0)), float(s.get("end_s", 0.0))) for s in segs if isinstance(s, Mapping)]
        if spans_s:
            cur_s = segs[_owner_piece_idx(start_s, end_s, spans_s)]
            if isinstance(cur_s, Mapping) and cur_s.get("regime") == "LIVE_CALLIN":
                return int(round(float(cur_s.get("start_s", 0.0)) * 1000.0)), int(round(float(cur_s.get("end_s", 0.0)) * 1000.0)), has_collab, multi_live
    return -1, 10**12, has_collab, multi_live


def callin_guest_aliases(
    clip_dir: Path, start_s: float, end_s: float, *, track: Sequence[Mapping[str, Any]] | None = None,
) -> set[str]:
    """Permitted non-host speaker aliases in a LIVE_CALLIN segment ('连线' + piece-scoped verified caller nicks)."""
    if regime_at(clip_dir, start_s, end_s) != "LIVE_CALLIN":
        return set()
    aliases: set[str] = {"连线"}
    doc = _read(clip_dir, "burn/speaker.persons.json")
    if not isinstance(doc, Mapping):
        return aliases
    host_names = {HOST, str(doc.get("host_name") or "").strip()}
    piece_lo, piece_hi, has_collab, multi_live = _callin_piece_bounds_ms(clip_dir, doc, start_s, end_s)
    raw_cue_spans = doc.get("cue_pill_spans")
    if isinstance(raw_cue_spans, list):
        for sp in raw_cue_spans:
            if isinstance(sp, Mapping) and sp.get("style_is_guest") and int(sp.get("end_ms", 0)) > piece_lo and int(sp.get("start_ms", 0)) < piece_hi:
                if _valid_callin_alias(lbl := str(sp.get("label") or "").strip(), host_names):
                    aliases.add(lbl)
        return aliases
    names_map = doc.get("names")
    if isinstance(names_map, Mapping) and not has_collab and str(doc.get("default_guest_name") or "连线") == "连线":
        if _valid_callin_alias(g_lbl := str(names_map.get("GUEST") or "").strip(), host_names):
            aliases.add(g_lbl)
    if isinstance(raw_labels := doc.get("cue_pill_labels"), list):
        srt_cues, any_srt = None, False
        for rel in ("burn/speaker.burned.srt", "burn/speaker.srt", "speaker/speaker.srt"):
            if (p := clip_dir / rel).is_file():
                from .subtitle_track import parse_blocks

                any_srt = True
                parsed = parse_blocks(p.read_text(encoding="utf-8"))
                if len(parsed) == len(raw_labels):
                    srt_cues = parsed
                    break
        if srt_cues is not None:
            for cue, raw_l in zip(srt_cues, raw_labels, strict=True):
                cs_ms, ce_ms = int(round(float(cue["start_s"]) * 1000.0)), int(round(float(cue["end_s"]) * 1000.0))
                if cue.get("speaker") == speaker_v8.GUEST_LABEL and ce_ms > piece_lo and cs_ms < piece_hi and _valid_callin_alias(lbl := str(raw_l or "").strip(), host_names):
                    aliases.add(lbl)
        elif not any_srt and track is not None and len(track) == len(raw_labels):
            for cue, raw_l in zip(track, raw_labels, strict=True):
                cs_ms, ce_ms = int(round(float(cue["start_s"]) * 1000.0)), int(round(float(cue["end_s"]) * 1000.0))
                if ce_ms > piece_lo and cs_ms < piece_hi and _valid_callin_alias(lbl := str(raw_l or "").strip(), host_names):
                    aliases.add(lbl)
        elif not multi_live and not has_collab and str(doc.get("default_guest_name") or "连线") == "连线":
            aliases.update(lbl for raw_l in raw_labels if _valid_callin_alias(lbl := str(raw_l or "").strip(), host_names))
    return aliases


@require(lambda start_s, end_s: math.isfinite(start_s) and math.isfinite(end_s) and end_s >= start_s)
@ensure(lambda current, target, result: (current != target) or result == ("", False))
def solo_speaker_refusal(
    clip_dir: Path, linked: bool, current: str | None, target: str, start_s: float, end_s: float,
) -> tuple[str, bool]:
    """(refusal_reason, needs_content_evidence) for changing `current` -> `target` on one cue."""
    if current == target:
        return "", False
    doc = _read(clip_dir, PATH)
    if not isinstance(doc, dict):
        return "", True
    reg = regime_at(clip_dir, start_s, end_s)
    if reg is None or reg in ("LIVE_CALLIN", "LINKED_COLLAB"):
        return "", True
    if target != HOST and current == HOST:
        if _has_overlapping_broadcast(doc, start_s, end_s):
            return "", True
        if reg == "HOST_ONLY":
            return refuse_guest_line(clip_dir, start_s, end_s), True
        if reg in ("PLAYED_MEDIA", "BROADCAST_ONLY"):
            return (f"当前子段为非连线声源（{reg}），不把主播句改为{target}", True) if not linked else ("", True)
    return "", True
