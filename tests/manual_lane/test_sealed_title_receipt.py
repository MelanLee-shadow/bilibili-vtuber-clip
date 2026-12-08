"""An old-format title receipt is taken only when the file itself was sealed (lane_publish.title_receipt)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.autoslice.lane_publish import title_receipt as tr

CID = "fm-20100512-clip-a"
AUTHORITY = {"bvid": "BV1sealed0000", "aid": 111, "cid": 222, "candidate_id": CID}


def _write(path: Path, **binding) -> Path:
    doc = {"schema_version": tr.SCHEMA_VERSION, "status": "VERIFIED_TITLE_ONLY",
           "binding": {**AUTHORITY, "original_title": "旧标题", "final_title": "新标题", **binding}}
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _seal(monkeypatch, path: Path) -> Path:
    monkeypatch.setattr(tr, "SEALED_TITLE_RECEIPT_SHA256", frozenset({hashlib.sha256(path.read_bytes()).hexdigest()}))
    return path


def test_a_sealed_receipt_of_this_clip_bv_and_title_is_accepted(tmp_path, monkeypatch):
    receipt = _seal(monkeypatch, _write(tmp_path / "receipt.json"))
    tr.validate_sealed_title_receipt(receipt, authority=AUTHORITY, candidate_id=CID, title="新标题")


def test_a_hand_written_receipt_is_refused_however_well_formed(tmp_path):
    # the forgery this check exists for: a VERIFIED_TITLE_ONLY file nobody verified
    receipt = _write(tmp_path / "receipt.json")
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_NOT_SEALED"):
        tr.validate_sealed_title_receipt(receipt, authority=AUTHORITY, candidate_id=CID, title="新标题")


def test_a_sealed_receipt_edited_afterwards_is_refused(tmp_path, monkeypatch):
    receipt = _seal(monkeypatch, _write(tmp_path / "receipt.json"))
    _write(receipt, final_title="另一个标题")
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_NOT_SEALED"):
        tr.validate_sealed_title_receipt(receipt, authority=AUTHORITY, candidate_id=CID, title="另一个标题")


@pytest.mark.parametrize(("authority", "candidate_id"), [
    ({**AUTHORITY, "bvid": "BV1another000"}, CID),
    ({**AUTHORITY, "cid": 999}, CID),
    ({**AUTHORITY, "candidate_id": "fm-20100512-clip-b"}, "fm-20100512-clip-b"),
])
def test_a_sealed_receipt_of_another_clip_or_bv_is_refused(tmp_path, monkeypatch, authority, candidate_id):
    receipt = _seal(monkeypatch, _write(tmp_path / "receipt.json"))
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_IDENTITY_DRIFT"):
        tr.validate_sealed_title_receipt(receipt, authority=authority, candidate_id=candidate_id, title="新标题")


def test_a_sealed_receipt_does_not_cover_a_title_it_did_not_set(tmp_path, monkeypatch):
    receipt = _seal(monkeypatch, _write(tmp_path / "receipt.json"))
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_TITLE_CHAIN_INVALID"):
        tr.validate_sealed_title_receipt(receipt, authority=AUTHORITY, candidate_id=CID, title="第三个标题")
    unchanged = _seal(monkeypatch, _write(tmp_path / "same.json", final_title="旧标题"))
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_TITLE_CHAIN_INVALID"):
        tr.validate_sealed_title_receipt(unchanged, authority=AUTHORITY, candidate_id=CID, title="旧标题")


def test_a_sealed_file_that_is_not_a_verified_title_receipt_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps({"schema_version": tr.SCHEMA_VERSION, "status": "PLANNED", "binding": dict(AUTHORITY)}))
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_INVALID"):
        tr.validate_sealed_title_receipt(_seal(monkeypatch, path), authority=AUTHORITY, candidate_id=CID, title="新标题")


def test_a_receipt_that_cannot_be_read_is_refused(tmp_path):
    with pytest.raises(tr.TitleReceiptError, match="TITLE_RECEIPT_UNREADABLE"):
        tr.validate_sealed_title_receipt(tmp_path / "missing.json", authority=AUTHORITY, candidate_id=CID, title="新标题")


def test_no_receipt_is_sealed_in_this_repository():
    assert tr.SEALED_TITLE_RECEIPT_SHA256 == frozenset()
