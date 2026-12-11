"""A clip whose review ends in 「定不下」 is a terminal answer the lane recognises (undecidable.py).

Witness: semantictalk_1533470_1748520_12021200_m (12-06): step 9 DONE, d166 still low-confidence and meaning-changing after
both post-review listening rounds.  Nothing in the lane knew that was an ending: the round took it for unfinished, an uploading
round stopped it at the upload step again and again, and its day's recordings were never reclaimed."""
import json

import pytest
from test_auto_round import clip, round_
from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane import undecidable as terminal
from src.autoslice.manual_lane.cli import main
from src.autoslice.manual_lane.state import ClipState

WORDS = "那我们四个人能成为幽默小丑吗"
REVIEWED_AT = "2026-12-06T05:53:53Z"


def held_row(did="d166", **over):
    """A doubt the review left held: CPA's own verdict 低 / affects the meaning, only one run for the wording (is_hold)."""
    return {"id": did, "cue_id": 1, "current": WORDS, "start_s": 0.0, "end_s": 2.0, "readings": {}, "state": "KEEP",
            "final_text": WORDS, "confidence": "低", "affects_meaning": True, "runs_same": 1, **over}


def settled_row(did="d001"):
    return held_row(did, start_s=2.0, end_s=4.0, confidence="高", affects_meaning=False)


def reviewed(task, cid, *, rows=None, rounds=2, labels=None, package=True):
    """A clip with its review DONE: the doubt table and subtitles on disk, `rounds` post-review listening rounds recorded."""
    state = clip(task, cid, {"review": {"status": "DONE", "at": REVIEWED_AT}})
    state.data["review"] = {"wide_held": {"targets": [], "windows": [], "before_holds": 1, "rounds": [{"phase": "applied"}] * rounds}} if rounds else {}
    if labels:
        state.data["reviewer_labels"] = labels
    state.save()
    directory = task / "clips" / cid
    (directory / "subs").mkdir(parents=True, exist_ok=True)
    (directory / "subs/doubts.json").write_text(json.dumps(rows if rows is not None else [held_row(), settled_row()]), encoding="utf-8")
    (directory / "subs/final.srt").write_text(f"1\n00:00:00,000 --> 00:00:02,000\n{WORDS}\n\n2\n00:00:02,000 --> 00:00:04,000\n好的\n", encoding="utf-8")
    if package:
        (directory / "pkg").mkdir(exist_ok=True)
        (directory / "pkg/final.mp4").write_bytes(b"0")
    return state


def superseded(state):
    state.data["clip"]["status"] = "SUPERSEDED"
    state.save()


def load(task, cid):
    return ClipState.load(task / "state" / f"{cid}.json"), task / "clips" / cid


def test_a_review_with_a_sentence_still_held_after_every_listening_level_ends_undecidable(tmp_path):
    reviewed(tmp_path, "c1")
    assert terminal.undecidable(*load(tmp_path, "c1")) == [{"id": "d166", "sentence": WORDS}]


@pytest.mark.parametrize("make", [
    pytest.param(lambda t: reviewed(t, "c1", rounds=1), id="a listening level is left"),
    pytest.param(lambda t: reviewed(t, "c1", rounds=0), id="no listening round yet"),
    pytest.param(lambda t: reviewed(t, "c1", rows=[settled_row()]), id="nothing held"),
    pytest.param(lambda t: reviewed(t, "c1", rows=[held_row(affects_meaning=False)]), id="held only on a doubt that does not change the meaning"),
    pytest.param(lambda t: clip(t, "c1", {"subtitles": {"status": "DONE"}}), id="review not done"),
    pytest.param(lambda t: superseded(reviewed(t, "c1")), id="superseded"),
])
def test_it_is_not_undecidable_while_a_level_is_left_or_nothing_is_held(tmp_path, make):
    make(tmp_path)
    assert terminal.undecidable(*load(tmp_path, "c1")) == []


def test_a_clip_whose_products_are_not_here_is_not_claimed(tmp_path):
    clip(tmp_path, "c1", {"review": {"status": "DONE", "at": REVIEWED_AT}})
    assert terminal.undecidable(*load(tmp_path, "c1")) == []


def test_a_round_does_not_run_it_again_count_it_stuck_or_send_it_to_upload(tmp_path):
    reviewed(tmp_path, "undecided")
    clip(tmp_path, "fresh")
    for upload in (False, True):
        result, calls = round_(tmp_path, lambda cid: None, upload=upload)
        assert calls == [["fresh"]] and result["stuck"] == [] and result["undecidable"] == {"undecided": ["d166"]}
        assert ar.pending(tmp_path, {"clips": {}}, upload=upload)[0] == ["fresh"]


def test_without_the_terminal_state_the_same_clip_is_run_into_the_upload_step_again_every_round(tmp_path, monkeypatch):
    """The old behaviour, on the same clip: with the definition off (the code before this change) an uploading round runs it."""
    reviewed(tmp_path, "undecided")
    monkeypatch.setattr(terminal, "undecidable", lambda state, clip_dir: [])
    result, calls = round_(tmp_path, lambda cid: None, upload=True)
    assert calls == [["undecided"]] and "undecided" not in result["finished"]


def day(tmp_path, *, package):
    reviewed(tmp_path, "undecided", package=package)
    states = ar._states(tmp_path)
    return ar.recordings_released(tmp_path, {"2026-11-09": {"status": "COMPLETE"}}, states, {})


