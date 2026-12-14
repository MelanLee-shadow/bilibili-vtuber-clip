"""An open recording gap is filled without a person: first from another recording copy, otherwise from the official replay.

Witness (A-CONCLUSION-gap1205): 66 minutes of the stream were missing, only ~12% of them kept as fragments by the recorder;
the N100 recorder's copy had the same fragments; the official replay of that stream covered the loss and was cut into three pieces by hand.
the channel's request  Each guard below fails on the base commit 761ab6e22 (there is no
rescue there at all) for the behaviour it names.  The media are synthetic (replay_world.py): noise "speech" written with ffmpeg lavfi video;
no real recording and no network is used.
"""

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import replay_world as w
from ops.recording import recording_continuity as continuity

from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import gap_alert as ga
from src.autoslice.manual_lane import replay_align as al
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.discover_media import REPLAY_SUFFIX
from src.autoslice.manual_lane.replay_job import DOWNLOADER_MISSING, FOUND, LANDED, MERGED, NOT_PUBLISHED, PARTIAL, REFUSED, WAITING, iso
from src.autoslice.manual_lane.replay_rescue_config import Copy, HostConfig, Series

S = w.STREAM_START
SERIES = Series(1, "season", 2)


def config(*, copies=(), argv=("fake-downloader",), series=SERIES):
    return HostConfig(True, tuple(copies), tuple(argv), "", series)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """One synthetic stream: 700 s of live audio; the recorder kept 0-200 and 400-600 whole, and the rest as fragments of a squeezed file."""
    root = tmp_path_factory.mktemp("world")
    sig = w.live(700)
    files = {}
    cut = lambda a, b: sig[int(a * w.SR): int(b * w.SR)]

    torn = np.concatenate([cut(0, 40), cut(250, 262)])
    files["torn"] = w.write_media(root / f"{w.stem_for(0)}.flv", torn)
    files["after"] = w.write_media(root / f"{w.stem_for(300)}.flv", cut(300, 600))
    files["before"] = w.write_media(root / f"{w.stem_for(0)}-whole.flv", cut(0, 200))
    files["late"] = w.write_media(root / f"{w.stem_for(400)}.flv", cut(400, 600))
    # a continuous copy of 150-450 and a copy of only 200-310, each with its xml
    files["copy_full"] = w.write_media(root / f"{w.stem_for(150)}.flv", cut(150, 450))
    files["copy_half"] = w.write_media(root / f"{w.stem_for(200)}.flv", cut(200, 310))
    for key, start in (("copy_full", 150), ("copy_half", 200)):
        w.write_xml(files[key].with_suffix(".xml"), S + start, [(10.0, f"{key}-a"), (60.0, f"{key}-b")])
    w.write_xml(files["torn"].with_suffix(".xml"), S, [(5.0, "t-a"), (100.5, "t-b"), (200.0, "t-c")])
    w.write_xml(files["after"].with_suffix(".xml"), S + 300, [(2.0, "r-a"), (50.0, "r-b")])
    files["replay"] = w.write_media(root / "replay.mp4", w.replay_of(sig, 2.0, ((150, 0.2),)), fmt="mp4")
    files["replay_jump"] = w.write_media(root / "replay-jump.mp4", w.replay_of(sig, 2.0, ((150, 4.3),)), fmt="mp4")
    files["replay_broken"] = w.write_media(root / "replay-broken.mp4", w.replay_of(sig, 2.0, ((150, 0.2),)), fmt="mp4", broken=True)
    short = root / "replay-short.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(files["replay"]), "-t", "200", "-c", "copy", "-y", str(short)], check=True)
    files["replay_short"] = short
    return {"sig": sig, "root": root, **files}


def torn_gap_job(tmp_path, world, *, rules=None, cfg=None):
    """The gap 0-300: a squeezed recording (FRAGMENTED: 52 s of media in 300 s) and then a whole one."""
    recs = (w.rec(w.stem_for(0), world["torn"], seconds=None, fragmented=True, opened=S, closed=S + 300),
            w.rec(w.stem_for(300), world["after"], seconds=300.0))
    return w.job_for(tmp_path, recs, ((0, 300),), config=cfg or config(), rules=rules)


def copying(world, path, name):
    """A downloader that 'downloads' a prepared replay file."""
    def downloader(job, replay, out):
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(world[path], out / "replay.mp4")
        return out / "replay.mp4"
    return downloader


def published(world, key):
    """The series listing that carries the replay prepared under `key`, with that file's own duration."""
    return w.lister(w.listing(rr.duration(world[key])))


def nothing_from_the_network(_series, _since):
    raise AssertionError("the replay listing must not be read when other copies cover the gap")


def landed_files(job):
    landing = Path(job.landing_dir)
    return sorted(p.name for p in landing.glob("*")) if landing.exists() else []


