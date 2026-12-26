"""Step 8 FMR deterministic local audio verification and bound upstream ASR reuse.

Replaces redundant post-burn whole-clip online BCUT/Jianying recognition in normal
production, mid-clip trims, compilations, revisions, and Step 9 repackages (with or
without branding intros) by:
1. Verifying that upstream dictation (`asr/bcut.srt` or `asr/jianying.srt`, or `_trim`
   origin dictation projected across `compilation.json` measured pieces) is interval-bound to this exact clip (`asr/interval.json`, cut window, piece boundaries);
2. Decoding 16 kHz mono PCM from `cut.mp4` (plus local `intro_media` and local recording
   pieces when available) and `final.mp4`, checking duration arithmetic, exact SHA-256 or
   multi-window normalized FFT cross-correlation (`r >= 0.88`, `|offset_error| <= 120 ms`,
   inter-window drift `<= 80 ms`);
3. Shifting the bound `cut`-clock dictation by `intro_offset_ms` onto `final.mp4`'s clock
   for `final_subtitle_audio_gate.capture_local_subtitle_audio_check`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess

import numpy as np

from src.autoslice.base.audio_receipt import (
    LOCAL_WITNESS_BUNDLE_SCHEMA as LOCAL_BUNDLE_SCHEMA,
    LocalPcmVerification as PcmVerificationReport,
    LocalPcmWindow as PcmWindowReport,
    LocalWitnessBundle as LocalWitnessPayload,
    LocalWitnessUtterance as WitnessUtterance,
    UpstreamAsrBinding as UpstreamBindingReport,
)
from src.autoslice.profile.intro_receipt import declared_no_intro

from . import compilation, trim
from .runner import Ctx
from .srt_text import SrtCue, parse_srt
from .state import is_recut_pending
from .transcript_cut_guard import transcript_cut_mismatch

SAMPLE_RATE = 16_000
SEARCH_RADIUS_S = 5.0
MAX_WINDOW_S = 2.0
MIN_CORR_R = 0.88
MIN_PIECE_CORR_R = 0.85
MAX_OFFSET_ERROR_MS = 120.0
MAX_PIECE_OFFSET_ERROR_MS = 150.0
MAX_WINDOW_DRIFT_MS = 80.0
MAX_DURATION_DELTA_MS = 300
MIN_VOICED_STD = 8.0
MIN_WINDOW_VOICED_STD = 80.0


class LocalAudioVerificationError(ValueError):
    """A deterministic local PCM or upstream binding check detected a real mismatch."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def snapshot_witness_files(package: Path) -> dict[str, bytes]:
    """Keep hash-bound A4/A4b witness artifacts in memory before `shutil.rmtree(package)`."""
    if not package.is_dir():
        return {}
    saved: dict[str, bytes] = {}
    for pattern in ("*.subtitle-audio-*", "*.subtitle-audio.*"):
        for p in package.glob(pattern):
            if p.is_file() and not p.is_symlink():
                saved[p.name] = p.read_bytes()
    ev = package / "evidence"
    for name in ("jianying.raw.json", "jianying.witness.srt", "jianying.video.sha256"):
        fp = ev / name
        if fp.is_file() and not fp.is_symlink():
            saved[f"evidence/{name}"] = fp.read_bytes()
    return saved


def restore_witness_files(package: Path, saved: Mapping[str, bytes]) -> None:
    """Restore preserved witness files into a freshly initialized FMR package directory."""
    if not saved or not package.is_dir():
        return
    for rel, payload in saved.items():
        dest = package / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)


def _decode_pcm16k(
    media: Path,
    *,
    label: str,
    start_ms: int | None = None,
    duration_ms: int | None = None,
) -> tuple[bytes, np.ndarray]:
    if not media.is_file() or media.is_symlink():
        raise LocalAudioVerificationError("LOCAL_PCM_MEDIA_MISSING", f"{label} missing or symlink: {media}")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
    if start_ms is not None and start_ms > 0:
        cmd.extend(["-ss", f"{start_ms / 1000.0:.3f}"])
    if duration_ms is not None and duration_ms > 0:
        cmd.extend(["-t", f"{duration_ms / 1000.0:.3f}"])
    # Keep timestamp-only shifts visible when decoding a muxed audio stream.
    cmd.extend(["-i", str(media), "-map", "0:a:0", "-af", f"aresample={SAMPLE_RATE}:async=1:first_pts=0",
                "-f", "s16le", "-ac", "1", "-c:a", "pcm_s16le", "-"])
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LocalAudioVerificationError("LOCAL_PCM_DECODE_FAILED", f"{label} ffmpeg error: {exc}") from exc
    if proc.returncode != 0 or proc.stderr.strip() or len(proc.stdout) < 2:
        err = proc.stderr.decode("utf-8", errors="replace").strip()[-240:]
        raise LocalAudioVerificationError(
            "LOCAL_PCM_DECODE_FAILED",
            f"{label} decode failed (rc={proc.returncode}, bytes={len(proc.stdout)}): {err}",
        )
    usable = len(proc.stdout) - (len(proc.stdout) % 2)
    raw = proc.stdout[:usable]
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float64)
    return raw, samples


