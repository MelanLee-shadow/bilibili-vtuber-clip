"""Pre-intro cut-media acoustic-prosodic cue extraction for Step 6 reading and writing.

7-Line Mathematical Spec Card:
1. 观测 (Observation): Step-2 pre-intro mono PCM x[n] in [-1, 1] at f_s = 16 kHz (`cut/cut.mp4`, `cut/cut.mp3`,
   `cut/cut.wav`, `fmr_source/cut.mp4`) and cut-relative subtitle cues {(s_k, e_k, w_k)}_{k=1..M} (`subs/final.srt`).
2. 未知量 (Unknowns): Clip-level delivery regime S in {soft_low, conversational, energetic} and top-K (K <= 5)
   cue-level objective prosodic shifts {(k, delta_dB_k, delta_st_k, cps_k)}.
3. 目标 (Objective): Rank salient cue-level paralinguistic deviations relative to clip voiced median level L_med and
   median pitch F0_med while keeping lexical/factual authority exclusively in `subs/final.srt`.
4. 约束 (Constraints, integer zero-tolerance): 0 post-intro media (`burn/final.mp4`, `pkg/final.mp4`) read;
   0 <= |cues_out| <= 5; strictly ascending 1 <= k_1 < ... < k_m <= M; all scalar summary metrics finite.
5. 可辨识性 (Identifiability): Identifiable iff duration >= 1.5 s, voiced frames >= 15 (>= 12% of frames), and
   periodic autocorrelation frames (r_ac >= 0.45 in [130, 620] Hz) >= 10 (>= 12% of voiced frames); else returns None.
6. 求解方法 (Method): Non-cue gap 25th-percentile noise floor capped at med(L_cue) - 12 dB, dual voiced/soft-speech
   thresholds, Hann-FFT high/low spectral tilt ([1.8, 6] kHz vs [0.15, 1] kHz), and normalized FFT autocorrelation F0.
7. 验收判据 (Acceptance & Failure Boundary): Zero timeline offset against `subs/final.srt`; guaranteed to return None
   (never hallucinating tags) when continuous loud BGM masks periodicity (r_ac < 0.45 on >88% voiced frames) or <1.5 s.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import functools
import hashlib
import inspect
import math
from pathlib import Path
import shutil
import subprocess
from typing import TYPE_CHECKING, Any, TypeVar, cast
import wave

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from .runner import Ctx
    from .subtitle_track import TrackCue

_F = TypeVar("_F", bound=Callable[..., Any])


def _fallback_contract(cond: Callable[..., object], *, post: bool) -> Callable[[_F], _F]:
    sig = inspect.signature(cond)
    params = tuple(sig.parameters)

    def deco(fn: _F) -> _F:
        fn_sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapped(*args: object, **kwargs: object) -> object:
            bound = fn_sig.bind(*args, **kwargs)
            bound.apply_defaults()
            if not post:
                check_args = {k: bound.arguments[k] for k in params if k in bound.arguments}
                if not cond(**check_args):
                    raise AssertionError(f"Precondition failed on {fn.__name__}")
            res = fn(*args, **kwargs)
            if post:
                env = {**bound.arguments, "result": res}
                check_args = {k: env[k] for k in params if k in env}
                if not cond(**check_args):
                    raise AssertionError(f"Postcondition failed on {fn.__name__}")
            return res

        return cast(_F, wrapped)

    return deco


if TYPE_CHECKING:

    def require(cond: Callable[..., object]) -> Callable[[_F], _F]: ...

    def ensure(cond: Callable[..., object]) -> Callable[[_F], _F]: ...

else:
    try:
        from icontract import ensure, require
    except ImportError:

        def require(cond: Callable[..., object]) -> Callable[[_F], _F]:
            return _fallback_contract(cond, post=False)

        def ensure(cond: Callable[..., object]) -> Callable[[_F], _F]:
            return _fallback_contract(cond, post=True)


SAMPLE_RATE = 16_000
FRAME_WIN = 640
FRAME_HOP = 320
MAX_CUE_HIGHLIGHTS = 5
READING_HEAD = "原片语音韵律线索（直接取自未装片头的剪辑源音轨，仅反映客观说话音量、语速与音调起伏，严禁据此猜测未说出的动机或改动字幕字面；台词与事实一律以字幕为准）："
WRITER_HEAD = "## 原片语音韵律线索"
WRITER_NOTE = (
    "字幕负责说了什么，语音韵律只负责客观是怎么说的（加引号的原话严禁增删改字，严禁凭声学线索编造字幕不支持的心理动机或事件）。"
    "若所选落点与字幕语境一致地呈现轻柔慢速、拖长尾音、断续停顿、突然压低音量或拔高重读，"
    "可在不加引号的写法里按编辑方法借括号语气、标点或拉长字母（如 zzz）表现状态变化；寻常平稳句子不硬加符号："
)
_PUNCT = frozenset("，。！？、…,.!?“”\"'‘’（）()《》【】[]—-：:;；~～· ")
# Step 6 depends on (2, 4) and runs before/parallel to Step 5 (intro burn): read ONLY pre-intro cut media directly.
_CUT_REL_CANDIDATES = (
    "cut/cut.mp4",
    "cut/cut.mp3",
    "cut/cut.wav",
    "fmr_source/cut.mp4",
)


@dataclass(frozen=True)
class CueProsody:
    cue_number: int
    start_s: float
    end_s: float
    score: float
    description: str


@dataclass(frozen=True)
class ProsodySummary:
    overall_kind: str
    overall_line: str
    clip_cps: float
    voiced_db_median: float
    f0_median_hz: float
    f0_iqr_hz: float
    spectral_tilt_db: float
    cues: tuple[CueProsody, ...]


_CACHE: dict[tuple[str, int, int, str], ProsodySummary | None] = {}


@require(lambda text: isinstance(text, str))
@ensure(lambda text, result: isinstance(result, int) and 0 <= result <= len(text))
def _lexical_char_count(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace() and ch not in _PUNCT)


def _candidate_roots(ctx: Ctx) -> list[Path]:
    roots = [ctx.clip_dir]
    remote = getattr(ctx.adapters, "remote", None)
    if type(remote).__name__ == "LocalRemote" and ctx.remote_dir:
        rpath = Path(ctx.remote_dir)
        if rpath != ctx.clip_dir and rpath.is_dir():
            roots.append(rpath)
    return roots


@ensure(
    lambda result: result is None
    or (result.is_file() and "burn/final" not in result.as_posix() and "pkg/final" not in result.as_posix())
)
def resolve_audio_source(ctx: Ctx) -> Path | None:
    """Locate Step 2's pre-intro cut media directly (`cut/cut.mp4` / `cut.mp3` / `cut.wav` / `fmr_source/cut.mp4`)."""
    for root in _candidate_roots(ctx):
        for rel in _CUT_REL_CANDIDATES:
            cand = root / rel
            if cand.is_file():
                return cand
    return None


