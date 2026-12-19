"""What must hold before the recording-gap rescue may be switched on (round 4: Fable's re-check of head a48b16b2a, items 2, 4, 5, 7, 8, 9).

Each test fails on aef0e178e (the merged head) for the behaviour it names and passes after the repair; the controls (one per item that has a
neighbour that must not change) pass on both.  The controller-side items (1, 3, 6) are in test_replay_rescue_round4_state.py.  Synthetic media
(replay_world.py), no network, no real recording.
"""

import json
import os
import re
import struct
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import replay_world as w
from test_replay_rescue import S, config, copying, landed_files, torn_gap_job, world  # noqa: F401 - `world` is the fixture
from test_replay_rescue_review import _bash

from src.autoslice.manual_lane import discover_media as dm
from src.autoslice.manual_lane import replay_align as al
from src.autoslice.manual_lane import replay_job as rj
from src.autoslice.manual_lane import replay_land as rl
from src.autoslice.manual_lane import replay_media as media
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane.replay_rescue_config import Copy, Series, load_rules


# ===== item 2: a step anywhere between two anchors never lands a piece whose true error exceeds what it declares =====================

O = 1000.0
STEP = 4.3                                        # the 07-25 swallow: 4.3 s at once


def anchor(replay: float, at_step: float, length: float = 30.0) -> al.Anchor:
    offset = O + (STEP if replay >= at_step else 0.0)
    return al.Anchor("rec", 1.0, replay + offset, replay, 0.95, 0.1, length)


def plan(tmp_path, anchors, *, last_replay: float):
    """The pieces `plan_pieces` makes for a stretch from just after the first anchor to the last anchor, on the real rules (1800 s pieces)."""
    rules = load_rules()
    job = w.job_for(tmp_path, (), ((0, 1),), config=config(), rules=rules)
    first = anchors[0]
    found = rr.Surveyed(list(anchors), {}, None, None, first.wall + first.length, last_replay + O)
    marks = [float(m) for m in range(0, int(last_replay) + 3000, 5)]
    return rr.plan_pieces(job, found, marks, last_replay + 1000.0), rules


def true_error(piece: rr.Slice, at_step: float) -> float:
    return abs(piece.wall - (piece.first + O + (STEP if piece.first >= at_step else 0.0)))


@pytest.mark.parametrize("at_step", [700.0, 1500.0, 1800.0, 3000.0, 4200.0])
@pytest.mark.parametrize("shape", ["two anchors 6000 s apart (A)", "anchors disagree on a long span (B)", "a short span that drifts too fast"])
def test_2_a_step_between_the_anchors_either_refuses_the_piece_or_is_inside_its_declared_bound(tmp_path, shape, at_step):
    """Counter-example A: two anchors 6000 s apart whose offsets differ by 4.3 s pass the fit; a piece 1800 s in has a true error of about 3.0 s
    and the old bound was 2.46 s.  Counter-example B: after ANCHORS_DISAGREE a piece named from its nearest anchor can be a whole step off while
    declaring 2.16 s.  A piece may land only if the truth is inside what it declares, and what it declares is inside the tolerance."""
    if shape.startswith("two"):
        anchors, last = [anchor(600.0, at_step), anchor(6600.0, at_step)], 6600.0
    elif shape.startswith("anchors disagree"):
        anchors, last = [anchor(600.0, at_step), anchor(3300.0, at_step), anchor(6600.0, at_step)], 6600.0
    else:
        anchors, last = [anchor(600.0, at_step), anchor(3300.0, at_step)], 3300.0
    (pieces, single, _why, refused), rules = plan(tmp_path, anchors, last_replay=last)
    for piece in pieces:
        assert true_error(piece, at_step) <= piece.error + 1e-6, f"piece at {piece.first}: truth {true_error(piece, at_step):.2f} s off, declared {piece.error:.2f}"
        assert piece.error <= rules.name_tolerance_s
    if at_step <= 1800.0 and shape.startswith("two"):
        assert refused, "the pieces between the anchors cannot be shown to be within the tolerance, and must be refused"
        assert all(code == "PIECE_NOT_ANCHORED" for code, _ in refused)


