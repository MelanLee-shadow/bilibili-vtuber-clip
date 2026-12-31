"""What ends a clip and whether its day is done with it: one definition (terminal.py, admin terminal-stops).

Witness: 12-02, the live task after one auto round.  `1373260_1533990_12021330` stopped at step 0 with COVERED_BY_EXTERNAL_CLIP
(another uploader had the window; "no new angle: not made") every round, and the day's discovery media were never reclaimed because it
was not "done"; `926880_..._m_r2` had step 9 DONE with `upload/HOLD`, which blocked `reclaim_discover` but not `recordings_released`.
`finished`/the round's choice, `recordings_released`, `reclaim_discover` and `status` each had their own list."""
import ast
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
from fakes import FakeRemote
from test_auto_round import clip, round_, stop
from test_undecidable_terminal import reviewed

from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane import discover
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.cli import main
from src.autoslice.manual_lane.state import ClipState

LANE = Path(ar.__file__).parent
DAY = 86400


# ----- the table: every code a gate can give is classified (the guard for members that do not exist yet) -----

def _gate_codes() -> set[str]:
    """Every reason code the gates can give: `Verdict.failed("CODE", ...)` anywhere in the lane, and the codes gates.py names as
    constants (`BOUNDARY_SHORT_QUEUED = "BOUNDARY_SHORT_QUEUED"`)."""
    codes = set()
    for path in LANE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "failed"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "Verdict"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                codes.add(node.args[0].value)
    for node in ast.parse((LANE / "gates.py").read_text(encoding="utf-8")).body:
        if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)
                and node.value.value == node.targets[0].id):
            codes.add(node.value.value)
    return codes


def test_every_gate_code_is_classified_as_an_answer_or_unfinished():
    from src.autoslice.manual_lane import terminal

    codes = _gate_codes()
    assert {"DEDUPE_FULL_DUPLICATE", "COVERED_BY_EXTERNAL_CLIP", "BOUNDARY_SHORT_QUEUED", "BOUNDARY_NOT_ACCEPTED",
            "BOUNDARY_TOO_SHORT_NOT_MUST_CUT"} <= codes   # the scan sees them
    assert sorted(codes - set(terminal.STOPS)) == [], "a gate code nobody classified: add it to terminal.STOPS (判定不做 or 没做完, with its basis)"
    assert all(stop_.basis for stop_ in terminal.STOPS.values())


def test_the_answers_are_exactly_the_judged_not_to_make_stops():
    from src.autoslice.manual_lane import terminal

    answers = {code for code, stop_ in terminal.STOPS.items() if stop_.terminal}
    assert answers == {"DEDUPE_FULL_DUPLICATE", "COVERED_BY_EXTERNAL_CLIP", "UPLOAD_EXTERNAL_FULL_DUPLICATE",
                       "BOUNDARY_TOO_SHORT_NOT_MUST_CUT", "COMPLIANCE_HIGH_RISK", "UPLOAD_COMPLIANCE_BLOCKED"}
    assert not terminal.is_terminal_stop("COMPLIANCE_SCAN_INCOMPLETE")
    assert not terminal.is_terminal_stop("UPLOAD_COMPLIANCE_UNVERIFIED")
    # the model's product not passing, a tool failing, an input missing are not answers (admin ruling): run again, then stuck
    assert not terminal.is_terminal_stop("BOUNDARY_NOT_ACCEPTED") and not terminal.is_terminal_stop("CPA_CALL_FAILED")
    # a story over 10 min is the model's product not passing; a must-cut short one waits for the evening's compilation
    assert not terminal.is_terminal_stop("BOUNDARY_LENGTH_UNREASONABLE") and not terminal.is_terminal_stop("BOUNDARY_SHORT_QUEUED")


# ----- a clip judged "not made" is over -----

def declined(task, cid, code, *, date="2026-11-09", step="dedupe"):
    state = clip(task, cid, {} if step == "boundary" else {"boundary": {"status": "DONE"}})
    state.data["clip"]["recording_date"] = date
    state.save()
    stop(task, cid, step, code)
    state = ClipState.load(task / "state" / f"{cid}.json")
    state.data["steps"][step]["note"] = "他人已有本段"
    state.save()
    return state


