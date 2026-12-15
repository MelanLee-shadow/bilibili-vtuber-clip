"""A4 subtitle-audio witness and optional A4b second witness for finished-media review."""

from __future__ import annotations
from typing import TYPE_CHECKING

import tempfile
from pathlib import Path
from typing import Any, Callable

from .common import FAIL, FLAG, PASS, FmrError, evidence_ref, file_sha, load_json, row, write_json

if TYPE_CHECKING:
    from .checks import Context


Provider = tuple[str, str, Callable[[bytes], Any], Callable[[Any], str]]
A4_PROVIDER_FAILED = "FINAL_SUBTITLE_AUDIO_BCUT_FAILED"     # the recogniser gave no witness (final_subtitle_audio_gate)


def audio_witness(
    ctx: Context,
    *,
    intro_offset_ms: Callable[[Context], int],
    latin_names: Callable[[], list[str]],
    fallback_order: Callable[[Context], list[Provider]],
    failure_code: Callable[[str], str],
) -> dict[str, Any]:
    """Verify subtitle-audio timing locally from bound upstream evidence, or fall back to single-provider ASR."""
    from src.autoslice.final_subtitle_audio_gate import (
        ALLOWED_PROVIDERS,
        FinalSubtitleAudioGateAdapters,
        FinalSubtitleAudioGateError,
        VERIFICATION_ONLINE_FALLBACK,
        _default_extract_audio,
        _load_cache,
        build_unavailable_audio_correspondence,
        capture_final_subtitle_audio_check,
        capture_local_subtitle_audio_check,
        validate_final_subtitle_audio_check,
    )
    from src.autoslice.witness_disagreement import find_witness_disagreements

    try:
        offset = intro_offset_ms(ctx)
    except FmrError as exc:
        return row("A4", FAIL, [str(exc).split(":")[0]])
    video_sha = file_sha(ctx.files["video"])
    masked = latin_names()
    record: Any = {
        "burned_preview": {
            "status": "BURNED", "path": str(ctx.files["video"]), "burned_sha256": video_sha,
            "branding_intro": {"intro_offset_ms": offset},
        },
        "artifact_hashes": {"burned_video_sha256": video_sha},
    }
    local_bundle = getattr(ctx.adapters, "local_witness", None)
    try:
        if local_bundle is not None:
            capture_local_subtitle_audio_check(
                record, ctx.files["srt"], ctx.root, ctx.cid, bundle=local_bundle, masked_writings=masked)
            validate_final_subtitle_audio_check(
                record, ctx.files["srt"], ctx.files["video"], ctx.root, candidate_id=ctx.cid)
        else:
            cached = _load_cache(
                record,
                candidate_id=ctx.cid,
                final_srt=ctx.files["srt"],
                actual_media=ctx.files["video"],
                output_dir=ctx.root,
                expected_intro=offset,
                masked_writings=masked,
                allowed_providers=ALLOWED_PROVIDERS,
            )
            if cached is not None:
                capture_final_subtitle_audio_check(
                    record, ctx.files["srt"], ctx.root, ctx.cid,
                    masked_writings=masked, cache_providers=ALLOWED_PROVIDERS)
                validate_final_subtitle_audio_check(
                    record, ctx.files["srt"], ctx.files["video"], ctx.root, candidate_id=ctx.cid)
            else:
                gate_adapter = getattr(ctx.adapters, "gate", None)
                extract = gate_adapter.extract_audio if gate_adapter is not None else _default_extract_audio
                ctx.root.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=f".{ctx.cid}.subtitle-audio-", dir=ctx.root) as tmp:
                    audio_file = Path(tmp) / "input.mp3"
                    extract(ctx.files["video"], audio_file)
                    if not audio_file.is_file():
                        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_EXTRACTION_FAILED: missing extracted mp3")
                    audio_bytes = audio_file.read_bytes()
                providers = fallback_order(ctx)
                attempted: list[str] = []
                provider_errors: list[str] = []
                succeeded = False
                for prov_name, prov_route, fn, to_srt_fn in providers:
                    attempted.append(prov_name)
                    one_adapter = FinalSubtitleAudioGateAdapters(
                        extract_audio=extract,
                        transcribe_bcut=fn,
                        to_srt=to_srt_fn,
                    )
                    try:
                        capture_final_subtitle_audio_check(
                            record, ctx.files["srt"], ctx.root, ctx.cid,
                            adapters=one_adapter,
                            masked_writings=masked,
                            provider=prov_name,
                            provider_route=prov_route,
                            verification_mode=VERIFICATION_ONLINE_FALLBACK,
                            preextracted_audio=audio_bytes,
                        )
                        succeeded = True
                        break
                    except FinalSubtitleAudioGateError as exc:
                        if A4_PROVIDER_FAILED not in str(exc):
                            raise
                        provider_errors.append(f"{prov_name}: {exc}")
                if not succeeded:
                    # Media extraction/decoding succeeded, and every attempted online ASR provider was unavailable:
                    # preserve an explicit UNAVAILABLE correspondence in record.json so the package can enter review,
                    # while automatic publishing remains hard-blocked.
                    ctx.record["subtitle_audio_correspondence"] = build_unavailable_audio_correspondence(
                        candidate_id=ctx.cid,
                        output_dir=ctx.root,
                        actual_media=ctx.files["video"],
                        final_srt=ctx.files["srt"],
                        intro_offset_ms=offset,
                        providers_attempted=attempted,
                        errors=provider_errors,
                    )
                    ctx.record.setdefault("artifact_hashes", {}).update(record["artifact_hashes"])
                    ctx.record["_burned_preview"] = record["burned_preview"]
                    joined_err = "; ".join(provider_errors) or A4_PROVIDER_FAILED
                    return row("A4", FAIL, ["FMR_A4_AUDIO_WITNESS_UNAVAILABLE"],
                               error=joined_err[:400], providers_attempted=attempted,
                               auto_publish_allowed=False)
                validate_final_subtitle_audio_check(
                    record, ctx.files["srt"], ctx.files["video"], ctx.root, candidate_id=ctx.cid)
    except (FinalSubtitleAudioGateError, ValueError, OSError) as exc:
        return row("A4", FAIL, [failure_code(str(exc))], error=str(exc)[:400])
    evidence = record["subtitle_audio_correspondence"]
    ctx.record["subtitle_audio_correspondence"] = evidence
    ctx.record.setdefault("artifact_hashes", {}).update(record["artifact_hashes"])
    ctx.record["_burned_preview"] = record["burned_preview"]
    witness = Path(evidence["witness_srt_path"])
    noms = find_witness_disagreements(
        ctx.text("srt"), witness.read_text(encoding="utf-8"), intro_offset_ms=offset)
    prov_tag = str(evidence.get("provider") or "bcut")
    for nom in noms:
        ctx.nominations["j1"].append({
            "ref": f"{prov_tag}:{nom['nomination_id']}", "source": f"{prov_tag.upper()}_WITNESS",
            "cue_index": nom["cue_index"], "final_span": nom["final_span"],
            "witness_span": nom["witness_span"],
        })
    # Anchors not covering start/middle/end without a contradiction do not fail A4 (anchor_timing_verdict); the
    # reviewer hears the uncovered stretch.
    thin = evidence.get("status") == "INSUFFICIENT"
    return row("A4", FLAG if thin else PASS, ["FMR_A4_ANCHORS_INSUFFICIENT"] if thin else [],
               witness_status=evidence.get("status"), provider=prov_tag,
               verification_mode=evidence.get("verification_mode"),
               nomination_count=len(noms), intro_offset_ms=offset)


