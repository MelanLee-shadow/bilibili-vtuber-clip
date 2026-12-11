"""Derive a missing historical intro attestation by matching the online Bilibili video's opening against the channel's intro library.

Fail-closed contract (census #178):
- Only runs when a published manuscript's online upload manifest predates `package_attestation.intro` and has no sidecar yet.
- Streams only the opening window (`max_intro_s + 2.5s`) of the published BV's video and audio DASH tracks over HTTPS
  (`*.bilivideo.com` / `*.bilivideo.cn`).
- Compares every eligible intro candidate (filtering `one_shot` entries by `one_shot_bindings` against `(recording_date, manuscript)`):
  requires full-span grayscale video correlation >= 0.92 (with both halves >= 0.88), 25ms-RMS audio envelope correlation >= 0.92,
  and prepended start alignment within +-100ms (`offset_ms` within +-120ms of the candidate's declared `duration_ms`), while the
  online video continues past the intro.
- Writes `<AUTOSLICE_BASE>/state/intro_attestations/<manifest_sha256>.json` ONLY on an exact unique match (1 passing candidate and
  every other candidate below 0.75 on both video and audio).  0 matches (including no-intro videos), >=2 matches, missing `bvid`,
  incomplete intro media, or network/ffmpeg errors raise `OnlineIntroUnmatched` (turned into `IntroNotAttested` by `online_intro`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import subprocess
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from src.autoslice.net.bounded_http import BILIBILI_USER_AGENT, BoundedHttpClient
from src.autoslice.net.public_bilibili_search import API, PublicBilibiliSearch
from src.autoslice.profile.branding_intro import CHANNEL_PROFILE, load_branding_intro_policy, policy_intros
from src.autoslice.profile.branding_intro_one_shot import one_shot_bindings

from .layout import REPO_ROOT, layout

VIDEO_FPS = 20                  # 50 ms per frame
FRAME_PIXELS = 16 * 9           # 16x9 grayscale frame
AUDIO_RATE = 4000               # 4 kHz mono s16le
AUDIO_STEP = 100                # 25 ms RMS envelope (40 Hz)
MAX_VIDEO_SHIFT_FRAMES = 2      # +-100 ms alignment tolerance at t=0
MAX_AUDIO_SHIFT_STEPS = 4       # +-100 ms alignment tolerance at t=0
MAX_OFFSET_DELTA_MS = 120
MIN_MAIN_TAIL_FRAMES = 10       # online video must continue >= 500 ms past the intro
MIN_CORR = 0.92
MIN_HALF_VIDEO_CORR = 0.88
MAX_RUNNER_UP_CORR = 0.75
ALLOWED_MEDIA_DOMAINS = ("bilivideo.com", "bilivideo.cn")
_REFERER_HOST = "www." + "bilibili.com"
_FM_DATE_RE = re.compile(r"^fm-(\d{4})(\d{2})(\d{2})-")


class OnlineIntroUnmatched(ValueError):
    """The online video's opening did not uniquely match a single registered intro."""


class IntroRecord(TypedDict):
    intro_id: str
    offset_ms: int
    sha256: str


class DerivedOnlineMeta(TypedDict):
    online_bvid: str
    part_cid: int
    video_corr: float
    audio_corr: float
    offset_delta_ms: int


class SidecarDoc(TypedDict):
    schema_version: str
    manifest: dict[str, str]
    intro: IntroRecord
    derived_from: DerivedOnlineMeta


@dataclass(frozen=True)
class OpeningFingerprint:
    video_frames: tuple[tuple[float, ...], ...]   # each tuple has FRAME_PIXELS floats
    audio_rms: tuple[float, ...]                  # 25 ms RMS envelope values


@dataclass(frozen=True)
class IntroCandidate:
    intro_id: str
    duration_ms: int
    media_sha256: str
    media_path: Path


@dataclass(frozen=True)
class MatchScore:
    candidate: IntroCandidate
    video_corr: float
    first_half_corr: float
    second_half_corr: float
    audio_corr: float
    offset_ms: int
    passes: bool


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = min(len(xs), len(ys))
    if n < 8:
        return 0.0
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    num = 0.0
    dx2 = 0.0
    dy2 = 0.0
    for i in range(n):
        dx = xs[i] - mx
        dy = ys[i] - my
        num += dx * dy
        dx2 += dx * dx
        dy2 += dy * dy
    denom = math.sqrt(dx2 * dy2)
    return num / denom if denom > 1e-9 else 0.0


def _flatten(frames: Sequence[Sequence[float]], count: int) -> list[float]:
    out: list[float] = []
    for idx in range(count):
        out.extend(frames[idx])
    return out


