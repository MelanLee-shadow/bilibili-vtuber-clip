"""The properties Fable's review (head 0b4a1af43) required of the recording-gap rescue, G to K: how it fails, what one path's
failure does to the other, concurrency and bookkeeping, what leaves the host, and the public snapshot.  A to F are in
test_replay_rescue_review.py.  Each test fails on 0b4a1af43 and passes after the repair.  Synthetic media, no network, no real recording.
"""

import fcntl
import json
import re
import shutil
import stat
import subprocess
import traceback
from dataclasses import replace
from pathlib import Path

import pytest
import replay_world as w
from test_replay_rescue import SERIES, config, copying, landed_files, torn_gap_job, world  # noqa: F401 - `world` is the fixture
from test_replay_rescue_state import GAP, NOW, InProcessHost, advance, enabled, ledger_day
from test_replay_rescue_state import world as state_world  # noqa: F401 - the state tests' fixture

from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import replay_align as al
from src.autoslice.manual_lane import replay_job as rj
from src.autoslice.manual_lane import replay_land as rl
from src.autoslice.manual_lane import replay_media as media
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.layout import REPO_ROOT, layout
from src.autoslice.manual_lane.replay_rescue_config import Copy, HostConfig

S = w.STREAM_START
SECRET = "TOKEN-SECRET-1234"


# ===== G: every failure says which kind it is, and has a bound =====================================================================

@pytest.mark.parametrize("entries, complete, word", [
    ([], True, "NOT_PUBLISHED"),
    ([{"bvid": w.BVID, "title": "回放 12月5日", "duration": 700, "pubdate": S + 5000}], True, "TITLE_UNRECOGNIZED"),
    (w.listing(100.0), True, "REPLAY_TOO_SHORT"),
    ([], False, "LISTING_INCOMPLETE"),
])
def test_G_not_published_unreadable_title_too_short_and_not_paged_far_enough_are_four_different_states(tmp_path, world, entries, complete, word):  # noqa: F811
    result = rr.rescue(torn_gap_job(tmp_path, world), lister=w.lister(entries, complete=complete))
    assert (result.outcome, result.replay) == ("WAITING", word)


class _Page:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def _series_pages(monkeypatch, pages):
    """Bilibili's series API as pages of 30 archives; `pages(n)` gives page n's pubdates."""
    asked = []

    def urlopen(request, timeout=0):
        n = int(re.search(r"(?:page_num|pn)=(\d+)", request.full_url).group(1))
        asked.append(n)
        return _Page({"code": 0, "data": {"archives": [{"bvid": f"BV1page{n:02d}x{i:02d}", "title": "t", "duration": 1, "pubdate": at}
                                                      for i, at in enumerate(pages(n))]}})
    monkeypatch.setattr(rr.urllib.request, "urlopen", urlopen)
    return asked


def test_G_the_listing_is_paged_until_an_upload_older_than_the_stream_and_says_when_it_was_not(monkeypatch):
    newest_first = lambda n: [S + 100_000 - 1000 * (30 * (n - 1) + i) for i in range(30)]
    asked = _series_pages(monkeypatch, newest_first)
    found = rr.list_series(SERIES, S + 100_000 - 1000 * 45)                    # the stream began 45 uploads back: on page 2
    assert asked == [1, 2] and len(found.entries) == 60 and found.complete
    asked.clear()
    never_old = lambda n: [S + 10**9 + i for i in range(30)]
    _series_pages(monkeypatch, never_old)
    stopped = rr.list_series(SERIES, S)
    assert stopped.complete is False and len(stopped.entries) == 30 * int(float(rr.lane_rules(rr.SECTION)["list_max_pages"]))


def _alien_replay(tmp_path):
    return w.write_media(tmp_path / "alien.mp4", w.live(702, seed=5), fmt="mp4")      # not this stream's audio: nothing can be anchored in it


