#!/usr/bin/env python3
"""witness_asr.py CUT.mp4 OUTDIR DURATION_MS [PROVIDERS] : whole-clip ASR witnesses (MOSS, MAI) for subtitle doubts.

Calls the repo's own modules on OCI3 (read-only deployed repo).  MOSS through transcribe_moss_evidence: its native
segments, overlapping segments included (two people at once is evidence, not an error; TASK-11: the strict one-track
transcribe_moss raised MOSS_OVERLAP on every clip, so MOSS never reached a doubt).  MAI through transcribe_mai (its
phrases split at sentence ends by word timing).  Credentials are loaded by the caller's sudo wrapper (moss.env /
mai.env are sourced there, never read or printed by this script) and by the modules themselves.  Every MAI request carries
the channel's hot words (mai_hotwords) and a result is reused only if its hotwords_sha256 (absent = none) matches too.  A
result heard with another list is not reused; OUTDIR/<provider>.json is one file per provider, so the new result replaces
it (the same as when the model or the audio changes).  Each provider writes
OUTDIR/<provider>.json with either
  {"status": "OK", "segments": [{"start_ms", "end_ms", "text", "speaker"}, ...], "input_sha256", "billed", ...}
or
  {"status": "UNAVAILABLE", "reason_code": "...", "message": "..."}  (no endpoint or keys).

A provider's client refusing what we handed it before any request (provider_failure_class.LOCAL_HANDOFF_REASONS), or an error
out of the call that is neither the client's nor the network's (recogniser_health.ours), is our fault: both providers are still
recorded, then the last stdout line is `WITNESS_WINDOWS_HANDOFF_ERROR {json}` (the one marker, recogniser_health.handoff_line)
and the exit code is 3, so the lane stops the step instead of reading UNAVAILABLE as "that recogniser heard nothing".

One call per provider and cut: an OK result, or an UNAVAILABLE result from a completed HTTP 2xx response, is reused
when input_sha256 (the extracted audio) and model match; an UNAVAILABLE result also needs adapter_sha256 (the provider
module's source hash) to match, so a parser fix re-reads the cut instead of trusting the old verdict.  A reply whose billed
audio is under a quarter of the clip did not hear it (provider_failure_class.asr_audio_check, 2026-12-12): UNAVAILABLE with
reason AUDIO_NOT_CONSUMED, never reused, asked again on the next run.
PROVIDERS: comma list, default "moss,mai".
"""
import hashlib
import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
REPO_ENV = "MANUAL_LANE_REMOTE_REPO"   # the deployed repo, set by the lane (adapters.remote_python)
# provider -> (module, function): MOSS by its evidence API (keeps overlap), MAI by its one-track API
PROVIDERS = {"moss": ("src.autoslice.moss_transcription", "transcribe_moss_evidence"),
             "mai": ("src.autoslice.mai_transcription", "transcribe_mai")}
MODEL_ATTR = {"moss": "MOSS_MODEL", "mai": "MAI_MODEL"}   # the one definition of each provider's model, in its module


def provider_model(name):
    return getattr(importlib.import_module(PROVIDERS[name][0]), MODEL_ATTR[name])


def adapter_sha256(name):
    """Hash of the adapter's source files (the provider module's ADAPTER_SOURCES, else the module's own file): a stored
    UNAVAILABLE verdict belongs to the parser that produced it."""
    mod = importlib.import_module(PROVIDERS[name][0])
    digest = hashlib.sha256()
    for path in sorted(getattr(mod, "ADAPTER_SOURCES", (mod.__file__,))):
        digest.update(Path(path).read_bytes())
    return digest.hexdigest()


def segments_of(meta):
    rows = []
    # MAI's one-track segments are its phrases split at sentence ends by word timing (closer to one BCUT sentence each);
    # MOSS's evidence has native segments only
    for seg in meta.get("segments") or meta.get("native_segments") or []:
        text = str(seg.get("text") or "").strip()
        if text:
            rows.append({"start_ms": int(seg["start_ms"]), "end_ms": int(seg["end_ms"]), "text": text,
                         "speaker": seg.get("speaker")})
    return rows