def extract_opening(video_input: str, audio_input: str, *, duration_s: float, remote_headers: bool = False) -> OpeningFingerprint:
    """Decode `duration_s` seconds of 16x9@20fps grayscale video and 4kHz 25ms-RMS audio via ffmpeg."""
    hdr = [
        "-headers",
        f"Referer: https://{_REFERER_HOST}/\r\nUser-Agent: {BILIBILI_USER_AGENT}\r\n",
    ] if remote_headers else []
    pv = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            *hdr, "-t", f"{duration_s:.3f}", "-i", video_input,
            "-vf", f"fps={VIDEO_FPS},scale=16:9:flags=area,format=gray",
            "-f", "rawvideo", "pipe:1",
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if pv.returncode != 0 or len(pv.stdout) < FRAME_PIXELS * 8:
        raise OnlineIntroUnmatched(f"ffmpeg 视频解码失败 (rc={pv.returncode})")
    pa = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            *hdr, "-t", f"{duration_s:.3f}", "-i", audio_input,
            "-vn", "-ac", "1", "-ar", str(AUDIO_RATE),
            "-f", "s16le", "pipe:1",
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if pa.returncode != 0 or len(pa.stdout) < AUDIO_STEP * 16:
        raise OnlineIntroUnmatched(f"ffmpeg 音频解码失败 (rc={pa.returncode})")
    n_frames = len(pv.stdout) // FRAME_PIXELS
    raw_v = pv.stdout
    frames = tuple(
        tuple(float(b) for b in raw_v[i * FRAME_PIXELS:(i + 1) * FRAME_PIXELS])
        for i in range(n_frames)
    )
    n_samples = len(pa.stdout) // 2
    samples = memoryview(pa.stdout).cast("h")[:n_samples]
    n_steps = n_samples // AUDIO_STEP
    rms: list[float] = []
    for i in range(n_steps):
        chunk = samples[i * AUDIO_STEP:(i + 1) * AUDIO_STEP]
        rms.append(math.sqrt(sum(float(s) * float(s) for s in chunk) / AUDIO_STEP))
    return OpeningFingerprint(video_frames=frames, audio_rms=tuple(rms))


def score_candidate(cand: IntroCandidate, cand_fp: OpeningFingerprint, online_fp: OpeningFingerprint) -> MatchScore:
    """Compare one intro candidate's opening fingerprint against the online video's opening."""
    n_v = len(cand_fp.video_frames)
    n_a = len(cand_fp.audio_rms)
    if n_v < 8 or n_a < 8 or len(online_fp.video_frames) < n_v + MIN_MAIN_TAIL_FRAMES:
        return MatchScore(cand, 0.0, 0.0, 0.0, 0.0, cand.duration_ms, False)

    best_v = -1.0
    best_h1 = -1.0
    best_h2 = -1.0
    best_shift = 0
    for shift in range(-MAX_VIDEO_SHIFT_FRAMES, MAX_VIDEO_SHIFT_FRAMES + 1):
        c_slice = cand_fp.video_frames[-shift:] if shift < 0 else cand_fp.video_frames
        o_slice = online_fp.video_frames[shift:] if shift > 0 else online_fp.video_frames
        usable = min(len(c_slice), len(o_slice))
        if usable < max(8, n_v - MAX_VIDEO_SHIFT_FRAMES):
            continue
        c_flat = _flatten(c_slice, usable)
        o_flat = _flatten(o_slice, usable)
        vc = _pearson(c_flat, o_flat)
        if vc > best_v:
            mid = usable // 2
            h1 = _pearson(_flatten(c_slice, mid), _flatten(o_slice, mid))
            h2 = _pearson(_flatten(c_slice[mid:], usable - mid), _flatten(o_slice[mid:], usable - mid))
            best_v, best_h1, best_h2, best_shift = vc, h1, h2, shift

    best_a = -1.0
    for shift in range(-MAX_AUDIO_SHIFT_STEPS, MAX_AUDIO_SHIFT_STEPS + 1):
        ca = cand_fp.audio_rms[-shift:] if shift < 0 else cand_fp.audio_rms
        oa = online_fp.audio_rms[shift:] if shift > 0 else online_fp.audio_rms
        usable_a = min(len(ca), len(oa))
        if usable_a < max(8, n_a - MAX_AUDIO_SHIFT_STEPS):
            continue
        best_a = max(best_a, _pearson(ca[:usable_a], oa[:usable_a]))

    frame_ms = 1000 // VIDEO_FPS
    offset_ms = cand.duration_ms + best_shift * frame_ms
    passes = (
        best_v >= MIN_CORR
        and best_h1 >= MIN_HALF_VIDEO_CORR
        and best_h2 >= MIN_HALF_VIDEO_CORR
        and best_a >= MIN_CORR
        and offset_ms > 0
        and abs(offset_ms - cand.duration_ms) <= MAX_OFFSET_DELTA_MS
    )
    return MatchScore(cand, best_v, best_h1, best_h2, best_a, offset_ms, passes)


