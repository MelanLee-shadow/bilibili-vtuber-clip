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






def _write_discover_ledger(task: Path, date: str, day: dict) -> dict[str, dict]:
    from src.autoslice.manual_lane import discover

    days = {date: day}
    path = discover.ledger_path(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": days}, ensure_ascii=False), encoding="utf-8")
    return days


@pytest.mark.parametrize(
    ("day_status", "settled", "queue_status", "waiting_why", "expect_terminal"),
    [
        ("COMPLETE", True, "WAITING", "NO_THEME：没有必切看点（片中剪除后转入），不自动成组", True),
        ("COMPLETE", True, "WAITING", "NOT_A_THEME：必切看点「联动同场」不是题材，同晚几段未必是同一件事，不自动成组", False),
        ("COMPLETE", False, "WAITING", "NO_THEME：没有必切看点（片中剪除后转入），不自动成组", False),
        ("PARTIAL", True, "WAITING", "NO_THEME：没有必切看点（片中剪除后转入），不自动成组", False),
        ("COMPLETE", True, "WAITING_FOR_BOUNDARY", "当天还有 1 条片没定边界", False),
        ("COMPLETE", True, "WAITING", "ALONE：同题材 1 段合计 52.4s", False),
        ("COMPLETE", True, "WAITING", "TOO_SHORT：同题材 2 段合计 55.0s", False),
    ],
    ids=[
        "settled-no-theme-declined",
        "settled-not-a-theme-waits",
        "unsettled-day-waits",
        "partial-day-waits",
        "waiting-for-boundary-waits",
        "themed-alone-waits",
        "themed-too-short-waits",
    ],
)
def test_trim_short_queued_terminal_only_on_settled_ungroupable_day(
    tmp_path: Path,
    day_status: str,
    settled: bool,
    queue_status: str,
    waiting_why: str,
    expect_terminal: bool,
) -> None:
    ans = _topic_answer((4, 6), (10, 12))
    ctx = _make_talk_clip(tmp_path, FakeCpa([ans, ans]))
    result = trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)
    assert result["status"] == gates.TRIM_SHORT_QUEUED

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    clip_dir = tmp_path / "clips" / CID
    date = "2026-12-18"
    day = {
        "status": day_status,
        "settled": settled,
        "built": [{"cid": CID, "state": str(state.path)}],
        short_queue.QUEUE_KEY: {
            "status": queue_status,
            "made": [],
            "failures": [],
            "pieces": [{"cid": CID}],
            "waiting": [{"cid": CID, "why": waiting_why}],
        },
    }
    days = _write_discover_ledger(tmp_path, date, day)

    end = terminal.ends(state, clip_dir)
    if expect_terminal:
        assert end == terminal.End("DECLINED", gates.TRIM_SHORT_QUEUED, waiting_why)
        assert terminal.day_done(state, clip_dir, {}) == "DECLINED"
        assert terminal.seat_end(state, clip_dir, state_of=lambda _c: None) == "DECLINED"
        assert terminal.waiting_clips(tmp_path, {CID: state}, {}, now=0.0) == {}
        assert auto_run.recordings_released(tmp_path, days, {CID: state}, {}, now=0.0) == [date]
        note_lines = terminal.notes(state, clip_dir)
        assert len(note_lines) == 1
        assert "排进同场短片合集队列" not in note_lines[0]
        assert "终态，不再续跑，不挡当天回收" in note_lines[0]
    else:
        assert end is None
        assert terminal.day_done(state, clip_dir, {}) is None
        assert terminal.seat_end(state, clip_dir, state_of=lambda _c: None) is None
        assert terminal.waiting_clips(tmp_path, {CID: state}, {}, now=0.0) == {date: [CID]}
        assert auto_run.recordings_released(tmp_path, days, {CID: state}, {}, now=0.0) == []


