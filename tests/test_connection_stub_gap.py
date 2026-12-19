"""A connection stub is judged by its own bytes and its session, never by how far the next piece opens after it.

The fixture is connection_stub_fixture: the stub closes at 20:29:53.17, the same-session
successor (closed, finalized) opens 1.18 s later.  The two real cases that outgrew the old 3 s cap were
3.157 s  and about 29 min 57 s .
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ops.recording import bililive_recorder_adapter as adapter
from ops.recording import recording_archive as identity
from tests.connection_stub_fixture import _connection_stub_fixture


def _successor_opens(webhook_files: dict, successor: Path, opened: str) -> str:
    key = f"{successor.parent.name}/{successor.name}"
    webhook_files[key]["file_open_time"] = opened
    return key


def _build(stub: Path, root: Path, webhook_files: dict, finalized: dict):
    return adapter.build_connection_stub_disposition(
        stub, record_root=root, webhook_files=webhook_files, finalized=finalized
    )


@pytest.mark.parametrize(
    ("opened", "gap"),
    [
        ("2026-08-12T20:29:56.3286935+08:00", 3.157),
        ("2026-08-12T20:59:50.1716935+08:00", 1797.0),
    ],
)
def test_stub_is_judged_whatever_the_gap_and_the_mover_stops_waiting(
    tmp_path: Path, monkeypatch, opened: str, gap: float
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    successor_key = _successor_opens(webhook_files, successor, opened)
    stub_key = f"{stub.parent.name}/{stub.name}"
    state = {"webhook_files": webhook_files, "finalized": finalized, "source_dispositions": {}}
    assert identity.predecessor_awaiting_disposition(state, successor_key) == stub_key

    row = _build(stub, tmp_path, webhook_files, finalized)

    assert row is not None
    assert row["session"]["successor_gap_seconds"] == pytest.approx(gap, abs=1e-6)
    adapter.validate_connection_stub_disposition(
        stub, row, record_root=tmp_path, webhook_files=webhook_files, finalized=finalized
    )
    state["source_dispositions"][stub_key] = row
    assert identity.predecessor_awaiting_disposition(state, successor_key) is None


def test_successor_must_not_open_before_the_stub_closes(tmp_path: Path, monkeypatch) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    _successor_opens(webhook_files, successor, "2026-08-12T20:29:53.0000000+08:00")
    assert _build(stub, tmp_path, webhook_files, finalized) is None


@pytest.mark.parametrize("unsettled", ["not_finalized", "still_open"])
def test_successor_must_be_closed_and_finalized_however_far_it_is(
    tmp_path: Path, monkeypatch, unsettled: str
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    key = _successor_opens(webhook_files, successor, "2026-08-12T20:59:50.1716935+08:00")
    assert _build(stub, tmp_path, webhook_files, finalized) is not None
    if unsettled == "not_finalized":
        finalized.pop(key)
    else:
        webhook_files[key]["status"] = "OPEN"
    assert _build(stub, tmp_path, webhook_files, finalized) is None