def _decode_wav_16k(path: Path) -> NDArray[np.float32] | None:
    import numpy as np

    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            rate = wf.getframerate()
            total = wf.getnframes()
            if channels < 1 or sampwidth != 2 or rate <= 0 or total <= 0:
                return None
            raw = wf.readframes(total)
    except (OSError, wave.Error, EOFError):
        return None
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if len(pcm) == 0:
        return None
    if channels > 1:
        usable = (len(pcm) // channels) * channels
        if usable == 0:
            return None
        pcm = np.mean(pcm[:usable].reshape(-1, channels), axis=1, dtype=np.float32)
    if rate != SAMPLE_RATE and len(pcm) > 1:
        out_len = max(1, int(round(len(pcm) * SAMPLE_RATE / rate)))
        x_old = np.linspace(0.0, 1.0, num=len(pcm), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm).astype(np.float32)
    return pcm


def _ffmpeg_binary() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if Path(candidate).is_file():
            return candidate
    return None


@require(lambda path: isinstance(path, Path))
@ensure(
    lambda result: result is None
    or (
        result.ndim == 1
        and int(result.shape[0]) >= 1
        and float(result.max()) <= 1.0001
        and float(result.min()) >= -1.0001
    )
)
def decode_audio_16k(path: Path) -> NDArray[np.float32] | None:
    """Decode pre-intro `path` into mono 16 kHz float32 PCM in [-1, 1]."""
    import numpy as np

    if path.suffix.lower() == ".wav":
        wav_pcm = _decode_wav_16k(path)
        if wav_pcm is not None:
            return wav_pcm
    ffmpeg = _ffmpeg_binary()
    if ffmpeg is None:
        return None
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "s16le",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    pcm = (np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768.0).copy()
    return pcm if len(pcm) >= 1 else None


def _valid_summary(cues: Sequence[TrackCue], result: ProsodySummary | None) -> bool:
    if result is None:
        return True
    nums = [item.cue_number for item in result.cues]
    return (
        result.overall_kind in {"soft_low", "conversational", "energetic"}
        and len(nums) <= MAX_CUE_HIGHLIGHTS
        and all(1 <= n <= len(cues) for n in nums)
        and all(a < b for a, b in zip(nums, nums[1:], strict=False))
        and all(
            math.isfinite(v)
            for v in (
                result.clip_cps,
                result.voiced_db_median,
                result.f0_median_hz,
                result.f0_iqr_hz,
                result.spectral_tilt_db,
            )
        )
    )


@require(lambda sr: isinstance(sr, int) and sr >= 8000)
@ensure(lambda cues, result: _valid_summary(cues, result))
def analyze_pcm(
    samples: NDArray[np.float32],
    cues: Sequence[TrackCue],
    *,
    sr: int = SAMPLE_RATE,
) -> ProsodySummary | None:
    """Extract normalized clip-level vocal state and salient per-cue prosodic shifts from pre-intro cut PCM."""
    import numpy as np

    if len(samples) < int(sr * 1.5) or not cues or not bool(np.isfinite(samples).all()):
        return None
    n_frames = (len(samples) - FRAME_WIN) // FRAME_HOP + 1
    if n_frames < 20:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(samples, FRAME_WIN)[::FRAME_HOP][:n_frames]
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms + 1e-9)

    in_cue = np.zeros(n_frames, dtype=bool)
    for cue in cues:
        c0 = max(0, int(float(cue["start_s"]) * sr / FRAME_HOP))
        c1 = min(n_frames, int(float(cue["end_s"]) * sr / FRAME_HOP) + 1)
        if c1 > c0:
            in_cue[c0:c1] = True
    gap_frames = db[~in_cue]
    raw_floor = float(np.percentile(gap_frames, 25)) if len(gap_frames) >= 10 else float(np.percentile(db, 5))
    cue_ref_db = float(np.median(db[in_cue])) if np.any(in_cue) else float(np.median(db))
    noise_floor = min(raw_floor, cue_ref_db - 12.0)
    voiced_thr = min(max(noise_floor + 6.5, -48.0), cue_ref_db - 6.0)
    soft_thr = min(max(noise_floor + 3.0, -54.0), voiced_thr - 3.0)

    voiced = db > voiced_thr
    voiced_count = int(np.sum(voiced))
    if voiced_count < 15 or (voiced_count / n_frames) < 0.12:
        return None

    hann = np.hanning(FRAME_WIN).astype(np.float32)
    spec = np.abs(np.fft.rfft(frames * hann, axis=1))
    freqs = np.fft.rfftfreq(FRAME_WIN, 1.0 / sr)
    low_power = np.sum(spec[:, (freqs >= 150.0) & (freqs < 1000.0)] ** 2, axis=1)
    high_power = np.sum(spec[:, (freqs >= 1800.0) & (freqs <= 6000.0)] ** 2, axis=1)
    tilt_db = 10.0 * np.log10((high_power + 1e-12) / (low_power + 1e-12))

    f0 = np.full(n_frames, np.nan, dtype=np.float32)
    active_idx = np.flatnonzero(db > soft_thr)
    min_lag, max_lag = max(1, int(sr / 620)), min(FRAME_WIN - 1, int(sr / 130))
    if len(active_idx) > 0 and max_lag > min_lag:
        centered = frames[active_idx] - np.mean(frames[active_idx], axis=1, keepdims=True)
        ac_spec = np.fft.rfft(centered, n=1024, axis=1)
        ac = np.fft.irfft(ac_spec * np.conj(ac_spec), n=1024, axis=1)[:, :FRAME_WIN]
        e0 = ac[:, 0]
        valid_e = e0 > 1e-9
        if np.any(valid_e):
            norm_seg = ac[valid_e, min_lag : max_lag + 1] / e0[valid_e, None]
            pk_rel = np.argmax(norm_seg, axis=1)
            pk_conf = norm_seg[np.arange(len(pk_rel)), pk_rel]
            periodic = pk_conf >= 0.45
            f0[active_idx[valid_e][periodic]] = float(sr) / (pk_rel[periodic].astype(np.float32) + float(min_lag))

    valid_f0 = f0[~np.isnan(f0)]
    if len(valid_f0) < 10 or (len(valid_f0) / max(1, voiced_count)) < 0.12:
        return None

    db_med = float(np.median(db[voiced]))
    tilt_med = float(np.median(tilt_db[voiced]))
    f0_med = float(np.median(valid_f0))
    f0_iqr = float(np.percentile(valid_f0, 75) - np.percentile(valid_f0, 25))

    total_chars = 0
    total_dur = 0.0
    for cue in cues:
        total_chars += _lexical_char_count(str(cue["text"]))
        total_dur += max(0.25, float(cue["end_s"]) - float(cue["start_s"]))
    clip_cps = total_chars / max(1.0, total_dur)

    is_soft_low = (clip_cps <= 2.95 and (tilt_med <= -16.5 or f0_iqr <= 65.0)) or (
        db_med <= -24.5 and tilt_med <= -17.0
    )
    is_energetic = f0_iqr >= 125.0 and tilt_med >= -10.5 and clip_cps >= 3.3
    if is_soft_low:
        overall_kind = "soft_low"
        overall_line = f"全片整体声音轻柔偏低、语速缓慢（约 {clip_cps:.1f} 字/秒）、气息偏弱且音调平缓"
    elif is_energetic:
        overall_kind = "energetic"
        overall_line = (
            f"全片整体嗓音明亮洪亮、语速较快、音调高低起伏大（基频四分位跨度约 {f0_iqr:.0f} Hz，语速约 {clip_cps:.1f} 字/秒）"
        )
    else:
        overall_kind = "conversational"
        overall_line = f"全片整体为自然日常交谈声线（语速约 {clip_cps:.1f} 字/秒），重点看局部句子的语气变化"

    slow_cps_cap = 1.85 if is_soft_low else min(1.9, clip_cps * 0.75)
    candidates: list[CueProsody] = []
    for idx, cue in enumerate(cues, 1):
        t0, t1 = float(cue["start_s"]), float(cue["end_s"])
        dur = t1 - t0
        i0 = max(0, int(t0 * sr / FRAME_HOP))
        i1 = min(n_frames, int(t1 * sr / FRAME_HOP) + 1)
        if i1 - i0 < 4 or dur < 0.45:
            continue
        seg_voiced = voiced[i0:i1]
        seg_soft = (db[i0:i1] > soft_thr) | (~np.isnan(f0[i0:i1]))
        v_ratio = float(np.mean(seg_voiced))
        soft_ratio = float(np.mean(seg_soft))
        if soft_ratio < 0.25:
            continue
        seg_db_med = (
            float(np.median(db[i0:i1][seg_voiced]))
            if v_ratio >= 0.25
            else float(np.median(db[i0:i1][seg_soft]))
        )
        soft_db_med = float(np.median(db[i0:i1][seg_soft]))
        delta_db = seg_db_med - db_med
        soft_delta_db = soft_db_med - db_med
        seg_f0 = f0[i0:i1]
        seg_f0 = seg_f0[~np.isnan(seg_f0)]
        f0_p90 = (
            float(np.percentile(seg_f0, 90))
            if len(seg_f0) >= 3
            else (float(np.median(seg_f0)) if len(seg_f0) > 0 else f0_med)
        )
        st_jump = 12.0 * math.log2(max(f0_p90, 80.0) / max(f0_med, 80.0))
        chars = _lexical_char_count(str(cue["text"]))
        cps = chars / max(0.25, dur)

        tags: list[str] = []
        score = 0.0
        if v_ratio >= 0.25 and delta_db >= 2.8 and st_jump >= 4.2:
            tags.append("音调突然拔高、音量加大（重读或高声惊呼）")
            score = max(score, delta_db + st_jump * 0.6)
        elif v_ratio >= 0.25 and st_jump >= 6.0 and delta_db >= 1.2:
            tags.append("局部音调或尾音明显上扬")
            score = max(score, st_jump * 0.7 + delta_db * 0.4)
        if soft_delta_db <= -3.8 and soft_ratio >= 0.45 and chars >= 3 and len(seg_f0) >= 2:
            tags.append("声音较全片基线明显压低变轻（轻声细语或低声嘟囔）")
            score = max(score, abs(soft_delta_db) * 0.95)
        if dur >= 1.8 and cps <= slow_cps_cap and chars >= 2:
            if soft_ratio >= 0.72:
                tags.append("语速放慢、拖长尾音拉腔")
            else:
                tags.append("说话断续、句间停顿或气声明显")
            score = max(score, (2.3 - cps) * 2.6 + (1.2 if is_soft_low else 0.0))
        if tags:
            candidates.append(CueProsody(idx, t0, t1, score, "；".join(tags)))

    candidates.sort(key=lambda item: (-item.score, item.cue_number))
    top_cues = tuple(sorted(candidates[:MAX_CUE_HIGHLIGHTS], key=lambda item: item.cue_number))
    return ProsodySummary(
        overall_kind=overall_kind,
        overall_line=overall_line,
        clip_cps=round(clip_cps, 2),
        voiced_db_median=round(db_med, 2),
        f0_median_hz=round(f0_med, 1),
        f0_iqr_hz=round(f0_iqr, 1),
        spectral_tilt_db=round(tilt_med, 2),
        cues=top_cues,
    )