def test_boundary_short_queued_must_cut_no_theme_stays_non_terminal(tmp_path: Path) -> None:
    """Owner-marked / must-cut `BOUNDARY_SHORT_QUEUED` clips still wait for a person even on a settled `NO_THEME` day."""
    ctx = _make_talk_clip(tmp_path, FakeCpa([]))
    ctx.state.record("boundary", ok=False, reason=gates.BOUNDARY_SHORT_QUEUED, products={}, cpa=[], note="必切短片")
    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    clip_dir = tmp_path / "clips" / CID
    day = {
        "status": "COMPLETE",
        "settled": True,
        "built": [{"cid": CID, "state": str(state.path)}],
        short_queue.QUEUE_KEY: {
            "status": "WAITING",
            "made": [],
            "failures": [],
            "pieces": [{"cid": CID}],
            "waiting": [{"cid": CID, "why": "NO_THEME：没有必切看点（只有频道主标记），不自动成组"}],
        },
    }
    days = _write_discover_ledger(tmp_path, "2026-12-18", day)
    assert terminal.ends(state, clip_dir) is None
    assert terminal.day_done(state, clip_dir, {}) is None
    assert auto_run.recordings_released(tmp_path, days, {CID: state}, {}, now=0.0) == []


def _patch_entry(ctx, **updates) -> None:
    sel_path = Path(ctx.state.data["clip"]["selection_file"])
    doc = json.loads(sel_path.read_text(encoding="utf-8"))
    doc["input_pool"][0].update(updates)
    sel_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def test_trim_short_queued_owner_mark_stays_non_terminal_and_locks_recording(tmp_path: Path) -> None:
    """Owner-marked must-cut clip trimmed under 60s stays non-terminal on a settled COMPLETE day and locks recordings."""
    ans = _topic_answer((4, 6), (10, 12))
    ctx = _make_talk_clip(tmp_path, FakeCpa([ans, ans]))
    _patch_entry(ctx, owner_mark={"at_ms": 120_000, "text": "切一下"})
    result = trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)
    assert result["status"] == gates.TRIM_SHORT_QUEUED

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    clip_dir = tmp_path / "clips" / CID
    date = "2026-12-18"
    day = {"status": "COMPLETE", "settled": True, "built": [{"cid": CID, "state": str(state.path)}]}
    record = short_queue.day_queue(tmp_path, date, day, final=True, build=lambda *_a: {}, adapters=ctx.adapters)
    assert record is not None and record["waiting"][0]["why"].startswith("NO_THEME：没有必切看点（只有频道主标记）")
    days = _write_discover_ledger(tmp_path, date, day)

    assert short_queue.is_must_cut_clip(state) is True
    assert terminal.ends(state, clip_dir) is None
    assert terminal.day_done(state, clip_dir, {}) is None
    assert auto_run.recordings_released(tmp_path, days, {CID: state}, {}, now=0.0) == []


def test_trim_short_queued_not_a_theme_must_cut_stays_non_terminal_and_locks_recording(tmp_path: Path) -> None:
    """Must-cut clip with non-theme draw (`NOT_A_THEME`, e.g. collab) trimmed under 60s stays non-terminal."""
    from src.autoslice.manual_lane.discover_select import MUST_CUT

    ans = _topic_answer((4, 6), (10, 12))
    ctx = _make_talk_clip(tmp_path, FakeCpa([ans, ans]), include_seat_reason=True, seat_reason_value=MUST_CUT)
    _patch_entry(ctx, must_cut=["collab"])
    result = trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)
    assert result["status"] == gates.TRIM_SHORT_QUEUED

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    clip_dir = tmp_path / "clips" / CID
    date = "2026-12-18"
    day = {"status": "COMPLETE", "settled": True, "built": [{"cid": CID, "state": str(state.path)}]}
    record = short_queue.day_queue(tmp_path, date, day, final=True, build=lambda *_a: {}, adapters=ctx.adapters)
    assert record is not None and record["waiting"][0]["why"].startswith("NOT_A_THEME：")
    days = _write_discover_ledger(tmp_path, date, day)

    assert short_queue.is_must_cut_clip(state) is True
    assert terminal.ends(state, clip_dir) is None
    assert terminal.day_done(state, clip_dir, {}) is None
    assert auto_run.recordings_released(tmp_path, days, {CID: state}, {}, now=0.0) == []


