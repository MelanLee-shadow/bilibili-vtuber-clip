"""S3-Wide Selective Astra Audio Review, Discrete Gate Laws & VoiceCard Selection.

Pure Python stdlib + numpy (OCI3 ``venv-main`` safe, zero multi-VOD imports).
"""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import re
import subprocess
import urllib.request
import wave
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import cast

import numpy as np

from .. import provider_failure_class as pfc
from . import responses_audio, sound_match
from .single_vod_clause_split import icontract, norm_key, phrase_clauses
from .single_vod_types import (
    AstraAudioSpanPart,
    AstraRemoteCueResult,
    AstraRemoteJobItem,
    AstraReply,
    AstraReviewOutcome,
    CueMeta,
    SingleVodReviewRules,
)

LOGGER = logging.getLogger(__name__)
_INTERNAL_HARD_PUNCT_RE = re.compile(r"[。！？!?]|--")
_TRAILING_NOTE_RE = re.compile(r"(?:\s*[（(][^（）()]*[）)])+\s*$")
_UNCLEAR_MARKERS = ("听不出", "听不清", "无声", "杂音", "无人声", "背景音", "unclear", "inaudible")
_ALLOWED_MATCH_STATUSES: frozenset[str] = frozenset({"exact", "homophone_or_typo", "partial_match"})
_EXACT_OR_HOMO_STATUSES: frozenset[str] = frozenset({"exact", "homophone_or_typo"})


def _finite_or(val: float, default: float) -> float:
    f = float(val)
    return f if math.isfinite(f) else default

# --------------------------------------------------------------------------- Discrete Gate Laws (Haskell-synced)


@icontract.ensure(
    lambda result: result in (
        "SKIP_ALREADY_SPLIT",
        "QUERY_UNCERTAIN",
        "QUERY_SIGN_FLIP",
        "QUERY_MIXED_UNSPLIT",
        "KEEP_S0",
    )
)
def decide_s3_abstention(
    already_split: bool,
    dur_ms: int,
    margin: float,
    raw_host_sign_flip: bool,
    has_internal_hard_punct: bool,
    mixed_voice_group: bool,
    *,
    margin_long: float = 0.75,
    margin_short: float = 0.85,
    short_threshold_s: float = 0.85,
) -> str:
    """Deterministic S3-Wide abstention decision mirroring ``specs/SingleVodGateSpec.hs``."""
    if already_split:
        return "SKIP_ALREADY_SPLIT"
    margin_bp = int(round(max(0.0, min(1.0, _finite_or(margin, 1.0))) * 10000.0))
    short_ms = int(round(max(0.0, _finite_or(short_threshold_s, 0.85)) * 1000.0))
    long_bp = int(round(max(0.0, min(1.0, _finite_or(margin_long, 0.75))) * 10000.0))
    short_bp = int(round(max(0.0, min(1.0, _finite_or(margin_short, 0.85))) * 10000.0))
    tau_bp = long_bp if int(dur_ms) >= short_ms else short_bp
    if margin_bp < tau_bp:
        return "QUERY_UNCERTAIN"
    if raw_host_sign_flip:
        return "QUERY_SIGN_FLIP"
    if has_internal_hard_punct or mixed_voice_group:
        return "QUERY_MIXED_UNSPLIT"
    return "KEEP_S0"


@icontract.ensure(lambda result: np.isfinite(result) and result >= 0.0)
def s3_priority_score(margin: float, raw_host_sign_flip: bool, mixed_unsplit: bool) -> float:
    """Priority score for capping S3-Wide queries at ``B_max`` without dropping clips."""
    m = max(0.0, min(1.0, _finite_or(margin, 1.0)))
    return (1.0 - m) + (0.35 if raw_host_sign_flip else 0.0) + (0.40 if mixed_unsplit else 0.0)


