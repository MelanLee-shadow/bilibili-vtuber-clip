"""Tests for local PCM + bound upstream ASR finished-media review and upload gating."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace
import wave

import numpy as np
import pytest

from scripts import free_asr_client as fac
from src.autoslice import final_subtitle_audio_gate as gate
from src.autoslice.base.audio_receipt import audio_correspondence_publish_verdict
from src.autoslice.finished_media_review import checks, package as fmr_package
from src.autoslice.lane_publish import manifest as lane_manifest
from src.autoslice.lane_publish.common import Refused
from src.autoslice.manual_lane import burn_look, fmr_witness_reuse as fwr, step10_check
from src.autoslice.manual_lane.adapters import Adapters as LaneAdapters, LocalRemote
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState

SR = 16_000

_ANCHOR_ROWS = [
    (800, 3_600, "开场先聊聊周末整理书架的意外发现"),
    (4_400, 7_200, "中间顺便回答刚才弹幕问的键盘型号"),
    (8_000, 10_800, "最后提醒大家明天下午准时收看节目"),
]


def _ts(ms: int) -> str:
    s, millis = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{millis:03d}"


def _format_srt(rows: list[tuple[int, int, str]]) -> str:
    return "\n\n".join(
        f"{idx}\n{_ts(s)} --> {_ts(e)}\n{text}"
        for idx, (s, e, text) in enumerate(rows, start=1)
    ) + "\n"


def _synth_signal(duration_s: float, *, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(round(duration_s * SR))
    t = np.arange(n, dtype=np.float64) / SR
    carrier = (
        0.45 * np.sin(2.0 * np.pi * (190.0 * t + 35.0 * np.sin(2.0 * np.pi * 1.7 * t)))
        + 0.35 * rng.standard_normal(n)
    )
    env = 0.35 + 0.65 * np.abs(np.sin(2.0 * np.pi * 2.3 * t + (seed % 7)))
    return np.clip(carrier * env * 12_000.0, -30_000.0, 30_000.0).astype("<i2")


def _write_mp4_from_pcm(path: Path, pcm: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wav_path = path.with_suffix(".tmp.wav")
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    dur = f"{pcm.shape[0] / SR:.3f}"
    proc = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=black:s=320x180:r=10:d={dur}",
            "-i", str(wav_path),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "16000", "-ac", "1", "-b:a", "96k",
            "-shortest", str(path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    wav_path.unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stderr


def _make_lane_ctx(tmp_path: Path, *, cid: str = "clip_demo", start_ms: int = 10_000, end_ms: int = 22_000) -> Ctx:
    task_dir = tmp_path / "task"
    clip_dir = task_dir / "clips" / cid
    (task_dir / "state").mkdir(parents=True, exist_ok=True)
    clip_dir.mkdir(parents=True, exist_ok=True)
    remote_dir = tmp_path / "remote" / cid
    remote_dir.mkdir(parents=True, exist_ok=True)
    state = ClipState.create(
        task_dir / "state" / f"{cid}.json",
        clip={
            "cid": cid,
            "recording_date": "2026-10-30",
            "source_name": "10000001_20261030-20-00-00.mp4",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "start_cue": 1,
            "end_cue": 3,
            "hook": "测试看点",
            "mac_bcut_srt": str(clip_dir / "asr/bcut.srt"),
            "remote_dir": str(remote_dir),
        },
        session={"recording_date": "2026-10-30", "participants": ["主播甲"]},
    )
    adapters = LaneAdapters(remote=LocalRemote(scripts_dir=tmp_path / "scripts"), cpa=lambda *_a, **_k: {})
    return Ctx(state=state, session=state.data["session"], clip_dir=clip_dir, remote_dir=str(remote_dir), adapters=adapters)


def _a4_ctx(
    pkg_root: Path,
    *,
    cid: str,
    video: Path,
    srt: Path,
    intro_receipt: Path,
    local_witness: object = None,
    gate_adapter: object = None,
    jianying_fn: object = None,
    use_jianying: bool = True,
) -> checks.Context:
    pkg_root.mkdir(parents=True, exist_ok=True)
    v_dst = pkg_root / f"{cid}.mp4"
    s_dst = pkg_root / f"{cid}.srt"
    i_dst = pkg_root / f"{cid}.intro-receipt.json"
    if video.resolve() != v_dst.resolve():
        v_dst.write_bytes(video.read_bytes())
    if srt.resolve() != s_dst.resolve():
        s_dst.write_bytes(srt.read_bytes())
    if intro_receipt.resolve() != i_dst.resolve():
        i_dst.write_bytes(intro_receipt.read_bytes())
    adapters = checks.Adapters(
        gate=gate_adapter,
        local_witness=local_witness,
        jianying=jianying_fn,  # type: ignore[arg-type]
        use_jianying=use_jianying,
    )
    return checks.Context(
        root=pkg_root,
        cid=cid,
        member={"recording_date": "2026-10-30", "source": {"pieces": []}},
        adapters=adapters,
    )


def test_local_pcm_and_bound_upstream_asr_pass_offline_with_and_without_intro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(checks, "_latin_names", lambda: [])
    monkeypatch.setattr(
        socket,
        "socket",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network socket forbidden during local review")),
    )
    ctx = _make_lane_ctx(tmp_path)
    main_pcm = _synth_signal(12.0, seed=42)
    cut_mp4 = tmp_path / "cut.mp4"
    _write_mp4_from_pcm(cut_mp4, main_pcm)

    (ctx.clip_dir / "asr").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "asr/interval.json").write_text(
        json.dumps({"source_name": "10000001_20261030-20-00-00.mp4", "start_ms": 10_000, "end_ms": 22_000}),
        encoding="utf-8",
    )
    srt_text = _format_srt(_ANCHOR_ROWS)
    (ctx.clip_dir / "asr/bcut.srt").write_text(srt_text, encoding="utf-8")
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    final_srt = ctx.clip_dir / "subs/final.srt"
    final_srt.write_text(srt_text, encoding="utf-8")
    (ctx.clip_dir / "cut").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "cut/probe.json").write_text(json.dumps({"format": {"duration": "12.0"}}), encoding="utf-8")

    no_intro = tmp_path / "no_intro.json"
    no_intro.write_text(json.dumps({"status": "NO_INTRO", "reason": "disabled", "intro_id": None, "intro_offset_ms": 0}), encoding="utf-8")
    bundle_path = fwr.build_local_witness_file(ctx, cut_local=cut_mp4, final_video=cut_mp4, intro_path=no_intro)
    assert bundle_path is not None
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert bundle["status"] == "PASS" and bundle["provider"] == "local_pcm_upstream_bcut"
    assert bundle["local_pcm_verification"]["exact_pcm_match"] is True

    fmr_ctx = _a4_ctx(
        tmp_path / "pkg-no-intro",
        cid="fm-20261030-demo",
        video=cut_mp4,
        srt=final_srt,
        intro_receipt=no_intro,
        local_witness=bundle,
        use_jianying=False,
    )
    res_a4 = checks.a4_audio_witness(fmr_ctx)
    res_a4b = checks.a4b_jianying(fmr_ctx)
    assert res_a4["status"] == "PASS" and res_a4["detail"]["provider"] == "local_pcm_upstream_bcut"
    assert res_a4b["status"] == "SKIPPED_DISABLED"
    corr = fmr_ctx.record["subtitle_audio_correspondence"]
    assert corr["auto_publish_allowed"] is True and corr["verification_mode"] == "local_pcm_and_upstream_asr"
    assert audio_correspondence_publish_verdict(corr) == ("OK", "")

    intro_pcm = _synth_signal(2.5, seed=99)
    intro_mp4 = tmp_path / "intro.mp4"
    final_with_intro = tmp_path / "final_with_intro.mp4"
    _write_mp4_from_pcm(intro_mp4, intro_pcm)
    _write_mp4_from_pcm(final_with_intro, np.concatenate((intro_pcm, main_pcm)))
    with_intro = tmp_path / "with_intro.json"
    with_intro.write_text(
        json.dumps({
            "status": "PREPENDED",
            "intro_id": "intro-v1",
            "intro_offset_ms": 2_500,
            "intro_media_path": str(intro_mp4),
        }),
        encoding="utf-8",
    )
    bundle_intro_path = fwr.build_local_witness_file(ctx, cut_local=cut_mp4, final_video=final_with_intro, intro_path=with_intro)
    assert bundle_intro_path is not None
    bundle_intro = json.loads(bundle_intro_path.read_text(encoding="utf-8"))
    assert bundle_intro["status"] == "PASS"
    assert bundle_intro["local_pcm_verification"]["min_corr_r"] >= 0.90
    assert bundle_intro["local_pcm_verification"]["max_abs_offset_error_ms"] <= 60.0
    assert "PASS" in bundle_intro["local_pcm_verification"]["intro_check"]

    fmr_intro_ctx = _a4_ctx(
        tmp_path / "pkg-with-intro",
        cid="fm-20261030-intro",
        video=final_with_intro,
        srt=final_srt,
        intro_receipt=with_intro,
        local_witness=bundle_intro,
        use_jianying=False,
    )
    res_intro = checks.a4_audio_witness(fmr_intro_ctx)
    assert res_intro["status"] == "PASS" and res_intro["detail"]["intro_offset_ms"] == 2_500


def test_trim_clip_inherits_jianying_only_origin_and_verifies_locally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "_latin_names", lambda: [])
    origin_ctx = _make_lane_ctx(tmp_path, cid="talk_origin", start_ms=10_000, end_ms=26_000)
    (origin_ctx.clip_dir / "asr").mkdir(parents=True, exist_ok=True)
    (origin_ctx.clip_dir / "asr/interval.json").write_text(
        json.dumps({"source_name": "10000001_20261030-20-00-00.mp4", "start_ms": 10_000, "end_ms": 26_000}),
        encoding="utf-8",
    )
    origin_asr_rows = [
        (800, 3_600, "开场先聊聊周末整理书架的意外发现"),
        (4_500, 7_500, "这段感谢礼物的话已经在片中被剪除"),
        (8_400, 11_200, "中间顺便回答刚才弹幕问的键盘型号"),
        (12_000, 14_800, "最后提醒大家明天下午准时收看节目"),
    ]
    (origin_ctx.clip_dir / "asr/jianying.srt").write_text(_format_srt(origin_asr_rows), encoding="utf-8")

    trim_cid = "talk_origin_trim"
    task_dir = origin_ctx.clip_dir.parent.parent
    trim_dir = task_dir / "clips" / trim_cid
    trim_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "manual-lane.compilation.v1",
        "cid": trim_cid,
        "theme": "",
        "hook": "测试看点",
        "reason": "",
        "virtual_source": f"compilation-{trim_cid}.flv",
        "virtual_path": str(tmp_path / f"compilation-{trim_cid}.flv"),
        "duration_ms": 12_000,
        "recordings": [{
            "segment": 1,
            "name": "10000001_20261030-20-00-00.mp4",
            "path": str(tmp_path / "nonlocal_recording.mp4"),
            "bcut_srt": str(tmp_path / "discover_bcut.srt"),
            "bcut_source_zero_ms": 0,
        }],
        "pieces": [
            {
                "index": 0, "segment": 1, "recording": "10000001_20261030-20-00-00.mp4",
                "start_cue": 0, "end_cue": 0, "why": "",
                "source_start_ms": 10_000, "source_end_ms": 14_000,
                "measured_ms": 4_000, "compiled_start_ms": 0, "compiled_end_ms": 4_000,
            },
            {
                "index": 1, "segment": 1, "recording": "10000001_20261030-20-00-00.mp4",
                "start_cue": 0, "end_cue": 0, "why": "",
                "source_start_ms": 18_000, "source_end_ms": 26_000,
                "measured_ms": 8_000, "compiled_start_ms": 4_000, "compiled_end_ms": 12_000,
            },
        ],
        "kind": "trim",
        "origin": {"cid": "talk_origin", "removed": [[2, 2]]},
    }
    (trim_dir / "compilation.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    trim_state = ClipState.create(
        task_dir / "state" / f"{trim_cid}.json",
        clip={
            "cid": trim_cid,
            "recording_date": "2026-10-30",
            "source_name": f"compilation-{trim_cid}.flv",
            "start_ms": 0,
            "end_ms": 12_000,
            "start_cue": 1,
            "end_cue": 3,
            "hook": "测试看点",
            "mac_bcut_srt": str(trim_dir / "compilation/virtual.bcut.srt"),
            "remote_dir": str(tmp_path / "remote" / trim_cid),
        },
        session={"recording_date": "2026-10-30", "participants": ["主播甲"]},
    )
    trim_ctx = Ctx(
        state=trim_state,
        session=trim_state.data["session"],
        clip_dir=trim_dir,
        remote_dir=str(tmp_path / "remote" / trim_cid),
        adapters=origin_ctx.adapters,
    )
    cut_mp4 = tmp_path / "trim_cut.mp4"
    _write_mp4_from_pcm(cut_mp4, _synth_signal(12.0, seed=77))
    final_srt = trim_dir / "subs/final.srt"
    final_srt.parent.mkdir(parents=True, exist_ok=True)
    final_srt.write_text(_format_srt(_ANCHOR_ROWS), encoding="utf-8")
    no_intro = tmp_path / "no_intro.json"
    no_intro.write_text(json.dumps({"status": "NO_INTRO", "reason": "disabled", "intro_id": None, "intro_offset_ms": 0}), encoding="utf-8")

    bundle_path = fwr.build_local_witness_file(trim_ctx, cut_local=cut_mp4, final_video=cut_mp4, intro_path=no_intro)
    assert bundle_path is not None
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert bundle["status"] == "PASS" and bundle["provider"] == "local_pcm_upstream_jianying"
    assert bundle["upstream_binding"]["mode"] == "trim_inherited"
    fmr_ctx = _a4_ctx(
        tmp_path / "pkg-trim",
        cid="fm-20261030-trim",
        video=cut_mp4,
        srt=final_srt,
        intro_receipt=no_intro,
        local_witness=bundle,
        use_jianying=False,
    )
    res = checks.a4_audio_witness(fmr_ctx)
    assert res["status"] == "PASS" and res["detail"]["provider"] == "local_pcm_upstream_jianying"


def test_fault_injections_intercept_corrupt_wrong_shifted_or_unbound_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(checks, "_latin_names", lambda: [])
    ctx = _make_lane_ctx(tmp_path)
    pcm_a = _synth_signal(12.0, seed=101)
    pcm_b = _synth_signal(12.0, seed=202)
    shift_samples = int(0.6 * SR)
    pcm_shifted_600ms = np.concatenate((np.zeros(shift_samples, dtype="<i2"), pcm_a[:-shift_samples]))

    cut_mp4 = tmp_path / "cut.mp4"
    wrong_mp4 = tmp_path / "wrong.mp4"
    shifted_mp4 = tmp_path / "shifted600.mp4"
    corrupt_mp4 = tmp_path / "corrupt.mp4"
    _write_mp4_from_pcm(cut_mp4, pcm_a)
    _write_mp4_from_pcm(wrong_mp4, pcm_b)
    _write_mp4_from_pcm(shifted_mp4, pcm_shifted_600ms)
    corrupt_mp4.write_bytes(b"not a valid mp4 container")

    (ctx.clip_dir / "asr").mkdir(parents=True, exist_ok=True)
    stamp_file = ctx.clip_dir / "asr/interval.json"
    stamp_file.write_text(
        json.dumps({"source_name": "10000001_20261030-20-00-00.mp4", "start_ms": 10_000, "end_ms": 22_000}),
        encoding="utf-8",
    )
    srt_text = _format_srt(_ANCHOR_ROWS)
    (ctx.clip_dir / "asr/bcut.srt").write_text(srt_text, encoding="utf-8")
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    final_srt = ctx.clip_dir / "subs/final.srt"
    final_srt.write_text(srt_text, encoding="utf-8")
    no_intro = tmp_path / "no_intro.json"
    no_intro.write_text(json.dumps({"status": "NO_INTRO", "reason": "disabled", "intro_id": None, "intro_offset_ms": 0}), encoding="utf-8")

    for name, bad_video, expected_code in (
        ("corrupt", corrupt_mp4, "LOCAL_PCM_DECODE_FAILED"),
        ("wrong_audio", wrong_mp4, "LOCAL_PCM_CONTENT_MISMATCH"),
        ("shifted_600ms", shifted_mp4, "LOCAL_PCM_TIMING_SHIFT"),
    ):
        bp = fwr.build_local_witness_file(ctx, cut_local=cut_mp4, final_video=bad_video, intro_path=no_intro)
        assert bp is not None
        doc = json.loads(bp.read_text(encoding="utf-8"))
        assert doc["status"] == "REJECTED" and doc["error_code"] == expected_code
        fmr_ctx = _a4_ctx(
            tmp_path / f"pkg-{name}",
            cid=f"fm-20261030-{name.replace('_', '-')}",
            video=bad_video if bad_video != corrupt_mp4 else cut_mp4,
            srt=final_srt,
            intro_receipt=no_intro,
            local_witness=doc,
            use_jianying=False,
        )
        res = checks.a4_audio_witness(fmr_ctx)
        assert res["status"] == "FAIL" and res["reason_codes"] == ["FMR_A4_AUDIO_WITNESS_REJECTED"]
        assert "subtitle_audio_correspondence" not in fmr_ctx.record

    stamp_file.write_text(
        json.dumps({"source_name": "10000001_20261030-20-00-00.mp4", "start_ms": 90_000, "end_ms": 102_000}),
        encoding="utf-8",
    )
    forged_bp = fwr.build_local_witness_file(ctx, cut_local=cut_mp4, final_video=cut_mp4, intro_path=no_intro)
    assert forged_bp is not None
    forged_doc = json.loads(forged_bp.read_text(encoding="utf-8"))
    assert forged_doc["status"] == "REJECTED" and forged_doc["error_code"] == "UPSTREAM_ASR_INTERVAL_MISMATCH"

    stamp_file.write_text(
        json.dumps({"source_name": "10000001_20261030-20-00-00.mp4", "start_ms": 10_000, "end_ms": 22_000}),
        encoding="utf-8",
    )
    saved_stamp = stamp_file.read_bytes()
    stamp_file.unlink()
    with pytest.raises(fwr.LocalAudioVerificationError, match="UPSTREAM_ASR_STAMP_MISSING"):
        fwr.resolve_bound_upstream_asr(ctx, manifest=None)
    (ctx.clip_dir / "asr/jianying.srt").write_text(srt_text, encoding="utf-8")
    assert fwr.resolve_bound_upstream_asr(ctx, manifest=None)[0] == "bcut"
    stamp_file.write_bytes(saved_stamp)

    shifted_srt = tmp_path / "shifted_final.srt"
    shifted_srt.write_text(_format_srt([(s + 2_500, e + 2_500, t) for s, e, t in _ANCHOR_ROWS]), encoding="utf-8")
    valid_bp = fwr.build_local_witness_file(ctx, cut_local=cut_mp4, final_video=cut_mp4, intro_path=no_intro)
    assert valid_bp is not None
    fmr_bad_srt = _a4_ctx(
        tmp_path / "pkg-shifted-srt",
        cid="fm-20261030-bad-srt",
        video=cut_mp4,
        srt=shifted_srt,
        intro_receipt=no_intro,
        local_witness=json.loads(valid_bp.read_text(encoding="utf-8")),
        use_jianying=False,
    )
    res_srt = checks.a4_audio_witness(fmr_bad_srt)
    assert res_srt["status"] == "FAIL" and res_srt["reason_codes"] == ["FMR_A4_AUDIO_WITNESS_REJECTED"]
    assert "subtitle_audio_correspondence" not in fmr_bad_srt.record


def test_external_handmade_single_provider_failover_and_dual_unavailable_review_vs_autopublish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(checks, "_latin_names", lambda: [])
    monkeypatch.setenv("FREE_ASR_COOLDOWN_DIR", str(tmp_path / "cooldown"))
    video = tmp_path / "external.mp4"
    _write_mp4_from_pcm(video, _synth_signal(12.0, seed=55))
    srt = tmp_path / "external.srt"
    srt.write_text(_format_srt(_ANCHOR_ROWS), encoding="utf-8")
    no_intro = tmp_path / "no_intro.json"
    no_intro.write_text(json.dumps({"status": "NO_INTRO", "reason": "disabled", "intro_id": None, "intro_offset_ms": 0}), encoding="utf-8")

    jy_payload = {
        "utterances": [
            {"start_time": s, "end_time": e, "transcript": text, "words": []}
            for s, e, text in _ANCHOR_ROWS
        ]
    }
    # Drive the real CLI adapter selection, not just the injected provider helpers.
    from scripts import finished_media_review as cli

    lane = _make_lane_ctx(tmp_path / "no-upstream")
    args = fwr.same_audio_recorded_args(lane, cut_local=video, final_video=video, intro_path=no_intro, existing_args=[])
    assert "--local-audio-witness" in args
    assert json.loads(Path(args[1]).read_text())["error_code"] == "UPSTREAM_ASR_MISSING"
    lane.state.data["imported"] = {"by": "owner"}
    args = fwr.same_audio_recorded_args(lane, cut_local=video, final_video=video, intro_path=no_intro, existing_args=[])
    assert args == []
    real = _a4_ctx(tmp_path / "pkg-cli", cid="fm-20261030-cli", video=video, srt=srt, intro_receipt=no_intro)
    real.adapters = cli._recorded_adapters(SimpleNamespace(no_jianying="--no-jianying" in args, bcut_recorded=None, jianying_recorded=None))
    calls = []

    def transcribe(sound, provider, **kwargs):
        calls.append(provider)
        if provider == "bcut":
            raise fac.AsrThrottled("HTTP 412")
        return jy_payload

    monkeypatch.setenv("MANUAL_LANE_BCUT_ENABLED", "1")
    monkeypatch.setattr(fac, "transcribe", transcribe)
    assert checks.a4_audio_witness(real)["status"] == "PASS"
    assert checks.a4b_jianying(real)["status"] == "SKIPPED_DISABLED"
    assert calls == ["bcut", "jianying"]
    failing_bcut = gate.FinalSubtitleAudioGateAdapters(
        extract_audio=lambda _m, out: out.write_bytes(b"mp3bytes"),
        transcribe_bcut=lambda _b: (_ for _ in ()).throw(fac.AsrThrottled("bcut HTTP 412")),
        to_srt=fac.to_srt,
    )
    single_ctx = _a4_ctx(
        tmp_path / "pkg-single-ok",
        cid="fm-20261030-single",
        video=video,
        srt=srt,
        intro_receipt=no_intro,
        gate_adapter=failing_bcut,
        jianying_fn=lambda _b: jy_payload,
        use_jianying=True,
    )
    res_single = checks.a4_audio_witness(single_ctx)
    assert res_single["status"] == "PASS" and res_single["detail"]["provider"] == "jianying"
    assert audio_correspondence_publish_verdict(single_ctx.record["subtitle_audio_correspondence"]) == ("OK", "")

    dual_ctx = _a4_ctx(
        tmp_path / "out/2026-10-30/fm-20261030-dualdown",
        cid="fm-20261030-dualdown",
        video=video,
        srt=srt,
        intro_receipt=no_intro,
        gate_adapter=failing_bcut,
        jianying_fn=lambda _b: (_ for _ in ()).throw(fac.AsrError("CapCut 503 unavailable")),
        use_jianying=True,
    )
    dual_ctx.files["speaker_srt"] = dual_ctx.root / "fm-20261030-dualdown.speaker.srt"
    dual_ctx.files["speaker_srt"].write_text(srt.read_text(encoding="utf-8"), encoding="utf-8")
    dual_ctx.files["ass"] = dual_ctx.root / "fm-20261030-dualdown.ass"
    dual_ctx.files["ass"].write_text("[Script Info]\n", encoding="utf-8")
    dual_ctx.files["cover"] = dual_ctx.root / "fm-20261030-dualdown.cover.png"
    dual_ctx.files["cover"].write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    dual_ctx.files["title"] = dual_ctx.root / "fm-20261030-dualdown.title.txt"
    dual_ctx.files["title"].write_text("【主播甲】测试标题", encoding="utf-8")
    dual_ctx.files["description"] = dual_ctx.root / "fm-20261030-dualdown.description.txt"
    dual_ctx.files["description"].write_text("测试简介", encoding="utf-8")
    (dual_ctx.root / "fm-20261030-dualdown.member.json").write_text("{}", encoding="utf-8")
    (dual_ctx.root / "evidence").mkdir(parents=True, exist_ok=True)
    res_dual = checks.a4_audio_witness(dual_ctx)
    assert res_dual["status"] == "FAIL" and res_dual["reason_codes"] == ["FMR_A4_AUDIO_WITNESS_UNAVAILABLE"]
    dual_ctx.record["pieces"] = [{"source_media_sha256": "sha256:" + "1" * 64, "source_start_ms": 0, "source_end_ms": 12_000, "source_name": "s.mp4"}]
    dual_ctx.record["upload_tags"] = {"status": "OK", "final_tags": ["主播甲", "杂谈"]}
    dual_ctx.record["_intro"] = {"status": "NO_INTRO", "intro_id": None, "intro_offset_ms": 0}
    (dual_ctx.root / "evidence/auto-checks.json").write_text(json.dumps({"checks": [res_dual]}), encoding="utf-8")
    record_file = fmr_package.write_record(dual_ctx)
    assert record_file is not None and record_file.is_file()

    saved_record = json.loads(record_file.read_text(encoding="utf-8"))
    assert saved_record["subtitle_audio_correspondence"]["status"] == "UNAVAILABLE"
    assert saved_record["subtitle_audio_correspondence"]["auto_publish_allowed"] is False
    assert saved_record["subtitle_audio_correspondence"]["providers_attempted"] == ["bcut", "jianying"]

    lane_ctx = _make_lane_ctx(tmp_path / "lane-unattended")
    lane_ctx.unattended = True
    with pytest.raises(step10_check.Stop) as stop_exc:
        step10_check.audio_verified(lane_ctx, dual_ctx.root)
    assert stop_exc.value.reason == "UPLOAD_AUDIO_UNVERIFIED"

    lane_ctx.continue_released = True
    with pytest.raises(step10_check.Stop, match="禁止自动投稿"):
        step10_check.audio_verified(lane_ctx, dual_ctx.root)
    lane_ctx.continue_released = False
    lane_ctx.unattended = False
    assert step10_check.audio_verified(lane_ctx, dual_ctx.root) is False

    (dual_ctx.root / "review_manifest.json").write_text(
        json.dumps({
            "schema_version": "finished-media-review-package.v1",
            "date": "2026-10-30",
            "candidate_id": "fm-20261030-dualdown",
            "items": [{"stem": "fm-20261030-dualdown", "intro_receipt": "fm-20261030-dualdown.intro-receipt.json"}],
        }),
        encoding="utf-8",
    )
    audit_json = dual_ctx.root / "package_audit.json"
    audit_json.write_text(json.dumps({"passed": True, "root": str(dual_ctx.root)}), encoding="utf-8")
    monkeypatch.setattr(
        lane_manifest,
        "_season",
        lambda: {"lane": "talk", "season_title": "测试合集", "season_id": 1, "section_id": 2, "source": "profile:test"},
    )
    monkeypatch.setattr(burn_look, "stale_parts", lambda _receipt: [])      # the package's look is not what this test is about
    monkeypatch.setattr(
        lane_manifest,
        "apply_tag_policy",
        lambda raw_tags, **_k: SimpleNamespace(ok=True, tags=tuple(raw_tags), reasons=()),
    )
    with pytest.raises(Refused, match="禁止自动投稿"):
        lane_manifest.make(
            video=dual_ctx.files["video"],
            cover=dual_ctx.files["cover"],
            package_audit=audit_json,
            title="【主播甲】测试标题",
            tags="主播甲,杂谈",
            final_human_review=None,
            authorized_by="auto",
            quote="standing rule",
            out=tmp_path / "blocked-manifest.json",
        )
    allowed_out = tmp_path / "human-override-manifest.json"
    doc = lane_manifest.make(
        video=dual_ctx.files["video"],
        cover=dual_ctx.files["cover"],
        package_audit=audit_json,
        title="【主播甲】测试标题",
        tags="主播甲,杂谈",
        final_human_review=None,
        authorized_by="operator",
        quote="人工已核对成片音画同步，放行上传",
        out=allowed_out,
        allow_unverified_audio=True,
    )
    assert doc["allow_unverified_audio"] is True
    assert lane_manifest.problems(doc) == []

@pytest.mark.parametrize("phase", [-1 / 3, 1 / 3, 0.5, -0.22])
def test_pcm_fractional_splice_keeps_short_high_frequency_burst_and_rejects_damage(phase):
    # Independently sample a continuous burst, with silence on both sides.
    # Non-periodic envelope and mixed frequencies give a unique lag.
    frequencies = np.random.default_rng(2026).uniform(0.5, 2.85, 64)

    def burst(t):
        envelope = np.exp(-((t - 2100) / 630) ** 2)
        return envelope * sum(np.sin(f * t) for f in frequencies)

    t = np.arange(16001, dtype=float)
    original = burst(t)
    shifted = burst(t - phase)
    search = np.pad(shifted, (551, 606))
    if abs(phase) >= 1 / 3:
        assert np.corrcoef(original, shifted)[0, 1] < fwr.MIN_CORR_R
    score, lag = fwr._ncc_peak(original, search)
    assert abs(lag - (551 + phase)) <= 0.51
    assert score > 0.98 if abs(phase) >= 1 / 3 else score >= fwr.MIN_CORR_R
    search[551 + 1700:551 + 2500] = 0
    assert fwr._ncc_peak(original, search)[0] < fwr.MIN_CORR_R


def test_local_pcm_finds_damage_between_loud_passages_and_mux_delay(tmp_path):
    clean = _synth_signal(36.0, seed=73)
    clean[6*SR:10*SR] //= 3
    damaged = clean.copy()
    damaged[6*SR:10*SR] = 0
    cut, broken, delayed = (tmp_path / name for name in ("cut.mp4", "broken.mp4", "late.mp4"))
    _write_mp4_from_pcm(cut, clean)
    _write_mp4_from_pcm(broken, damaged)
    with pytest.raises(fwr.LocalAudioVerificationError, match="LOCAL_PCM_CONTENT_MISMATCH"):
        fwr.verify_local_pcm_alignment(cut, broken, intro_offset_ms=0)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(cut), "-itsoffset", "0.5", "-i", str(cut),
                    "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", str(delayed)], check=True)
    with pytest.raises(fwr.LocalAudioVerificationError, match="LOCAL_PCM_(DURATION_MISMATCH|TIMING_SHIFT)"):
        fwr.verify_local_pcm_alignment(cut, delayed, intro_offset_ms=0)


def test_local_pcm_skips_breathing_hiss_window_without_breaking_quiet_or_silent_clips(tmp_path):
    """Regression for OCI3 12-14 clip #1 (window-18 std=21.3 mic hiss dropping AAC correlation to 0.8676 < 0.88):
    normal speech clips skip <80 PCM-std breathing windows, genuinely quiet clips still verify via the 0-window fallback,
    and digital silence (<8 PCM-std) still raises LOCAL_PCM_SILENT."""
    rng = np.random.default_rng(1216)
    base = _synth_signal(20.0, seed=91)
    # Insert a 3s breathing/mic-hiss pause (std ~ 21) in the middle where independent codec floor noise lowers corr < 0.88
    p0, p1 = 8 * SR, 11 * SR
    hiss_cut = rng.normal(0.0, 21.0, size=p1 - p0).astype("<i2")
    hiss_burned = (0.82 * hiss_cut + rng.normal(0.0, 13.0, size=p1 - p0)).astype("<i2")
    sig_cut = base.copy()
    sig_burned = base.copy()
    sig_cut[p0:p1] = hiss_cut
    sig_burned[p0:p1] = hiss_burned

    cut_mp4, burned_mp4 = tmp_path / "cut_hiss.mp4", tmp_path / "burned_hiss.mp4"
    _write_mp4_from_pcm(cut_mp4, sig_cut)
    _write_mp4_from_pcm(burned_mp4, sig_burned)
    res = fwr.verify_local_pcm_alignment(cut_mp4, burned_mp4, intro_offset_ms=0)
    assert len(res["windows"]) >= 4

    # Genuinely very quiet speech everywhere (std ~ 35, all < 80) triggers the len(chosen) == 0 fallback and still passes
    quiet = np.clip((_synth_signal(12.0, seed=92).astype(np.float64) * 0.008), -120, 120).astype("<i2")
    q_cut, q_burned = tmp_path / "q_cut.mp4", tmp_path / "q_burned.mp4"
    _write_mp4_from_pcm(q_cut, quiet)
    _write_mp4_from_pcm(q_burned, quiet)
    assert len(fwr.verify_local_pcm_alignment(q_cut, q_burned, intro_offset_ms=0)["windows"]) >= 1

    # True near-digital-silence (< 8.0 std everywhere) still raises LOCAL_PCM_SILENT
    silent = rng.normal(0.0, 2.0, size=10 * SR).astype("<i2")
    s_cut, s_burned = tmp_path / "s_cut.mp4", tmp_path / "s_burned.mp4"
    _write_mp4_from_pcm(s_cut, silent)
    _write_mp4_from_pcm(s_burned, silent)
    with pytest.raises(fwr.LocalAudioVerificationError, match="LOCAL_PCM_SILENT"):
        fwr.verify_local_pcm_alignment(s_cut, s_burned, intro_offset_ms=0)