def test_the_days_recordings_are_released_while_the_undecided_clips_package_is_there(tmp_path):
    assert day(tmp_path, package=True) == ["2026-11-09"]


def test_the_day_stays_open_when_the_undecided_clips_package_is_gone(tmp_path):
    assert day(tmp_path, package=False) == []


def test_an_ordinary_unpublished_clip_still_keeps_its_day_open(tmp_path):
    clip(tmp_path, "plain", {"review": {"status": "DONE"}})
    assert ar.recordings_released(tmp_path, {"2026-11-09": {"status": "COMPLETE"}}, ar._states(tmp_path), {}) == []


def test_the_owners_listening_after_the_review_reopens_it(tmp_path):
    labels = {"imported_at": "2026-12-07T01:00:00Z", "labels": [{"doubt_id": "d166"}]}
    reviewed(tmp_path, "c1", labels=labels)
    assert terminal.undecidable(*load(tmp_path, "c1")) == []
    older = {"imported_at": "2026-12-05T01:00:00Z", "labels": [{"doubt_id": "d166"}]}      # heard before the review: it saw them
    reviewed(tmp_path, "c2", labels=older)
    assert terminal.undecidable(*load(tmp_path, "c2")) != []
    other = {"imported_at": "2026-12-07T01:00:00Z", "labels": [{"doubt_id": "d001"}]}       # a label for another sentence
    reviewed(tmp_path, "c3", labels=other)
    assert terminal.undecidable(*load(tmp_path, "c3")) != []


@pytest.mark.parametrize("start", ["review", "package", "subtitles"])
def test_redo_from_the_review_or_earlier_ends_it(tmp_path, start):
    from src.autoslice.manual_lane import redo
    from test_redo import no_adapters

    state = reviewed(tmp_path, "c1")
    state.data["clip"]["remote_dir"] = str(tmp_path / "remote")
    state.save()
    assert terminal.undecidable(*load(tmp_path, "c1"))
    redo.redo_clip(task=tmp_path, cid="c1", start=start, adapters_for=no_adapters)
    assert terminal.undecidable(*load(tmp_path, "c1")) == []


def cli(capsys, *args):
    assert main(list(args)) == 0
    return capsys.readouterr().out


def test_status_names_the_class_with_the_sentence_ids(tmp_path, capsys):
    reviewed(tmp_path, "undecided")
    clip(tmp_path, "fresh")
    out = cli(capsys, "status", "--task-dir", str(tmp_path))
    assert f"片 undecided  定不下（不发）：d166「{WORDS}」" in out
    assert "定不下（不发）的片" in out and f"undecided（d166「{WORDS}」）" in out and "片 fresh  还没开始" in out
    assert f"定不下（不发）：d166「{WORDS}」" in cli(capsys, "status", "--task-dir", str(tmp_path), "--cid", "undecided")
    assert "定不下" not in cli(capsys, "status", "--task-dir", str(tmp_path), "--cid", "fresh")


def test_the_listening_page_takes_the_undecided_sentences(tmp_path, capsys):
    state = reviewed(tmp_path, "undecided")
    directory = tmp_path / "clips/undecided"
    (directory / "asr").mkdir()
    (directory / "asr/bcut.srt").write_text(f"1\n00:00:00,000 --> 00:00:02,000\n{WORDS}\n\n2\n00:00:02,000 --> 00:00:04,000\n好的\n", encoding="utf-8")
    (directory / "cut").mkdir()
    (directory / "cut/probe.json").write_text("{}", encoding="utf-8")
    state.data["clip"]["remote_dir"] = str(tmp_path / "remote")
    state.save()
    from src.autoslice.manual_lane import cli as lane_cli

    seen = {}
    lane_cli.write_queue = lambda out, plans, remote_for: seen.update(plans=plans) or {"items": sum(len(p["items"]) for p in plans)}
    try:
        cli(capsys, "listen-queue", "--task-dir", str(tmp_path))
    finally:
        from src.autoslice.manual_lane import listen

        lane_cli.write_queue = listen.write_queue
    assert [(p["cid"], [i["doubt_id"] for i in p["items"]]) for p in seen["plans"]] == [("undecided", ["d166"])]


def _day_with_undecided(tmp_path, monkeypatch, *, package):
    """A finished day whose clips are all published but one that ended in 「定不下」 (test_published_definition's day)."""
    from test_published_definition import PAIR, PAIR_ROWS, discover_day, world

    work, task, _base, _registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    kept = discover_day(work, task, monkeypatch)
    state = reviewed(task, "undecided", package=package)
    state.data["clip"]["recording_date"] = ClipState.load(task / "state/pub.json").data["clip"]["recording_date"]
    state.save()
    return task, kept


@pytest.mark.parametrize("package,reclaimed", [(True, True), (False, False)], ids=["package-kept", "package-gone"])
def test_the_days_discovery_media_go_while_the_undecided_clips_package_is_there(tmp_path, monkeypatch, package, reclaimed):
    from test_published_definition import host_round

    task, kept = _day_with_undecided(tmp_path, monkeypatch, package=package)
    host_round(task, [])
    assert (not kept["audio"].exists()) is reclaimed


def test_a_dry_run_does_not_call_a_day_open_for_the_undecided_clip_with_its_package(tmp_path, monkeypatch):
    task, _kept = _day_with_undecided(tmp_path, monkeypatch, package=True)
    open_clips = {c for entries in ar.reclaim_dry_run(task, now=0)["by_day"].values() for e in entries
                  for c in e["checks"]["day_open"]["not_done"]}
    assert "undecided" not in open_clips