def _refine_pcm_peak(template: np.ndarray, search: np.ndarray, peak: int, score: float) -> float:
    """Recheck the same window within half a sample of its integer peak.

    Decoding each file at 16 kHz independently puts a 48 kHz splice on a
    fractional sample. Shift the waveform, not the threshold. Include real
    neighbouring samples so the FFT's periodic boundary lies outside the window.
    The reported lag remains rounded to the nearest PCM sample.
    """
    pad = 256
    end = peak + len(template)
    region = search[max(0, peak - pad):end + pad]
    start = min(peak, pad)
    spectrum = np.fft.rfft(region)
    phase = 2j * np.pi * np.fft.rfftfreq(len(region))
    # Six phases per sample cover thirds (48 kHz) and halves (32 kHz).
    for tick in (-3, -2, -1, 1, 2, 3):
        shifted = np.fft.irfft(spectrum * np.exp(phase * (tick / 6)), n=len(region))
        aligned = shifted[start:start + len(template)]
        if float(np.std(aligned)) > 0:
            score = max(score, float(np.corrcoef(template, aligned)[0, 1]))
    return score


def _ncc_peak(template: np.ndarray, search: np.ndarray) -> tuple[float, int]:
    """Exact normalized Pearson cross-correlation peak via float64 FFT + cumulative energies."""
    length = int(template.shape[0])
    total = int(search.shape[0])
    if length < 160 or total < length:
        return (0.0, 0)
    x0 = template - float(np.mean(template))
    ex = float(np.dot(x0, x0))
    if ex <= 1e-6:
        return (0.0, 0)
    n_fft = 1 << int(math.ceil(math.log2(max(2, total + length - 1))))
    cc = np.fft.irfft(np.fft.rfft(search, n_fft) * np.conj(np.fft.rfft(x0, n_fft)), n_fft)[: total - length + 1]
    cs1 = np.concatenate((np.zeros(1, dtype=np.float64), np.cumsum(search)))
    cs2 = np.concatenate((np.zeros(1, dtype=np.float64), np.cumsum(search * search)))
    sum_y = cs1[length:] - cs1[:-length]
    sum_y2 = cs2[length:] - cs2[:-length]
    var_y = sum_y2 - (sum_y * sum_y) / float(length)
    denom = np.sqrt(ex * np.maximum(var_y, 1e-6))
    scores = np.where(var_y > 1e-6, cc / denom, -1.0)
    best = int(np.argmax(scores))
    score = float(np.clip(scores[best], -1.0, 1.0))
    if score < MIN_CORR_R and var_y[best] > 1e-6:
        score = _refine_pcm_peak(template, search, best, score)
    return score, best


