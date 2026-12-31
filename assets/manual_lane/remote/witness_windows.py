#!/usr/bin/env python3
"""witness_windows.py WINDOWS.json CUT.mp4 OUTDIR PROVIDERS [--reuse-only]

Window-level ASR witnesses (TASK-11): the doubt windows of step 3 (the same windows the Gemini listening uses, one
sentence each, stage_impl.listen_windows) transcribed by MAI (mai_transcription.MAI_MODEL) and MOSS Pro through the repo's evidence
APIs (transcribe_mai_evidence / transcribe_moss_evidence: the provider's native segments, overlap kept as evidence,
never forced into one track).  PROVIDERS is a comma list of mai, moss.

KEY: one call per (provider, model, hot words, excerpt bytes).  The excerpt is the window's audio cut from CUT.mp4 (mono
16 kHz mp3); its sha256 names the cached result OUTDIR/cache/<provider>-<model>-<sha>.json, and a MAI call that carries the
channel's hot words (mai_hotwords) adds their hash: <provider>-<model>-<hotwords sha>-<sha>.json, so a result heard with
another list (or none) is never read for this one and is not deleted.  The excerpt is cut once per window, atomically
(window_excerpt.py), and that one file is hashed and sent for every provider; a cut that comes out empty is an ERROR
(EXCERPT_EMPTY) record for that window and provider, nothing is looked up, sent or cached.  An OK or NO_SPEECH result, or an answer the
parser rejected, is reused; a transport failure is recorded in this run's output and asked again on a later run.

USAGE: each new call records what the provider returned about the audio it billed: MAI `durationMilliseconds`, MOSS
any `usage` / `duration` fields of its response, plus the excerpt's own length.  A reply whose billed audio is under a quarter
of the excerpt did not hear it (provider_failure_class.asr_audio_check, 2026-12-12): AUDIO_NOT_CONSUMED, a transport failure
(not cached, asked again on a later run), never OK or NO_SPEECH.  OUTDIR/result-<name>.json holds the
records of this run; the last stdout line is `WITNESS_WINDOWS_DONE <n> {counts}`.

A provider's client refusing what we handed it before any request (provider_failure_class.LOCAL_HANDOFF_REASONS: audio
type, size, duration), or an error out of the call that is neither the client's nor the network's (recogniser_health.ours:
TypeError, AttributeError ...), is our fault, not a recogniser that heard nothing: the records are still written, the last stdout
line is `WITNESS_WINDOWS_HANDOFF_ERROR {json}` and the exit code is 3, so the lane stops the step.

--reuse-only: never call a provider; only cached results are read, the rest are left missing.

Run on OCI3 as root with moss.env / mai.env loaded by the caller's sudo wrapper (never read or printed here); the
repo is read-only.
"""
import hashlib
import importlib
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ENV = "MANUAL_LANE_REMOTE_REPO"   # the deployed repo, set by the lane (adapters.remote_python)
WORKERS = 4


def _cut_window(win, cut, audio_dir):
    """The window with its excerpt cut once (`mp3`: shared by every provider of this pass), or with `cut_error` when the
    cut came out empty: that window's records are errors and no audio is sent for it (window_excerpt.py)."""
    _repo_on_path()
    from src.autoslice import window_excerpt as we
    try:
        return dict(win, mp3=str(we.excerpt(win, cut, audio_dir)))
    except we.EmptyExcerpt as exc:
        return dict(win, cut_error={"reason_code": exc.reason_code, "message": str(exc)[:200]})


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _repo_on_path():
    if os.environ[REPO_ENV] not in sys.path:     # once per process, not once per call
        sys.path.insert(0, os.environ[REPO_ENV])


def _provider_fn(name):
    _repo_on_path()
    if name == "mai":
        from src.autoslice.mai_transcription import (
            transcribe_mai_evidence as fn,
        )
    elif name == "moss":
        from src.autoslice.moss_transcription import (
            transcribe_moss_evidence as fn,
        )
    else:
        raise ValueError(f"unknown provider {name}")
    return fn