@icontract.ensure(lambda result: result in ("ADOPT_SPEAKER", "REJECT_KEEP_S0"))
def decide_astra_adopt(
    all_statuses_allowed: bool,
    heard_empty_or_unclear: bool,
    runs_agree: bool,
    short_cue: bool,
    sound_share: float,
    match_exact_or_homophone: bool,
    has_valid_speaker: bool,
    acoustic_veto_blocked: bool = False,
    *,
    sound_share_min: float = 0.40,
) -> str:
    """Two-step anti-adsorption verdict mirroring ``specs/SingleVodGateSpec.hs``."""
    if (
        (not all_statuses_allowed)
        or heard_empty_or_unclear
        or (not runs_agree)
        or (not has_valid_speaker)
        or acoustic_veto_blocked
    ):
        return "REJECT_KEEP_S0"
    share_bp = int(round(max(0.0, min(1.0, _finite_or(sound_share, 0.0))) * 10000.0))
    min_bp = int(round(max(0.0, min(1.0, _finite_or(sound_share_min, 0.40))) * 10000.0))
    if short_cue:
        return "ADOPT_SPEAKER" if (share_bp > 0 or match_exact_or_homophone) else "REJECT_KEEP_S0"
    return "ADOPT_SPEAKER" if share_bp >= min_bp else "REJECT_KEEP_S0"


def _has_internal_hard_punct(text: str) -> bool:
    stripped = _TRAILING_NOTE_RE.sub("", str(text or "").strip()).strip()
    if len(stripped) <= 2:
        return False
    return bool(_INTERNAL_HARD_PUNCT_RE.search(stripped[:-1]))


@icontract.ensure(lambda max_lines, result: len(result) <= max(0, int(max_lines)))
def select_s3_candidates(
    cues_meta: Sequence[CueMeta],
    *,
    max_lines: int = 24,
    margin_long: float = 0.75,
    margin_short: float = 0.85,
    short_threshold_s: float = 0.85,
) -> list[int]:
    """Select up to ``max_lines`` cue indices for S3-Wide review, ordered by descending priority."""
    scored: list[tuple[float, int]] = []
    for idx, meta in enumerate(cues_meta):
        dec = decide_s3_abstention(
            already_split=bool(meta.get("already_split", False)),
            dur_ms=int(meta.get("dur_ms", 0)),
            margin=float(meta.get("margin", 1.0)),
            raw_host_sign_flip=bool(meta.get("raw_host_sign_flip", False)),
            has_internal_hard_punct=bool(meta.get("has_internal_hard_punct", False)),
            mixed_voice_group=bool(meta.get("mixed_voice_group", False)),
            margin_long=margin_long,
            margin_short=margin_short,
            short_threshold_s=short_threshold_s,
        )
        if dec in ("QUERY_UNCERTAIN", "QUERY_SIGN_FLIP", "QUERY_MIXED_UNSPLIT"):
            prio = s3_priority_score(
                float(meta.get("margin", 1.0)),
                bool(meta.get("raw_host_sign_flip", False)),
                bool(meta.get("has_internal_hard_punct", False)) or bool(meta.get("mixed_voice_group", False)),
            )
            scored.append((prio, idx))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [idx for _, idx in scored[: max(0, int(max_lines))]]


