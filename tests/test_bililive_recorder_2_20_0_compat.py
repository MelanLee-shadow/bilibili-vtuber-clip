"""What BililiveRecorder 2.20.0 changes for the adapter (read from the v2.18.0...v2.20.0 source and a real 2.20.0 xml from N100):
a `<gift>` line now exists for the platform's SEND_GIFT_V2 message (its raw is `{"dmscore":…,"pb":"<base64 protobuf>"}`, one element per
gift item), and the SessionStarted / FileOpening webhook payloads carry two more fields, Qn and QnDescription."""
from __future__ import annotations

import json
from pathlib import Path

from ops.recording import bililive_recorder_adapter as adapter

ROOM = 123456
RELATIVE = "Videos/123456/2026-12-13/123456_20261213-21-00-00.flv"


def _raw(attr: dict) -> str:
    return json.dumps(attr, ensure_ascii=False, separators=(",", ":")).replace("&", "&amp;").replace('"', "&quot;")


def test_send_gift_v2_elements_convert_one_event_per_gift_item(tmp_path: Path) -> None:
    v2 = {"dmscore": 1512, "pb": "CKOwtg8SD+WNgem6u+S5g29yaWVudA=="}
    xml = tmp_path / "123456_20261213-21-00-00.xml"
    xml.write_text(
        '<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorder version="2.20.0"/>'
        '<BililiveRecorderRecordInfo roomid="123456" name="主播" title="测试" start_time="2026-12-13T21:00:00+08:00"/>'
        f'<gift ts="138.800" user="甲" uid="1" giftname="薯条" giftcount="3" raw="{_raw(v2)}" />'
        # one message with two items is written as two elements that share ts and raw
        f'<gift ts="139.000" user="乙" uid="2" giftname="薯条" giftcount="1" raw="{_raw(v2)}" />'
        f'<gift ts="139.000" user="乙" uid="2" giftname="情书" giftcount="2" raw="{_raw(v2)}" />'
        "</i>",
        encoding="utf-8",
    )

    data, info, count = adapter.xml_to_jsonl(xml)

    rows = [json.loads(line) for line in data.decode("utf-8").splitlines()]
    assert count == 3 and info["roomid"] == "123456"
    assert [row["cmd"] for row in rows] == ["SEND_GIFT"] * 3
    assert all(row["data"] == v2 for row in rows)


def _events(extra_opening: dict, extra_started: dict) -> list[dict]:
    started = {"EventType": "SessionStarted", "EventTimestamp": "2026-12-13T21:00:00+08:00",
               "EventId": "33333333-3333-4333-8333-333333333333",
               "EventData": {"RoomId": ROOM, "SessionId": "session-a", **extra_started}}
    opening = {"EventType": "FileOpening", "EventTimestamp": "2026-12-13T21:00:00+08:00",
               "EventId": "44444444-4444-4444-8444-444444444444",
               "EventData": {"RoomId": ROOM, "SessionId": "session-a", "RelativePath": RELATIVE,
                             "FileOpenTime": "2026-12-13T21:00:00+08:00", **extra_opening}}
    closed = {"EventType": "FileClosed", "EventTimestamp": "2026-12-13T21:30:00+08:00",
              "EventId": "55555555-5555-4555-8555-555555555555",
              "EventData": {"RoomId": ROOM, "SessionId": "session-a", "RelativePath": RELATIVE, "FileSize": 1234,
                            "Duration": 1800.0, "FileOpenTime": "2026-12-13T21:00:00+08:00",
                            "FileCloseTime": "2026-12-13T21:30:00+08:00"}}
    return [started, opening, closed]


def _ledger(tmp_path: Path, name: str, events: list[dict]) -> dict:
    journal = tmp_path / name
    for event in events:
        adapter.append_webhook_event(journal, event, room_id=ROOM)
    state: dict = {}
    assert adapter.reconcile_webhook_journal(journal, state, room_id=ROOM)
    assert not adapter.reconcile_webhook_journal(journal, state, room_id=ROOM)
    return state["webhook_files"]


def test_the_qn_fields_of_2_19_webhooks_change_nothing_in_the_ledger(tmp_path: Path) -> None:
    qn = {"Qn": 10000, "QnDescription": "原画"}
    old = _ledger(tmp_path, "old.jsonl", _events({}, {}))
    new = _ledger(tmp_path, "new.jsonl", _events(qn, qn))

    assert new == old
    assert next(iter(new.values()))["status"] == "CLOSED"