def _model(name):
    """The provider's model, from its module's one definition (part of the cache key: a new model is a new answer)."""
    _provider_fn(name)     # puts the repo on sys.path
    if name == "mai":
        from src.autoslice.mai_transcription import MAI_MODEL as model
    else:
        from src.autoslice.moss_transcription import MOSS_MODEL as model
    return model


def billed(name, raw):
    """What the provider's own response says about the audio it processed (no key material is in these fields)."""
    if not isinstance(raw, dict):
        return {}
    if name == "mai":
        return {"duration_ms": raw.get("durationMilliseconds")}
    out = {k: raw[k] for k in ("usage", "duration", "duration_ms", "audio_duration") if k in raw}
    return out


def segments_of(meta):
    rows = []
    for seg in meta.get("native_segments") or []:
        text = str(seg.get("text") or "").strip()
        if text:
            rows.append({"start_ms": int(seg["start_ms"]), "end_ms": int(seg["end_ms"]), "text": text,
                         "speaker": seg.get("speaker")})
    return rows


def _mai_hotwords():
    """The hot-word module (not the MAI client): it decides which provider takes the channel's list and what its identity is."""
    _repo_on_path()
    return importlib.import_module("src.autoslice.mai_hotwords")


def _pfc():
    _repo_on_path()
    from src.autoslice import provider_failure_class
    return provider_failure_class


def _recogniser_health():
    _repo_on_path()
    from src.autoslice.manual_lane import recogniser_health
    return recogniser_health


def _mai_gate():
    _repo_on_path()
    return importlib.import_module("src.autoslice.base.mai_gate")


def _mai_gate_runtime():
    _repo_on_path()
    return importlib.import_module("src.autoslice.base.mai_gate_runtime")


def call(name, mp3, duration_ms, hotwords):
    fn = _provider_fn(name)
    started = time.monotonic()
    try:
        kwargs = _mai_hotwords().hotword_kwargs(name, hotwords)
        if name == "mai" and getattr(fn, "__module__", "") == "src.autoslice.mai_transcription":
            mai_mod = importlib.import_module("src.autoslice.mai_transcription")
            if duration_ms is not None and (isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0):
                raise mai_mod._error("MAI_DURATION_INVALID", "duration_ms must be a non-negative integer")
            mai_mod._read_audio(Path(mp3))
            mgr = _mai_gate_runtime()
            pfc_mod = _pfc()
            host = mai_mod.resolve_endpoint_host()
            meta = mgr.run_mai_gated(
                lambda: fn(Path(mp3), duration_ms=duration_ms, **kwargs),
                duration_s=duration_ms / 1000.0,
                endpoint_host=host,
                error_cls=mai_mod.MaiTranscriptionError,
                audio_check=lambda raw, sec: pfc_mod.asr_audio_check("mai", raw, seconds=sec),
                not_consumed_verdict=pfc_mod.NOT_CONSUMED,
                local_handoff_reasons=pfc_mod.LOCAL_HANDOFF_REASONS,
            )
        else:
            meta = fn(Path(mp3), duration_ms=duration_ms, **kwargs)
    except Exception as exc:  # noqa: BLE001 - the module's own error type carries reason_code
        meta = getattr(exc, "metadata", None) or {}
        rec = {"status": "ERROR", "reason_code": getattr(exc, "reason_code", None) or type(exc).__name__,
               "message": str(exc)[:200], "elapsed_s": round(time.monotonic() - started, 2),
               "billed": billed(name, meta.get("raw_response")), "http_status": meta.get("http_status"),
               **({"local_fault": True} if _recogniser_health().ours(exc) else {})}
        return _mai_gate_runtime().attach_diagnostics(rec, meta)
    check = meta.get("_mai_audio_check") or _pfc().asr_audio_check(name, meta.get("raw_response"), seconds=duration_ms / 1000)
    if check["verdict"] == _pfc().NOT_CONSUMED:
        return {"status": _pfc().AUDIO_NOT_CONSUMED, "reason_code": _pfc().AUDIO_NOT_CONSUMED, "audio_check": check,
                "elapsed_s": round(time.monotonic() - started, 2), "billed": billed(name, meta.get("raw_response")),
                "http_status": meta.get("http_status")}
    return {"status": meta.get("status", "OK"), "segments": segments_of(meta),
            "elapsed_s": round(time.monotonic() - started, 2), "billed": billed(name, meta.get("raw_response")),
            "model": meta.get("model"), "response_sha256": meta.get("response_sha256"),
            "diagnostics": meta.get("diagnostics") or []}


