from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from scripts.free_asr_client import to_srt
from src.autoslice import final_subtitle_audio_gate as gate


def _time(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _srt(rows: list[tuple[int, int, str]]) -> str:
    return "\n\n".join(
        f"{index}\n{_time(start)} --> {_time(end)}\n{text}"
        for index, (start, end, text) in enumerate(rows, start=1)
    ) + "\n"


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


_ROWS = [
    (1_000, 5_000, "开场这句内容很特别"),
    (23_000, 27_000, "中段这里继续说明问题"),
    (42_000, 46_000, "最后我们明确完成收束"),
]


def _raw_result(rows: list[tuple[int, int, str]]) -> dict:
    return {
        "utterances": [
            {
                "start_time": start,
                "end_time": end,
                "transcript": text,
                "words": [],
            }
            for start, end, text in rows
        ]
    }


def _record(
    tmp_path: Path,
    *,
    intro_offset_ms: int = 6_200,
    rows: list[tuple[int, int, str]] = _ROWS,
) -> tuple[dict, Path, Path]:
    media = tmp_path / "candidate.burned.mp4"
    media.write_bytes(b"exact burned media")
    digest = _sha(media)
    record = {
        "artifact_hashes": {"burned_video_sha256": digest},
        "burned_preview": {
            "status": "BURNED",
            "path": str(media),
            "burned_sha256": digest,
            "branding_intro": {"intro_offset_ms": intro_offset_ms},
        },
    }
    final_srt = tmp_path / "candidate.recut.srt"
    final_srt.write_text(_srt(rows), encoding="utf-8")
    return record, final_srt, media


def _adapters(
    *,
    witness_rows: list[tuple[int, int, str]],
    calls: dict[str, int],
) -> gate.FinalSubtitleAudioGateAdapters:
    raw = _raw_result(witness_rows)

    def extract(_media: Path, output: Path) -> None:
        calls["extract"] = calls.get("extract", 0) + 1
        output.write_bytes(b"normalized extracted audio")

    def transcribe(sound: bytes) -> dict:
        assert sound == b"normalized extracted audio"
        calls["transcribe"] = calls.get("transcribe", 0) + 1
        return raw

    def render(result: dict) -> str:
        calls["to_srt"] = calls.get("to_srt", 0) + 1
        return to_srt(result)

    return gate.FinalSubtitleAudioGateAdapters(extract, transcribe, render)


_LEGACY_COMPOSITE_POLICY_KEYS = (
    "composite_enabled_when_single_coverage_insufficient",
    "composite_max_cues_per_side",
    "composite_gap_min_ms",
    "composite_gap_max_ms",
    "composite_match",
    "composite_counts_as_one_anchor",
    "composite_requires_unique_text",
)


_UNIQUENESS_POLICY_KEYS = ("anchor_uniqueness", "anchor_occurrence_match", "anchor_repeat_resolution")
_UNIQUENESS_ANCHOR_KEYS = ("occurrence_resolution", "occurrences_before", "occurrences_after")


def _strip_uniqueness_policy(receipt: dict) -> dict:
    """Return the shape the same inputs had before the uniqueness policy key."""

    legacy = copy.deepcopy(receipt)
    for key in _UNIQUENESS_POLICY_KEYS:
        legacy["anchor_policy"].pop(key)
    for anchor in legacy["anchors"]:
        for key in _UNIQUENESS_ANCHOR_KEYS:
            anchor.pop(key)
    return legacy


def _bind_receipt(record: dict, receipt: dict) -> None:
    evidence = record["subtitle_audio_correspondence"]
    evidence["receipt"] = receipt
    evidence["receipt_sha256"] = "sha256:" + hashlib.sha256(
        (json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    ).hexdigest()
    envelope_path = Path(evidence["correspondence_path"])
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["receipt"] = copy.deepcopy(receipt)
    envelope_path.write_text(
        json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _bind_legacy_single_anchor_receipt(record: dict) -> None:
    """Rewrite only the synthetic envelope to the pre-composite receipt shape."""

    evidence = record["subtitle_audio_correspondence"]
    legacy = _strip_uniqueness_policy(evidence["receipt"])
    legacy["anchor_coverage"].pop("cue_ids")
    for key in _LEGACY_COMPOSITE_POLICY_KEYS:
        legacy["anchor_policy"].pop(key)
    for anchor in legacy["anchors"]:
        for key in ("anchor_kind", "final_cue_indices", "witness_cue_indices"):
            anchor.pop(key)

    evidence["receipt"] = legacy
    evidence["receipt_sha256"] = "sha256:" + hashlib.sha256(
        (json.dumps(legacy, ensure_ascii=False, sort_keys=True) + "\n").encode(
            "utf-8"
        )
    ).hexdigest()
    envelope_path = Path(evidence["correspondence_path"])
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["receipt"] = copy.deepcopy(legacy)
    envelope_path.write_text(
        json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def test_capture_binds_actual_burn_and_reuses_exact_cache(tmp_path: Path) -> None:
    record, final_srt, _media = _record(tmp_path)
    witness_rows = [
        (start + 6_200, end + 6_200, text) for start, end, text in _ROWS
    ]
    calls: dict[str, int] = {}
    adapters = _adapters(witness_rows=witness_rows, calls=calls)

    captured = gate.capture_final_subtitle_audio_check(
        record, final_srt, tmp_path / "evidence", "candidate", adapters=adapters
    )

    evidence = captured["subtitle_audio_correspondence"]
    assert evidence["status"] == "PASS"
    assert evidence["timing_status"] == "PASS"
    assert evidence["intro_offset_ms"] == 6_200
    assert evidence["provider"] == "bcut"
    assert calls == {"extract": 1, "transcribe": 1, "to_srt": 1}
    for path in gate.subtitle_audio_artifact_paths(captured):
        assert path.is_file()

    def unavailable(*_args):
        raise AssertionError("exact same-media cache must avoid a provider call")

    reused = gate.capture_final_subtitle_audio_check(
        captured,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=gate.FinalSubtitleAudioGateAdapters(unavailable, unavailable, unavailable),
    )
    assert reused["subtitle_audio_correspondence"]["cache_reused"] is True
    assert calls == {"extract": 1, "transcribe": 1, "to_srt": 1}


def test_wrong_time_witness_is_a_blocking_capture_result(tmp_path: Path) -> None:
    record, final_srt, _media = _record(tmp_path, intro_offset_ms=6_200)
    wrong_rows = [
        (start + 9_750, end + 9_750, text) for start, end, text in _ROWS
    ]
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "wrong-evidence",
        "candidate",
        adapters=_adapters(witness_rows=wrong_rows, calls={}),
    )

    evidence = captured["subtitle_audio_correspondence"]
    assert evidence["status"] == "BLOCK"
    assert evidence["timing_status"] == "BLOCK"
    assert "GLOBAL_TIMING_SHIFT" in evidence["reason_codes"]


def test_validation_rejects_media_and_witness_drift(tmp_path: Path) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    assert gate.validate_final_subtitle_audio_check(captured, final_srt, media)["status"] == "PASS"

    other_media = tmp_path / "other.mp4"
    other_media.write_bytes(b"different media")
    with pytest.raises(ValueError, match="MEDIA_HASH_DRIFT"):
        gate.validate_final_subtitle_audio_check(captured, final_srt, other_media)

    witness = gate.subtitle_audio_artifact_paths(captured)[0]
    witness.write_text(witness.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="WITNESS_HASH_DRIFT"):
        gate.validate_final_subtitle_audio_check(captured, final_srt, media)


def test_frozen_resume_accepts_only_known_receipt_metadata_growth(
    tmp_path: Path,
) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    _bind_legacy_single_anchor_receipt(captured)

    with pytest.raises(ValueError, match="RECEIPT_DRIFT"):
        gate.validate_final_subtitle_audio_check(captured, final_srt, media)

    receipt = gate.validate_final_subtitle_audio_check(
        captured,
        final_srt,
        media,
        allow_frozen_receipt_metadata_compatibility=True,
    )
    assert receipt["status"] == "PASS"


def test_receipt_without_uniqueness_policy_replays_under_its_own_rule(tmp_path: Path) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    current = captured["subtitle_audio_correspondence"]["receipt"]
    assert current["anchor_policy"]["anchor_uniqueness"] == gate.ANCHOR_UNIQUENESS_POLICY
    _bind_receipt(captured, _strip_uniqueness_policy(current))

    # Ordinary validation (no frozen projection) accepts the pre-policy shape
    # because it is recomputed under the legacy rule it declares by omission.
    receipt = gate.validate_final_subtitle_audio_check(captured, final_srt, media)
    assert receipt["status"] == "PASS"
    assert "anchor_uniqueness" not in receipt["anchor_policy"]

    # A legacy-shaped receipt cannot claim anchors the legacy rule never chose.
    tampered = _strip_uniqueness_policy(current)
    tampered["anchors"][0]["occurrence_resolution"] = "unique"
    _bind_receipt(captured, tampered)
    with pytest.raises(ValueError, match="RECEIPT_DRIFT"):
        gate.validate_final_subtitle_audio_check(captured, final_srt, media)


def test_receipt_declaring_unknown_uniqueness_policy_is_refused(tmp_path: Path) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    receipt = copy.deepcopy(captured["subtitle_audio_correspondence"]["receipt"])
    receipt["anchor_policy"]["anchor_uniqueness"] = "relaxed-anything-goes"
    _bind_receipt(captured, receipt)

    with pytest.raises(ValueError, match="ANCHOR_UNIQUENESS_POLICY_UNSUPPORTED"):
        gate.validate_final_subtitle_audio_check(captured, final_srt, media)


def test_capture_upgrades_cached_legacy_receipt_without_provider_call(tmp_path: Path) -> None:
    record, final_srt, _media = _record(tmp_path, intro_offset_ms=0)
    calls: dict[str, int] = {}
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls=calls),
    )
    current = captured["subtitle_audio_correspondence"]["receipt"]
    _bind_receipt(captured, _strip_uniqueness_policy(current))

    def unavailable(*_args):
        raise AssertionError("a policy upgrade must reuse the cached BCUT observation")

    upgraded = gate.capture_final_subtitle_audio_check(
        captured,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=gate.FinalSubtitleAudioGateAdapters(unavailable, unavailable, unavailable),
    )["subtitle_audio_correspondence"]
    assert calls == {"extract": 1, "transcribe": 1, "to_srt": 1}
    assert upgraded["cache_reused"] is True
    assert upgraded["receipt"] == current
    envelope = json.loads(Path(upgraded["correspondence_path"]).read_text(encoding="utf-8"))
    assert envelope["receipt_policy_upgrade"]["provider_calls"] == 0
    assert envelope["receipt_policy_upgrade"]["from_anchor_uniqueness"] == (
        gate.anchor_uniqueness_policy_of({"anchor_policy": {}})
    )


@pytest.mark.parametrize("semantic_drift", [False, True])
def test_frozen_resume_validates_record_seal_with_relocatable_receipt_paths(
    tmp_path: Path, semantic_drift: bool,
) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    _bind_legacy_single_anchor_receipt(captured)
    evidence = captured["subtitle_audio_correspondence"]
    evidence["receipt"]["inputs"]["final_srt"]["path"] = "/relocated/candidate.srt"
    if semantic_drift:
        evidence["receipt"]["timing_summary"]["median_start_delta_ms"] += 1
    evidence["receipt_sha256"] = "sha256:" + hashlib.sha256(
        (json.dumps(evidence["receipt"], ensure_ascii=False, sort_keys=True) + "\n").encode(
            "utf-8"
        )
    ).hexdigest()

    if semantic_drift:
        with pytest.raises(ValueError, match="RECORD_RECEIPT_DRIFT"):
            gate.validate_final_subtitle_audio_check(
                captured, final_srt, media,
                allow_frozen_receipt_metadata_compatibility=True,
            )
    else:
        receipt = gate.validate_final_subtitle_audio_check(
            captured, final_srt, media,
            allow_frozen_receipt_metadata_compatibility=True,
        )
        assert receipt["status"] == "PASS"


@pytest.mark.parametrize("mutation", ["timing", "source_index"])
def test_frozen_resume_rejects_legacy_semantic_changes(
    tmp_path: Path, mutation: str,
) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    _bind_legacy_single_anchor_receipt(captured)
    receipt = captured["subtitle_audio_correspondence"]["receipt"]
    if mutation == "timing":
        receipt["timing_summary"]["median_start_delta_ms"] += 1
    else:
        receipt["anchors"][0]["final_cue_index"] = "changed"
    captured["subtitle_audio_correspondence"]["receipt_sha256"] = "sha256:" + hashlib.sha256(
        (json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n").encode(
            "utf-8"
        )
    ).hexdigest()
    envelope_path = Path(captured["subtitle_audio_correspondence"]["correspondence_path"])
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["receipt"] = copy.deepcopy(receipt)
    envelope_path.write_text(
        json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="RECEIPT_DRIFT"):
        gate.validate_final_subtitle_audio_check(
            captured,
            final_srt,
            media,
            allow_frozen_receipt_metadata_compatibility=True,
        )


def test_frozen_resume_does_not_weaken_media_or_receipt_hash_gates(
    tmp_path: Path,
) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    _bind_legacy_single_anchor_receipt(captured)

    other_media = tmp_path / "other.mp4"
    other_media.write_bytes(b"different media")
    with pytest.raises(ValueError, match="MEDIA_HASH_DRIFT"):
        gate.validate_final_subtitle_audio_check(
            captured,
            final_srt,
            other_media,
            allow_frozen_receipt_metadata_compatibility=True,
        )

    captured["subtitle_audio_correspondence"]["receipt_sha256"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="RECEIPT_HASH_DRIFT"):
        gate.validate_final_subtitle_audio_check(
            captured,
            final_srt,
            media,
            allow_frozen_receipt_metadata_compatibility=True,
        )


def test_frozen_resume_rejects_composite_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    current = copy.deepcopy(captured["subtitle_audio_correspondence"]["receipt"])
    _bind_legacy_single_anchor_receipt(captured)
    current["anchors"][0]["anchor_kind"] = "composite"
    current["anchors"][0]["final_cue_indices"] = ["1", "2"]
    current["anchors"][0]["witness_cue_indices"] = ["1", "2"]
    monkeypatch.setattr(
        gate,
        "check_subtitle_audio_correspondence",
        lambda *_args, **_kwargs: current,
    )

    with pytest.raises(ValueError, match="RECEIPT_DRIFT"):
        gate.validate_final_subtitle_audio_check(
            captured,
            final_srt,
            media,
            allow_frozen_receipt_metadata_compatibility=True,
        )


def test_validation_requires_canonical_package_stem_and_supports_renames(
    tmp_path: Path,
) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    package = tmp_path / "package"
    package.mkdir()
    with pytest.raises(ValueError, match="PACKAGE_EVIDENCE_MISSING"):
        gate.validate_final_subtitle_audio_check(
            captured, final_srt, media, package_root=package
        )

    renamed = package / "发布标题.srt"
    renamed.write_bytes(final_srt.read_bytes())
    for source in gate.subtitle_audio_artifact_paths(captured):
        suffix = source.name.removeprefix("candidate")
        (package / f"发布标题{suffix}").write_bytes(source.read_bytes())
    receipt = gate.validate_final_subtitle_audio_check(
        captured, renamed, media, package_root=package
    )
    assert receipt["status"] == "PASS"


def test_validation_rederives_witness_from_raw_result(tmp_path: Path) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    paths = gate.subtitle_audio_artifact_paths(captured)
    raw_path = paths[3]
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    raw["utterances"][0]["transcript"] = "篡改后的原始识别"
    raw_path.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    envelope_path = paths[2]
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["raw_result_sha256"] = _sha(raw_path)
    envelope_path.write_text(
        json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    captured["subtitle_audio_correspondence"]["raw_result_sha256"] = _sha(raw_path)

    with pytest.raises(ValueError, match="WITNESS_DERIVATION_DRIFT"):
        gate.validate_final_subtitle_audio_check(captured, final_srt, media)


def test_validation_does_not_call_ffmpeg_or_provider(tmp_path: Path, monkeypatch) -> None:
    record, final_srt, media = _record(tmp_path, intro_offset_ms=0)
    captured = gate.capture_final_subtitle_audio_check(
        record,
        final_srt,
        tmp_path / "evidence",
        "candidate",
        adapters=_adapters(witness_rows=_ROWS, calls={}),
    )
    unavailable = gate.FinalSubtitleAudioGateAdapters(
        lambda *_args: (_ for _ in ()).throw(AssertionError("ffmpeg called")),
        lambda *_args: (_ for _ in ()).throw(AssertionError("provider called")),
        lambda *_args: (_ for _ in ()).throw(AssertionError("provider converter called")),
    )
    monkeypatch.setattr(gate, "_DEFAULT_ADAPTERS", unavailable)
    assert gate.validate_final_subtitle_audio_check(captured, final_srt, media)["status"] == "PASS"


_POSTBURN_ROWS = [
    (1_000, 5_000, "开场这句内容很特别"),
    (8_000, 12_000, "前段这里继续说明问题"),
    (18_000, 22_000, "中段这里保留完整语义"),
    (30_000, 34_000, "这里有乱码需要审看"),
    (45_000, 49_000, "最后我们明确完成收束"),
]
_POSTBURN_WITNESS_ROWS = [
    (start + 6_200, end + 6_200, text)
    for start, end, text in _POSTBURN_ROWS
]
# Cue 4 reads 更正 in the witness but 乱码 in the final. The deterministic
# witness-disagreement nomination now turns that into an exact-final question
# (see tests/test_witness_disagreement.py); the scripted-CPA fixtures below use
# a pinyin-equal witness so they keep exercising CPA-discovered findings only.
_POSTBURN_DISAGREEING_WITNESS_ROWS = [
    (start, end, "这里有更正需要审看" if index == 3 else text)
    for index, (start, end, text) in enumerate(_POSTBURN_WITNESS_ROWS)
]
_POSTBURN_WITNESS_ROWS[3] = (
    _POSTBURN_WITNESS_ROWS[3][0],
    _POSTBURN_WITNESS_ROWS[3][1],
    "这里有乱马需要审看",
)


def _postburn_record(tmp_path: Path, *, disagreeing: bool = False) -> tuple[dict, Path, Path]:
    record, final_srt, media = _record(
        tmp_path,
        intro_offset_ms=6_200,
        rows=_POSTBURN_ROWS,
    )
    return (
        gate.capture_final_subtitle_audio_check(
            record,
            final_srt,
            tmp_path / "evidence",
            "candidate",
            adapters=_adapters(
                witness_rows=(
                    _POSTBURN_DISAGREEING_WITNESS_ROWS if disagreeing else _POSTBURN_WITNESS_ROWS
                ),
                calls={},
            ),
        ),
        final_srt,
        media,
    )


def _postburn_chat_audit(final_srt: Path) -> dict:
    return {
        "final_review_audit": {
            "schema_version": "final-review-audit.v2",
            "reviewed_srt_sha256": _sha(final_srt),
            "status": "CLEAN",
            "release_gate": "PASS",
            "findings": [],
            "validated_finding_count": 0,
        }
    }