def test_2_with_no_step_and_a_small_drift_the_pieces_still_land(tmp_path):
    """Control, unchanged on the base: a replay that only drifts (2 s in 4100 s) between two anchors keeps its pieces.  With two anchors alone
    the bound is the whole difference of their offsets, since a step cannot be told from a drift: a pair that differ by 2.5 s (12-05) keeps
    only the pieces near the middle and the ends - the fragments that begin inside that gap are what add anchors there (test_F)."""
    drift = lambda r: O + 2.0 * (r - 600.0) / 4100.0
    anchors = [al.Anchor("rec", 1.0, 600.0 + drift(600.0), 600.0, 0.95, 0.1, 30.0),
               al.Anchor("rec", 1.0, 4700.0 + drift(4700.0), 4700.0, 0.95, 0.1, 30.0)]
    (pieces, single, _why, refused), _rules = plan(tmp_path, anchors, last_replay=4700.0)
    assert single is not None and pieces and not refused
    assert all(abs(p.wall - (p.first + drift(p.first))) <= p.error for p in pieces)


# ===== item 4: no terminal state leaves media in the work directory; an orphaned provenance has a way out =============================

@pytest.mark.parametrize("how", ["refused", "partial", "a defect"])
def test_4_every_terminal_state_leaves_no_media_in_the_work_directory(tmp_path, world, monkeypatch, how):  # noqa: F811
    """A replay that jumps 4.3 s: with a 0.02 s tolerance every piece is refused, with 2.0 s only the ones next to an anchor land."""
    job = torn_gap_job(tmp_path, world, rules=w.rules_for_test(piece_seconds=60.0, name_tolerance_s=0.02 if how == "refused" else 2.0))
    listed, downloader = w.lister(w.listing(rr.duration(world["replay_jump"]))), copying(world, "replay_jump", "replay_jump")
    if how == "a defect":
        monkeypatch.setattr(rr, "survey", lambda *a, **k: (_ for _ in ()).throw(KeyError("boom")))
        with pytest.raises(KeyError):
            rr.rescue(job, lister=listed, downloader=downloader)
    else:
        assert rr.rescue(job, lister=listed, downloader=downloader).outcome == how.upper()
    work = Path(job.work_dir)
    assert not any((work / name).exists() for name in ("dl", "stage", "merge")), sorted(p.name for p in work.iterdir())