def test_G_a_refusal_that_does_not_depend_on_chance_is_final_until_the_inputs_change(tmp_path, monkeypatch, state_world):    # noqa: F811
    alien = _alien_replay(tmp_path)
    monkeypatch.setattr(rr, "list_series", w.lister(w.listing(rr.duration(alien))))

    def download(job, replay, out):
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(alien, out / "replay.mp4")
        return out / "replay.mp4"
    monkeypatch.setattr(rr, "download", download)
    host, day = InProcessHost(), ledger_day(state_world, tmp_path)
    advance(tmp_path, day, host)
    advance(tmp_path, day, host, now=NOW + 30)
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == "REFUSED" and entry["final"] is True and entry["kind"] == "NO_ANCHOR" and entry.get("next_attempt_at") is None
    assert "不再自动重试" in rs.describe(entry)
    launches = [c for c in host.calls if "launch" in c]
    advance(tmp_path, day, host, now=NOW + 10 * 86400)                          # ten days on: the same inputs, the same answer, no attempt
    assert [c for c in host.calls if "launch" in c] == launches
    day["segments"].append({"name": w.stem_for(650), "path": "p", "mtime": "1", "stub": False, "audio_duration_seconds": 40.0})    # a new recording
    advance(tmp_path, day, host, now=NOW + 10 * 86400 + 60)
    assert len([c for c in host.calls if "launch" in c]) == len(launches) + 1 and day["replay_rescue"]["gaps"][rs.key_of(GAP)]["attempts"] == 1


def test_G_the_attempts_are_bounded_and_the_last_state_is_exhausted_not_endless_waiting(tmp_path, monkeypatch, state_world):     # noqa: F811
    monkeypatch.setattr(rr, "list_series", w.lister([]))
    rules = w.rules_for_test(max_attempts=2)
    host, day = InProcessHost(), ledger_day(state_world, tmp_path)
    clock = NOW
    for _ in range(6):
        advance(tmp_path, day, host, now=clock, rules=rules)
        clock += 3 * 3600
    assert len([c for c in host.calls if "launch" in c]) == 2
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == "EXHAUSTED" and "2" in rs.describe(entry)


def test_G_ffmpeg_and_ffprobe_have_a_time_limit_and_a_timeout_fails_the_attempt_by_name(tmp_path, monkeypatch, world):       # noqa: F811
    real = subprocess.run
    limits = []

    def hang(command, **kw):
        limits.append(kw.get("timeout"))
        assert kw.get("timeout"), f"{command[0]} was started with no time limit"
        raise subprocess.TimeoutExpired(command, kw["timeout"])
    job = torn_gap_job(tmp_path, world)
    monkeypatch.setattr(media.subprocess, "run", hang)
    with pytest.raises(al.MediaTimeout):
        media.duration(world["replay"])
    monkeypatch.setattr(al.subprocess, "run", hang)
    with pytest.raises(al.MediaTimeout):
        al.pcm(str(world["replay"]))
    monkeypatch.setattr(media.subprocess, "run", real)
    monkeypatch.setattr(al.subprocess, "run", real)
    monkeypatch.setattr(rr, "gates", lambda *a, **k: (_ for _ in ()).throw(al.MediaTimeout("ffmpeg did not finish")))
    result = rr.rescue(job, lister=w.lister(w.listing(702.2)), downloader=copying(world, "replay", "replay"))
    assert (result.outcome, result.kind, result.final) == ("FAILED", "MEDIA_TIMEOUT", False) and all(limits)


def test_G_a_program_defect_is_a_terminal_state_with_a_traceback_not_a_failure_retried_every_twelve_hours(tmp_path, monkeypatch, world, state_world):   # noqa: F811
    job = torn_gap_job(tmp_path, world)
    path = tmp_path / "job.json"
    rj.write_json(path, job.document())
    monkeypatch.setattr(rr, "list_series", w.lister(w.listing(702.2)))
    monkeypatch.setattr(rr, "parse_replays", lambda entries: {}["no such key"])
    assert rr.run(path) == 0
    done = json.loads((job.work / rr.result_file(job.job_id)).read_text(encoding="utf-8"))
    assert (done["outcome"], done["final"], done["kind"]) == ("PROGRAM_ERROR", True, "PROGRAM_ERROR") and "KeyError" in done["detail"]
    log = job.work / f"traceback-{job.job_id}.txt"
    assert "KeyError" in log.read_text(encoding="utf-8") and stat.S_IMODE(log.stat().st_mode) == 0o600
    host, day = InProcessHost(), ledger_day(state_world, tmp_path / "c")
    advance(tmp_path / "c", day, host)
    advance(tmp_path / "c", day, host, now=NOW + 30)
    advance(tmp_path / "c", day, host, now=NOW + 5 * 86400)
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == "PROGRAM_ERROR" and entry["final"] and len([c for c in host.calls if "launch" in c]) == 1