def choose_unique_match(scores: Sequence[MatchScore]) -> MatchScore:
    """Return the sole passing candidate when every non-passing candidate is clearly separated, else fail closed."""
    passed = [s for s in scores if s.passes]
    if not passed:
        top = max(scores, key=lambda s: min(s.video_corr, s.audio_corr), default=None)
        detail = f"最高 {top.candidate.intro_id} v={top.video_corr:.3f} a={top.audio_corr:.3f}" if top else "无候选"
        raise OnlineIntroUnmatched(f"线上原片开头与片头库无匹配（0 命中，{detail}）")
    if len(passed) > 1:
        names = ", ".join(f"{s.candidate.intro_id}(v={s.video_corr:.3f},a={s.audio_corr:.3f})" for s in passed)
        raise OnlineIntroUnmatched(f"线上原片开头命中多个片头（不唯一：{names}）")
    winner = passed[0]
    close = [
        s for s in scores
        if s is not winner and max(s.video_corr, s.audio_corr) >= MAX_RUNNER_UP_CORR
    ]
    if close:
        names = ", ".join(f"{s.candidate.intro_id}(v={s.video_corr:.3f},a={s.audio_corr:.3f})" for s in close)
        raise OnlineIntroUnmatched(f"次优片头相似度过高，拒绝猜测（{names}）")
    return winner


def _recording_date_of(manuscript: str, row_date: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", row_date):
        return row_date
    m = _FM_DATE_RE.match(manuscript)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def _resolve_candidate_media(expected_sha: str, raw_list: object, intro_id: str, intro_dir: Path) -> Path:
    raw_paths = [Path(str(p)) for p in raw_list] if isinstance(raw_list, Sequence) and not isinstance(raw_list, str) else []
    search_paths = [intro_dir / p.name for p in raw_paths] + [p if p.is_absolute() else REPO_ROOT / p for p in raw_paths]
    for candidate in search_paths:
        if candidate.is_file() and not candidate.is_symlink():
            if hashlib.sha256(candidate.read_bytes()).hexdigest() == expected_sha:
                return candidate
    raise OnlineIntroUnmatched(f"片头素材缺失或哈希不符：{intro_id}")


def load_eligible_candidates(
    manuscript: str,
    recording_date: str,
    *,
    manifest_path: Path | None = None,
    intro_dir: Path | None = None,
) -> list[IntroCandidate]:
    policy_file = manifest_path or CHANNEL_PROFILE.asset_file("branding_intro_manifest")
    policy = load_branding_intro_policy(policy_file)
    if policy is None:
        raise OnlineIntroUnmatched("本频道未启用片头清单")
    media_root = intro_dir or Path(layout().intro_dir)
    rec_day = _recording_date_of(manuscript, recording_date)
    out: list[IntroCandidate] = []
    for entry in policy_intros(policy):
        if not isinstance(entry, Mapping):
            continue
        bindings = one_shot_bindings(entry)
        if bindings:
            if rec_day:
                if (rec_day, manuscript) not in bindings:
                    continue
            elif not any(cid == manuscript for _d, cid in bindings):
                continue
        video_meta = entry.get("video")
        if not isinstance(video_meta, Mapping):
            raise OnlineIntroUnmatched(f"片头清单缺少 video 字段：{entry.get('intro_id')}")
        dur_raw = video_meta.get("duration_ms")
        dur_ms = int(dur_raw) if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) else 0
        sha = str(video_meta.get("sha256") or "").removeprefix("sha256:")
        if dur_ms <= 0 or len(sha) != 64:
            raise OnlineIntroUnmatched(f"片头清单元数据不完整：{entry.get('intro_id')}")
        intro_id = str(entry["intro_id"])
        out.append(
            IntroCandidate(
                intro_id=intro_id,
                duration_ms=dur_ms,
                media_sha256=sha,
                media_path=_resolve_candidate_media(sha, entry.get("runtime_media_paths"), intro_id, media_root),
            )
        )
    if not out:
        raise OnlineIntroUnmatched("片头清单中没有可用候选")
    return out