def true_start(world, piece: Path) -> float:
    """Where a landed piece really begins on the live clock (the piece's head found in the live signal)."""
    head = al.pcm(str(piece), 0.5, 20.0)
    hit = al.locate(head, world["sig"].astype(np.float32))
    return hit.at - 0.5


def named(stem: str) -> float:
    return rr.dt.datetime.strptime(stem.split("_")[1], "%Y%m%d-%H-%M-%S").replace(tzinfo=rr.BEIJING).timestamp() - S


# ===== guards: the merge path ==================================================================================================

def test_identical_fragments_give_the_merge_nothing_and_the_replay_is_chosen_and_named_in_the_event(tmp_path, world):
    """12-05: the N100 files had the same cut times and identical durations: merge finds nothing, the replay path is taken, and the
    event's 「官方回放」 field says what it found instead of 「discover 不查」 (base: the field was a constant)."""
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    shutil.copy(world["torn"], copy_dir / world["torn"].name)                               # the same patchwork, byte for byte
    job = torn_gap_job(tmp_path, world, cfg=config(copies=[Copy("n100", str(tmp_path / "n100"))]))
    merged = rm.merge(job)
    assert merged.landed == [] and merged.copies[0]["files"][0]["verdict"] == continuity.FRAGMENTED
    asked = []
    result = rr.rescue(job, lister=w.lister(w.listing(702.2), asked=asked), downloader=lambda *a: (_ for _ in ()).throw(OSError("stop here")))
    assert [a[0] for a in asked] == [SERIES] and result.replay == FOUND and result.replay_info["bvid"] == w.BVID
    day = {"recording_coverage": {"gaps": [{"start": iso(S), "end": iso(S + 300), "seconds": 300, "files": [], "status": "OPEN",
                                            "waived_reason": None}]},
           "replay_rescue": {"gaps": {f"{iso(S)}|{iso(S + 300)}": {"state": result.replay, "bvid": w.BVID, "attempts": 1,
                                                                      "detail": result.detail}}}}
    event = ga.open_gaps({"2026-12-05": day})[0]
    assert "discover 不查" not in event.replay and w.BVID in event.replay


def test_a_continuous_second_copy_covering_the_gap_is_landed_and_fills_it_with_no_replay_step(tmp_path, world):
    journal = w.journal(tmp_path / "n100.jsonl", w.stem_for(150), seconds=300.0, opened=150, closed=450)          # the copy proves itself continuous
    cfg = config(copies=[Copy("n100", str(tmp_path / "n100"), events=str(journal))])
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    for suffix in (".flv", ".xml"):
        shutil.copy(world["copy_full"].with_suffix(suffix), copy_dir / world["copy_full"].with_suffix(suffix).name)
    recs = (w.rec(w.stem_for(0), world["before"], seconds=200.0), w.rec(w.stem_for(400), world["late"], seconds=200.0))
    job = w.job_for(tmp_path, recs, ((200, 400),), config=cfg)
    result = rr.rescue(job, lister=nothing_from_the_network)
    assert (result.outcome, result.replay) == (LANDED, MERGED) and len(result.landed) == 1
    piece = Path(job.landing_dir) / f"{result.landed[0]}.flv"
    assert abs(named(result.landed[0]) - true_start(world, piece)) <= 1.0           # named by wall clock, on a keyframe
    assert (Path(job.landing_dir) / f"{result.landed[0]}.copy-provenance.json").exists()
    # discover's own definition of coverage: the gap is FILLED by the landed piece
    rows = [{"name": w.stem_for(0), "path": "p", "mtime": "1", "stub": False, "audio_duration_seconds": 200.0},
            {"name": w.stem_for(400), "path": "p", "mtime": "1", "stub": False, "audio_duration_seconds": 200.0},
            {"name": result.landed[0], "path": "p", "mtime": "1", "stub": False,
             "audio_duration_seconds": rr.duration(piece)}]
    coverage = dc.assess(tmp_path, dc.audio_evidence(rows, {}), [], [{"start": iso(S + 200), "end": iso(S + 400), "seconds": 200.0, "files": [],
                                                                          "status": "OPEN", "waived_reason": None}], [])
    assert [g["status"] for g in coverage["gaps"]] == ["FILLED"]