@icontract.ensure(
    lambda target_idx, allowed_speakers, result: (
        all(target_idx not in v for v in result.values())
        and (allowed_speakers is None or all(k in set(allowed_speakers) for k in result))
    )
)
def select_voice_cards(
    cues_meta: Sequence[CueMeta],
    posteriors: np.ndarray,
    classes: Sequence[str],
    target_idx: int,
    *,
    allowed_speakers: Sequence[str] | None = None,
    max_per_speaker: int = 2,
    pad_ms: int = 200,
) -> dict[str, list[int]]:
    """Pick clean per-speaker VoiceCard cue indices strictly isolated from target padded audio.

    When ``allowed_speakers`` is given, only anchored/enrolled speakers in that set receive
    named VoiceCards (preventing arbitrary labels on unanchored free vMF clusters).
    """
    n = len(cues_meta)
    has_target_bounds = 0 <= target_idx < n and ("start_ms" in cues_meta[target_idx] and "end_ms" in cues_meta[target_idx])
    t_s = int(cues_meta[target_idx].get("start_ms", 0)) - pad_ms if has_target_bounds else 0
    t_e = int(cues_meta[target_idx].get("end_ms", 0)) + pad_ms if has_target_bounds else 0
    allowed_set = {str(s) for s in allowed_speakers} if allowed_speakers is not None else None

    cards: dict[str, list[int]] = {}
    for k, cls_name in enumerate(classes):
        if allowed_set is not None and str(cls_name) not in allowed_set:
            continue
        ranked: list[tuple[float, int]] = []
        for i in range(n):
            if i == target_idx:
                continue
            m = cues_meta[i]
            if bool(m.get("already_split", False)) or bool(m.get("mixed_voice_group", False)):
                continue
            if has_target_bounds and ("start_ms" in m and "end_ms" in m):
                c_s = int(m.get("start_ms", 0)) - pad_ms
                c_e = int(m.get("end_ms", 0)) + pad_ms
                if c_s < t_e and t_s < c_e:
                    continue
                if any(
                    j != i
                    and "start_ms" in cues_meta[j]
                    and "end_ms" in cues_meta[j]
                    and int(cues_meta[j].get("start_ms", 0)) < c_e
                    and c_s < int(cues_meta[j].get("end_ms", 0))
                    for j in range(n)
                ):
                    continue
            d_s = float(m.get("dur_ms", 0)) / 1000.0
            if d_s < 1.1 or d_s > 4.5:
                continue
            min_gap_s = max(0.15, float(pad_ms) / 1000.0)
            if float(m.get("gap_prev_s", 1.0)) < min_gap_s or float(m.get("gap_next_s", 1.0)) < min_gap_s:
                continue
            pk = float(posteriors[i, k])
            if pk < 0.68:
                continue
            ranked.append((pk * (d_s / (d_s + 0.8)), i))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]))
        if ranked:
            cards[str(cls_name)] = [idx for _, idx in ranked[:max_per_speaker]]
    return cards


@icontract.ensure(lambda result: result[0] in ("ADOPT_SPEAKER", "ADOPT_SPLIT", "REJECT_KEEP_S0"))
def verify_and_adopt_astra_reply(
    cue_text: str,
    replies: Sequence[AstraReply],
    valid_speakers: Sequence[str],
    *,
    dur_ms: int = 0,
    ac_max_prob: float = 0.0,
    cpu_speaker: str = "",
    mixed_or_punct: bool = False,
    sound_share_min: float = 0.40,
) -> tuple[str, str]:
    """Verify two-step Astra replies against ``cue_text`` via strict positive allowlist & acoustic veto."""
    if not replies:
        return "REJECT_KEEP_S0", ""
    valid_set = {str(s).strip() for s in valid_speakers if str(s).strip()}
    speakers: list[str] = []
    split_sigs: list[tuple[str, ...]] = []
    min_share = 1.0
    all_statuses_allowed = True
    any_unclear = False
    all_exact_or_homo = True
    all_exact = True

    ck = norm_key(cue_text)
    short_cue = len(ck) <= 2
    n_clauses = len(phrase_clauses(cue_text))

    any_split = False
    all_split = True
    for rep in replies:
        spk = str(rep.get("speaker") or "").strip()
        heard = str(rep.get("actual_heard") or "").strip()
        status = str(rep.get("match_status") or "").strip().lower()
        if status not in _ALLOWED_MATCH_STATUSES:
            all_statuses_allowed = False
        if not heard or any(mk in heard.lower() for mk in _UNCLEAR_MARKERS):
            any_unclear = True
        if status not in _EXACT_OR_HOMO_STATUSES:
            all_exact_or_homo = False
        if status != "exact":
            all_exact = False
        sh = sound_match.share(cue_text, sound_match.sounds(heard)) if heard else 0.0
        min_share = min(min_share, sh)
        speakers.append(spk)
        is_split = bool(rep.get("split", False))
        any_split = any_split or is_split
        all_split = all_split and is_split
        raw_csp = rep.get("clause_speakers")
        if is_split and isinstance(raw_csp, Sequence) and not isinstance(raw_csp, (str, bytes)):
            csp = tuple(str(x).strip() for x in raw_csp)
            split_sigs.append(csp)
        else:
            split_sigs.append(())

    # If ANY run requested a multi-speaker split, handle strictly inside the split branch —
    # NEVER fall through to whole-line ADOPT_SPEAKER on split disagreement or "其他"/"听不出" clause labels.
    if any_split:
        if (
            all_split
            and n_clauses >= 2
            and all(len(sig) == n_clauses for sig in split_sigs)
            and len(set(split_sigs)) == 1
            and len(set(split_sigs[0])) >= 2
            and all(x in valid_set for x in split_sigs[0])
        ):
            verdict = decide_astra_adopt(
                all_statuses_allowed=all_statuses_allowed,
                heard_empty_or_unclear=any_unclear,
                runs_agree=True,
                short_cue=short_cue,
                sound_share=min_share,
                match_exact_or_homophone=all_exact_or_homo,
                has_valid_speaker=True,
                acoustic_veto_blocked=False,
                sound_share_min=sound_share_min,
            )
            if verdict == "ADOPT_SPEAKER":
                return "ADOPT_SPLIT", "|".join(split_sigs[0])
        return "REJECT_KEEP_S0", ""

    runs_agree = len(set(speakers)) == 1 and bool(speakers[0])
    chosen = speakers[0] if runs_agree else ""
    ac_bp = int(round(max(0.0, min(1.0, float(ac_max_prob))) * 10000.0))
    same_as_cpu = bool(cpu_speaker) and (chosen == cpu_speaker)
    veto_blocked = (
        int(dur_ms) >= 1200
        and (not mixed_or_punct)
        and ac_bp >= 9000
        and (not all_exact)
        and (not same_as_cpu)
    )
    verdict = decide_astra_adopt(
        all_statuses_allowed=all_statuses_allowed,
        heard_empty_or_unclear=any_unclear,
        runs_agree=runs_agree,
        short_cue=short_cue,
        sound_share=min_share,
        match_exact_or_homophone=all_exact_or_homo,
        has_valid_speaker=chosen in valid_set,
        acoustic_veto_blocked=veto_blocked,
        sound_share_min=sound_share_min,
    )
    return verdict, (chosen if verdict == "ADOPT_SPEAKER" else "")



