"""Mid-clip `trim` of agreed unrelated `topic` interludes leaving `< CLIP_MIN_SECONDS` routes the clip to `short_queue`
(`TRIM_SHORT_QUEUED`) instead of falling back to `NONE` and publishing the uncut clip standalone."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx, pin_fake_host, srt

from src.autoslice.manual_lane import auto_run, cli, gates, short_queue, speaker_v8, subtitle_track, terminal, trim_run
from src.autoslice.manual_lane.runner import RunReport
from src.autoslice.manual_lane.srt_text import format_srt
from src.autoslice.manual_lane.state import ClipState

HOST = speaker_v8.HOST
CID = "clip"

# 15-cue clip of 123.6 s (start_ms=100_000, end_ms=223_600):
# Cues 4..6 (20.0..48.0 s, 28.0 s) and cues 10..12 (75.0..102.0 s, 27.0 s) are mid-talk song-request topic interludes
# (55.0 s total <= 50% of 123.6 s, passing EDGE, NO_THANKS, and TOPIC_TOO_LONG), while cutting both leaves
# [0.0, 15.35], [53.88, 71.35], [104.02, 123.6] -> 15.35 + 17.47 + 19.58 = 52.4 s (< 60.0 s).
_SPANS_S: tuple[tuple[float, float, str], ...] = (
    (0.0, 5.0, "正题第一句"),
    (5.5, 10.0, "正题第二句"),
    (10.5, 15.0, "正题第三句"),
    (20.0, 29.0, "插话登记一下第一首点歌"),
    (29.5, 38.5, "插话把歌名记到本子上"),
    (39.0, 48.0, "插话这首排在第三位"),
    (54.0, 59.5, "回到正题第四句"),
    (60.0, 65.5, "回到正题第五句"),
    (66.0, 71.0, "回到正题第六句"),
    (75.0, 84.0, "插话再登记一首点歌"),
    (84.5, 93.0, "插话确认伴奏版本"),
    (93.5, 102.0, "插话点歌名单先收口"),
    (104.14, 110.5, "正题收尾第七句"),
    (111.0, 117.0, "正题收尾第八句"),
    (117.5, 123.6, "正题收尾第九句"),
)


def _topic_answer(*spans: tuple[int, int]) -> str:
    return json.dumps(
        {"remove": [{"start_cue": a, "end_cue": b, "kind": "topic", "why": "点歌登记插话"} for a, b in spans]},
        ensure_ascii=False,
    )


def _thanks_answer(*spans: tuple[int, int]) -> str:
    return json.dumps(
        {"remove": [{"start_cue": a, "end_cue": b, "kind": "thanks", "thanked": "x", "why": "单纯致谢"} for a, b in spans]},
        ensure_ascii=False,
    )


def _make_talk_clip(
    task: Path,
    cpa: FakeCpa,
    *,
    thanks_text: bool = False,
    include_seat_reason: bool = False,
    seat_reason_value: str | None = None,
):
    cues = [
        {
            "start_s": s,
            "end_s": e,
            "text": (f"谢谢大家送出的礼物{i}" if thanks_text and i in (4, 5, 6, 10, 11, 12) else text),
            "speaker": HOST,
        }
        for i, (s, e, text) in enumerate(_SPANS_S, 1)
    ]
    ctx = make_ctx(task, remote=FakeRemote(), cpa=cpa, bcut_text=srt(80))
    entry = {
        "cid": CID,
        "candidate_id": CID,
        "source": {"name": "seg_01", "path": "/rec/seg_01.flv", "directory": "/rec"},
        "start_ms": 100_000,
        "end_ms": 223_600,
        "cue_ids": ["1", "15"],
        "hook": "主线故事钩子",
        **({"seat_reason": seat_reason_value} if include_seat_reason else {}),
    }
    sel_path = task / "entries" / f"{CID}.json"
    sel_path.parent.mkdir(parents=True, exist_ok=True)
    sel_path.write_text(json.dumps({"input_pool": [entry]}, ensure_ascii=False), encoding="utf-8")

    clip = ctx.state.data["clip"]
    clip.update(
        recording_date="2026-12-18",
        source_name="seg_01.flv",
        start_ms=100_000,
        end_ms=223_600,
        start_cue=1,
        end_cue=15,
        hook="主线故事钩子",
        selection_file=str(sel_path),
    )
    for rel, body in (
        ("subs/final.srt", subtitle_track.format_blocks(cues, labels=False)),
        ("speaker/speaker.srt", subtitle_track.format_blocks(cues, labels=True)),
        ("subs/doubts.json", "[]"),
        (
            "asr/bcut.srt",
            format_srt([{"id": i, "start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"]} for i, c in enumerate(cues, 1)]),
        ),
        (
            "boundary/decision.json",
            json.dumps({"adopted": {"start_cue": 1, "end_cue": 15, "start_ms": 100_000, "end_ms": 223_600}}),
        ),
    ):
        path = ctx.clip_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    for key in ("boundary", "dedupe", "cut", "subtitles", "speaker"):
        ctx.state.record(key, ok=True, reason="", products={}, cpa=[], note="")
    return ctx


def _wire_cli(monkeypatch: pytest.MonkeyPatch, ctx) -> list[tuple[str, int | None]]:
    pin_fake_host(monkeypatch)
    monkeypatch.setattr(cli, "SshRemote", lambda **_k: ctx.adapters.remote)
    monkeypatch.setattr(cli, "SshCpaJudge", lambda _remote: ctx.adapters.cpa)
    monkeypatch.setattr(cli, "DanmakuSource", lambda: ctx.adapters.danmaku)
    calls: list[tuple[str, int | None]] = []

    def fake_run_clip(run_ctx, steps, *, until=None, upload=False, quote=None, **_schedule):
        calls.append((run_ctx.state.data["clip"]["cid"], until))
        return RunReport(passed=[1, 0, 2, 3, 4], stopped_at=None, reason="")

    monkeypatch.setattr(cli, "run_clip", fake_run_clip)
    return calls


@pytest.mark.parametrize(
    "include_seat_reason,seat_reason_value",
    [(False, None), (True, None)],
    ids=["seat_reason_absent", "seat_reason_none"],
)
def test_agreed_topic_trim_leaving_under_min_seconds_queues_for_compilation_and_halts_standalone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    include_seat_reason: bool,
    seat_reason_value: str | None,
) -> None:
    ans = _topic_answer((4, 6), (10, 12))
    cpa = FakeCpa([ans, ans])
    ctx = _make_talk_clip(
        tmp_path,
        cpa,
        include_seat_reason=include_seat_reason,
        seat_reason_value=seat_reason_value,
    )

    result = trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)
    assert result["status"] == gates.TRIM_SHORT_QUEUED
    assert result["kept_s"] == pytest.approx(52.4)
    assert result["short_spans"] == [[4, 6], [10, 12]]
    assert result["pieces_ms"] == [[100_000, 115_350], [153_880, 171_350], [204_020, 223_600]]
    assert result["successor"] is None
    assert not (tmp_path / "state" / f"{CID}_trim.json").exists()

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    assert state.data["clip"].get("status") is None
    assert state.step("burn")["status"] == "STOPPED"
    assert state.step("burn")["reason"] == gates.TRIM_SHORT_QUEUED
    assert terminal.stopped_at(state) == ("burn", gates.TRIM_SHORT_QUEUED)
    assert gates.TRIM_SHORT_QUEUED in terminal.STOPS
    assert not terminal.is_terminal_stop(gates.TRIM_SHORT_QUEUED)

    # Idempotent FINAL status: second call makes no extra CPA requests, and `cmd_trim` exits 0.
    calls = _wire_cli(monkeypatch, ctx)
    assert cli.main(["trim", "--task-dir", str(tmp_path), "--cid", CID]) == 0
    trim_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert trim_out["status"] == gates.TRIM_SHORT_QUEUED
    assert cpa.calls == ["trim-1", "trim-2"]

    # `run --trim` stops cleanly after Step 4 + trim without advancing to Step 5 standalone.
    rc = cli.main(["run", "--task-dir", str(tmp_path), "--cid", CID, "--trim"])
    run_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 1
    assert calls == [(CID, 4)]
    assert run_out["cid"] == CID
    assert run_out["stopped_at"] == 5
    assert run_out["reason"] == gates.TRIM_SHORT_QUEUED
    assert run_out["trim"]["status"] == gates.TRIM_SHORT_QUEUED

    # Unattended `auto_run.pending` skips `TRIM_SHORT_QUEUED` clips (neither re-run nor marked stuck).
    for upload in (False, True):
        to_run, stuck = auto_run.pending(tmp_path, {"clips": {}}, upload=upload, version="v1")
        assert to_run == [] and stuck == []

    # `short_queue.day_queue` lists the clip cleanly without KeyError when `seat_reason` is absent or None.
    day = {"built": [{"cid": CID, "state": str(tmp_path / "state" / f"{CID}.json")}]}
    built_leads: list[object] = []
    record = short_queue.day_queue(
        tmp_path,
        "2026-12-18",
        day,
        final=True,
        build=lambda _t, _d, _a, lead: built_leads.append(lead) or {},
        adapters=ctx.adapters,
    )
    assert record is not None
    assert not built_leads
    assert record["status"] == "WAITING"
    assert len(record["pieces"]) == 1
    assert record["pieces"][0]["cid"] == CID
    assert record["pieces"][0]["pieces_ms"] == [[100_000, 115_350], [153_880, 171_350], [204_020, 223_600]]
    assert record["waiting"][0]["cid"] == CID
    assert record["waiting"][0]["why"].startswith("NO_THEME：")


def test_pure_thanks_spans_leaving_under_min_seconds_still_return_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ans = _thanks_answer((4, 6), (10, 12))
    ctx = _make_talk_clip(tmp_path, FakeCpa([ans, ans]), thanks_text=True)

    result = trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)
    assert result["status"] == "NONE"
    assert [v["veto"] for v in result["vetoed"]] == ["TOO_SHORT", "TOO_SHORT"]

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    assert state.step("burn") == {}

    # Because status is NONE (not TRIM_SHORT_QUEUED), `run --trim` proceeds with the original clip as before.
    calls = _wire_cli(monkeypatch, ctx)
    rc = cli.main(["run", "--task-dir", str(tmp_path), "--cid", CID, "--trim"])
    run_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0
    assert calls == [(CID, 4), (CID, None)]
    assert run_out["trim"]["status"] == "NONE"