def test_4_a_failure_that_will_be_retried_keeps_the_download_while_attempts_remain_and_not_after(tmp_path, world, monkeypatch):  # noqa: F811
    """Control + bound: the disk failed after the download passed its gates; the retry may reuse it - until it is the last attempt."""
    monkeypatch.setattr(rr, "survey", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    listed = w.lister(w.listing(rr.duration(world["replay"])))
    first = torn_gap_job(tmp_path / "a", world)
    assert rr.rescue(first, lister=listed, downloader=copying(world, "replay", "replay")).kind == "IO_ERROR"
    assert (Path(first.work_dir) / "dl").is_dir()
    last = replace(torn_gap_job(tmp_path / "b", world), attempt=int(w.rules_for_test().max_attempts))
    rr.rescue(last, lister=listed, downloader=copying(world, "replay", "replay"))
    assert not (Path(last.work_dir) / "dl").exists()


def test_4_a_provenance_with_no_video_is_reported_once_and_goes_with_its_released_day(tmp_path, monkeypatch):
    direct, archive = tmp_path / "direct" / w.ROOM, tmp_path / "archive" / w.ROOM
    (direct / "2026-11-01").mkdir(parents=True)
    stem = f"{w.ROOM}_20261101-21-00-00"                       # a landing that was killed after its provenance: no video was ever there
    (direct / "2026-11-01" / f"{stem}{rl.REPLAY_SUFFIX}").write_text("{}")
    long_ago = time.time() - 7 * 86400
    for path in (direct / "2026-11-01" / f"{stem}{rl.REPLAY_SUFFIX}", direct / "2026-11-01"):
        os.utime(path, (long_ago, long_ago))
    monkeypatch.setattr(dm, "direct_room", lambda: str(direct))
    monkeypatch.setattr(dm, "archive_dir", lambda d: f"{archive}/{d}")
    host = _bash(tmp_path)
    sweep = lambda: dm.read_sweep(host.run_script(name="s", body=dm.sweep_command(["2026-11-01"], stub_max=120_000, remove=True), timeout=60).stdout)
    first = sweep()
    assert first["orphans"] == [f"2026-11-01 {stem}"] and first["swept"] == ["2026-11-01"]
    assert not (direct / "2026-11-01").exists()
    assert sweep()["orphans"] == [] and sweep()["swept"] == []         # said once: the next look finds nothing to say


# ===== item 5: a defect after something landed keeps what landed ====================================================================

def _copy_half(tmp_path, world):  # noqa: F811
    journal = w.journal(tmp_path / "n100.jsonl", w.stem_for(200), seconds=110.0, opened=200, closed=310)
    cfg = config(copies=[Copy("n100", str(tmp_path / "n100"), events=str(journal))])
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    for suffix in (".flv", ".xml"):
        (copy_dir / world["copy_half"].with_suffix(suffix).name).write_bytes(world["copy_half"].with_suffix(suffix).read_bytes())
    recs = (w.rec(w.stem_for(0), world["before"], seconds=200.0), w.rec(w.stem_for(400), world["late"], seconds=200.0))
    return w.job_for(tmp_path, recs, ((200, 400),), config=cfg)


def test_5_a_program_error_after_the_merge_landed_a_piece_keeps_the_landed_piece_in_the_result(tmp_path, world, monkeypatch):  # noqa: F811
    job = _copy_half(tmp_path, world)
    monkeypatch.setattr(rr, "list_series", lambda *a, **k: (_ for _ in ()).throw(KeyError("a defect in the replay road")))
    job_file = tmp_path / "job.json"
    rj.write_json(job_file, job.document())
    assert rr.run(job_file) == 0
    result = json.loads((Path(job.work_dir) / rr.result_file(job.job_id)).read_text())
    assert result["outcome"] == "PROGRAM_ERROR" and result["final"] is True
    assert len(result["landed"]) == 1 and result["merge"]["landed"] == result["landed"]
    assert [p for p in landed_files(job) if p.endswith(".flv")] == [f"{result['landed'][0]}.flv"]


def test_5_a_merge_that_crashes_after_landing_still_reports_what_it_landed(tmp_path, world, monkeypatch):  # noqa: F811
    job = _copy_half(tmp_path, world)
    real = rm.land

    def land_then_crash(pieces, landing, into=None):
        real(pieces, landing, into=into)
        raise RuntimeError("a defect right after the landing")
    monkeypatch.setattr(rm, "land", land_then_crash)
    result = rr.rescue(job, lister=w.lister([]))
    assert len(result.landed) == 1 and result.merge["landed"] == result.landed and any("crashed" in n for n in result.merge["notes"])


# ===== item 7: the gates do not vanish when the listing gives no duration ==========================================================

def _lying_replay(tmp_path, world) -> Path:  # noqa: F811
    """A replay file cut short after its header was written: 350 s of data, a container that says 702."""
    full = w.write_media(tmp_path / "full.flv", w.replay_of(world["sig"], 2.0, ((150, 0.2),)))
    short = tmp_path / "short.flv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(full), "-c", "copy", "-t", "350", "-y", str(short)], check=True)
    data = bytearray(short.read_bytes())
    at = data.index(b"duration") + len(b"duration")
    assert data[at] == 0
    data[at + 1: at + 9] = struct.pack(">d", rr.duration(full))
    short.write_bytes(bytes(data))
    return short


def _no_duration(entries: list[dict]) -> list[dict]:
    return [{k: v for k, v in e.items() if k != "duration"} for e in entries]


def test_7_a_listing_without_a_duration_still_gates_the_replay_by_what_the_stretch_needs(tmp_path, world):  # noqa: F811
    job = torn_gap_job(tmp_path, world)
    listed = w.lister(_no_duration(w.listing(702)))
    result = rr.rescue(job, lister=listed, downloader=copying(world, "replay_short", "replay_short"))      # 200 s: it cannot reach 300 s
    assert (result.outcome, result.kind) == ("REFUSED", "DURATION") and landed_files(job) == []


def test_7_a_replay_cut_short_after_its_header_is_refused_whether_or_not_the_listing_gave_a_duration(tmp_path, world):  # noqa: F811
    lying = _lying_replay(tmp_path, world)
    assert rr.duration(lying) > 700
    def fetch(_job, _replay, out):
        out.mkdir(parents=True, exist_ok=True)
        (out / "replay.mp4").write_bytes(lying.read_bytes())
        return out / "replay.mp4"
    for name, entries in (("no duration", _no_duration(w.listing(702))), ("a duration", w.listing(702))):
        job = torn_gap_job(tmp_path / name.replace(" ", "-"), world)
        result = rr.rescue(job, lister=w.lister(entries), downloader=fetch)
        assert (result.outcome, result.kind) == ("REFUSED", "DURATION"), name
        assert "cut short" in result.detail and landed_files(job) == []


def test_7_the_gate_window_is_never_open(tmp_path, world, monkeypatch):  # noqa: F811
    seen = []
    real = rr.gates
    monkeypatch.setattr(rr, "gates", lambda *a, **k: seen.append(k) or real(*a, **k))
    job = torn_gap_job(tmp_path, world)
    rr.rescue(job, lister=w.lister(_no_duration(w.listing(702))), downloader=copying(world, "replay", "replay"))
    first = seen[0]
    assert first["min_seconds"] > 0 and first["min_bytes"] > 0 and first["max_seconds"] > first["min_seconds"]


# ===== item 8: what the code can stop trusting without a real replay ===============================================================

class _Response:
    def __init__(self, body: dict):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def _api(entries: list[dict], mode: str):
    """A fake of the series listing: `honors` the sort it is asked for, `ignores` it (always oldest first), or has it `inverted`."""
    oldest_first = sorted(entries, key=lambda e: e["pubdate"])

    def urlopen(request, timeout=60):
        url = request.full_url
        page = int(re.search(r"(?:page_num|pn)=(\d+)", url).group(1))
        newest = "sort_reverse=true" in url or "sort=desc" in url
        seq = {"honors": oldest_first[::-1] if newest else oldest_first, "ignores": oldest_first,
               "inverted": oldest_first if newest else oldest_first[::-1]}[mode]
        return _Response({"code": 0, "data": {"archives": seq[(page - 1) * 30: page * 30]}})
    return urlopen


@pytest.mark.parametrize("mode", ["honors", "ignores", "inverted"])
@pytest.mark.parametrize("kind", ["season", "series"])
def test_8_the_listing_is_ordered_by_its_own_dates_not_by_the_sort_it_asked_for(monkeypatch, mode, kind):
    entries = [{"bvid": f"BV1testrepl{i % 10}", "title": f"【直播回放】测试 {i}", "pubdate": 1_700_000_000 + 86400 * i} for i in range(70)]
    monkeypatch.setattr(rr.urllib.request, "urlopen", _api(entries, mode))
    newest = entries[-1]["pubdate"]
    listing = rr.list_series(Series(1, kind, 2), stop_before=newest - 3600)           # the stream began an hour before the newest upload
    assert any(e["pubdate"] == newest for e in listing.entries) and listing.complete


def test_8_a_cut_is_named_for_the_keyframe_it_really_begins_at_not_the_second_it_was_asked_for(tmp_path, world):  # noqa: F811
    """A replay with a 3 s GOP (the test media's is 1 s, which hides this).  A cut asked to begin at 10.7 s begins at the keyframe at 9.0:
    the name, the danmaku window and the length the gate expects all follow 9.0."""
    replay = w.write_media(tmp_path / "g3.mp4", w.replay_of(world["sig"], 2.0), fmt="mp4", gop=30)
    marks = rr.keyframes(replay)
    assert marks[3] - marks[2] == pytest.approx(3.0, abs=0.05)
    job = torn_gap_job(tmp_path, world)
    asked = marks[3] + 1.7
    part = rr.Slice(asked, asked + 60.0, S + 100.0, 0.3, None)
    found = rr.Surveyed([], {}, None, None, S, S + 300)
    chosen = rr.Replay(w.BVID, "t", rr.duration(replay), rr.dt.datetime(2026, 12, 5, 20, tzinfo=rr.BEIJING))
    built, = rr.cut_pieces(job, chosen, replay, [part], None, found, "h", rr.duration(replay), {})
    assert built.provenance["cut"]["replay_first_packet"] == pytest.approx(marks[3], abs=0.02)
    assert abs(rj.epoch(built.provenance["cut"]["start"]) - (S + 100.0 - 1.7)) < 0.05
    assert media.duration(built.flv) == pytest.approx(60.0 + 1.7, abs=0.6)


# ===== item 10: a cut from the head of a file keeps the first GOP =================================================================

def _flv_with_b_frames(path: Path, seconds: float = 12.0, gop: int = 60, sound: str = "sine=frequency=440:sample_rate=44100") -> Path:
    """30 fps video with B-frames (the first picture is shown at 0.067 s, its first dts is 0) in 2 s GOPs, and AAC: the shape of a real
    recorder's FLV, whose first keyframe is above zero, so no keyframe is at or before 0."""
    run = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=30:duration={seconds}",
                          "-f", "lavfi", "-i", f"{sound}:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                          "-bf", "2", "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-c:a", "aac", "-b:a", "32k", "-f", "flv",
                          "-y", str(path)], capture_output=True, check=False)
    assert run.returncode == 0, run.stderr.decode()
    return path


