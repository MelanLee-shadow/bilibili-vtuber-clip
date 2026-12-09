import hashlib
import json
from pathlib import Path

import pytest

import src.autoslice.independent_context_adjudication as independent_module


SOURCE = "1\n00:00:01,000 --> 00:00:04,000\n错误原句\n"
FINDING = {"cue_index": 1, "suspect": "错误", "suggestion": "误认",
           "proposed_full_cue": "误认原句", "repair_class": "phonetic"}


def _srt(*texts):
    return "\n\n".join(
        f"{index}\n00:00:{index * 5:02d},000 --> 00:00:{index * 5 + 4:02d},000\n{text}"
        for index, text in enumerate(texts, start=1)
    ) + "\n"


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _range_clip_context():
    return {
        "schema_version": "lidousha-clip-context.v1",
        "candidate_id": "candidate-range-test",
        "pieces": [
            {
                "source_media_sha256": hashlib.sha256(b"range-source").hexdigest()
            }
        ],
        "whole_clip_draft_srt_sha256": "unused-in-test",
        "context_sha256": "unused-in-test",
        "mutation_authorized": False,
    }


def _padded_recording_provenance(tmp_path, media_path):
    original = tmp_path / "recording.mp4"
    original.write_bytes(b"original recording bytes")
    original_sha = hashlib.sha256(original.read_bytes()).hexdigest()
    piece = tmp_path / "piece.mp4"
    piece.write_bytes(media_path.read_bytes())
    media_sha = hashlib.sha256(piece.read_bytes()).hexdigest()
    piece_proof = piece.with_suffix(".provenance.json")
    padded_proof = media_path.with_suffix(".provenance.json")
    _write_json(piece_proof, {
        "source_path": str(original), "source_sha256": original_sha,
        "source_media_binding": "sha256:" + original_sha,
        "start_ms": 438350, "end_ms": 617760,
        "output_path": str(piece), "output_sha256": media_sha,
    })
    _write_json(padded_proof, {
        "inputs": [{"path": str(piece), "sha256": media_sha}],
        "output_path": str(media_path), "output_sha256": media_sha,
    })
    return original_sha, original, piece, piece_proof, padded_proof


def _multi_padded_recording_provenance(tmp_path, media_path):
    """Create a producer-style padded output made from two real pieces."""
    original = tmp_path / "recording.mp4"
    original.write_bytes(b"original recording bytes")
    original_sha = hashlib.sha256(original.read_bytes()).hexdigest()
    pieces = []
    intervals = ((438350, 500000), (500000, 617760))
    media = media_path.read_bytes()
    split = len(media) // 2
    for index, (payload, (start_ms, end_ms)) in enumerate(
        zip((media[:split], media[split:]), intervals, strict=True)
    ):
        piece = tmp_path / f"piece_{index}.mp4"
        piece.write_bytes(payload)
        piece_sha = hashlib.sha256(payload).hexdigest()
        piece_proof = piece.with_suffix(".provenance.json")
        _write_json(piece_proof, {
            "source_path": str(original), "source_sha256": original_sha,
            "source_media_binding": "sha256:" + original_sha,
            "start_ms": start_ms, "end_ms": end_ms,
            "output_path": str(piece), "output_sha256": piece_sha,
        })
        pieces.append((piece, piece_proof, piece_sha, start_ms, end_ms))
    padded_proof = media_path.with_suffix(".provenance.json")
    _write_json(padded_proof, {
        "inputs": [
            {"path": str(piece), "sha256": piece_sha}
            for piece, _proof, piece_sha, _start, _end in pieces
        ],
        "output_path": str(media_path),
        "output_sha256": hashlib.sha256(media).hexdigest(),
    })
    return original_sha, original, pieces, padded_proof


def _source_context_provenance(tmp_path):
    """Build the one-piece source-context envelope used by stage40/41."""
    media = tmp_path / "source-context.mp4"
    source = tmp_path / "recording.flv"
    media.write_bytes(b"source-context-bytes")
    source.write_bytes(b"immutable-parent-recording")
    media_sha = hashlib.sha256(media.read_bytes()).hexdigest()
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    start_ms, end_ms = 1_075_200, 1_226_160
    row = {
        "piece_id": "piece_0",
        "source_path": str(source),
        "source_sha256": "sha256:" + source_sha,
        "source_start_ms": start_ms,
        "source_end_ms": end_ms,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "duration_ms": end_ms - start_ms,
        "materialized_path": str(media),
        "materialized_sha256": "sha256:" + media_sha,
    }
    provenance_path = tmp_path / "padded-context.provenance.json"
    provenance = {
        "schema_version": "lidousha-speaker-recut-provenance.v1",
        "source_path": str(source),
        "source_sha256": "sha256:" + source_sha,
        "source_start_ms": start_ms,
        "source_end_ms": end_ms,
        "padded_path": str(media),
        "padded_sha256": "sha256:" + media_sha,
        "padded_duration_ms": end_ms - start_ms,
        "parent_full_hash_recomputed": False,
        "parent_full_decode_repeated": False,
        "piece_provenance_rows": [row],
    }
    _write_json(provenance_path, provenance)
    request = {
        "clip_context_binding": {
            "source_media_sha256s": ["sha256:" + source_sha],
        },
    }
    return request, media, source, provenance_path, provenance, media_sha, source_sha


