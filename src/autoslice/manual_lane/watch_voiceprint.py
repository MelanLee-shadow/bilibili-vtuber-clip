"""Open-set CAM++ enrollment cosine & MOSS diarization fusion for watched-video speaker attribution."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import channel, speaker_v8
from . import step4_other_voices as ov

if TYPE_CHECKING:
    from .runner import Ctx
    from .srt_text import SrtCue

OPEN_SET_COS_GAP = 0.25  # open-set CAM++ cosine drop below confirmed host voiceprint that exposes an OOD voice


def video_rows(decided: Sequence[speaker_v8.SpeakerDecision], route: str) -> list[speaker_v8.SpeakerDecision]:
    """Initial per-cue speaker rows for a clip with played-video or synced-lyric voices."""
    out: list[speaker_v8.SpeakerDecision] = []
    for d in decided:
        维护者 = d.get("source") == "维护者"
        why = ("维护者 标注" if 维护者 else speaker_v8.NO_WORKSPACE if d.get("voiceprint_missing") else
               f"v8 {channel.HOST}概率 {d.get('host_prob')}")
        out.append(cast(speaker_v8.SpeakerDecision,
                        dict(d, v8_speaker=d["speaker"], clusters={}, label_from="v8", review_route=route,
                             speaker_confidence="高" if 维护者 else "低", speaker_why=why)))
    return out


def video_moss_evidence(
    ctx: Ctx,
    final_cues: Sequence[SrtCue],
    fused: list[speaker_v8.SpeakerDecision],
    *,
    v8_configured_fn: Callable[[], bool],
    local_fn: Callable[[Ctx, str], Path],
    optional_json_fn: Callable[[Path, str], Any],
    moss_names_fn: Callable[[Ctx, list[Any]], dict[str, speaker_v8.ClusterName] | None],
) -> tuple[dict[int, str], str]:
    """Use whole-clip MOSS diarization + open-set CAM++ enrollment cosine (cluster-level and per-cue `host_cos`)
    to inform watched-video speaker review and override closed-set 3-female v8 false ties/positives on OOD voices."""
    if not v8_configured_fn():
        return {}, ""
    cues: list[speaker_v8.MillisecondSpan] = [
        {"start_ms": round(c["start_s"] * 1000), "end_ms": round(c["end_s"] * 1000)} for c in final_cues]
    doc = optional_json_fn(local_fn(ctx, "witness/moss.json"), "分人证据 witness/moss.json") or {}
    segs = [s for s in doc.get("segments") or [] if s.get("speaker")] if doc.get("status") == "OK" else []
    named = moss_names_fn(ctx, segs) if len({str(s["speaker"]) for s in segs}) >= 2 else None
    if named and (not all("cos" in v for v in named.values())
                  or {v["speaker"] for v in named.values()} != {speaker_v8.HOST, speaker_v8.GUEST_LABEL}):
        named = None
    assigned = speaker_v8.cue_clusters(cues, segs, named) if named else [None] * len(cues)
    host_samples = sorted(
        float(r["host_cos"]) for r in fused
        if type(r.get("host_cos")) in (int, float) and (int(r["end_ms"]) - int(r["start_ms"])) >= 1000
        and float(r.get("host_prob") or 0.0) >= 0.80 and not float(r.get("on_screen") or 0.0)
    )
    moss_host_cos: float | None = (
        max(float(v["cos"]) for v in named.values() if v["speaker"] == speaker_v8.HOST) if named else None
    )
    cue_ref_cos: float | None = (
        host_samples[len(host_samples) // 2] if host_samples and host_samples[len(host_samples) // 2] >= 0.35 else moss_host_cos
    )
    ref_host_cos: float | None = moss_host_cos if moss_host_cos is not None else cue_ref_cos
    notes: dict[int, str] = {}
    broken = 0
    for i, (cue, row, cc) in enumerate(zip(cues, fused, assigned, strict=True)):
        c0, c1 = int(cue["start_ms"]), int(cue["end_ms"])
        cue_cos = float(row["host_cos"]) if type(row.get("host_cos")) in (int, float) else None
        cue_cos_min = float(row["host_cos_min"]) if type(row.get("host_cos_min")) in (int, float) else cue_cos
        cue_cos_max = float(row["host_cos_max"]) if type(row.get("host_cos_max")) in (int, float) else cue_cos
        note_parts: list[str] = []
        if cue_cos is not None:
            note_parts.append(f"本句开集声纹余弦 {cue_cos:.2f}" + (f"（主播单句参考 {cue_ref_cos:.2f}）" if cue_ref_cos is not None else ""))
        if (cue_cos_min is not None and cue_cos_max is not None
                and cue_cos_min < 0.20 and cue_cos_max >= 0.30 and cue_cos_max - cue_cos_min >= 0.20):
            note_parts.append(f"句内分块声纹跨度 {cue_cos_min:.2f}→{cue_cos_max:.2f}（兼有非主播与主播两段声源）")
        w_cos: float | None = None
        if named and cc is not None:
            overlaps = sorted(
                (max(c0, int(sg["start_ms"])), min(c1, int(sg["end_ms"])), named[str(sg["speaker"])]["speaker"], float(named[str(sg["speaker"])]["cos"]))
                for sg in segs if str(sg.get("speaker") or "") in named and min(c1, int(sg["end_ms"])) > max(c0, int(sg["start_ms"]))
            )
            if overlaps:
                if row.get("source") != "维护者":
                    row["clusters"] = {"moss": cc["speaker"]}
                whos = {w for _, _, w, _ in overlaps}
                if len(whos) == 1:
                    only_who = next(iter(whos))
                    w_cos = sum((s1 - s0) * c for s0, s1, _, c in overlaps) / sum(s1 - s0 for s0, s1, _, _ in overlaps)
                    note_parts.append(
                        f"MOSS分簇声纹：{only_who}（簇余弦 {w_cos:.2f} vs 主播簇 {ref_host_cos:.2f}）"
                        if only_who == speaker_v8.GUEST_LABEL and ref_host_cos is not None
                        else f"MOSS分簇声纹：{only_who}（簇余弦 {w_cos:.2f}）"
                    )
                else:
                    merged: list[list[int | str]] = []
                    for s0, s1, w, _ in overlaps:
                        if merged and merged[-1][2] == w and s0 <= int(merged[-1][1]) + 50:
                            merged[-1][1] = max(int(merged[-1][1]), s1)
                        else:
                            merged.append([s0, s1, w])
                    parts = "、".join(f"{(int(a) - c0) / 1000:.1f}–{(int(b) - c0) / 1000:.1f}s {w}" for a, b, w in merged)
                    g_ov = [(s1 - s0, c) for s0, s1, w, c in overlaps if w == speaker_v8.GUEST_LABEL]
                    g_cos = sum(d * c for d, c in g_ov) / sum(d for d, _ in g_ov)
                    note_parts.append(f"MOSS句内分段：{parts}（非主播簇余弦 {g_cos:.2f} vs 主播簇 {ref_host_cos:.2f}）")
        if note_parts:
            notes[i] = "；".join(note_parts)
        if row.get("source") == "维护者" or row.get("voiceprint_missing") or row.get("unshown"):
            continue
        moss_pure_guest = bool(cc is not None and cc["speaker"] == speaker_v8.GUEST_LABEL and speaker_v8.HOST not in cc["ms"])
        ood_moss = bool(moss_pure_guest and (
            row.get("v8_mid") == "tie"
            or (ref_host_cos is not None and w_cos is not None and ref_host_cos - w_cos >= OPEN_SET_COS_GAP)
        ))
        ood_cue_cos = bool(
            cc is None and (c1 - c0) >= 1000 and cue_ref_cos is not None and cue_cos_max is not None
            and cue_cos_max < 0.22 and cue_ref_cos - cue_cos_max >= 0.20
        )
        if ood_moss or ood_cue_cos:
            row["speaker"] = speaker_v8.GUEST_LABEL
            row["v8_mid"] = ""
            row["label_from"] = "moss" if ood_moss else "campp_cos"
            tag = "MOSS分簇声纹非主播" if ood_moss else f"开集声纹余弦偏低({cue_cos:.2f})"
            row["speaker_why"] = f"{row['speaker_why']}；{tag}" if row.get("speaker_why") else tag
            broken += 1
    if not named and not broken and not notes:
        return {}, ""
    summary = ("，".join(f"{k}→{v['speaker']}（余弦 {v['cos']}）" for k, v in sorted(named.items()))
               if named else f"单句开集声纹参考余弦 {ref_host_cos:.2f}" if ref_host_cos is not None else "单句开集声纹")
    return notes, f"被看视频开集声纹：{summary}；纠偏 v8 闭集平局/误判 {broken} 句"


def render_video_prompt(
    ctx: Ctx,
    fused: Sequence[speaker_v8.SpeakerDecision],
    asked: Sequence[int],
    final_cues: Sequence[SrtCue],
    frames: Mapping[int, Sequence[ov.FrameReading]],
    *,
    moss_notes: Mapping[int, str] | None,
    voice_tie_fn: Callable[[speaker_v8.SpeakerDecision], bool],
    flat_fn: Callable[[str], str],
    context_lines_fn: Callable[[Ctx], tuple[str, str]],
    render_fn: Callable[..., str],
) -> str:
    lines = "\n".join(f"{i + 1} [{'?' if voice_tie_fn(r) else r['speaker']}] {flat_fn(final_cues[i]['text'])}"
                      for i, r in enumerate(fused))
    pending = "\n".join(ov.evidence_line(i, flat_fn(final_cues[i]["text"]), frames.get(i, []), fused[i].get("host_prob"),
                                         "打平" if voice_tie_fn(fused[i]) else fused[i]["speaker"],
                                         unshown=str(fused[i].get("unshown") or ""),
                                         moss_note=(moss_notes or {}).get(i, "")) for i in asked)
    names, fans = context_lines_fn(ctx)
    return render_fn("speaker_video.md", host=speaker_v8.HOST, guest=speaker_v8.GUEST_LABEL, lines=lines,
                     pending=pending, names=names, fans=fans)