def _first_packet(path: Path, stream: str) -> float:
    run = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-read_intervals", "%+#1", "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return float(run.stdout.split()[0])


@pytest.mark.parametrize("ask", ["zero", "first keyframe", "before it"])
def test_10_a_cut_asked_for_the_head_holds_the_picture_from_the_files_first_frame_and_is_as_long_as_the_file(tmp_path, ask):
    """An input-side `-ss` at the head of an FLV skips its first GOP: the cut had sound and no picture for the first seconds, and the first
    packet `first_timestamp` named was a whole GOP into the file (the 21:00 rescue).  The head is cut without a seek."""
    source = _flv_with_b_frames(tmp_path / "head.flv")
    marks = media.keyframes(source)
    assert 0.0 < marks[0] < 0.2 and len(marks) >= 5
    asked = {"zero": 0.0, "first keyframe": marks[0], "before it": marks[0] / 2}[ask]
    real = media.first_timestamp(source, asked)
    assert real == pytest.approx(marks[0], abs=0.002)
    work = tmp_path / "work"
    work.mkdir()
    out = work / "head.flv"
    seconds = media.cut_copy(source, asked, media.duration(source), out, work=work)
    assert seconds == pytest.approx(media.duration(source), abs=0.3)
    assert _first_packet(out, "v:0") == pytest.approx(real, abs=0.002)              # first_timestamp names where the cut really begins
    assert abs(_first_packet(out, "v:0") - _first_packet(out, "a:0")) < 0.15      # the sound does not run ahead of the picture by a GOP