@pytest.mark.parametrize(
    "raw_ledger",
    [
        None,
        "{}",
        json.dumps({"schema": "wrong.schema.v0", "days": {}}),
        "[]",
        "null",
        "{not-json",
        json.dumps({"schema": "manual-lane.discover-ledger.v1", "days": [1, 2]}),
        json.dumps({
            "schema": "manual-lane.discover-ledger.v1",
            "days": {
                "2026-12-18": {
                    "status": "COMPLETE",
                    "settled": True,
                    "short_queue": {"status": "WAITING", "waiting": ["corrupted"], "failures": []},
                }
            },
        }),
        json.dumps({
            "schema": "manual-lane.discover-ledger.v1",
            "days": {
                "2026-12-18": {
                    "status": "COMPLETE",
                    "settled": True,
                    "short_queue": {
                        "status": "WAITING",
                        "waiting": [{"cid": CID, "why": "NO_THEME：没有必切看点（片中剪除后转入），不自动成组"}],
                        "failures": ["corrupted"],
                    },
                }
            },
        }),
    ],
    ids=[
        "missing-ledger",
        "empty-object-bad-schema",
        "wrong-schema",
        "top-level-list",
        "top-level-null",
        "invalid-json",
        "non-dict-days",
        "corrupted-waiting-item",
        "corrupted-failures-item",
    ],
)
def test_trim_short_queued_corrupted_or_missing_ledger_fails_closed(tmp_path: Path, raw_ledger: str | None) -> None:
    """Missing or malformed `discover/ledger.json` must fail closed (None) without crashing or releasing recordings."""
    from src.autoslice.manual_lane import discover

    ans = _topic_answer((4, 6), (10, 12))
    ctx = _make_talk_clip(tmp_path, FakeCpa([ans, ans]))
    assert trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)["status"] == gates.TRIM_SHORT_QUEUED

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    clip_dir = tmp_path / "clips" / CID
    ledger_file = discover.ledger_path(tmp_path)
    if raw_ledger is not None:
        ledger_file.parent.mkdir(parents=True, exist_ok=True)
        ledger_file.write_text(raw_ledger, encoding="utf-8")

    assert terminal.ends(state, clip_dir) is None
    assert terminal.day_done(state, clip_dir, {}) is None


def test_trim_short_queued_cross_midnight_segment_follows_recording_date(tmp_path: Path) -> None:
    """A post-midnight segment belonging to `recording_date=''` checks `days['']`, not ''."""
    ans = _topic_answer((4, 6), (10, 12))
    ctx = _make_talk_clip(tmp_path, FakeCpa([ans, ans]))
    ctx.state.data["clip"]["source_name"] = "2026-12-19_00-30-00_seg02.flv"
    ctx.state.data["clip"]["recording_date"] = "2026-12-18"
    ctx.state.save()
    assert trim_run.trim_clip(task=tmp_path, cid=CID, adapters_for=lambda _rd: ctx.adapters)["status"] == gates.TRIM_SHORT_QUEUED

    state = ClipState.load(tmp_path / "state" / f"{CID}.json")
    clip_dir = tmp_path / "clips" / CID
    # Only the next calendar day  is settled; the clip's own recording_date  is still unsettled.
    from src.autoslice.manual_lane import discover

    ledger_days = {
        "2026-12-18": {
            "status": "COMPLETE",
            "settled": False,
            "built": [{"cid": CID, "state": str(state.path)}],
            short_queue.QUEUE_KEY: {
                "status": "WAITING",
                "made": [],
                "failures": [],
                "waiting": [{"cid": CID, "why": "NO_THEME：没有必切看点（片中剪除后转入），不自动成组"}],
            },
        },
        "2026-12-19": {
            "status": "COMPLETE",
            "settled": True,
            "built": [{"cid": CID, "state": str(state.path)}],
            short_queue.QUEUE_KEY: {
                "status": "WAITING",
                "made": [],
                "failures": [],
                "waiting": [{"cid": CID, "why": "NO_THEME：没有必切看点（片中剪除后转入），不自动成组"}],
            },
        },
    }
    path = discover.ledger_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": ledger_days}, ensure_ascii=False), encoding="utf-8")

    assert terminal.ends(state, clip_dir) is None
    assert auto_run.recordings_released(tmp_path, ledger_days, {CID: state}, {}, now=0.0) == ["2026-12-19"]

    # Once the clip's own recording_date  becomes settled, it ends as DECLINED and releases .
    ledger_days["2026-12-18"]["settled"] = True
    path.write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": ledger_days}, ensure_ascii=False), encoding="utf-8")
    assert terminal.ends(state, clip_dir) == terminal.End(
        "DECLINED", gates.TRIM_SHORT_QUEUED, "NO_THEME：没有必切看点（片中剪除后转入），不自动成组"
    )
    assert auto_run.recordings_released(tmp_path, ledger_days, {CID: state}, {}, now=0.0) == ["2026-12-18", "2026-12-19"]