@pytest.mark.parametrize("code, step", [("COVERED_BY_EXTERNAL_CLIP", "dedupe"), ("DEDUPE_FULL_DUPLICATE", "dedupe"),
                                        ("BOUNDARY_TOO_SHORT_NOT_MUST_CUT", "boundary")])
def test_a_clip_judged_not_to_be_made_is_not_run_again_nor_stuck(tmp_path, code, step):
    declined(tmp_path, "covered", code, step=step)
    clip(tmp_path, "fresh")
    ledger = {"clips": {"covered": {"runs": 9, "stopped": {"step": step, "reason": code, "times": 9, "version": ""}}}}
    for upload in (False, True):
        run, stuck = ar.pending(tmp_path, ledger, upload=upload)
        assert run == ["fresh"] and stuck == []
        result, calls = round_(tmp_path, lambda cid: None, upload=upload)
        assert calls == [["fresh"]] and result["stuck"] == [] and result["declined"] == {"covered": code}


def test_a_stop_that_is_not_an_answer_is_still_run_and_then_stuck(tmp_path):
    for code in ("BOUNDARY_NOT_ACCEPTED", "CPA_CALL_FAILED", "SOME_CODE_NOBODY_CLASSIFIED"):
        clip(tmp_path, code.lower())
        stop(tmp_path, code.lower(), "boundary", code)
    assert ar.pending(tmp_path, {"clips": {}}, upload=False)[0] == ["boundary_not_accepted", "cpa_call_failed", "some_code_nobody_classified"]


def test_redo_to_an_earlier_step_reopens_it(tmp_path):
    """`redo` forgets the stop's record (redo.py: the steps of the closure); nothing else says it was an answer."""
    from src.autoslice.manual_lane import terminal

    declined(tmp_path, "covered", "COVERED_BY_EXTERNAL_CLIP")
    state = ClipState.load(tmp_path / "state/covered.json")
    assert terminal.ends(state, tmp_path / "clips/covered").kind == "DECLINED"
    del state.data["steps"]["dedupe"]
    assert terminal.ends(state, tmp_path / "clips/covered") is None