def billed(name, raw):
    """What the provider's own response says about the audio it processed (no key material is in these fields)."""
    if not isinstance(raw, dict):
        return {}
    if name == "mai":
        return {"duration_ms": raw.get("durationMilliseconds")}
    return {k: raw[k] for k in ("usage", "duration", "duration_ms", "audio_duration") if k in raw}


def _mai_hotwords():
    return importlib.import_module("src.autoslice.mai_hotwords")


def _recogniser_health():
    return importlib.import_module("src.autoslice.manual_lane.recogniser_health")


def _mai_gate():
    return importlib.import_module("src.autoslice.base.mai_gate")


def _mai_gate_runtime():
    return importlib.import_module("src.autoslice.base.mai_gate_runtime")


def provider_call(name, hotwords):
    """The call of provider `name` with the channel's hot words (`hotword_kwargs` decides which provider takes them)."""
    module, func = PROVIDERS[name]
    mod = importlib.import_module(module)
    fn = getattr(mod, func)
    extra = _mai_hotwords().hotword_kwargs(name, hotwords)
    if func != "transcribe_mai":
        return lambda audio, duration_ms: fn(audio, duration_ms=duration_ms, **extra)

    def mai(audio, duration_ms):
        def _invoke():
            try:
                return fn(audio, duration_ms=duration_ms, **extra)[1]
            except mod.MaiTranscriptionError as exc:
                # MAI answered, but its reply cannot be one subtitle track (word times out of order, phrases overlapping).
                # The phrases in that same reply are still what it heard: read them as evidence, without a second call.
                meta = getattr(exc, "metadata", None) or {}
                if meta.get("segments") or meta.get("native_segments"):
                    return {**meta, "status": "OK", "diagnostics": [{"reason_code": exc.reason_code}]}
                if not isinstance(meta.get("raw_response"), dict):
                    raise
                try:
                    native, _labels, diagnostics = mod._parse_evidence_response(meta["raw_response"], duration_ms=duration_ms)
                except mod.MaiTranscriptionError:
                    raise exc from None
                return {**meta, "status": "OK" if native else "NO_SPEECH", "native_segments": native,
                        "diagnostics": [*diagnostics, {"reason_code": exc.reason_code}]}

        if getattr(fn, "__module__", "") != "src.autoslice.mai_transcription":
            return _invoke()
        if duration_ms is not None and (isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0):
            raise mod._error("MAI_DURATION_INVALID", "duration_ms must be a non-negative integer")
        mod._read_audio(audio)
        mgr = _mai_gate_runtime()
        pfc_mod = importlib.import_module("src.autoslice.provider_failure_class")
        host = mod.resolve_endpoint_host()
        return mgr.run_mai_gated(
            _invoke,
            duration_s=(duration_ms or 0) / 1000.0,
            endpoint_host=host,
            error_cls=mod.MaiTranscriptionError,
            audio_check=lambda raw, sec: pfc_mod.asr_audio_check("mai", raw, seconds=sec),
            not_consumed_verdict=pfc_mod.NOT_CONSUMED,
            local_handoff_reasons=pfc_mod.LOCAL_HANDOFF_REASONS,
        )
    return mai