# --------------------------------------------------------------------------- S3-Wide Audio Review


_MIN_WAV_BYTES = 1600  # >=50 ms of 16 kHz mono 16-bit PCM (rejects ffmpeg 44-78 B EOF header-only output)


def _extract_wav_b64(media_path: Path, start_ms: int, end_ms: int, pad_ms: int = 200) -> str:
    s_s = max(0.0, (start_ms - pad_ms) / 1000.0)
    dur_s = max(0.25, (end_ms - start_ms + 2 * pad_ms) / 1000.0)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-ss", f"{s_s:.3f}", "-t", f"{dur_s:.3f}", "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, check=False)
    except OSError:
        return ""
    return base64.b64encode(res.stdout).decode("ascii") if (res.returncode == 0 and len(res.stdout) >= _MIN_WAV_BYTES) else ""


@icontract.ensure(lambda result: isinstance(result, str))
def slice_pcm_wav_b64(arr_16k: np.ndarray, start_ms: int, end_ms: int, pad_ms: int = 200) -> str:
    """Encode an in-memory 16 kHz mono float/int waveform slice as base64 WAV."""
    sr = 16000
    arr = np.asarray(arr_16k, dtype=np.float64).reshape(-1)
    if arr.size == 0:
        return ""
    i0 = max(0, int(round((start_ms - pad_ms) * sr / 1000.0)))
    i1 = min(len(arr), int(round((end_ms + pad_ms) * sr / 1000.0)))
    if i1 <= i0 + 160:
        i1 = min(len(arr), i0 + 800)
    seg = arr[i0:i1]
    peak = float(np.max(np.abs(seg))) if seg.size else 0.0
    if peak > 1.05:
        seg = seg / peak
    pcm16 = np.clip(seg * 32767.0, -32768, 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _audio_seconds_and_prompt_from_record(rec: responses_audio.Record) -> tuple[float, str]:
    audio_bytes = 0
    text_parts: list[str] = [str(rec.get("instructions") or "")]
    for turn in rec.get("input") or ():
        for part in turn.get("content") or ():
            if part.get("type") == "input_audio":
                audio_bytes += max(0, int(part.get("bytes", 0)) - 44)
            elif part.get("type") == "input_text":
                text_parts.append(str(part.get("text") or ""))
    return audio_bytes / 32000.0, "\n".join(text_parts)


def _audio_seconds_and_prompt(wire_body: responses_audio.Body) -> tuple[float, str]:
    return _audio_seconds_and_prompt_from_record(responses_audio.record(wire_body))


def _load_auth_tiers() -> dict[str, str]:
    raw = os.environ.get("AUTOSLICE_CPA_GPT_AUTH_TIERS") or os.environ.get("AUTOSLICE_CPA_GEMINI_AUTH_TIERS") or "{}"
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items()}
    except ValueError:
        pass
    return {}