def test_10_no_seek_is_made_at_or_before_the_first_keyframe_and_a_later_start_still_seeks(tmp_path):
    """The decision itself, which both `first_timestamp` and `cut_copy` take: a newer ffmpeg than production's may cut the head right
    anyway, but a seek that is made there is what skipped the GOP."""
    source = _flv_with_b_frames(tmp_path / "head.flv")
    marks = media.keyframes(source)
    assert [media._seek(source, ask) for ask in (-1.0, 0.0, marks[0] / 2, marks[0])] == [[]] * 4
    assert media._seek(source, marks[2]) == ["-ss", f"{marks[2]:.6f}"]


def test_10_control_a_cut_from_a_later_keyframe_begins_where_first_timestamp_says_and_ends_at_its_end(tmp_path):
    """The interior is cut with `-ss` as before; `first_timestamp` names its beginning, and `-to` is still a position on the source's clock."""
    source = _flv_with_b_frames(tmp_path / "head.flv")
    marks = media.keyframes(source)
    work = tmp_path / "work"
    work.mkdir()
    out = work / "middle.flv"
    real = media.first_timestamp(source, marks[2])
    seconds = media.cut_copy(source, marks[2], marks[4], out, work=work)
    assert real <= marks[2] + 0.002
    assert seconds == pytest.approx(marks[4] - real, abs=0.35)
    assert abs(_first_packet(out, "v:0") - _first_packet(out, "a:0")) < 0.15


