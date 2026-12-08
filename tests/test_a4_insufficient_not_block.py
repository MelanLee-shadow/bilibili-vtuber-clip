"""Anchors that do not cover start/middle/end block delivery only when the anchors that exist contradict.

Fixture: the real 426670 final SRT and BCUT witness SRT (intro 9728 ms, eight consistent anchors at 22-32 ms,
none in the last third).  Before anchor_timing_verdict the receipt was BLOCK and the lane could not attest.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice import anchor_timing_verdict as verdict
from src.autoslice import final_subtitle_audio_gate as gate
from scripts.free_asr_client import to_srt
from src.autoslice.finished_media_review import checks
from src.autoslice.subtitle_audio_correspondence import (
    CorrespondenceInputError,
    check_subtitle_audio_correspondence,
    parse_timed_srt,
)

FIXTURES = Path(__file__).parent / "fixtures" / "a4_insufficient_426670"
FINAL = (FIXTURES / "final.srt").read_text(encoding="utf-8")
WITNESS = (FIXTURES / "witness.srt").read_text(encoding="utf-8")
INTRO_MS = 9_728
CODE = "INSUFFICIENT_UNIQUE_ANCHORS_START_MIDDLE_END"
def _rows(text: str) -> list[tuple[int, int, str]]:
    return [(cue.start_ms, cue.end_ms, cue.text) for cue in parse_timed_srt(text)]


WITNESS_ROWS = _rows(WITNESS)


def _shift(*, only_cue: int | None = None, by_ms: int) -> list[tuple[int, int, str]]:
    """Witness rows with all (or one, by 1-based index) moved later by ``by_ms``."""
    return [(start + by_ms, end + by_ms, text) if only_cue in (None, i) else (start, end, text)
            for i, (start, end, text) in enumerate(WITNESS_ROWS, start=1)]


def _raw(rows: list[tuple[int, int, str]]) -> dict:
    return {"utterances": [{"start_time": s, "end_time": e, "transcript": t, "words": []} for s, e, t in rows]}


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _package(tmp_path: Path, *, final: str = FINAL) -> tuple[dict, Path, Path]:
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"burned media bytes")
    srt = tmp_path / "clip.srt"
    srt.write_text(final, encoding="utf-8")
    digest = _sha(media)
    record = {
        "artifact_hashes": {"burned_video_sha256": digest},
        "burned_preview": {"status": "BURNED", "path": str(media), "burned_sha256": digest,
                           "branding_intro": {"intro_offset_ms": INTRO_MS}},
    }
    return record, srt, media


def _adapters(rows: list[tuple[int, int, str]] | None) -> gate.FinalSubtitleAudioGateAdapters:
    def transcribe(_audio: bytes) -> dict:
        if rows is None:
            raise RuntimeError("recogniser gave nothing")
        return _raw(rows)

    return gate.FinalSubtitleAudioGateAdapters(lambda _media, out: out.write_bytes(b"audio"), transcribe, to_srt)


def _capture(tmp_path: Path, witness: list | None = WITNESS_ROWS) -> tuple[dict, Path, Path, Path]:
    record, srt, media = _package(tmp_path)
    out = tmp_path / "evidence"
    captured = gate.capture_final_subtitle_audio_check(record, srt, out, "clip", adapters=_adapters(witness))
    return captured, srt, media, out


def test_recogniser_without_result_still_fails_capture(tmp_path: Path) -> None:
    record, srt, _media = _package(tmp_path)
    with pytest.raises(gate.FinalSubtitleAudioGateError, match="FINAL_SUBTITLE_AUDIO_BCUT_FAILED"):
        gate.capture_final_subtitle_audio_check(record, srt, tmp_path / "evidence", "clip", adapters=_adapters(None))
    assert checks.a4_failure_code("FINAL_SUBTITLE_AUDIO_BCUT_FAILED: RuntimeError") == "FMR_A4_AUDIO_WITNESS_UNAVAILABLE"


def test_too_few_anchors_say_nothing_and_still_block() -> None:
    thin = verdict.judge_timing([20, 25], coverage_pass=False, intro_offset_ms=INTRO_MS, timeline_end_ms=60_000,
                                resolution=verdict.INSUFFICIENT_RESOLUTION)
    assert (thin["status"], thin["timing_status"]) == ("BLOCK", "INSUFFICIENT")
    legacy = verdict.judge_timing([20, 25, 30], coverage_pass=False, intro_offset_ms=INTRO_MS, timeline_end_ms=60_000,
                                  resolution=verdict.LEGACY_INSUFFICIENT_RESOLUTION)
    assert legacy["status"] == "BLOCK"
    assert verdict.blocks_delivery("BLOCK", "INSUFFICIENT") and not verdict.blocks_delivery("INSUFFICIENT", "INSUFFICIENT")
    assert verdict.blocks_delivery("INSUFFICIENT", "BLOCK") and not verdict.blocks_delivery("PASS", "PASS")


def test_receipt_without_the_key_replays_legacy_and_unknown_key_is_refused(tmp_path: Path) -> None:
    captured, srt, media, out = _capture(tmp_path)
    receipt = captured["subtitle_audio_correspondence"]["receipt"]
    paths = {key: Path(captured["subtitle_audio_correspondence"][f"{key}_path"])
             for key in ("witness_srt", "provenance")}
    legacy = check_subtitle_audio_correspondence(
        srt, media, paths["witness_srt"], paths["provenance"], intro_offset_ms=INTRO_MS, assess_text=True,
        insufficiency_resolution=verdict.LEGACY_INSUFFICIENT_RESOLUTION)
    assert legacy["status"] == "BLOCK" and "insufficient_anchors" not in legacy["anchor_policy"]
    assert verdict.insufficiency_resolution_of(legacy) == verdict.LEGACY_INSUFFICIENT_RESOLUTION
    assert verdict.insufficiency_resolution_of(receipt) == verdict.INSUFFICIENT_RESOLUTION
    with pytest.raises(CorrespondenceInputError):
        verdict.insufficiency_resolution_of({"anchor_policy": {"insufficient_anchors": "other"}})


def test_cached_legacy_block_receipt_is_recomputed_without_provider_call(tmp_path: Path) -> None:
    captured, srt, media, out = _capture(tmp_path)
    evidence = captured["subtitle_audio_correspondence"]
    legacy = check_subtitle_audio_correspondence(
        srt, media, Path(evidence["witness_srt_path"]), Path(evidence["provenance_path"]), intro_offset_ms=INTRO_MS,
        assess_text=True, insufficiency_resolution=verdict.LEGACY_INSUFFICIENT_RESOLUTION)
    envelope_path = Path(evidence["correspondence_path"])
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["receipt"] = legacy
    envelope_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def forbidden(*_args):
        raise AssertionError("the cached observation must be reused")

    again = gate.capture_final_subtitle_audio_check(
        _package(tmp_path)[0], srt, out, "clip",
        adapters=gate.FinalSubtitleAudioGateAdapters(forbidden, forbidden, forbidden))
    upgraded = again["subtitle_audio_correspondence"]
    assert upgraded["cache_reused"] is True and upgraded["status"] == "INSUFFICIENT"


def _a4_context(tmp_path: Path, witness: list | None, monkeypatch) -> SimpleNamespace:
    root = tmp_path / "pkg"
    root.mkdir(parents=True)
    (root / "clip.mp4").write_bytes(b"burned media bytes")
    (root / "clip.srt").write_text(FINAL, encoding="utf-8")
    ctx = SimpleNamespace(
        root=root, cid="clip", record={}, nominations={"j1": [], "j6": []},
        files={"video": root / "clip.mp4", "srt": root / "clip.srt"},
        adapters=SimpleNamespace(gate=_adapters(witness)),
        text=lambda key: (root / "clip.srt").read_text(encoding="utf-8"))
    monkeypatch.setattr(checks, "_intro_offset_ms", lambda _ctx: INTRO_MS)
    monkeypatch.setattr(checks, "_latin_names", lambda: [])
    return ctx


def test_fmr_a4_flags_insufficient_and_fails_contradiction_and_missing_witness(tmp_path: Path, monkeypatch) -> None:
    ctx = checks.a4_audio_witness(_a4_context(tmp_path / "a", WITNESS_ROWS, monkeypatch))
    assert (ctx["status"], ctx["reason_codes"]) == ("FLAG", ["FMR_A4_ANCHORS_INSUFFICIENT"])
    bad = checks.a4_audio_witness(_a4_context(tmp_path / "b", _shift(by_ms=2_000), monkeypatch))
    assert (bad["status"], bad["reason_codes"]) == ("FAIL", ["FMR_A4_AUDIO_WITNESS_REJECTED"])
    none = checks.a4_audio_witness(_a4_context(tmp_path / "c", None, monkeypatch))
    assert (none["status"], none["reason_codes"]) == ("FAIL", ["FMR_A4_AUDIO_WITNESS_UNAVAILABLE"])