def test_source_context_provenance_binds_real_one_piece_recording(tmp_path):
    request, media, source, provenance_path, _provenance, media_sha, source_sha = (
        _source_context_provenance(tmp_path)
    )
    binding = independent_module._range_media_source_binding(
        request, str(media), media_sha,
    )
    assert binding == {
        "role": "PRODUCER_PADDED_MEDIA_FROM_RECORDING",
        "media_sha256": media_sha,
        "recording_sha256": source_sha,
        "recording_start_ms": 1_075_200,
        "recording_end_ms": 1_226_160,
        "padded_provenance_path": str(provenance_path),
        "padded_provenance_sha256": hashlib.sha256(provenance_path.read_bytes()).hexdigest(),
        "piece_count": 1,
        "piece_id": "piece_0",
        "piece_source_interval_ms": [1_075_200, 1_226_160],
    }
    assert source.is_file() and media.is_file()


@pytest.mark.parametrize("drift", ["source", "media", "row_interval", "row_media"])
def test_source_context_provenance_rejects_byte_or_binding_drift(tmp_path, drift):
    request, media, source, provenance_path, provenance, media_sha, _source_sha = (
        _source_context_provenance(tmp_path)
    )
    if drift == "source":
        source.write_bytes(b"changed-parent-recording")
    elif drift == "media":
        media.write_bytes(b"changed-source-context")
    else:
        row = dict(provenance["piece_provenance_rows"][0])
        if drift == "row_interval":
            row["end_ms"] += 1
        else:
            row["materialized_path"] = str(tmp_path / "other.mp4")
        provenance["piece_provenance_rows"] = [row]
        _write_json(provenance_path, provenance)
    assert independent_module._range_media_source_binding(
        request, str(media), media_sha,
    ) is None


def test_source_context_bad_legacy_sidecar_does_not_fallback_to_explicit_envelope(tmp_path):
    request, media, _source, _provenance_path, _provenance, media_sha, _source_sha = (
        _source_context_provenance(tmp_path)
    )
    legacy_path = media.with_suffix(".provenance.json")
    _write_json(legacy_path, {"schema_version": "ordinary-producer-padded.v1"})
    assert independent_module._range_media_source_binding(
        request, str(media), media_sha,
    ) is None


def _refresh_receipt_binding(bindings, provider, row):
    provider_binding = bindings["providers"][provider]
    receipt_path = Path(provider_binding["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt.update({key: row[key] for key in independent_module._RECEIPT_FIELDS})
    receipt_sha = _write_json(receipt_path, receipt)
    provider_binding["receipt_sha256"] = receipt_sha
    row["receipt_sha256"] = receipt_sha


def _answer(choice, *, candidate_id="", supported=False, prompt=None):
    answer = {"choice": choice, "candidate_id": candidate_id,
                       "ranking": [{"choice": choice, "p": .98},
                                   *[{"choice": c, "p": .01} for c in ("CURRENT", "PROPOSED", "NEITHER") if c != choice]],
                       "needs_audio": not supported, "reason": "实际原音候选与整片语境",
                       "current_utterance_supported": supported,
                       "current_utterance_support_reason": "目标原句得到支持" if supported else "原句仍无法成立"}
    if prompt is not None and "\nSPAN_REVIEW_INPUT\n" in prompt:
        data=json.loads(prompt.split("\nSPAN_REVIEW_INPUT\n",1)[1].split("\nEND_SPAN_REVIEW_INPUT\n",1)[0])
        # These existing minimal provider fixtures have no sealed acoustic
        # acquisitions. Respond to the current schema without fabricating any
        # alignment; compilation stays explicitly blocked, and only their
        # independently tested legacy full-utterance contract is exercised.
        answer['span_review']={'binding_sha256':data['binding']['binding_sha256'],
            'request_sha256':data['request_sha256'],
            'context_basis':'Synthetic legacy full-utterance contract; no sealed span acoustic authority.',
            'all_audio_questions_located':True,'target_needs_audio':not supported,
            'alignments':[],'audio_questions':[]}
    return json.dumps(answer)


def _sound_row(**changes):
    return {"kind":"environment_sound", "status":"OBSERVED", "start_ms":8000,
            "end_ms":8300,"description":"A brief hard impact after the phrase; object not established", **changes}