# A start in the head of an FLV: the sound of `pcm` is the sound at `start + n / SR` on the file's clock.  ffmpeg 4.4.2 (production) began a
# decode asked for 0 / 0.033 / 0.05 / 0.1 s at 0.661 s, so every position found in such an array was 0.66 s off; the Mac's ffmpeg may not.

def _noise_flv(tmp_path: Path) -> tuple[Path, np.ndarray]:
    """An FLV with B-frames whose sound is seeded white noise (no two moments alike), and its sound decoded without any seek."""
    source = _flv_with_b_frames(tmp_path / "noise.flv", sound="anoisesrc=sample_rate=44100:amplitude=0.5:seed=7")
    run = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-vn", "-ac", "1", "-ar", str(al.SR), "-f", "s16le", "-"],
                         capture_output=True, check=True)
    return source, np.frombuffer(run.stdout, dtype=np.int16).astype(np.float32)


@pytest.mark.parametrize("start", [0.0, 0.033, 0.05, 0.1, 0.5, 3.0, 4.3])
def test_10_pcm_from_a_start_in_the_head_is_the_sound_at_that_start_on_the_files_clock(tmp_path, start):
    source, reference = _noise_flv(tmp_path)
    got = al.pcm(str(source), start, 2.0)
    assert len(got) == pytest.approx(2.0 * al.SR, abs=40)
    first, margin = round(start * al.SR), 400
    window = reference[max(first - margin, 0): first + len(got) + margin]
    lags = np.correlate(window, got, mode="valid")                       # how far `got` lies from where the file's clock puts it
    lag = int(np.argmax(lags)) - (first - max(first - margin, 0))
    assert abs(lag) <= 8, (start, lag)                                    # 1 ms: the later starts keep the input seek and its rounding


def test_10_pcm_of_the_whole_file_is_the_decode_without_a_seek(tmp_path):
    source, reference = _noise_flv(tmp_path)
    got = al.pcm(str(source))
    assert abs(len(got) - len(reference)) <= 2 and np.array_equal(got[: len(reference)], reference[: len(got)])


