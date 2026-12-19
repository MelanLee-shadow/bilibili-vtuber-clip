"""The properties Fable's review (head 0b4a1af43) required of the recording-gap rescue before it may be switched on, A to F.

One test (or a few) per property; each fails on 0b4a1af43 and passes after the repair (the second half of the properties, G to K, is in
test_replay_rescue_review_ops.py).  A feature that is off still has to be safe when it is on: it never writes, deletes or overwrites outside
its own work directory, only material proven continuous enters a recording, a half-finished landing is never a recording.  Synthetic media
(replay_world.py), no network, no real recording.
"""

import json
import os
import shlex
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import replay_world as w
from fakes import root_commands
from test_replay_rescue import S, config, copying, landed_files, named, torn_gap_job, true_start, world  # noqa: F401 - `world` is the fixture

from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import discover_media as dm
from src.autoslice.manual_lane import replay_align as al
from src.autoslice.manual_lane import replay_job as rj
from src.autoslice.manual_lane import replay_land as rl
from src.autoslice.manual_lane import replay_media as media
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.replay_rescue_config import Copy, load_host_config

ENTRY = {"title": "【直播回放】测试 2026年12月05日20点场", "duration": 702}


def fingerprint(path: Path) -> tuple[bytes, int]:
    return path.read_bytes(), path.stat().st_mtime_ns


@pytest.fixture
def precious(tmp_path):
    """An original recording outside the job's work directory: the one thing that must never change."""
    folder = tmp_path / "precious"
    folder.mkdir()
    (folder / f"{w.stem_for(0)}.flv").write_bytes(os.urandom(4096))
    return folder, {p.name: fingerprint(p) for p in folder.iterdir()}


# ===== A: nothing is written, removed or overwritten outside the work directory ==================================================

@pytest.mark.parametrize("bvid", ["../../precious", "-o", "BV1/../x", ""])
def test_A_a_hostile_upload_id_is_refused_before_any_file_operation(tmp_path, world, precious, bvid):          # noqa: F811
    """The id comes from a remote response: `../../precious` resolved to the original recordings' directory, was reused as a 'download',
    failed the size gate and was removed whole; `-o` became a downloader option."""
    folder, before = precious
    job = torn_gap_job(tmp_path, world)
    (job.work / "dl").mkdir(parents=True)          # an earlier attempt's download directory: `dl/../../precious` then resolves to the originals

    def no_download(*_args):
        raise AssertionError("nothing may be downloaded for an id that is not an upload id")
    result = rr.rescue(job, lister=w.lister([{**ENTRY, "bvid": bvid}]), downloader=no_download)
    assert {p.name: fingerprint(p) for p in folder.iterdir()} == before                  # bytes and mtimes of the original
    assert result.landed == [] and landed_files(job) == []


def test_A_every_removal_and_every_output_is_asserted_inside_the_work_directory(tmp_path, world, precious):    # noqa: F811
    folder, before = precious
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError):
        rj.remove_tree(work, folder)
    with pytest.raises(ValueError):
        rj.remove_tree(work, work)                              # the work directory itself is not "inside" it
    with pytest.raises(ValueError):
        media.cut_copy(world["replay"], 0.0, 5.0, folder / "x.flv", work=work)      # ffmpeg -y would overwrite there
    with pytest.raises(ValueError):                              # a job that names its landing directory as its work directory
        replace(torn_gap_job(tmp_path, world), work_dir=str(tmp_path / "landing"))
    with pytest.raises(ValueError):
        replace(torn_gap_job(tmp_path, world), date="../2026")
    assert {p.name: fingerprint(p) for p in folder.iterdir()} == before and list(work.iterdir()) == []


# ===== B: the other recorder's copies never share a directory with the recordings ===============================================

def _profile(path: Path, root: str, **copy) -> Path:
    path.write_text(json.dumps({"replay_rescue": {"enabled": True, "copies": [{"name": "n100", "root": root, **copy}],
                                                   "downloader": {"argv": ["x"]}, "series": {"mid": 1, "kind": "season", "id": 2}}}), encoding="utf-8")
    return path