def test_a_copy_covering_half_the_gap_lands_that_half_and_leaves_the_rest_to_the_replay(tmp_path, world):
    journal = w.journal(tmp_path / "n100.jsonl", w.stem_for(200), seconds=110.0, opened=200, closed=310)
    cfg = config(copies=[Copy("n100", str(tmp_path / "n100"), events=str(journal))])
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    for suffix in (".flv", ".xml"):
        shutil.copy(world["copy_half"].with_suffix(suffix), copy_dir / world["copy_half"].with_suffix(suffix).name)
    recs = (w.rec(w.stem_for(0), world["before"], seconds=200.0), w.rec(w.stem_for(400), world["late"], seconds=200.0))
    job = w.job_for(tmp_path, recs, ((200, 400),), config=cfg)
    probe = replace(job, landing_dir=str(tmp_path / "probe-landing"), work_dir=str(tmp_path / "probe-work"))
    merged = rm.merge(probe)
    assert len(merged.landed) == 1 and merged.covered[0][0] <= S + 200 + 1 and merged.covered[0][1] >= S + 309
    left = rm.remaining(probe, merged)
    assert len(left) == 1 and left[0][0] == merged.covered[0][1] and left[0][1] == S + 400          # what is left is from 310 to 400
    asked = []
    result = rr.rescue(job, lister=w.lister([], asked=asked))                    # the replay is not published yet
    assert [a[0] for a in asked] == [SERIES] and result.replay == NOT_PUBLISHED and result.outcome == WAITING     # the rest went to the replay path
    assert result.landed == merged.landed and len([f for f in landed_files(job) if f.endswith(".flv")]) == 1   # only the covered half landed


# ===== guards: the replay path =================================================================================================

def test_a_replay_that_is_not_published_yet_is_waited_for_and_the_look_is_recorded(tmp_path, world):
    result = rr.rescue(torn_gap_job(tmp_path, world), lister=w.lister([]))
    assert (result.outcome, result.replay) == (WAITING, NOT_PUBLISHED) and "looked_at" in result.replay_info and landed_files(torn_gap_job(tmp_path, world)) == []


def test_without_a_configured_or_installed_downloader_an_event_says_so_and_nothing_is_landed(tmp_path, world):
    for argv, why in (((), "no downloader command is configured"), (("/nonexistent/downloader-xyz",), "not installed")):
        job = torn_gap_job(tmp_path, world, cfg=config(argv=argv))
        result = rr.rescue(job, lister=w.lister(w.listing(702.2)))
        assert (result.outcome, result.replay) == (DOWNLOADER_MISSING, DOWNLOADER_MISSING) and why in result.detail
        assert landed_files(job) == []
        text = rs.describe({"state": result.replay, "detail": result.detail, "bvid": w.BVID, "attempts": 1})
        assert "下载器" in text or "downloader" in text
        assert (Path(job.work_dir) / "dl").exists() is False


@pytest.mark.parametrize("which, gate", [("replay_short", "duration"), ("replay_broken", "decode")])
def test_a_replay_that_fails_a_gate_is_refused_reported_and_nothing_is_landed(tmp_path, world, which, gate):
    job = torn_gap_job(tmp_path, world)
    result = rr.rescue(job, lister=w.lister(w.listing(702.2)), downloader=copying(world, which, which))
    assert (result.outcome, result.replay) == (REFUSED, REFUSED) and gate in result.detail.lower()
    assert landed_files(job) == [] and result.landed == []


def test_the_good_replay_is_aligned_cut_by_keyframes_and_landed_with_provenance_and_danmaku_by_wall_time(tmp_path, world):
    job = torn_gap_job(tmp_path, world)
    result = rr.rescue(job, lister=w.lister(w.listing(702.2)), downloader=copying(world, "replay", "replay"))
    assert (result.outcome, result.replay) == (LANDED, LANDED) and len(result.landed) == 2
    landing = Path(job.landing_dir)
    for stem in result.landed:
        provenance = json.loads((landing / f"{stem}.replay-provenance.json").read_text(encoding="utf-8"))
        assert provenance["schema"] == "replay-gap-fill-provenance.v1" and provenance["source"]["bvid"] == w.BVID
        assert provenance["flv_sha256"] and provenance["xml_sha256"] and provenance["gates"]["piece"]["audio_decode_errors"] == 0
        assert provenance["cut"]["method"] == "ffmpeg stream copy, no re-encode" and provenance["anchor"]["anchors"]
        assert provenance["seams"] and all(s["ncc"] >= job.rules.junction_min_ncc for s in provenance["seams"])
        assert abs(named(stem) - true_start(world, landing / f"{stem}.flv")) <= job.rules.name_tolerance_s   # the name is the wall clock
        assert (landing / f"{stem}.flv").stat().st_mode & 0o777 == 0o600
    # danmaku: rows of the recorder's own xml, byte for byte, only the relative time re-based on the piece's start
    first = landing / f"{result.landed[0]}.xml"
    rows = [line for line in first.read_text(encoding="utf-8-sig").splitlines() if line.startswith("  <d ")]
    original = [line for line in world["torn"].with_suffix(".xml").read_text(encoding="utf-8").splitlines() if line.startswith("  <d ")]
    assert rows and all(line.split(">", 1)[1] in [o.split(">", 1)[1] for o in original] for line in rows)       # text and raw payload untouched
    # the opening the rescue proved continuous is reported so the old fragment's gap shrinks
    assert result.continuity and result.continuity[0]["name"] == w.stem_for(0) and 30 <= result.continuity[0]["continuous_seconds"] <= 40
    assert not (Path(job.work_dir) / "dl").exists() and not (Path(job.work_dir) / "stage").exists()      # what the run made is gone
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in landing.glob("*")}
    again = rr.rescue(job, lister=w.lister(w.listing(702.2)), downloader=copying(world, "replay", "replay"))
    assert again.landed == result.landed and {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in landing.glob("*")} == before   # no clobber: left as it is