def _cues_digest(cues: Sequence[TrackCue]) -> str:
    payload = "|".join(f"{float(c['start_s']):.3f}-{float(c['end_s']):.3f}:{c['text']}" for c in cues)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@ensure(lambda cues, result: _valid_summary(cues, result))
def for_clip(ctx: Ctx, cues: Sequence[TrackCue]) -> ProsodySummary | None:
    """Compute (or return cached) prosody summary from Step 2's pre-intro cut media when available."""
    if not cues:
        return None
    source_path = resolve_audio_source(ctx)
    if source_path is None:
        return None
    try:
        st = source_path.stat()
    except OSError:
        return None
    key = (str(source_path), st.st_mtime_ns, st.st_size, _cues_digest(cues))
    if key in _CACHE:
        return _CACHE[key]
    try:
        pcm = decode_audio_16k(source_path)
        summary = analyze_pcm(pcm, cues) if pcm is not None else None
    except ImportError:
        summary = None
    if len(_CACHE) >= 32:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = summary
    return summary


def _cue_lines(summary: ProsodySummary) -> list[str]:
    return [
        f"- 字幕第 {item.cue_number} 句（{item.start_s:.1f}–{item.end_s:.1f}s）：{item.description}"
        for item in summary.cues
    ]


@ensure(lambda summary, result: (result == "") if summary is None else result.startswith(READING_HEAD))
def reading_block(summary: ProsodySummary | None) -> str:
    """Format prosody summary for `title_understanding.reading_background` ("" when unavailable)."""
    if summary is None:
        return ""
    lines = [READING_HEAD, f"- 整体声线：{summary.overall_line}", *_cue_lines(summary)]
    return "\n".join(lines)


@ensure(lambda summary, result: (result == "") if summary is None else result.startswith(WRITER_HEAD))
def writer_block(summary: ProsodySummary | None) -> str:
    """Format prosody summary for `title_understanding.writer_background` ("" when unavailable)."""
    if summary is None:
        return ""
    lines = [WRITER_HEAD, WRITER_NOTE, f"- 整体声线：{summary.overall_line}", *_cue_lines(summary)]
    return "\n".join(lines)