def record(name, call, audio, outdir, duration_ms, input_sha, hotwords):
    """Reuse a same-input, same-model, same-hot-words OK or completed HTTP 2xx result without another call.  `hotwords`
    is what `call` sends (the caller builds both from the one channel list): the stored result records its identity."""
    identity = _mai_hotwords().hotwords_identity(name, hotwords)
    model = provider_model(name)
    adapter = adapter_sha256(name)
    dest = outdir / f"{name}.json"
    if dest.exists():
        try:
            prev = json.loads(dest.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
        if prev.get("hotwords_sha256") != identity:   # heard with another list (a result without the field had none)
            prev = {}
        http_status = prev.get("http_status")
        reason = prev.get("reason_code")
        non_terminal_2xx = _mai_gate()._NON_TERMINAL_2XX_REASONS
        blocked_2xx = (
            prev.get("status") == "AUDIO_NOT_CONSUMED"
            or reason in ("AUDIO_NOT_CONSUMED", "MAI_RESPONSE_NOT_JSON", "MAI_CREDENTIAL_ECHO")
            or (reason in non_terminal_2xx and http_status == 200)
        )
        terminal = not blocked_2xx and (
            prev.get("status") == "OK"
            or (
                prev.get("status") == "UNAVAILABLE"
                and type(http_status) is int
                and 200 <= http_status < 300
                and prev.get("adapter_sha256") == adapter
            )
        )
        if terminal and prev.get("input_sha256") == input_sha and prev.get("model") == model:
            print(name, "REUSED", prev.get("segment_count", ""), flush=True)
            return prev
    started = time.monotonic()
    try:
        meta = call(audio, duration_ms)
        rows = segments_of(meta)
        result = {"status": "OK" if rows else "UNAVAILABLE", "segments": rows, "segment_count": len(rows),
                  "input_sha256": input_sha, "billed": billed(name, meta.get("raw_response")),
                  "elapsed_s": round(time.monotonic() - started, 2), "model": model, "adapter_sha256": adapter,
                  "http_status": meta.get("http_status"),
                  "diagnostics": meta.get("diagnostics") or []}
        if not rows:
            result["reason_code"] = f"{name.upper()}_{meta.get('status', 'NO_SEGMENTS')}"
        pfc = importlib.import_module("src.autoslice.provider_failure_class")
        check = pfc.asr_audio_check(name, meta.get("raw_response"), seconds=duration_ms / 1000)
        if check["verdict"] == pfc.NOT_CONSUMED:     # answered without the audio: no evidence, asked again next run
            result.update(status="UNAVAILABLE", segments=[], segment_count=0, reason_code=pfc.AUDIO_NOT_CONSUMED,
                          audio_check=check)
    except Exception as exc:  # noqa: BLE001 - the module's own error type carries reason_code
        meta = getattr(exc, "metadata", None) or {}
        result = {"status": "UNAVAILABLE", "reason_code": getattr(exc, "reason_code", None) or type(exc).__name__,
                  "message": str(exc)[:200], "input_sha256": input_sha, "model": model, "adapter_sha256": adapter, "billed": billed(name, meta.get("raw_response")),
                  "elapsed_s": round(time.monotonic() - started, 2), "http_status": meta.get("http_status")}
        _mai_gate_runtime().attach_diagnostics(result, meta)
        if _recogniser_health().ours(exc):      # neither the client's error nor the network's: our code (main exits non-zero)
            result["local_fault"] = True
    result["hotwords_sha256"] = identity
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(name, result["status"], result.get("reason_code", ""), result.get("segment_count", ""), flush=True)
    return result


def main(argv):
    cut_video, outdir, duration_ms = Path(argv[1]), Path(argv[2]), int(argv[3])
    providers = [p for p in (argv[4] if len(argv) > 4 else "moss,mai").split(",") if p]
    outdir.mkdir(parents=True, exist_ok=True)
    # Providers accept WAV/MP3/FLAC audio only (MAI rejects mp4), so extract the clip's audio first.
    audio = outdir / "audio.mp3"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(cut_video), "-vn", "-ac", "1",
                    "-ar", "16000", "-b:a", "64k", str(audio)], check=True)
    input_sha = hashlib.sha256(audio.read_bytes()).hexdigest()
    if os.environ[REPO_ENV] not in sys.path:     # once per process, not once per call
        sys.path.insert(0, os.environ[REPO_ENV])
    hotwords = _mai_hotwords().channel_hotwords(Path(os.environ[REPO_ENV]))
    results = [{**record(name, provider_call(name, hotwords), audio, outdir, duration_ms, input_sha, hotwords), "provider": name}
               for name in ("moss", "mai") if name in providers]
    if line := _recogniser_health().handoff_line(results):    # the client refused what we handed it, or our own error: not "heard nothing"
        print(line, flush=True)
        return 3
    print("WITNESS_DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