def run_one(win, name, cut, out, reuse_only, hotwords):
    """One (window, provider).  `win` comes from _cut_window: its `mp3` is the one file that is hashed for the cache key
    and sent, so key, call and window audio are the same bytes.  A window whose cut was empty (`cut_error`) is an ERROR
    record before any cache is looked at, and nothing is sent for it."""
    model = _model(name)
    identity = _mai_hotwords().hotwords_identity(name, hotwords)
    dur_ms = int(round((win["audio"][1] - win["audio"][0]) * 1000))
    base = {"win": win["win"], "provider": name, "model": model, "audio_sha256": None, "excerpt_ms": dur_ms,
            "hotwords_sha256": identity}
    if "cut_error" in win:
        return dict(base, status="ERROR", **win["cut_error"], reused=False)
    mp3 = win["mp3"]
    digest = base["audio_sha256"] = _sha(mp3)
    cache = out / "cache" / ("-".join(part for part in (name, model, identity, digest) if part) + ".json")
    if cache.exists():
        return dict(base, **json.loads(cache.read_text(encoding="utf-8")), reused=True)
    if reuse_only:
        return dict(base, status="MISSING", reused=False)
    rec = call(name, mp3, dur_ms, hotwords)
    # a provider that answered (HTTP 2xx) with a terminal result is kept; transport/429/5xx failures are retried
    if _mai_gate().is_terminal_window_asr_record(rec):
        cache.write_text(json.dumps({**rec, "hotwords_sha256": identity}, ensure_ascii=False), encoding="utf-8")
    return dict(base, **rec, reused=False)


def main(argv):
    windows = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    cut, out = Path(argv[2]), Path(argv[3])
    providers = [p for p in argv[4].split(",") if p]
    reuse_only = "--reuse-only" in argv
    extra_idx = argv.index("--extra-hotwords") if "--extra-hotwords" in argv else -1
    extra = json.loads(Path(argv[extra_idx + 1]).read_text(encoding="utf-8")) if extra_idx >= 0 and extra_idx + 1 < len(argv) else ()
    (out / "audio").mkdir(parents=True, exist_ok=True)
    (out / "cache").mkdir(parents=True, exist_ok=True)
    repo_root = Path(os.environ[REPO_ENV])
    mh = _mai_hotwords()
    hotwords = mh.channel_hotwords(repo_root)
    if extra:
        hotwords = mh.merge_context_hotwords(hotwords, extra, never=mh.channel_never(repo_root))
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        cut_windows = list(pool.map(lambda w: _cut_window(w, cut, out / "audio"), windows))   # once per window
        jobs = [(w, p) for w in cut_windows for p in providers]
        records = list(pool.map(lambda job: run_one(job[0], job[1], cut, out, reuse_only, hotwords), jobs))
    name = Path(argv[1]).stem
    (out / f"result-{name}.json").write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    if line := _recogniser_health().handoff_line(records):    # our hand-over or our own error: not a recogniser that heard nothing
        print(line, flush=True)
        return 3
    counts = {"reused": sum(1 for r in records if r.get("reused"))}
    for r in records:
        if not r.get("reused"):
            counts[r["status"]] = counts.get(r["status"], 0) + 1
    counts["new_audio_ms"] = sum(r["excerpt_ms"] for r in records
                                if not r.get("reused") and r["status"] != "MISSING" and r["audio_sha256"])
    print(f"WITNESS_WINDOWS_DONE {len(records)} {json.dumps(counts)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