def test_G_a_job_the_host_never_answers_for_does_not_stay_running_forever(tmp_path, state_world):     # noqa: F811
    class Silent(InProcessHost):
        def run_script(self, *, name, body, timeout):
            self.calls.append(name)
            return RemoteResult(0, json.dumps({"launched": 1}), "") if "launch" in name else RemoteResult(255, "", "ssh: no route to host")
    host, day, rules = Silent(), ledger_day(state_world, tmp_path), w.rules_for_test()
    advance(tmp_path, day, host, rules=rules)
    advance(tmp_path, day, host, now=NOW + 3600, rules=rules)
    assert day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == rs.RUNNING
    advance(tmp_path, day, host, now=NOW + int(rules.max_running_hours * 3600) + 100, rules=rules)
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == "FAILED" and entry["kind"] == "TIMED_OUT" and "could not be asked" in entry["detail"]


# ===== H: one road failing does not stop the other, and the rescue does not stop the clip-making ===================================

def _broken_xml(path: Path) -> Path:
    path.write_text('<?xml version="1.0"?>\n<i>\n  <BililiveRecorder version="2" />\n</i>\n', encoding="utf-8")        # no start_time
    return path


def test_H_a_copy_whose_danmaku_file_is_unreadable_still_lands_its_video_and_the_replay_road_still_runs(tmp_path, world):    # noqa: F811
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    shutil.copy(world["copy_half"], copy_dir / world["copy_half"].name)
    _broken_xml(copy_dir / world["copy_half"].with_suffix(".xml").name)
    journal = w.journal(tmp_path / "n100.jsonl", w.stem_for(200), seconds=110.0, opened=200, closed=310)
    recs = (w.rec(w.stem_for(0), world["before"], seconds=200.0), w.rec(w.stem_for(400), world["late"], seconds=200.0))
    job = w.job_for(tmp_path, recs, ((200, 400),), config=config(copies=[Copy("n100", str(tmp_path / "n100"), events=str(journal))]))
    asked = []
    result = rr.rescue(job, lister=w.lister([], asked=asked))
    assert len(result.landed) == 1 and asked                                          # the merge landed its half, and the replay road ran
    meta = json.loads((Path(job.landing_dir) / f"{result.landed[0]}.copy-provenance.json").read_text(encoding="utf-8"))
    assert meta["danmaku"]["unreadable_xml"] == [world["copy_half"].with_suffix(".xml").name] and meta["danmaku"]["rows"] == 0


def test_H_a_recordings_unreadable_danmaku_file_costs_the_pieces_its_rows_not_the_pieces(tmp_path, world):         # noqa: F811
    torn = tmp_path / world["torn"].name
    shutil.copy(world["torn"], torn)
    _broken_xml(torn.with_suffix(".xml"))
    recs = (w.rec(w.stem_for(0), torn, seconds=None, fragmented=True, opened=S, closed=S + 300), w.rec(w.stem_for(300), world["after"], seconds=300.0))
    job = w.job_for(tmp_path, recs, ((0, 300),), config=config())
    result = rr.rescue(job, lister=w.lister(w.listing(702.2)), downloader=copying(world, "replay", "replay"))
    assert (result.outcome, len(result.landed)) == ("LANDED", 2)
    meta = json.loads((Path(job.landing_dir) / f"{result.landed[0]}.replay-provenance.json").read_text(encoding="utf-8"))
    assert torn.with_suffix(".xml").name in meta["danmaku"]["unreadable_xml"] and meta["danmaku"]["holes"]       # named, and the hole is recorded


def test_H_one_days_rescue_that_raises_is_one_failure_with_its_traceback_and_the_other_days_and_the_round_go_on(tmp_path, monkeypatch):
    task = tmp_path / "task"
    gap = {"start": "x", "end": "y", "status": "OPEN", "waived_reason": None}
    ledger = {"days": {"2026-12-04": {"recording_coverage": {"gaps": [gap]}}, "2026-12-05": {"recording_coverage": {"gaps": [gap]}}}}
    seen = []

    def advance_one(**kw):
        seen.append(kw["date"])
        if kw["date"] == "2026-12-04":
            raise KeyError("a damaged state file")
        return False
    monkeypatch.setattr(rs, "advance", advance_one)
    monkeypatch.setattr(dv, "load_host_config", lambda **kw: enabled())
    monkeypatch.setattr(dv, "direct_room", lambda: "/direct/22966160")
    failures = dv._rescue_open_gaps(task, InProcessHost(), ledger, [], NOW)
    assert seen == ["2026-12-04", "2026-12-05"]
    assert [(f["date"], f["code"]) for f in failures] == [("2026-12-04", "REPLAY_RESCUE_DAY_FAILED")]
    log = dv.root_of(task) / "2026-12-04" / "replay-rescue-error.txt"
    assert "KeyError" in log.read_text(encoding="utf-8") and stat.S_IMODE(log.stat().st_mode) == 0o600