@pytest.mark.parametrize("where", ["same", "inside", "above"])
def test_B_a_copy_root_that_overlaps_the_recordings_is_refused_when_the_configuration_is_loaded(tmp_path, where):
    direct = tmp_path / "direct"
    root = {"same": direct, "inside": direct / "n100", "above": tmp_path}[where]
    with pytest.raises(ValueError):
        load_host_config({}, path=_profile(tmp_path / "manual_lane.json", str(root)), protected={"the direct recordings root": str(direct)})
    ok = load_host_config({}, path=_profile(tmp_path / "ok.json", str(tmp_path / "n100-copy")), protected={"the direct recordings root": str(direct)})
    assert ok is not None and ok.copies[0].root == str(tmp_path / "n100-copy")


def test_B_an_rsync_source_that_starts_with_a_dash_is_refused_and_the_fetch_cannot_leave_a_partial_file_under_its_final_name(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        Copy("n100", str(tmp_path / "n100"), rsync_from="-e sh")
    seen = []
    monkeypatch.setattr(rm.subprocess, "run", lambda argv, **kw: seen.append(list(argv)) or subprocess.CompletedProcess(argv, 0, "", ""))
    rm.rsync_fetch(Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data"), w.DATE, w.ROOM, tmp_path / "work")
    argv = seen[0]
    assert "--" in argv and argv.index("--") < min(i for i, a in enumerate(argv) if a.startswith("host:"))     # paths are never options
    assert any(a.startswith("--partial-dir=") for a in argv) and "--partial" not in argv                      # a half file waits in a hidden directory


# ===== C: only a copy proven continuous is merged ===================================================================================

def test_C_a_copy_whose_continuity_is_unknown_is_not_merged_and_the_gap_goes_to_the_replay(tmp_path, world):    # noqa: F811
    """No journal and no same-named primary file: nothing proves the copy's media seconds are wall seconds, and a merge has no alignment
    or seam check of its own (the module said 'by its measured audio', which no code did)."""
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    for suffix in (".flv", ".xml"):
        shutil.copy(world["copy_full"].with_suffix(suffix), copy_dir / world["copy_full"].with_suffix(suffix).name)
    recs = (w.rec(w.stem_for(0), world["before"], seconds=200.0), w.rec(w.stem_for(400), world["late"], seconds=200.0))
    job = w.job_for(tmp_path, recs, ((200, 400),), config=config(copies=[Copy("n100", str(tmp_path / "n100"))]))
    merged = rm.merge(job)
    assert merged.landed == [] and merged.covered == [] and merged.copies[0]["files"][0]["verdict"] == "UNKNOWN"
    asked = []
    result = rr.rescue(job, lister=w.lister([], asked=asked))
    assert asked and landed_files(job) == [] and result.replay == "NOT_PUBLISHED"


# ===== D: a landing that is killed leaves no recording, and heals ==================================================================

class Killed(BaseException):
    """The process dies here (SIGKILL: nothing after this runs, nothing is cleaned up)."""


def _pieces(tmp_path, world, count=1):          # noqa: F811
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)
    out = []
    for n, key in zip(range(count), ("copy_half", "copy_full")):
        stem = w.stem_for(100 * (n + 1))
        flv, xml = stage / f"{stem}.flv", stage / f"{stem}.xml"
        shutil.copy(world[key], flv)
        shutil.copy(world[key].with_suffix(".xml"), xml)
        doc = rl.provenance(why="t", source={}, cut={}, anchor={}, danmaku={}, gates={}, made_by="t", attempt=1)
        out.append(rl.Piece(stem, flv, xml, doc, rl.REPLAY_SUFFIX))
    return out


class ListingRemote:
    """Run the host's inventory command against the temporary recording directory."""

    def run_script(self, *, name, body, timeout):
        [command] = root_commands(body)
        result = subprocess.run(shlex.split(command), capture_output=True, text=True, timeout=timeout)
        return RemoteResult(result.returncode, result.stdout, result.stderr)


def inventory_of(monkeypatch, landing: Path):
    monkeypatch.setattr(dm, "direct_room", lambda: str(landing.parent))
    monkeypatch.setattr(dm, "archive_room", lambda: str(landing.parent / "no-archive"))
    return dm.inventory(ListingRemote(), w.DATE)


def _complete(landing: Path, stem: str) -> bool:
    meta = landing / f"{stem}{rl.REPLAY_SUFFIX}"
    if not (meta.exists() and (landing / f"{stem}.flv").exists() and (landing / f"{stem}.xml").exists()):
        return False
    doc = json.loads(meta.read_text(encoding="utf-8"))
    return doc["flv_sha256"] == rj.sha256(landing / f"{stem}.flv") and doc["xml_sha256"] == rj.sha256(landing / f"{stem}.xml")


@pytest.mark.parametrize("kill_before", [0, 1, 2, 3, 4, 5])
def test_D_a_landing_killed_at_any_step_is_never_seen_as_a_recording_and_the_next_attempt_completes_it(tmp_path, monkeypatch, world, kill_before):  # noqa: F811
    landing = tmp_path / w.DATE
    landing.mkdir()
    pieces = _pieces(tmp_path, world, count=2)
    real, calls = rl._place, {"n": 0}

    def place(source, target):
        if calls["n"] == kill_before:
            raise Killed
        calls["n"] += 1
        real(source, target)
    monkeypatch.setattr(rl, "_place", place)
    try:
        rl.land(pieces, landing)
    except Killed:
        pass
    monkeypatch.setattr(rl, "_place", real)
    seen = inventory_of(monkeypatch, landing)
    for segment in seen.segments:                       # what discover would take for a recording is a whole one
        assert _complete(landing, segment.name), f"{segment.name} is a recording to discover, but its landing is not finished"
        assert segment.rescued == "replay"
    assert seen.lone_danmaku == ()                      # a landing in progress is not a danmaku file waiting for its recording
    rl.land(pieces, landing)                            # the next attempt, by no one's hand
    assert all(_complete(landing, p.stem) for p in pieces)
    assert sorted(p.name for p in landing.iterdir() if p.name.startswith(".")) == []              # no hidden scratch left behind


def test_D_a_write_that_fails_part_way_leaves_nothing_a_retry_cannot_clear(tmp_path, monkeypatch, world):       # noqa: F811
    landing = tmp_path / w.DATE
    landing.mkdir()
    pieces = _pieces(tmp_path, world)
    real, calls = shutil.copyfile, {"n": 0}

    def full_disk(source, target, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            Path(target).write_bytes(b"half")
            raise OSError(28, "No space left on device")
        return real(source, target, *a, **kw)
    monkeypatch.setattr(rl.shutil, "copyfile", full_disk)
    with pytest.raises(OSError):
        rl.land(pieces, landing)
    assert not (landing / f"{pieces[0].stem}.flv").exists()
    monkeypatch.setattr(rl.shutil, "copyfile", real)
    rl.land(pieces, landing)
    assert _complete(landing, pieces[0].stem)


def test_D_a_file_of_the_recorders_own_under_the_same_name_is_never_replaced_or_adopted(tmp_path, world):      # noqa: F811
    landing = tmp_path / w.DATE
    landing.mkdir()
    pieces = _pieces(tmp_path, world)
    theirs = landing / f"{pieces[0].stem}.flv"
    theirs.write_bytes(b"the recorder's own file")
    before = fingerprint(theirs)
    with pytest.raises(rl.LandingRefused):
        rl.land(pieces, landing)
    assert fingerprint(theirs) == before and not (landing / f"{pieces[0].stem}.xml").exists()


# ===== E: a rescued recording is recognisable ======================================================================================

def test_E_the_inventory_reads_the_provenance_and_marks_a_rescued_recording_and_the_gap_names_what_filled_it(tmp_path, monkeypatch, world):     # noqa: F811
    landing = tmp_path / w.DATE
    landing.mkdir()
    pieces = _pieces(tmp_path, world)
    rl.land(pieces, landing)
    ordinary = landing / f"{w.stem_for(900)}.flv"
    shutil.copy(world["after"], ordinary)
    seen = inventory_of(monkeypatch, landing)
    assert {s.name: s.rescued for s in seen.segments} == {pieces[0].stem: "replay", ordinary.stem: ""}
    # the gap judgement: the rescued piece covers it by the same union rule, and the gap says the lane made that part
    rows = [{"name": pieces[0].stem, "path": "p", "mtime": "1", "stub": False, "audio_duration_seconds": 160.0, "rescued": "replay"},
            {"name": w.stem_for(0), "path": "q", "mtime": "1", "stub": False, "audio_duration_seconds": 100.0},
            {"name": w.stem_for(260), "path": "r", "mtime": "1", "stub": False, "audio_duration_seconds": 100.0}]
    old = [{"start": rj.iso(S + 100), "end": rj.iso(S + 260), "seconds": 160.0, "files": [], "status": "OPEN", "waived_reason": None}]
    coverage = dc.assess(tmp_path, dc.audio_evidence(rows, {}), [], old, [])
    assert [(g["status"], g.get("filled_by")) for g in coverage["gaps"]] == [("FILLED", [pieces[0].stem])]


def _bash(directory: Path):
    """The media host runs the script with GNU coreutils; this machine's `head` has no `-n -N`, so a shim of it comes first on the PATH."""
    shim = directory / "bin"
    shim.mkdir(exist_ok=True)
    (shim / "head").write_text("#!/usr/bin/env python3\nimport sys\nn = int(sys.argv[2])\nlines = sys.stdin.read().splitlines()\n"
                               "print('\\n'.join(lines[:n]))\n", encoding="utf-8")
    (shim / "head").chmod(0o755)

    class Host:
        def run_script(self, *, name, body, timeout):
            script = directory / "script.sh"
            script.write_text(body, encoding="utf-8")
            run = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=False, cwd=directory,
                                 env={**os.environ, "PATH": f"{shim}:{os.environ['PATH']}"})
            return RemoteResult(run.returncode, run.stdout, run.stderr)
    return Host()


def test_E_the_lane_does_not_clear_a_released_day_that_holds_a_rescued_piece_the_archive_lacks_and_reports_it(tmp_path, monkeypatch):
    direct, archive = tmp_path / "direct" / w.ROOM, tmp_path / "archive" / w.ROOM
    days = ["2026-11-01", "2026-11-02", "2026-11-03"]
    for day in days:
        (direct / day).mkdir(parents=True)
        (direct / day / f"{w.ROOM}_{day.replace('-', '')}-20-00-00.xml").write_bytes(b"x")
        (archive / day).mkdir(parents=True)
        (archive / day / f"{w.ROOM}_{day.replace('-', '')}-20-00-00.xml").write_bytes(b"x")
    stem = f"{w.ROOM}_20261101-21-00-00"
    (direct / "2026-11-01" / f"{stem}.flv").write_bytes(b"rescued" * 30_000)         # over stub_max_bytes
    (direct / "2026-11-01" / f"{stem}{rl.REPLAY_SUFFIX}").write_text("{}")
    stem2 = f"{w.ROOM}_20261102-21-00-00"                                      # a rescued piece the archive does have, whole: its day may go
    (direct / "2026-11-02" / f"{stem2}{rl.COPY_SUFFIX}").write_text("{}")
    (archive / "2026-11-02" / f"{stem2}.flv").write_bytes(b"archived")
    (archive / "2026-11-02" / f"{stem2}{rl.COPY_SUFFIX}").write_text("{}")
    long_ago = time.time() - 7 * 86400
    for path in (*direct.rglob("*"), direct):
        os.utime(path, (long_ago, long_ago))
    monkeypatch.setattr(dm, "direct_room", lambda: str(direct))
    monkeypatch.setattr(dm, "archive_dir", lambda d: f"{archive}/{d}")
    swept = dm.read_sweep(_bash(tmp_path).run_script(name="s", body=dm.sweep_command(days, stub_max=120_000, remove=True), timeout=60).stdout)
    assert {k: set(v) for k, v in swept["kept"].items()} == {"2026-11-01": {f"{stem}.flv video", f"{stem}{rl.REPLAY_SUFFIX} not_on_115"}}
    assert (direct / "2026-11-01").exists() and not (direct / "2026-11-02").exists() and not (direct / "2026-11-03").exists()


# ===== F: a piece's name matches its content =======================================================================================

def test_F_a_swallowed_stretch_inside_the_gap_cannot_land_a_piece_with_a_name_error_it_did_not_check(tmp_path, world):     # noqa: F811
    """12-05's two end anchors fit any line exactly (residual 0): the claimed 0.3 s error was no evidence.  The replay here lost 4.3 s at
    live second 80, a step the line spreads over the whole gap; every piece that lands must carry an error claim the truth stays within."""
    sig = world["sig"]
    stepped = w.write_media(tmp_path / "stepped.mp4", w.replay_of(sig, 2.0, ((80, 4.3),)), fmt="mp4")
    job = torn_gap_job(tmp_path, world, rules=w.rules_for_test(max_drift_rate=0.03, piece_seconds=150.0))
    def fetch(_job, _replay, out):
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(stepped, out / "r.mp4")
        return out / "r.mp4"
    result = rr.rescue(job, lister=w.lister(w.listing(rr.duration(stepped))), downloader=fetch)
    landing = Path(job.landing_dir)
    assert result.refused and any("PIECE_NOT_ANCHORED" in r["reason"] for r in result.refused)         # the middle piece is refused, not landed
    for stem in result.landed:
        claim = json.loads((landing / f"{stem}{rl.REPLAY_SUFFIX}").read_text(encoding="utf-8"))["anchor"]["name_error_bound_s"]
        assert abs(named(stem) - true_start(world, landing / f"{stem}.flv")) <= claim <= job.rules.name_tolerance_s


def test_F_a_seam_that_joins_but_where_the_names_put_the_same_content_apart_is_refused(tmp_path, world):       # noqa: F811
    job = torn_gap_job(tmp_path, world)
    replay = world["replay"]
    found = rr.survey(job, al.pcm(str(replay)), [(S, S + 300)])
    slices, single, _why, _out = rr.plan_pieces(job, found, rr.keyframes(replay), rr.duration(replay))
    chosen = rr.Replay(w.BVID, "t", rr.duration(replay), rr.dt.datetime(2026, 12, 5, 20, tzinfo=rr.BEIJING))
    good = rr.cut_pieces(job, chosen, replay, slices, single, found, "h", rr.duration(replay), {})
    rr.check_seams(good, slices, found, job)                                    # names and content agree: passes
    assert all(abs(s["offset_s"]) <= job.rules.name_tolerance_s for p in good for s in p.provenance["seams"])
    shifted = [replace(part, wall=part.wall + 4.0) for part in slices]            # the same content, named 4 s later
    bad = rr.cut_pieces(replace(job, work_dir=str(tmp_path / "work2")), chosen, replay, shifted, single, found, "h", rr.duration(replay), {})
    with pytest.raises(al.AlignError) as refused:
        rr.check_seams(bad, shifted, found, job)
    assert refused.value.code == "SEAM_OFFSET"


def test_F_a_fragmented_recording_that_begins_inside_the_gap_gives_an_anchor_there(tmp_path, world):          # noqa: F811
    """The end anchors cannot show a step between them; the continuous opening of a fragmented file inside the stretch can."""
    sig = world["sig"]
    inner = w.write_media(tmp_path / f"{w.stem_for(150)}.flv", np.concatenate([sig[150 * w.SR: 190 * w.SR], sig[260 * w.SR: 272 * w.SR]]))
    stepped = w.write_media(tmp_path / "stepped.mp4", w.replay_of(sig, 2.0, ((80, 4.3),)), fmt="mp4")
    recs = (w.rec(w.stem_for(0), world["torn"], seconds=None, fragmented=True, opened=S, closed=S + 150),
            w.rec(w.stem_for(150), inner, seconds=None, fragmented=True, opened=S + 150, closed=S + 300),
            w.rec(w.stem_for(300), world["after"], seconds=300.0))
    job = w.job_for(tmp_path, recs, ((0, 300),), config=config())
    found = rr.survey(job, al.pcm(str(stepped)), [(S, S + 300)])
    inside_anchors = [a for a in found.anchors if a.stem == w.stem_for(150)]
    assert inside_anchors and abs(inside_anchors[0].offset - S - (-6.3)) < 0.3         # the step is in it: offset -2.0 before, -6.3 after
    left = [a for a in found.anchors if a.stem == w.stem_for(0)]
    assert left and abs(left[0].offset - S - (-2.0)) < 0.3


_ = (np, dc)          # imported for the fixtures' sake