def test_status_lists_them_in_their_own_class_with_the_reason(tmp_path, capsys):
    declined(tmp_path, "covered", "COVERED_BY_EXTERNAL_CLIP")
    clip(tmp_path, "fresh")
    assert main(["status", "--task-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "判定不做（不发）的片" in out and "covered（COVERED_BY_EXTERNAL_CLIP）" in out
    assert "片 covered  判定不做（不发）：COVERED_BY_EXTERNAL_CLIP：他人已有本段" in out and "片 fresh  还没开始" in out
    assert main(["status", "--task-dir", str(tmp_path), "--cid", "covered"]) == 0
    assert "判定不做（不发）：COVERED_BY_EXTERNAL_CLIP" in capsys.readouterr().out


# ----- the day: the same answer from every function that asks -----

KINDS = {          # kind -> (builds the clip for a date, whether the day is done with it)
    "published": (lambda t, c, d: clip(t, c, {"review": {"status": "DONE"}, "upload": {"status": "DONE"}}), True),
    "superseded": (lambda t, c, d: clip(t, c, {"review": {"status": "DONE"}}, status="SUPERSEDED"), True),
    "undecidable-with-package": (lambda t, c, d: reviewed(t, c), True),
    "undecidable-package-gone": (lambda t, c, d: reviewed(t, c, package=False), False),
    "covered": (lambda t, c, d: declined(t, c, "COVERED_BY_EXTERNAL_CLIP"), True),
    "full-duplicate": (lambda t, c, d: declined(t, c, "DEDUPE_FULL_DUPLICATE"), True),
    "too-short-not-must-cut": (lambda t, c, d: declined(t, c, "BOUNDARY_TOO_SHORT_NOT_MUST_CUT", step="boundary"), True),
    "held": (lambda t, c, d: [clip(t, c, {"review": {"status": "DONE"}}), (t / "clips" / c / "upload").mkdir(parents=True),
                              (t / "clips" / c / "upload/HOLD").write_text("kept")], True),
    "reviewed-not-sent": (lambda t, c, d: clip(t, c, {"review": {"status": "DONE"}}), False),
    "stopped-on-a-tool": (lambda t, c, d: [clip(t, c, {"boundary": {"status": "DONE"}}), stop(t, c, "dedupe", "DEDUPE_TOOL_FAILED")], False),
    "boundary-not-adopted": (lambda t, c, d: [clip(t, c), stop(t, c, "boundary", "BOUNDARY_NOT_ACCEPTED")], False),
    "boundary-over-ten-minutes": (lambda t, c, d: [clip(t, c), stop(t, c, "boundary", "BOUNDARY_LENGTH_UNREASONABLE")], False),
}


def a_day_per_kind(tmp_path, monkeypatch, kinds=KINDS):
    """One finished day per kind of clip: its clip (state, products), the day's discovery media on the host, and the discover ledger."""
    from types import SimpleNamespace

    work, task = tmp_path / "work", tmp_path / "task"
    monkeypatch.setattr(ar, "layout", lambda: SimpleNamespace(session_root=lambda date: str(work / date)))
    monkeypatch.setattr(ar, "_published", lambda remote, states: {c: None for c in states if c.startswith("published")})
    days, media, dates = {}, {}, {}
    for number, (kind, (build, _done)) in enumerate(kinds.items(), start=1):
        date = f"2026-10-{number:02d}"
        build(task, kind, date)
        state = ClipState.load(task / "state" / f"{kind}.json")
        state.data["clip"]["recording_date"] = date
        state.save()
        days[date] = {"status": "COMPLETE"}
        dates[kind] = date
        media[kind] = work / date / "discover" / "s1" / "audio.wav"
        media[kind].parent.mkdir(parents=True)
        media[kind].write_bytes(b"0" * 2_000_000)
        old = time.time() - 3 * DAY
        for path in (media[kind], media[kind].parent, media[kind].parent.parent):
            os.utime(path, (old, old))
    discover.ledger_path(task).parent.mkdir(parents=True, exist_ok=True)
    discover.ledger_path(task).write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": days}))
    return task, days, media, dates


def host(name, body, remote):
    done = subprocess.run(["bash", "-c", body], capture_output=True, text=True)      # the media host runs the script for real, here
    return RemoteResult(done.returncode, done.stdout, done.stderr)


def test_the_round_the_recordings_and_the_discovery_media_agree_for_every_kind_of_clip(tmp_path, monkeypatch):
    task, days, media, dates = a_day_per_kind(tmp_path, monkeypatch)
    states = ar._states(task)
    published = {c: None for c in states if c.startswith("published")}
    expected_done = {kind: done for kind, (_build, done) in KINDS.items()}
    # 1. the day's recordings
    released = ar.recordings_released(task, days, states, published, now=time.time())
    assert {kind for kind, date in dates.items() if date in released} == {k for k, v in expected_done.items() if v}
    # 2. the day's discovery media
    ledger = {"clips": {}}
    ar.reclaim_discover(task, ledger, FakeRemote(on_script=host), now=time.time())
    assert {kind for kind, path in media.items() if not path.exists()} == {k for k, v in expected_done.items() if v}
    # 3. the round's choice and `finished`: an answer or a made clip is not run again; the rest is (a held clip is left to its holder)
    run, _stuck = ar.pending(task, {"clips": {}}, upload=True)
    for kind in KINDS:
        over = ar.finished(states[kind], task / "clips" / kind, upload=True)
        assert over == (kind in {"published", "superseded", "undecidable-with-package", "undecidable-package-gone", "covered", "full-duplicate",
                                  "too-short-not-must-cut"}), kind
        assert (kind in run) == (not over and kind not in {"held"}), kind


def test_a_held_clip_does_not_keep_the_discovery_media_because_no_step_of_a_clip_reads_them(tmp_path):
    """The fact behind it (admin: if redo/run after a HOLD never read the day's discover media, a HOLD clip does not block, like the
    recordings): `<work>/<date>/discover/` is read by `discover` and written by it only.  A clip's steps read its own work directory,
    the recording on 115 and the task's text.  This reads every module of the lane: none but discover*.py and the reclaim names it."""
    pattern = re.compile(r"remote_dir_of|session_root\([^)]*\)\}?/discover")
    readers = sorted(p.name for p in LANE.glob("*.py") if pattern.search(p.read_text(encoding="utf-8")))
    assert [name for name in readers if not name.startswith("discover") and name != "auto_run.py"] == []


# ----- stale days: a clip nobody has written to for a week, rebuildable from 115, no longer keeps the day's media -----

def a_stale_day(tmp_path, monkeypatch, *, age_days, bcut=True, on_115=True):
    from src.autoslice.manual_lane import discover_media

    task, days, media, _dates = a_day_per_kind(tmp_path, monkeypatch, {"idle": (lambda t, c, d: clip(t, c, {"review": {"status": "DONE"}}), False)})
    state = ClipState.load(task / "state/idle.json")
    if bcut:
        (tmp_path / "x.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        state.data["clip"]["mac_bcut_srt"] = str(tmp_path / "x.srt")
        state.save()
    shims = tmp_path / "shims"                      # the host's GNU `stat -c %s`, for a machine that has BSD stat
    shims.mkdir()
    (shims / "stat").write_text('#!/bin/bash\nwc -c < "${@: -1}" | tr -d " "\n')
    (shims / "stat").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    archive = tmp_path / "115"
    (archive / "2026-10-01").mkdir(parents=True)
    if on_115:
        (archive / "2026-10-01" / "rec1.flv").write_bytes(b"0" * 10)
    monkeypatch.setattr(discover_media, "archive_dir", lambda date: str(archive / date))
    monkeypatch.setattr(ar, "root_script", lambda cmd, env: cmd.replace("'\\''", "'") + "\n")      # 115 is read as root: here, as this user
    ledger = json.loads(discover.ledger_path(task).read_text())
    ledger["days"]["2026-10-01"]["segments"] = [{"name": "rec1", "path": "/rec/2026-10-01/rec1.flv", "stub": False}]
    discover.ledger_path(task).write_text(json.dumps(ledger))
    for path in [task / "state/idle.json", *(task / "clips").rglob("*")] if (task / "clips").exists() else [task / "state/idle.json"]:
        stamp = time.time() - age_days * DAY
        os.utime(path, (stamp, stamp))
    return task, media["idle"]


@pytest.mark.parametrize("age,reclaimed", [(6, False), (8, True)], ids=["day-6-kept", "day-8-reclaimed"])
def test_an_idle_unfinished_clip_gives_up_the_days_discovery_media_after_seven_days(tmp_path, monkeypatch, age, reclaimed):
    task, audio = a_stale_day(tmp_path, monkeypatch, age_days=age)
    ledger = {"clips": {}}
    done = ar.reclaim_discover(task, ledger, FakeRemote(on_script=host), now=time.time())
    assert (not audio.exists()) is reclaimed and bool(done) is reclaimed
    if reclaimed:
        assert ledger["discover_reclaimed"]["2026-10-01"]["abandoned"] == ["idle"]


@pytest.mark.parametrize("kwargs", [{"bcut": False}, {"on_115": False}], ids=["no-whole-recording-subtitles", "recording-not-on-115"])
def test_it_is_not_given_up_when_it_cannot_be_rebuilt(tmp_path, monkeypatch, kwargs):
    task, audio = a_stale_day(tmp_path, monkeypatch, age_days=30, **kwargs)
    ar.reclaim_discover(task, {"clips": {}}, FakeRemote(on_script=host), now=time.time())
    assert audio.exists()


def test_the_threshold_is_one_configured_number():
    from src.autoslice.manual_lane import terminal
    from src.autoslice.manual_lane.lane_rules import rules

    assert terminal.stale_days() == float(rules("auto")["stale_days"]) == 7