def _select_voiced_windows(samples: np.ndarray) -> list[tuple[str, int, int]]:
    total = int(samples.shape[0])
    if total < int(0.2 * SAMPLE_RATE):
        raise LocalAudioVerificationError("LOCAL_PCM_TOO_SHORT", f"cut audio has only {total} samples")
    edge = min(int(0.35 * SAMPLE_RATE), total // 10)
    # Test each voiced stretch, including gaps between the loudest passages.
    # Equal-sized windows avoid a tiny final fragment at the end of a long clip.
    length = total - 2 * edge
    count = max(1, math.ceil(length / (MAX_WINDOW_S * SAMPLE_RATE)))
    candidates: list[tuple[str, int, int, float]] = []
    for i in range(count):
        lo = edge + i * length // count
        hi = edge + (i + 1) * length // count
        std = float(np.std(samples[lo:hi]))
        candidates.append((f"window-{i + 1}", lo, hi, std))
    chosen: list[tuple[str, int, int]] = [
        (lbl, lo, hi) for lbl, lo, hi, std in candidates if std >= MIN_WINDOW_VOICED_STD
    ]
    if len(chosen) < 2:
        floor = MIN_VOICED_STD if not chosen else 32.0
        above_floor = [(lbl, lo, hi, std) for lbl, lo, hi, std in candidates if std >= floor]
        if above_floor and (not chosen or len(above_floor) >= 2):
            stds_desc = sorted((std for _, _, _, std in above_floor), reverse=True)
            ref_std = stds_desc[1] if (chosen and len(stds_desc) >= 2) else stds_desc[0]
            thresh = max(floor, 0.5 * ref_std)
            chosen = [(lbl, lo, hi) for lbl, lo, hi, std in above_floor if std >= MIN_WINDOW_VOICED_STD or (std >= floor and std >= thresh)]
    if not chosen:
        raise LocalAudioVerificationError("LOCAL_PCM_SILENT", "no voiced window above digital silence floor in cut audio")
    return chosen


def _intro_spec(intro_path: Path) -> tuple[int, Path | None]:
    try:
        raw = json.loads(intro_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LocalAudioVerificationError("INTRO_RECEIPT_UNREADABLE", str(exc)) from exc
    if not isinstance(raw, dict):
        raise LocalAudioVerificationError("INTRO_RECEIPT_UNREADABLE", "intro receipt is not a JSON object")
    if declared_no_intro(raw):
        return (0, None)
    offset = raw.get("intro_offset_ms")
    if type(offset) is not int or offset <= 0:
        raise LocalAudioVerificationError("INTRO_OFFSET_INVALID", f"invalid intro_offset_ms={offset!r}")
    media_str = raw.get("intro_media_path")
    media = Path(media_str) if isinstance(media_str, str) and media_str else None
    if media is not None and (media.is_symlink() or not media.is_file()):
        media = None
    return (offset, media)


def _verify_local_compilation_pieces(
    cut_samples: np.ndarray,
    manifest: compilation.Manifest,
    clip_start_ms: int,
    clip_end_ms: int,
) -> int:
    rec_paths = {r["name"]: Path(r["path"]) for r in manifest["recordings"]}
    if not rec_paths or not all(p.is_file() and not p.is_symlink() for p in rec_paths.values()):
        return 0
    checked = 0
    for piece in manifest["pieces"]:
        lo = max(clip_start_ms, int(piece["compiled_start_ms"]))
        hi = min(clip_end_ms, int(piece["compiled_end_ms"]))
        if hi - lo < 1_200:
            continue
        cut_s0 = round(((lo - clip_start_ms) * SAMPLE_RATE) / 1000.0)
        cut_s1 = min(int(cut_samples.shape[0]), round(((hi - clip_start_ms) * SAMPLE_RATE) / 1000.0))
        excerpt_len = min(int(6.0 * SAMPLE_RATE), cut_s1 - cut_s0)
        if excerpt_len < int(1.0 * SAMPLE_RATE):
            continue
        best_off = 0
        best_std = -1.0
        step_n = max(int(1.0 * SAMPLE_RATE), excerpt_len // 2)
        for off in range(0, max(1, (cut_s1 - cut_s0) - excerpt_len + 1), step_n):
            s_val = float(np.std(cut_samples[cut_s0 + off : cut_s0 + off + excerpt_len]))
            if s_val > best_std:
                best_std, best_off = s_val, off
        if best_std < MIN_VOICED_STD:
            continue
        template = cut_samples[cut_s0 + best_off : cut_s0 + best_off + excerpt_len]
        src_start_ms = int(piece["source_start_ms"]) + (lo - int(piece["compiled_start_ms"])) + round((best_off * 1000.0) / SAMPLE_RATE)
        margin_ms = 1_500
        read_start_ms = max(0, src_start_ms - margin_ms)
        lead_ms = src_start_ms - read_start_ms
        read_dur_ms = round((excerpt_len * 1000.0) / SAMPLE_RATE) + lead_ms + margin_ms
        _raw, rec_samples = _decode_pcm16k(
            rec_paths[piece["recording"]],
            label=f"piece-{piece['index']}",
            start_ms=read_start_ms,
            duration_ms=read_dur_ms,
        )
        corr_r, best_k = _ncc_peak(template, rec_samples)
        err_ms = ((best_k * 1000.0) / SAMPLE_RATE) - float(lead_ms)
        if corr_r < MIN_PIECE_CORR_R or abs(err_ms) > MAX_PIECE_OFFSET_ERROR_MS:
            raise LocalAudioVerificationError(
                "LOCAL_PCM_PIECE_SOURCE_MISMATCH",
                f"piece {piece['index']} vs recording {piece['recording']}: corr_r={corr_r:.4f}, err_ms={err_ms:.1f}",
            )
        checked += 1
    return checked


def verify_local_pcm_alignment(
    cut_local: Path,
    final_video: Path,
    *,
    intro_offset_ms: int,
    intro_media: Path | None = None,
    manifest: compilation.Manifest | None = None,
    clip_start_ms: int = 0,
    clip_end_ms: int = 0,
) -> PcmVerificationReport:
    """Verify decoded 16 kHz mono PCM alignment between `cut_local` (+ optional intro) and `final_video`."""
    cut_raw, cut_samples = _decode_pcm16k(cut_local, label="cut_media")
    final_raw, final_samples = _decode_pcm16k(final_video, label="final_media")
    cut_duration_ms = round((int(cut_samples.shape[0]) * 1000.0) / SAMPLE_RATE)
    final_duration_ms = round((int(final_samples.shape[0]) * 1000.0) / SAMPLE_RATE)
    if clip_end_ms > clip_start_ms and abs(cut_duration_ms - (clip_end_ms - clip_start_ms)) > MAX_DURATION_DELTA_MS:
        raise LocalAudioVerificationError(
            "LOCAL_PCM_DURATION_MISMATCH",
            f"cut={cut_duration_ms}ms vs selected interval {clip_start_ms}..{clip_end_ms}ms",
        )
    if abs(final_duration_ms - (intro_offset_ms + cut_duration_ms)) > MAX_DURATION_DELTA_MS:
        raise LocalAudioVerificationError(
            "LOCAL_PCM_DURATION_MISMATCH",
            f"final={final_duration_ms}ms vs intro({intro_offset_ms}ms)+cut({cut_duration_ms}ms)",
        )
    cut_pcm_sha = "sha256:" + hashlib.sha256(cut_raw).hexdigest()
    final_pcm_sha = "sha256:" + hashlib.sha256(final_raw).hexdigest()
    voiced = _select_voiced_windows(cut_samples)
    exact_match = (intro_offset_ms == 0 and cut_raw == final_raw)
    window_reports: list[PcmWindowReport] = []
    if exact_match:
        for label, c0, c1 in voiced:
            window_reports.append({
                "label": label,
                "cut_start_ms": round((c0 * 1000.0) / SAMPLE_RATE),
                "cut_end_ms": round((c1 * 1000.0) / SAMPLE_RATE),
                "corr_r": 1.0,
                "measured_offset_ms": 0.0,
                "offset_error_ms": 0.0,
            })
    else:
        radius = int(SEARCH_RADIUS_S * SAMPLE_RATE)
        exp_intro_samples = round((intro_offset_ms * SAMPLE_RATE) / 1000.0)
        for label, c0, c1 in voiced:
            exp_pos = exp_intro_samples + c0
            s0 = max(0, exp_pos - radius)
            s1 = min(int(final_samples.shape[0]), exp_pos + (c1 - c0) + radius)
            if s1 - s0 < c1 - c0:
                raise LocalAudioVerificationError(
                    "LOCAL_PCM_WINDOW_OUT_OF_RANGE",
                    f"{label} window [{c0}:{c1}] out of final range (final_samples={int(final_samples.shape[0])})",
                )
            corr_r, best_k = _ncc_peak(cut_samples[c0:c1], final_samples[s0:s1])
            measured_offset_ms = (((s0 + best_k - c0) * 1000.0) / SAMPLE_RATE)
            offset_error_ms = measured_offset_ms - float(intro_offset_ms)
            if corr_r < MIN_CORR_R:
                raise LocalAudioVerificationError(
                    "LOCAL_PCM_CONTENT_MISMATCH",
                    f"{label} window corr_r={corr_r:.4f} < {MIN_CORR_R}",
                )
            if abs(offset_error_ms) > MAX_OFFSET_ERROR_MS:
                raise LocalAudioVerificationError(
                    "LOCAL_PCM_TIMING_SHIFT",
                    f"{label} window offset_error_ms={offset_error_ms:.1f}ms (expected {intro_offset_ms}ms, measured {measured_offset_ms:.1f}ms)",
                )
            window_reports.append({
                "label": label,
                "cut_start_ms": round((c0 * 1000.0) / SAMPLE_RATE),
                "cut_end_ms": round((c1 * 1000.0) / SAMPLE_RATE),
                "corr_r": round(corr_r, 6),
                "measured_offset_ms": round(measured_offset_ms, 2),
                "offset_error_ms": round(offset_error_ms, 2),
            })
    errors = [w["offset_error_ms"] for w in window_reports]
    drift_ms = (max(errors) - min(errors)) if len(errors) >= 2 else 0.0
    if drift_ms > MAX_WINDOW_DRIFT_MS:
        raise LocalAudioVerificationError(
            "LOCAL_PCM_TIMING_DRIFT",
            f"inter-window drift {drift_ms:.1f}ms > {MAX_WINDOW_DRIFT_MS}ms",
        )
    report: PcmVerificationReport = {
        "status": "PASS",
        "actual_media_sha256": _file_sha256(final_video),
        "cut_media_sha256": _file_sha256(cut_local),
        "final_pcm_sha256": final_pcm_sha,
        "cut_pcm_sha256": cut_pcm_sha,
        "intro_offset_ms": intro_offset_ms,
        "cut_duration_ms": cut_duration_ms,
        "final_duration_ms": final_duration_ms,
        "exact_pcm_match": exact_match,
        "min_corr_r": round(min(w["corr_r"] for w in window_reports), 6),
        "max_abs_offset_error_ms": round(max(abs(e) for e in errors), 2),
        "window_drift_ms": round(drift_ms, 2),
        "windows": window_reports,
    }
    if intro_offset_ms > 0:
        if intro_media is not None and intro_media.is_file():
            _iraw, intro_samples = _decode_pcm16k(intro_media, label="intro_media")
            i_len = int(intro_samples.shape[0])
            c0 = max(0, i_len // 6)
            c1 = min(i_len, c0 + min(int(6.0 * SAMPLE_RATE), max(160, i_len - c0)))
            if c1 - c0 >= 160 and float(np.std(intro_samples[c0:c1])) >= MIN_VOICED_STD:
                head_end = min(int(final_samples.shape[0]), round(((intro_offset_ms + 1_500) * SAMPLE_RATE) / 1000.0))
                icorr, ik = _ncc_peak(intro_samples[c0:c1], final_samples[:head_end])
                ierr_ms = (((ik - c0) * 1000.0) / SAMPLE_RATE)
                if icorr < MIN_CORR_R or abs(ierr_ms) > MAX_OFFSET_ERROR_MS:
                    raise LocalAudioVerificationError(
                        "LOCAL_PCM_INTRO_MISMATCH",
                        f"intro waveform mismatch: corr_r={icorr:.4f}, offset_error_ms={ierr_ms:.1f}ms",
                    )
                report["intro_check"] = f"PASS(r={icorr:.4f},err={ierr_ms:.1f}ms)"
            else:
                report["intro_check"] = "PASS_QUIET_INTRO"
        else:
            report["intro_check"] = "MEDIA_NOT_LOCAL_MAIN_OFFSET_VERIFIED"
    if manifest is not None and clip_end_ms > clip_start_ms:
        pieces_checked = _verify_local_compilation_pieces(cut_samples, manifest, clip_start_ms, clip_end_ms)
        if pieces_checked:
            report["piece_checks"] = pieces_checked
    return report


def _check_interval_stamp(
    clip_dir: Path,
    *,
    source_name: str,
    start_ms: int,
    end_ms: int,
    allow_legacy_unstamped: bool,
) -> None:
    stamp_path = clip_dir / "asr/interval.json"
    if not stamp_path.is_file():
        from .lane_rules import asr_roles

        # Match the legacy pair exception in step3_subtitles._fetch_free_asr.
        if allow_legacy_unstamped and (
            all(_load_nonempty_srt(clip_dir / f"asr/{p}.srt") for p in ("bcut", "jianying"))
            or all(_load_nonempty_srt(clip_dir / f"asr/{p}.srt") for p in asr_roles(clip_dir))
        ):
            return
        raise LocalAudioVerificationError("UPSTREAM_ASR_STAMP_MISSING", f"missing {stamp_path}")
    try:
        doc = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LocalAudioVerificationError("UPSTREAM_ASR_STAMP_INVALID", str(exc)) from exc
    if (
        not isinstance(doc, dict)
        or doc.get("source_name") != source_name
        or type(doc.get("start_ms")) is not int
        or doc.get("start_ms") != start_ms
        or type(doc.get("end_ms")) is not int
        or doc.get("end_ms") != end_ms
    ):
        raise LocalAudioVerificationError(
            "UPSTREAM_ASR_INTERVAL_MISMATCH",
            f"asr/interval.json={doc!r} != expected ({source_name!r}, {start_ms}, {end_ms})",
        )


def _load_nonempty_srt(path: Path) -> list[SrtCue] | None:
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        return None
    cues = parse_srt(path.read_text(encoding="utf-8"))
    return cues if cues else None


def resolve_bound_upstream_asr(
    ctx: Ctx, *, manifest: compilation.Manifest | None,
) -> tuple[str, list[SrtCue], UpstreamBindingReport] | None:
    """Return `(upstream_provider, cut_clock_cues, binding_report)` when bound upstream ASR exists.

    Raises `LocalAudioVerificationError` if upstream files exist with a broken/forged interval
    binding; returns `None` only when the clip genuinely has no upstream ASR directory and is
    not a `_trim` clip (e.g. a raw external manual import).
    """
    clip = ctx.state.data["clip"]
    source_name = str(clip["source_name"])
    start_ms, end_ms = int(clip["start_ms"]), int(clip["end_ms"])

    if manifest is not None and manifest.get("kind") == compilation.KIND_TRIM:
        origin_block = manifest.get("origin")
        origin_cid = str(origin_block["cid"]) if origin_block else ""
        if not origin_cid:
            raise LocalAudioVerificationError("TRIM_ORIGIN_MISSING", "compilation.json kind=trim lacks origin.cid")
        if source_name != manifest.get("virtual_source"):
            raise LocalAudioVerificationError(
                "TRIM_VIRTUAL_SOURCE_MISMATCH",
                f"clip source {source_name!r} != compilation virtual_source {manifest.get('virtual_source')!r}",
            )
        if not (0 <= start_ms < end_ms <= int(manifest["duration_ms"]) + compilation.CONCAT_TOLERANCE_MS):
            raise LocalAudioVerificationError(
                "TRIM_CUT_WINDOW_OUT_OF_RANGE",
                f"trim cut {start_ms}..{end_ms} outside compiled duration {manifest['duration_ms']}",
            )
        task_dir = ctx.clip_dir.parent.parent
        origin_state_path = task_dir / "state" / f"{origin_cid}.json"
        origin_dir = task_dir / "clips" / origin_cid
        if not origin_state_path.is_file():
            raise LocalAudioVerificationError("TRIM_ORIGIN_STATE_MISSING", f"missing {origin_state_path}")
        try:
            origin_state = json.loads(origin_state_path.read_text(encoding="utf-8"))
            origin_clip = origin_state["clip"]
            ox_source = str(origin_clip["source_name"])
            ox_start, ox_end = int(origin_clip["start_ms"]), int(origin_clip["end_ms"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise LocalAudioVerificationError("TRIM_ORIGIN_STATE_INVALID", str(exc)) from exc
        _check_interval_stamp(
            origin_dir,
            source_name=ox_source,
            start_ms=ox_start,
            end_ms=ox_end,
            allow_legacy_unstamped=not is_recut_pending(origin_state) and not transcript_cut_mismatch(origin_dir, include_final=False),
        )
        pieces = manifest.get("pieces") or []
        if not pieces:
            raise LocalAudioVerificationError("TRIM_PIECES_EMPTY", "compilation.json has no pieces")
        prev_compiled = 0
        for piece in pieces:
            if piece.get("recording") != ox_source:
                raise LocalAudioVerificationError(
                    "TRIM_PIECE_RECORDING_MISMATCH",
                    f"piece recording {piece.get('recording')!r} != origin source {ox_source!r}",
                )
            ps, pe = int(piece["source_start_ms"]), int(piece["source_end_ms"])
            cs, ce = int(piece["compiled_start_ms"]), int(piece["compiled_end_ms"])
            if not (ox_start - 50 <= ps < pe <= ox_end + 50) or cs != prev_compiled or ce <= cs:
                raise LocalAudioVerificationError(
                    "TRIM_PIECE_INTERVAL_INVALID",
                    f"piece source={ps}..{pe} compiled={cs}..{ce} invalid against origin {ox_start}..{ox_end}",
                )
            prev_compiled = ce
        from .lane_rules import asr_roles

        chosen_provider = ""
        origin_cues: list[SrtCue] | None = None
        for prov in dict.fromkeys((*asr_roles(origin_dir), "jianying", "bcut", "local_xasr")):
            origin_cues = _load_nonempty_srt(origin_dir / f"asr/{prov}.srt")
            if origin_cues is not None:
                chosen_provider = prov
                break
        if origin_cues is None:
            raise LocalAudioVerificationError("TRIM_ORIGIN_ASR_MISSING", f"origin {origin_cid} has no upstream ASR srt")
        windows = [
            (
                (int(p["source_start_ms"]) - ox_start) / 1000.0,
                (int(p["source_start_ms"]) - ox_start + int(p["compiled_end_ms"]) - int(p["compiled_start_ms"])) / 1000.0,
            )
            for p in pieces
        ]
        offset_s = start_ms / 1000.0
        length_s = (end_ms - start_ms) / 1000.0
        mapped: list[SrtCue] = []
        for idx, row in enumerate(trim.moved_bcut(origin_cues, windows), start=1):
            s_val = max(0.0, float(row["start_s"]) - offset_s)
            e_val = min(length_s, float(row["end_s"]) - offset_s)
            if e_val > s_val:
                mapped.append({"id": idx, "start_s": round(s_val, 3), "end_s": round(e_val, 3), "text": str(row["text"])})
        if not mapped:
            raise LocalAudioVerificationError("TRIM_MAPPED_ASR_EMPTY", "no origin ASR cues remain inside trimmed cut window")
        return (
            chosen_provider,
            mapped,
            {
                "status": "BOUND",
                "mode": "trim_inherited",
                "upstream_provider": chosen_provider,
                "source_name": source_name,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "cue_count": len(mapped),
                "origin_cid": origin_cid,
                "piece_count": len(pieces),
            },
        )

    from .lane_rules import asr_roles

    chosen_provider = ""
    cues: list[SrtCue] | None = None
    for prov in dict.fromkeys((*asr_roles(ctx.clip_dir), "jianying", "bcut", "local_xasr")):
        srt_path = ctx.clip_dir / f"asr/{prov}.srt"
        cues = _load_nonempty_srt(srt_path)
        if cues is not None:
            chosen_provider = prov
            break
    if cues is None:
        if (ctx.clip_dir / "asr/interval.json").is_file():
            _check_interval_stamp(
                ctx.clip_dir,
                source_name=source_name,
                start_ms=start_ms,
                end_ms=end_ms,
                allow_legacy_unstamped=False,
            )
        if not ctx.state.data.get("imported") or manifest is not None:
            raise LocalAudioVerificationError("UPSTREAM_ASR_MISSING", "no usable dictation for this production cut")
        return None
    if manifest is not None and source_name != manifest.get("virtual_source"):
        raise LocalAudioVerificationError(
            "COMPILATION_VIRTUAL_SOURCE_MISMATCH",
            f"clip source {source_name!r} != compilation virtual_source {manifest.get('virtual_source')!r}",
        )
    _check_interval_stamp(
        ctx.clip_dir,
        source_name=source_name,
        start_ms=start_ms,
        end_ms=end_ms,
        allow_legacy_unstamped=not is_recut_pending(ctx.state.data) and not transcript_cut_mismatch(ctx.clip_dir, include_final=False),
    )
    if why := transcript_cut_mismatch(ctx.clip_dir, include_final=False):
        raise LocalAudioVerificationError("UPSTREAM_ASR_CUT_OVERRUN", why)
    binding: UpstreamBindingReport = {
        "status": "BOUND",
        "mode": "compilation_clip_asr" if manifest is not None else "clip_asr",
        "upstream_provider": chosen_provider,
        "source_name": source_name,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "cue_count": len(cues),
    }
    if manifest is not None:
        binding["piece_count"] = len(manifest["pieces"])
    return chosen_provider, cues, binding


def _cues_to_shifted_utterances(cues: Sequence[SrtCue], *, intro_offset_ms: int) -> list[WitnessUtterance]:
    out: list[WitnessUtterance] = []
    for cue in cues:
        start = round(float(cue["start_s"]) * 1000.0) + intro_offset_ms
        end = round(float(cue["end_s"]) * 1000.0) + intro_offset_ms
        text = str(cue["text"]).strip()
        if end > start and text:
            out.append({"start_time": start, "end_time": end, "transcript": text, "words": []})
    return out


def build_local_witness_file(
    ctx: Ctx,
    *,
    cut_local: Path,
    final_video: Path,
    intro_path: Path,
) -> Path | None:
    """Write `pkg/local-audio-witness.json` when bound upstream ASR exists (or an error bundle if verification fails).

    Returns `None` only when local PCM between `cut_local` and `final_video` is valid AND no upstream
    ASR exists at all (allowing external/manual fallback).
    """
    out_dir = ctx.clip_dir / "pkg"
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = out_dir / "local-audio-witness.json"
    clip = ctx.state.data["clip"]
    try:
        manifest = compilation.load_manifest(ctx.clip_dir)
        offset_ms, intro_media = _intro_spec(intro_path)
        pcm_report = verify_local_pcm_alignment(
            cut_local,
            final_video,
            intro_offset_ms=offset_ms,
            intro_media=intro_media,
            manifest=manifest,
            clip_start_ms=int(clip["start_ms"]),
            clip_end_ms=int(clip["end_ms"]),
        )
        bound = resolve_bound_upstream_asr(ctx, manifest=manifest)
        if bound is None:
            bundle_path.unlink(missing_ok=True)
            return None
        upstream_provider, cues, binding_report = bound
        utterances = _cues_to_shifted_utterances(cues, intro_offset_ms=offset_ms)
        if not utterances:
            raise LocalAudioVerificationError("UPSTREAM_ASR_UTTERANCES_EMPTY", "upstream ASR produced zero usable utterances")
        payload: LocalWitnessPayload = {
            "schema_version": LOCAL_BUNDLE_SCHEMA,
            "status": "PASS",
            "provider": f"local_pcm_upstream_{upstream_provider}",
            "actual_media_sha256": pcm_report["actual_media_sha256"],
            "final_pcm_sha256": pcm_report["final_pcm_sha256"],
            "intro_offset_ms": offset_ms,
            "local_pcm_verification": pcm_report,
            "upstream_binding": binding_report,
            "utterances": utterances,
        }
    except (LocalAudioVerificationError, compilation.CompilationError) as exc:
        payload = {
            "schema_version": LOCAL_BUNDLE_SCHEMA,
            "status": "REJECTED",
            "error_code": exc.code,
            "error_detail": str(exc)[:400],
        }
    bundle_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bundle_path


def same_audio_recorded_args(
    ctx: Ctx, *, cut_local: Path, final_video: Path, intro_path: Path, existing_args: Sequence[str],
) -> list[str]:
    """Build CLI arguments for `finished_media_review.py check` using local PCM + bound upstream ASR."""
    if any(flag in existing_args for flag in ("--local-audio-witness", "--bcut-recorded")):
        return ["--no-jianying"] if "--no-jianying" not in existing_args and "--jianying-recorded" not in existing_args else []
    witness_file = build_local_witness_file(ctx, cut_local=cut_local, final_video=final_video, intro_path=intro_path)
    out: list[str] = []
    if witness_file is not None:
        out.extend(["--local-audio-witness", str(witness_file)])
        if "--no-jianying" not in existing_args and "--jianying-recorded" not in existing_args:
            out.append("--no-jianying")
    return out


def init_and_check(
    fmr_fn: Callable[..., subprocess.CompletedProcess[str]],
    ctx: Ctx,
    *,
    package: Path,
    member_path: Path,
    cut_local: Path,
    final_video: Path,
    intro_path: Path,
    rev_args: Sequence[str],
) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str] | None]:
    saved = snapshot_witness_files(package)
    if package.exists():
        shutil.rmtree(package)
    init = fmr_fn("init", "--member", str(member_path), "--out-root", str(ctx.clip_dir / "fmr"))
    if init.returncode != 0 or not package.is_dir():
        return init, None
    extra = [*rev_args, *same_audio_recorded_args(ctx, cut_local=cut_local, final_video=final_video, intro_path=intro_path, existing_args=rev_args)]
    if "--local-audio-witness" not in extra:
        restore_witness_files(package, saved)
    check = fmr_fn("check", "--package", str(package), "--tags-from", str(ctx.clip_dir / "tags/tags.json"), *extra)
    return init, check