def _check_responses_audio_consumed_record(raw_resp: AstraReply, req_record: responses_audio.Record) -> None:
    usage = raw_resp.get("usage")
    if not isinstance(usage, Mapping):
        return
    audio_s, prompt_text = _audio_seconds_and_prompt_from_record(req_record)
    check = pfc.responses_audio_check(
        dict(usage),
        seconds=audio_s if audio_s > 0.0 else None,
        prompt_text=prompt_text,
    )
    if check.get("verdict") == pfc.NOT_CONSUMED:
        raise RuntimeError(f"{pfc.AUDIO_NOT_CONSUMED}: {check}")


def _check_responses_audio_consumed(raw_resp: AstraReply, wire_body: responses_audio.Body) -> None:
    _check_responses_audio_consumed_record(raw_resp, responses_audio.record(wire_body))


def _default_cpa_post(url: str, api_key: str, wire_body: responses_audio.Body, timeout_s: float = 90.0) -> AstraReply:
    req = urllib.request.Request(
        url,
        data=json.dumps(wire_body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        payload = cast(AstraReply, dict(json.loads(resp.read().decode("utf-8"))))
        _check_responses_audio_consumed(payload, wire_body)
        tier = pfc.route_tier(resp.headers, _load_auth_tiers())
        if tier is not None:
            payload["_key_tier"] = tier
        req_id = str(payload.get("id") or getattr(resp.headers, "get", lambda _k, _d="": "")("x-request-id", "") or "")
        if req_id:
            payload["_request_id"] = req_id
        resp_model = str(payload.get("model") or "")
        if resp_model:
            payload["_response_model"] = resp_model
        return payload


def _astra_instructions(clause_list: Sequence[str]) -> str:
    if len(clause_list) >= 2:
        schema_instr = (
            "Return strict JSON: {\"actual_heard\": str, \"match_status\": str, \"speaker\": str, "
            "\"split\": bool, \"clause_speakers\": [str, ...]}. "
            f"If different speakers say different clauses in the TARGET audio, set \"split\": true and provide "
            f"\"clause_speakers\" with exact length {len(clause_list)} using allowed speakers (or \"其他\"/\"听不出\" if unidentifiable); "
            "otherwise set \"split\": false and \"clause_speakers\": []."
        )
    else:
        schema_instr = "Return strict JSON: {\"actual_heard\": str, \"match_status\": str, \"speaker\": str}."
    return (
        "You are a forensic speaker attribution listener. "
        "Step 1: Independently transcribe what is actually spoken in the TARGET audio into `actual_heard` "
        "(do NOT copy the proposed subtitle or context lines if not spoken; write `听不出` if inaudible). "
        "Step 2: Compare `actual_heard` to the proposed subtitle and set `match_status` to one of "
        "`exact`, `homophone_or_typo`, `partial_match`, or `not_heard`. "
        "Step 3: Using the reference VoiceCards, identify `speaker` from the allowed list; "
        "if the voice does not match any allowed speaker (e.g., external video, game NPC, or unidentifiable voice), "
        "set `speaker` to `其他` or `听不出` instead of guessing a roster name. "
        + schema_instr
    )


def _astra_text_blocks(
    valid_speakers: Sequence[str],
    context_lines: Sequence[str],
    target_text: str,
    clause_list: Sequence[str],
) -> tuple[str, list[str]]:
    head = f"Allowed speakers: {', '.join(valid_speakers)} (or 其他 / 听不出 if voice matches none)"
    tail: list[str] = []
    ctx_clean = [str(line).strip() for line in context_lines if str(line).strip()]
    if ctx_clean:
        tail.append("Context lines (reference only, do NOT copy into actual_heard):\n" + "\n".join(ctx_clean))
    tail.append(f"TARGET proposed subtitle: {target_text}")
    if len(clause_list) >= 2:
        tail.append("TARGET clauses:\n" + "\n".join(f"{ci}. {c}" for ci, c in enumerate(clause_list, 1)))
    return head, tail


@icontract.ensure(lambda model, result: result["model"] == model and result["store"] is False and len(result["input"]) == 1)
def build_astra_review_body(
    *,
    model: str,
    effort: str,
    target_text: str,
    target_wav_b64: str,
    voice_card_clips: Mapping[str, Sequence[tuple[str, str]]],
    valid_speakers: Sequence[str],
    context_lines: Sequence[str] = (),
    clauses: Sequence[str] = (),
    max_output_tokens: int = 900,
) -> responses_audio.Body:
    """Build a CPA ``/v1/responses`` audio request using ``responses_audio.body``."""
    clause_list = [str(c).strip() for c in clauses if str(c).strip()]
    head, tail = _astra_text_blocks(valid_speakers, context_lines, target_text, clause_list)
    parts: list[dict[str, str]] = [{"type": "input_text", "text": head}]
    for spk, clips in voice_card_clips.items():
        for idx, (card_txt, card_b64) in enumerate(clips, 1):
            parts.append({"type": "input_text", "text": f"VoiceCard [{spk}] #{idx}: {card_txt}"})
            parts.append({"type": "input_audio", "audio_url": f"data:audio/wav;base64,{card_b64}"})
    parts.extend({"type": "input_text", "text": t} for t in tail)
    parts.append({"type": "input_audio", "audio_url": f"data:audio/wav;base64,{target_wav_b64}"})
    return responses_audio.body(
        model=model,
        instructions=_astra_instructions(clause_list),
        effort=effort,
        max_output_tokens=max_output_tokens,
        content=parts,
    )


def _context_lines_for_cue(cues_meta: Sequence[CueMeta], idx: int) -> list[str]:
    return [
        f"[{'prev-' + str(idx - ci) if ci < idx else 'next+' + str(ci - idx)}] {ct}"
        for ci in range(max(0, idx - 2), min(len(cues_meta), idx + 3))
        if ci != idx and (ct := str(cues_meta[ci].get("text") or "").strip())
    ]


def _build_remote_job_item(
    *,
    idx: int,
    runs: int,
    model: str,
    effort: str,
    cues_meta: Sequence[CueMeta],
    card_map: Mapping[str, Sequence[int]],
    valid_speakers: Sequence[str],
    max_output_tokens: int = 900,
    pad_ms: int = 200,
) -> AstraRemoteJobItem:
    meta = cues_meta[idx]
    target_text = str(meta.get("text") or "")
    clause_list = [c[0].strip() for c in phrase_clauses(target_text) if c[0].strip()]
    head, tail = _astra_text_blocks(valid_speakers, _context_lines_for_cue(cues_meta, idx), target_text, clause_list)
    parts: list[AstraAudioSpanPart] = [{"type": "input_text", "text": head}]
    for spk, idxs in card_map.items():
        for card_no, ci in enumerate(idxs, 1):
            cm = cues_meta[ci]
            parts.append({
                "type": "input_audio_span",
                "label": f"VoiceCard [{spk}] #{card_no}: {str(cm.get('text') or '')}",
                "start_ms": int(cm.get("start_ms", 0)),
                "end_ms": int(cm.get("end_ms", 0)),
                "pad_ms": pad_ms,
                "role": "card",
            })
    parts.extend({"type": "input_text", "text": t} for t in tail)
    parts.append({
        "type": "input_audio_span",
        "start_ms": int(meta.get("start_ms", 0)),
        "end_ms": int(meta.get("end_ms", 0)),
        "pad_ms": pad_ms,
        "role": "target",
    })
    return {
        "idx": idx,
        "runs": runs,
        "model": model,
        "effort": effort,
        "instructions": _astra_instructions(clause_list),
        "max_output_tokens": max_output_tokens,
        "content": parts,
    }


def _finalize_cue_outcome(
    meta: CueMeta,
    replies: Sequence[AstraReply],
    classes: Sequence[str],
    *,
    runs: int,
    sound_share_min: float,
    req_record: responses_audio.Record | None = None,
    last_err: str = "",
) -> AstraReviewOutcome:
    mixed_or_punct = bool(meta.get("mixed_voice_group", False)) or bool(meta.get("has_internal_hard_punct", False))
    if len(replies) < runs:
        verdict, payload_str = "REJECT_KEEP_S0", ""
    else:
        verdict, payload_str = verify_and_adopt_astra_reply(
            str(meta.get("text") or ""),
            replies,
            classes,
            dur_ms=int(meta.get("dur_ms", 0)),
            ac_max_prob=float(meta.get("ac_max_prob", 0.0)),
            cpu_speaker=str(meta.get("cpu_speaker") or ""),
            mixed_or_punct=mixed_or_punct,
            sound_share_min=sound_share_min,
        )
    out_item: AstraReviewOutcome = {
        "verdict": verdict,
        "speaker": payload_str if verdict == "ADOPT_SPEAKER" else "",
        "runs": len(replies),
    }
    if req_record is not None:
        out_item["request_record"] = req_record
    if verdict == "ADOPT_SPLIT" and payload_str:
        out_item["clause_speakers"] = payload_str.split("|")
    if last_err:
        out_item["error"] = last_err
    return out_item


def _review_remote_batch(
    cands: Sequence[int],
    cues_meta: Sequence[CueMeta],
    posteriors: np.ndarray,
    classes: Sequence[str],
    *,
    model: str,
    effort: str,
    runs: int,
    sound_share_min: float,
    allowed_card_speakers: Sequence[str] | None,
    remote_batch_fn: Callable[[Sequence[AstraRemoteJobItem]], Mapping[int, AstraRemoteCueResult]],
) -> dict[int, AstraReviewOutcome]:
    job_items = [
        _build_remote_job_item(
            idx=idx, runs=runs, model=model, effort=effort, cues_meta=cues_meta,
            card_map=select_voice_cards(cues_meta, posteriors, classes, idx, allowed_speakers=allowed_card_speakers),
            valid_speakers=classes,
        )
        for idx in cands
    ]
    try:
        batch_out = remote_batch_fn(job_items)
    except Exception as exc:  # noqa: BLE001 - fatal remote error must be disclosed, never silently dropped
        err = f"{type(exc).__name__}: {str(exc)[:240]}"
        LOGGER.warning("S3-Wide remote batch failed: %s", err)
        return {idx: {"verdict": "REJECT_KEEP_S0", "speaker": "", "runs": 0, "error": err} for idx in cands}
    outcomes: dict[int, AstraReviewOutcome] = {}
    for idx in cands:
        res = batch_out.get(idx) or {}
        req_rec = res.get("request_record")
        last_err = str(res.get("error") or "")
        replies: list[AstraReply] = []
        for raw in res.get("replies") or ():
            try:
                if req_rec is not None:
                    _check_responses_audio_consumed_record(raw, req_rec)
                parsed = _parse_astra_json(raw)
                if parsed:
                    replies.append(parsed)
                elif not last_err:
                    last_err = "S3_WIDE_PARSE_FAILED: reply contained no valid JSON object"
            except Exception as exc:  # noqa: BLE001 - malformed or audio-stripped reply falls back to S0
                last_err = f"{type(exc).__name__}: {str(exc)[:160]}"
                LOGGER.warning("S3-Wide Astra reply validation error on cue %d: %s", idx, last_err)
        outcomes[idx] = _finalize_cue_outcome(
            cues_meta[idx], replies, classes, runs=runs, sound_share_min=sound_share_min,
            req_record=req_rec, last_err=last_err,
        )
    return outcomes


def _parse_astra_json(raw_resp: AstraReply) -> AstraReply:
    if "actual_heard" in raw_resp and ("speaker" in raw_resp or "clause_speakers" in raw_resp):
        return cast(AstraReply, dict(raw_resp))
    text = str(raw_resp.get("output_text") or "")
    if not text:
        for item in raw_resp.get("output") or ():
            for c in item.get("content") or ():
                if c.get("type") in ("output_text", "text"):
                    text += str(c.get("text") or "")
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
        return cast(AstraReply, parsed) if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


@icontract.ensure(lambda cues_meta, result: all(0 <= k < len(cues_meta) for k in result))
def review_s3_wide_astra(
    *,
    cues_meta: Sequence[CueMeta],
    posteriors: np.ndarray,
    classes: Sequence[str],
    review_cfg: SingleVodReviewRules,
    audio_slice_fn: Callable[[int, int], str] | None = None,
    requester: Callable[[responses_audio.Body], AstraReply] | None = None,
    allowed_card_speakers: Sequence[str] | None = None,
    remote_batch_fn: Callable[[Sequence[AstraRemoteJobItem]], Mapping[int, AstraRemoteCueResult]] | None = None,
    unavailable_error: str = "",
) -> dict[int, AstraReviewOutcome]:
    """Run S3-Wide selective two-step anti-adsorption review on capped high-priority cues."""
    if not bool(review_cfg.get("enabled", False)):
        return {}
    max_lines = int(review_cfg.get("max_lines", 24))
    runs = max(1, int(review_cfg.get("runs", 2)))
    model = str(review_cfg.get("model", "gpt-6.3-astra"))
    effort = str(review_cfg.get("effort", "medium"))
    margin_long = float(review_cfg.get("margin_long", 0.75))
    margin_short = float(review_cfg.get("margin_short", 0.85))
    short_threshold_s = float(review_cfg.get("short_threshold_s", 0.85))
    sound_share_min = float(review_cfg.get("sound_share_min", 0.40))
    cands = select_s3_candidates(
        cues_meta,
        max_lines=max_lines,
        margin_long=margin_long,
        margin_short=margin_short,
        short_threshold_s=short_threshold_s,
    )
    if not cands:
        return {}
    if remote_batch_fn is not None:
        return _review_remote_batch(
            cands, cues_meta, posteriors, classes,
            model=model, effort=effort, runs=runs, sound_share_min=sound_share_min,
            allowed_card_speakers=allowed_card_speakers, remote_batch_fn=remote_batch_fn,
        )
    if audio_slice_fn is None or requester is None:
        err = unavailable_error or "S3_WIDE_UNAVAILABLE: review enabled without media-host runner or local requester"
        LOGGER.warning("S3-Wide review unavailable for %d candidate cue(s): %s", len(cands), err)
        return {idx: {"verdict": "REJECT_KEEP_S0", "speaker": "", "runs": 0, "error": err} for idx in cands}

    outcomes: dict[int, AstraReviewOutcome] = {}
    for idx in cands:
        meta = cues_meta[idx]
        target_b64 = audio_slice_fn(int(meta.get("start_ms", 0)), int(meta.get("end_ms", 0)))
        if not target_b64:
            outcomes[idx] = {"verdict": "REJECT_KEEP_S0", "speaker": "", "runs": 0, "error": "S3_WIDE_SLICE_FAILED: empty target audio slice"}
            continue
        card_map = select_voice_cards(cues_meta, posteriors, classes, idx, allowed_speakers=allowed_card_speakers)
        card_clips: dict[str, list[tuple[str, str]]] = {}
        for spk, idxs in card_map.items():
            for ci in idxs:
                b64 = audio_slice_fn(int(cues_meta[ci].get("start_ms", 0)), int(cues_meta[ci].get("end_ms", 0)))
                if b64:
                    card_clips.setdefault(spk, []).append((str(cues_meta[ci].get("text") or ""), b64))
        target_text = str(meta.get("text") or "")
        wire_body = build_astra_review_body(
            model=model, effort=effort, target_text=target_text, target_wav_b64=target_b64,
            voice_card_clips=card_clips, valid_speakers=classes,
            context_lines=_context_lines_for_cue(cues_meta, idx),
            clauses=[c[0] for c in phrase_clauses(target_text)],
        )
        replies: list[AstraReply] = []
        last_err = ""
        for _ in range(runs):
            try:
                raw = requester(wire_body)
                _check_responses_audio_consumed(raw, wire_body)
                parsed = _parse_astra_json(raw)
                if parsed:
                    replies.append(parsed)
                elif not last_err:
                    last_err = "S3_WIDE_PARSE_FAILED: reply contained no valid JSON object"
            except Exception as exc:  # noqa: BLE001 - transient error must fall back to S0, never crash step 4
                last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                LOGGER.warning("S3-Wide Astra review error on cue %d: %s", idx, last_err)
        outcomes[idx] = _finalize_cue_outcome(
            meta, replies, classes, runs=runs, sound_share_min=sound_share_min,
            req_record=responses_audio.record(wire_body), last_err=last_err,
        )
    return outcomes