def jianying_witness(ctx: Context, *, intro_offset_ms: Callable[[Context], int]) -> dict[str, Any]:
    if not getattr(ctx.adapters, "use_jianying", True):
        return row("A4b", "SKIPPED_DISABLED", ["FMR_A4B_DISABLED"])
    # Normal production and online fallback never send a redundant second whole-clip online ASR request;
    # A4b runs only when an explicit recorded jianying fixture/callable was supplied or cached on disk.
    if ctx.record.get("subtitle_audio_correspondence", {}).get("provider") == "jianying":
        return row("A4b", "SKIPPED_DISABLED", ["FMR_A4B_DISABLED"])
    jy_fn = getattr(ctx.adapters, "jianying", None)
    vsha = file_sha(ctx.files["video"])
    raw_p, sha_p = ctx.evidence / "jianying.raw.json", ctx.evidence / "jianying.video.sha256"
    has_cached = raw_p.is_file() and sha_p.is_file() and sha_p.read_text(encoding="utf-8").strip() == vsha
    if jy_fn is None and not has_cached:
        return row("A4b", "SKIPPED_DISABLED", ["FMR_A4B_DISABLED"])
    from scripts import free_asr_client
    from src.autoslice.final_subtitle_audio_gate import _default_extract_audio
    from src.autoslice.witness_disagreement import find_witness_disagreements

    try:
        offset = intro_offset_ms(ctx)
        if jy_fn is None and has_cached:
            raw = load_json(raw_p)
        else:
            assert jy_fn is not None
            gate_adapter = getattr(ctx.adapters, "gate", None)
            extract = gate_adapter.extract_audio if gate_adapter is not None else _default_extract_audio
            with tempfile.TemporaryDirectory(prefix=".fmr-jy-", dir=ctx.evidence) as tmp:
                extract(ctx.files["video"], audio := Path(tmp) / "input.mp3")
                raw = jy_fn(audio.read_bytes())
        witness_text = free_asr_client.to_srt(raw)
        noms = find_witness_disagreements(ctx.text("srt"), witness_text, intro_offset_ms=offset)
    except Exception as exc:  # provider/unavailable is a documented, non-fatal skip
        return row("A4b", "SKIPPED_UNAVAILABLE", ["FMR_A4B_UNAVAILABLE"], error=str(exc)[:300])
    write_json(ctx.evidence / "jianying.raw.json", raw)
    (ctx.evidence / "jianying.video.sha256").write_text(vsha, encoding="utf-8")
    (ctx.evidence / "jianying.witness.srt").write_text(witness_text, encoding="utf-8")
    for nom in noms:
        ctx.nominations["j1"].append({
            "ref": f"jianying:{nom['nomination_id']}", "source": "JIANYING_WITNESS",
            "cue_index": nom["cue_index"], "final_span": nom["final_span"],
            "witness_span": nom["witness_span"],
        })
    return row("A4b", PASS, [], nomination_count=len(noms),
               evidence=[evidence_ref(ctx.root, ctx.evidence / "jianying.witness.srt")])