# ===== I: concurrency and bookkeeping ===============================================================================================

def test_I_two_attempts_in_one_work_directory_never_delete_each_others_results(tmp_path, monkeypatch, world):     # noqa: F811
    monkeypatch.setattr(rr, "list_series", w.lister([]))
    job = torn_gap_job(tmp_path, world)
    for job_id in ("first", "second"):
        path = tmp_path / f"{job_id}.json"
        rj.write_json(path, replace(job, job_id=job_id).document())
        assert rr.run(path) == 0
    assert all((job.work / rr.result_file(job_id)).exists() for job_id in ("first", "second"))


def test_I_a_second_round_on_the_same_day_leaves_the_day_to_the_round_that_is_on_it(tmp_path, state_world):       # noqa: F811
    host, day = InProcessHost(), ledger_day(state_world, tmp_path)
    (tmp_path / "day").mkdir()
    with open(tmp_path / "day" / rs.LOCK_FILE, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert advance(tmp_path, day, host) is False and host.calls == []
    advance(tmp_path, day, host)
    assert [c.split("-")[1] for c in host.calls] == ["launch"]


def test_I_what_landed_only_grows_a_later_attempt_that_lands_nothing_does_not_forget_it(tmp_path):
    key = rs.key_of(GAP)
    state = {"job": {"job_id": "j", "gaps": [key]}, "gaps": {key: {"attempts": 1, "landed": ["a", "b"]}}}
    rs._ingest(tmp_path, state, {"job_id": "j", "outcome": "WAITING", "replay": "NOT_PUBLISHED", "landed": [], "refused": []}, w.rules_for_test(), NOW)
    assert state["gaps"][key]["landed"] == ["a", "b"]
    state["job"] = {"job_id": "k", "gaps": [key]}
    rs._ingest(tmp_path, state, {"job_id": "k", "outcome": "LANDED", "replay": "LANDED", "landed": ["c"], "refused": []}, w.rules_for_test(), NOW)
    assert state["gaps"][key]["landed"] == ["a", "b", "c"]


def test_I_nothing_to_rescue_is_not_reported_as_merged(tmp_path, world):          # noqa: F811
    recs = (w.rec(w.stem_for(0), world["before"], seconds=200.0), w.rec(w.stem_for(400), world["late"], seconds=200.0))
    job = w.job_for(tmp_path, recs, ((200, 210),), config=config())                 # 10 s: under the gap minimum, nothing is left to do
    result = rr.rescue(job, lister=w.lister([]))
    assert result.landed == [] and result.replay == "NOTHING_OPEN" and "拼上" not in rs.describe({"state": result.replay, "detail": result.detail})


def test_I_a_rescue_that_was_on_and_is_off_is_marked_stopped_in_the_ledger_not_left_showing_running(tmp_path, state_world):      # noqa: F811
    day = ledger_day(state_world, tmp_path)
    day["replay_rescue"] = {"gaps": {rs.key_of(GAP): {"state": rs.RUNNING, "attempts": 1}}}
    off = HostConfig(False, (), (), "", None)
    assert advance(tmp_path, day, InProcessHost(), config=off) is True
    assert day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == "DISABLED" and "已停用" in rs.describe(day["replay_rescue"]["gaps"][rs.key_of(GAP)])
    assert advance(tmp_path, day, InProcessHost(), config=off) is False             # and said once


# ===== J: what a tool said stays in its own log ====================================================================================

def _script(path: Path, text: str) -> Path:
    path.write_text("#!/bin/sh\n" + text, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_J_the_downloaders_words_go_to_a_private_log_in_the_work_directory_and_not_into_the_result(tmp_path, world):       # noqa: F811
    downloader = _script(tmp_path / "dl.sh", f"echo {SECRET} >&2\nexit 3\n")
    job = torn_gap_job(tmp_path, world, cfg=config(argv=(str(downloader), "{bvid}")))
    result = rr.rescue(job, lister=w.lister(w.listing(702.2)))
    assert (result.outcome, result.kind) == ("FAILED", "DOWNLOAD_FAILED") and "rc=3" in result.detail
    assert SECRET not in json.dumps(result.document(), ensure_ascii=False)
    log = job.work / "downloader.log"
    assert SECRET in log.read_text(encoding="utf-8") and stat.S_IMODE(log.stat().st_mode) == 0o600


def test_J_rsyncs_words_go_to_a_private_log_and_not_into_the_error_or_the_notes(tmp_path, monkeypatch, world):       # noqa: F811
    monkeypatch.setattr(rm.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 23, "", f"rsync: {SECRET}"))
    job = replace(torn_gap_job(tmp_path, world), config=config(copies=[Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")]))
    merged = rm.merge(job)
    assert merged.landed == [] and SECRET not in json.dumps(merged.document()) and "rc=23" in " ".join(merged.notes)
    log = job.work / "rsync-n100.log"
    assert SECRET in log.read_text(encoding="utf-8") and stat.S_IMODE(log.stat().st_mode) == 0o600


def test_J_a_launch_that_fails_keeps_the_hosts_words_beside_the_state_not_in_it(tmp_path, state_world):          # noqa: F811
    class NoStart(InProcessHost):
        def run_script(self, *, name, body, timeout):
            self.calls.append(name)
            return RemoteResult(1, "", f"Traceback ... {SECRET}")
    host, day = NoStart(), ledger_day(state_world, tmp_path)
    advance(tmp_path, day, host)
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == "FAILED" and entry["kind"] == "LAUNCH_FAILED" and SECRET not in json.dumps(day["replay_rescue"], ensure_ascii=False)
    assert SECRET not in (tmp_path / "day" / rs.STATE_FILE).read_text(encoding="utf-8")
    assert SECRET in (tmp_path / "day" / "replay-rescue-launch.log").read_text(encoding="utf-8")


# ===== K: the public snapshot ======================================================================================================

def test_K_no_file_of_the_rescue_holds_an_upload_id_the_exporters_real_id_pattern_would_flag(tmp_path):
    from scripts._export_oss_scan import REAL_BVID

    root = REPO_ROOT
    files = [*(root / "src/autoslice/manual_lane").glob("replay_*.py"), root / "src/autoslice/manual_lane/gap_alert.py",
             *(root / "tests/manual_lane").glob("*replay_*.py"), root / "profiles/lidousha/manual_lane.json", root / "assets/manual_lane/lane_rules.json"]
    hits = {f.relative_to(root).as_posix(): found.group(0) for f in files for found in [re.search(REAL_BVID, f.read_text(encoding="utf-8"))] if found}
    assert hits == {}
    assert w.BVID != "" and not re.search(REAL_BVID, w.BVID)                         # the synthetic upload id of the tests is not a real-looking one


def test_K_the_files_the_rescue_writes_at_run_time_are_under_the_hosts_work_and_task_roots_not_in_the_repository():
    assert not Path(layout().work_root).resolve().is_relative_to(REPO_ROOT.resolve())
    assert rs.STATE_FILE.endswith(".json") and "/" not in rs.STATE_FILE and "/" not in dc.CONTINUITY_FILE      # beside the day's ledger, whose root is the task's


# ===== the same class: other places that take a path or a name from outside, found by the scan of the review's findings ============

def test_the_same_class_the_danmaku_output_the_landing_name_and_the_rsync_target_are_checked_like_the_rest(tmp_path):
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    work.mkdir()
    elsewhere.mkdir()
    start = rr.dt.datetime(2026, 12, 5, 20, tzinfo=rr.BEIJING)
    with pytest.raises(ValueError):                                      # the danmaku file is written by `Path.write_text`: not outside the work directory
        media.slice_danmaku(elsewhere / "x.xml", start, start + rr.dt.timedelta(seconds=5), [], work=work)
    assert list(elsewhere.iterdir()) == []
    with pytest.raises(ValueError):                                      # a stem is a recorder's file stem, never a path (it is what a retry unlinks)
        rl.Piece("../../x", work / "a.flv", work / "a.xml", {}, rl.REPLAY_SUFFIX)
    with pytest.raises(ValueError):                                      # the day and the room are path parts of the rsync target
        rm.rsync_fetch(Copy("n100", str(tmp_path / "n100"), rsync_from="host:/d"), "../../2026-12-05", w.ROOM, work)
    assert not (tmp_path / "n100").exists()


_ = (traceback, landed_files)          # kept for the fixtures' sake