def test_10_no_input_seek_is_made_in_the_head_and_a_later_start_seeks(monkeypatch):
    """The decision itself, which `pcm` and `source_read` take from head_seek: a newer ffmpeg than production's may decode the head right
    anyway, but an input-side seek made there is what began the sound at 0.661 s."""
    seen: list[list[str]] = []

    def fake_run(command, **_kw):
        seen.append(list(command))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(al.subprocess, "run", fake_run)
    for start in (-1.0, 0.0, 0.033, 0.05, 0.1, 0.5):
        al.pcm("rec.flv", start)
    assert all("-ss" not in c[: c.index("-i")] for c in seen)                       # no seek before the input
    assert ["-ss" in c for c in seen] == [False, False, True, True, True, True]      # the head is read from 0 and dropped after decoding
    assert [c[c.index("-ss") + 1] for c in seen if "-ss" in c] == ["0.033", "0.050", "0.100", "0.500"]
    seen.clear()
    al.pcm("rec.flv", 3.0, 5.0)
    (command,) = seen
    assert command.count("-ss") == 1 and command[command.index("-ss") + 1] == "3.000" and command.index("-ss") < command.index("-i")
    assert command[command.index("-t") + 1] == "5.000"


# ===== item 9: tests the review found missing ======================================================================================

def test_9_a_seam_that_does_not_join_is_refused(tmp_path, world):  # noqa: F811
    job = torn_gap_job(tmp_path, world)
    replay = world["replay"]
    found = rr.survey(job, al.pcm(str(replay)), [(S, S + 300)])
    slices, single, _why, _out = rr.plan_pieces(job, found, rr.keyframes(replay), rr.duration(replay))
    chosen = rr.Replay(w.BVID, "t", rr.duration(replay), rr.dt.datetime(2026, 12, 5, 20, tzinfo=rr.BEIJING))
    built = rr.cut_pieces(job, chosen, replay, slices, single, found, "h", rr.duration(replay), {})
    unrelated = rj.Rec(w.stem_for(400), str(world["late"]), False, False, None, None, 200.0)       # live 400-600: not what precedes the first piece
    with pytest.raises(al.AlignError) as refused:
        rr.check_seams(built, slices, replace(found, left=unrelated), job)
    assert refused.value.code == "SEAM_MISMATCH"


def at(hour: int, minute: int = 0, day: int = 5) -> float:
    return rr.dt.datetime(2026, 12, day, hour, minute, tzinfo=rr.BEIJING).timestamp()


def replay_at(label_day: int, label_hour: int, seconds: float | None = 8000.0) -> rr.Replay:
    return rr.Replay(f"BV1testrepl{label_hour % 10}", f"【直播回放】测试 2026年12月{label_day:02d}日{label_hour}点场", seconds,
                     rr.dt.datetime(2026, 12, label_day, label_hour, tzinfo=rr.BEIJING))


@pytest.mark.parametrize("start, label, chosen", [
    (at(20, 5), (5, 20), True),                       # the same day, the same hour
    (at(20, 50), (5, 21), True),                      # within an hour of the label
    (at(20, 5), (5, 22), False),                      # the wrong hour
    (at(20, 5), (4, 20), False),                      # the same hour on another day
    (at(23, 50), (5, 23), True),                      # a session that runs on past midnight is the one labelled with the day it began
    (at(23, 50), (6, 0), False),                      # ... not the next day's first session
    (at(0, 20, day=6), (5, 23), False),               # and a stream that began after midnight is of the new day
])
def test_9_the_replay_chosen_is_the_one_of_that_session_by_its_label(start, label, chosen):
    got, _short = rr.choose_replay([replay_at(*label)], stream_start=start, need_end=start + 600, slack=30.0)
    assert (got is not None) is chosen


def test_9_a_replay_that_does_not_reach_the_end_is_reported_short_not_absent():
    got, short = rr.choose_replay([replay_at(5, 20, seconds=300.0)], stream_start=at(20, 5), need_end=at(20, 5) + 3000, slack=30.0)
    assert got is None and len(short) == 1


def test_9_a_copy_root_inside_the_landing_directory_is_refused_by_the_job(tmp_path):
    cfg = config(copies=[Copy("n100", str(tmp_path / "landing" / "copy"))])
    with pytest.raises(ValueError, match="same directory|holds the other"):
        w.job_for(tmp_path, (), ((0, 300),), config=cfg)


_ = (np, Series)
