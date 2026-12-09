from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from src.autoslice import native_audio_budget_receipt as receipts
from src.autoslice.mai_transcription import MAI_MODEL
from src.autoslice.moss_transcription import MOSS_MODEL
from src.autoslice.native_audio_budget_receipt import BudgetReceiptPersistenceError


def _evidence(audio: bytes, *, provider: str) -> dict[str, object]:
    model = {"moss": MOSS_MODEL, "mai": MAI_MODEL}[provider]
    return {
        "provider": provider,
        "model": model,
        "status": "OBSERVED",
        "input_audio_sha256": hashlib.sha256(audio).hexdigest(),
        "response_sha256": ("a" if provider == "moss" else "b") * 64,
        "native_segments": [
            {"start_ms": 0, "end_ms": 500, "text": "原话"}
        ],
        "native_timeline": {"valid": True},
        "raw_response": {"text": "原话"},
    }


def test_source_hash_rejects_in_place_identity_drift_while_fd_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"stable before read")
    real_fstat = os.fstat
    calls = 0

    def mutate_after_open(fd: int) -> os.stat_result:
        nonlocal calls
        result = real_fstat(fd)
        calls += 1
        if calls == 1:
            with source.open("ab") as handle:
                handle.write(b"drift")
        return result

    monkeypatch.setattr(receipts.os, "fstat", mutate_after_open)
    with pytest.raises(
        BudgetReceiptPersistenceError,
        match="source changed while hashing",
    ):
        receipts._source_sha256_stable(source, label="test")
    assert calls == 2