# ===== guards: alignment ===========================================================================================================

def _anchors(world, replay_audio, rules):
    sig = world["sig"]
    left = al.find_anchor(replay_audio, sig[: 100 * w.SR].astype(np.float32), stem="l", start_wall=0.0, t=60.0, length=20.0, rules=rules, expect=None, window=0)
    right = al.find_anchor(replay_audio, sig[300 * w.SR: 400 * w.SR].astype(np.float32), stem="r", start_wall=300.0, t=1.0, length=20.0, rules=rules,
                           expect=None, window=0)
    return left, right


def test_a_replay_with_a_known_offset_and_drift_maps_within_tolerance(world):
    rules = w.rules_for_test()
    audio = w.replay_of(world["sig"], 2.0, ((150, 0.2),)).astype(np.float32)
    left, right = _anchors(world, audio, rules)
    assert left is not None and right is not None
    assert abs(left.offset + 2.0) < 0.05 and abs(right.offset + 2.2) < 0.05                       # lead 2 s, then 0.2 s more
    mapping = al.fit_single([left, right], rules)
    for live_t, tolerance in ((70.0, 0.05), (250.0, 0.2)):                                       # inside the gap: interpolated
        replay_t = live_t + 2.0 + (0.2 if live_t > 150 else 0.0)
        assert abs(mapping.wall(replay_t) - live_t) < 0.2 + tolerance


def test_a_replay_that_swallowed_seconds_between_the_anchors_refuses_the_single_mapping(world):
    rules = w.rules_for_test()
    audio = w.replay_of(world["sig"], 2.0, ((150, 4.3),)).astype(np.float32)
    left, right = _anchors(world, audio, rules)
    assert abs(right.offset - left.offset) > 4
    with pytest.raises(al.AlignError) as refused:
        al.fit_single([left, right], rules)
    assert refused.value.code == "ANCHORS_DISAGREE"


def test_three_anchors_off_one_line_refuse_the_single_mapping_but_two_that_agree_do_not():
    rules = w.rules_for_test()
    mk = lambda replay, offset: al.Anchor("s", 0.0, replay + offset, replay, 0.99, 0.05)
    assert al.fit_single([mk(0, 2.0), mk(300, 2.3)], rules).residual < 1e-9
    with pytest.raises(al.AlignError, match="ANCHORS_DISAGREE"):
        al.fit_single([mk(0, 2.0), mk(150, 4.0), mk(300, 2.1)], rules)
    with pytest.raises(al.AlignError, match="ANCHORS_ONE_SIDED"):
        al.fit_single([mk(0, 2.0)], rules)


def test_when_the_anchors_disagree_each_piece_converges_alone_and_a_piece_that_does_not_is_refused(tmp_path, world):
    """No single mapping; a piece next to an anchor is named from it, one between anchors that disagree is named from the middle of what the
    truth may be and lands only if the bound that declares (half the disagreement and the anchors' 0.3 s) is within the tolerance."""
    near = torn_gap_job(tmp_path / "a", world, rules=w.rules_for_test(piece_seconds=60.0, name_tolerance_s=2.0))
    result = rr.rescue(near, lister=published(world, "replay_jump"), downloader=copying(world, "replay_jump", "replay_jump"))
    assert result.outcome == PARTIAL and 0 < len(result.landed) < 5 and any("PIECE_NOT_ANCHORED" in r["reason"] for r in result.refused)
    landing = Path(near.landing_dir)
    for stem in result.landed:                                           # whatever landed is named right, on the far side of the jump too
        declared = json.loads((landing / f"{stem}{REPLAY_SUFFIX}").read_text())["anchor"]["name_error_bound_s"]
        assert abs(named(stem) - true_start(world, landing / f"{stem}.flv")) <= min(declared, 2.0) + 0.5
    far = torn_gap_job(tmp_path / "b", world, rules=w.rules_for_test(piece_seconds=60.0, name_tolerance_s=0.02))
    none = rr.rescue(far, lister=published(world, "replay_jump"), downloader=copying(world, "replay_jump", "replay_jump"))
    assert (none.outcome, none.replay) == (REFUSED, REFUSED) and landed_files(far) == []        # no piece converged: nothing unaligned lands