def _safe_dash_url(tracks: object, label: str) -> str:
    if not isinstance(tracks, list) or not tracks:
        raise OnlineIntroUnmatched(f"线上稿件缺少 DASH {label} 流")
    valid_tracks = [t for t in tracks if isinstance(t, Mapping)]
    valid_tracks.sort(key=lambda t: int(bw) if isinstance(bw := t.get("bandwidth"), int) else 0)
    for track in valid_tracks:
        urls: list[object] = [track.get("baseUrl") or track.get("base_url")]
        backups = track.get("backupUrl") or track.get("backup_url")
        if isinstance(backups, list):
            urls.extend(backups)
        for raw in urls:
            if not isinstance(raw, str):
                continue
            parsed = urllib.parse.urlsplit(raw)
            host = (parsed.hostname or "").lower()
            if (
                parsed.scheme == "https"
                and not parsed.username
                and not parsed.password
                and not parsed.port
                and any(host == d or host.endswith("." + d) for d in ALLOWED_MEDIA_DOMAINS)
            ):
                return raw
    raise OnlineIntroUnmatched(f"线上稿件没有受信任的 DASH {label} 地址")


def fetch_online_dash(bvid: str) -> tuple[int, str, str]:
    """Return `(part_cid, video_dash_url, audio_dash_url)` of the first page of `bvid`."""
    bili = PublicBilibiliSearch(BoundedHttpClient(max_requests=12), now=dt.datetime.now(dt.timezone.utc))
    page_resp = bili.get(API + "/x/player/pagelist?" + urllib.parse.urlencode({"bvid": bvid}))
    pages = page_resp.get("data") if isinstance(page_resp, Mapping) else None
    if not isinstance(pages, list) or not pages or not isinstance(pages[0], Mapping):
        raise OnlineIntroUnmatched(f"读不到 {bvid} 的分P信息")
    cid_raw = pages[0].get("cid")
    if not isinstance(cid_raw, int) or isinstance(cid_raw, bool) or cid_raw <= 0:
        raise OnlineIntroUnmatched(f"{bvid} 的分P cid 无效")
    play_resp = bili.signed_get(
        "/x/player/wbi/playurl",
        {"bvid": bvid, "cid": cid_raw, "fnval": 16, "fnver": 0, "fourk": 0},
    )
    data = play_resp.get("data") if isinstance(play_resp, Mapping) else None
    dash = data.get("dash") if isinstance(data, Mapping) else None
    if not isinstance(dash, Mapping):
        raise OnlineIntroUnmatched(f"读不到 {bvid} 的 DASH 流")
    return cid_raw, _safe_dash_url(dash.get("video"), "video"), _safe_dash_url(dash.get("audio"), "audio")


def attest_from_online_video(
    manuscript: str,
    manifest_binding: Mapping[str, str],
    *,
    schema_version: str,
    sidecar_file: Path,
    candidates_loader: Callable[[str, str], Sequence[IntroCandidate]] | None = None,
    dash_fetcher: Callable[[str], tuple[int, str, str]] | None = None,
    extractor: Callable[..., OpeningFingerprint] | None = None,
) -> IntroRecord:
    """Match the published BV's opening against the intro library, atomically persist the sidecar, and return `intro`."""
    from . import title_history

    proj = title_history._row_projection(manuscript)
    bvid = str((proj or {}).get("bvid") or "").strip()
    if not bvid.startswith("BV1"):
        raise OnlineIntroUnmatched("登记里没有线上 bvid")
    rec_date = str((proj or {}).get("recording_date") or "")

    load_fn = candidates_loader or load_eligible_candidates
    fetch_fn = dash_fetcher or fetch_online_dash
    extract_fn = extractor or extract_opening

    candidates = list(load_fn(manuscript, rec_date))
    max_window_s = max(c.duration_ms for c in candidates) / 1000.0 + 2.5
    part_cid, v_url, a_url = fetch_fn(bvid)
    online_fp = extract_fn(v_url, a_url, duration_s=max_window_s, remote_headers=True)

    by_path: dict[Path, OpeningFingerprint] = {}
    scores: list[MatchScore] = []
    for cand in candidates:
        fp = by_path.get(cand.media_path)
        if fp is None:
            fp = extract_fn(str(cand.media_path), str(cand.media_path), duration_s=cand.duration_ms / 1000.0 + 0.5, remote_headers=False)
            by_path[cand.media_path] = fp
        scores.append(score_candidate(cand, fp, online_fp))

    winner = choose_unique_match(scores)
    intro: IntroRecord = {
        "intro_id": winner.candidate.intro_id,
        "offset_ms": winner.offset_ms,
        "sha256": winner.candidate.media_sha256,
    }
    doc: SidecarDoc = {
        "schema_version": schema_version,
        "manifest": {"path": manifest_binding["path"], "sha256": manifest_binding["sha256"]},
        "intro": intro,
        "derived_from": {
            "online_bvid": bvid,
            "part_cid": part_cid,
            "video_corr": round(winner.video_corr, 4),
            "audio_corr": round(winner.audio_corr, 4),
            "offset_delta_ms": winner.offset_ms - winner.candidate.duration_ms,
        },
    }
    sidecar_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = sidecar_file.with_name(f".{sidecar_file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(sidecar_file)
    return intro
