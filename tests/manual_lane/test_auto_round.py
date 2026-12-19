"""`auto`: one unattended round - discover, run every unfinished clip, leave a clip that keeps stopping at one place."""
import json
import time
from datetime import datetime

import pytest
from fakes import SESSION
from lane_registry import register
from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane.state import ClipState


def clip(task, cid, steps=None, status=None):
    info = {"cid": cid, "recording_date": "2026-11-09", "source_name": "s.flv", "start_ms": 0, "end_ms": 1000,
            "start_cue": 1, "end_cue": 2, "hook": "", "mac_bcut_srt": "x.srt", "remote_dir": f"/r/{cid}"}
    if status:
        info["status"] = status
    state = ClipState.create(task / "state" / f"{cid}.json", clip=info, session=SESSION)
    state.data["steps"] = steps or {}
    state.save()
    return state


def stop(task, cid, step, reason, cpa=None):
    state = ClipState.load(task / "state" / f"{cid}.json")
    state.data["steps"][step] = {"status": "STOPPED", "reason": reason, **({"cpa": cpa} if cpa else {})}
    state.save()


def finish(task, cid, last="review"):
    state = ClipState.load(task / "state" / f"{cid}.json")
    state.data["steps"] = {last: {"status": "DONE"}}
    state.save()


def round_(task, on_run, *, upload=False, found=None):
    calls = []

    def run_clips(cids):
        calls.append(list(cids))
        for cid in cids:
            on_run(cid)
        return 0
    result = ar.auto_round(task, discover_days=lambda: found or {"days": []}, run_clips=run_clips, upload=upload)
    return result, calls


def test_a_round_runs_every_unfinished_clip_and_only_those(tmp_path):
    clip(tmp_path, "done", {"review": {"status": "DONE"}})
    clip(tmp_path, "fresh")
    clip(tmp_path, "halfway", {"cut": {"status": "DONE"}})
    clip(tmp_path, "replaced", status="SUPERSEDED")
    result, calls = round_(tmp_path, lambda cid: finish(tmp_path, cid), found={"days": [{"date": "2026-11-09"}]})
    assert calls == [["fresh", "halfway"]] and result["finished"] == ["fresh", "halfway"] and result["stuck"] == []
    assert result["discover"] == {"days": [{"date": "2026-11-09"}]}
    assert round_(tmp_path, lambda cid: None)[1] == []                 # nothing left: the next round runs nothing


def test_with_the_upload_a_reviewed_clip_is_not_finished_until_it_is_online(tmp_path):
    clip(tmp_path, "reviewed", {"review": {"status": "DONE"}})
    assert round_(tmp_path, lambda cid: None)[1] == []
    result, calls = round_(tmp_path, lambda cid: finish(tmp_path, cid, "upload"), upload=True)
    assert calls == [["reviewed"]] and result["finished"] == ["reviewed"]


def test_a_reviewed_clip_someone_kept_back_is_not_run_by_an_uploading_round(tmp_path):
    clip(tmp_path, "kept", {"review": {"status": "DONE"}})
    clip(tmp_path, "ready", {"review": {"status": "DONE"}})
    hold = tmp_path / "clips/kept/upload/HOLD"
    hold.parent.mkdir(parents=True)
    hold.write_text("kept back by the reviewer")
    result, calls = round_(tmp_path, lambda cid: finish(tmp_path, cid, "upload"), upload=True)
    assert calls == [["ready"]] and result["finished"] == ["ready"]
    hold.unlink()
    assert round_(tmp_path, lambda cid: finish(tmp_path, cid, "upload"), upload=True)[1] == [["kept"]]


def test_a_clip_kept_back_half_way_is_not_run_on(tmp_path):
    """clips held for their selection score kept running steps 5-9 on the models."""
    clip(tmp_path, "kept", {"cut": {"status": "DONE"}})
    hold = tmp_path / "clips/kept/upload/HOLD"
    hold.parent.mkdir(parents=True)
    hold.write_text("under the selection score")
    assert round_(tmp_path, lambda cid: finish(tmp_path, cid))[1] == []
    hold.unlink()
    assert round_(tmp_path, lambda cid: finish(tmp_path, cid))[1] == [["kept"]]


def test_a_clip_that_stops_at_the_same_place_three_rounds_is_left_alone(tmp_path):
    clip(tmp_path, "bad")
    clip(tmp_path, "good")
    def run(cid):
        if cid == "bad":
            stop(tmp_path, cid, "subtitles", "ASR_MISSING_SOURCE")
        else:
            finish(tmp_path, cid)
    assert [round_(tmp_path, run)[1] for _ in range(3)] == [[["bad", "good"]], [["bad"]], [["bad"]]]
    result, calls = round_(tmp_path, run)
    assert calls == [] and result["stuck"] == [{"cid": "bad", "step": "subtitles", "reason": "ASR_MISSING_SOURCE", "times": 3,
                                             "version": ""}]
    ledger = json.loads(ar.ledger_path(tmp_path).read_text())
    assert ledger["clips"]["bad"]["runs"] == 3 and "stopped" not in ledger["clips"]["good"]
    stop(tmp_path, "bad", "subtitles", "ANOTHER_REASON")              # it stops somewhere else now (someone changed something)
    assert round_(tmp_path, lambda cid: None)[1] == [["bad"]]          # so it is run again, and the count starts over
    assert json.loads(ar.ledger_path(tmp_path).read_text())["clips"]["bad"]["stopped"]["times"] == 1


def test_a_clip_waiting_for_the_platform_is_polled_every_round(tmp_path):
    clip(tmp_path, "uploading", {"review": {"status": "DONE"}})
    def waits(cid):
        stop(tmp_path, cid, "upload", ar.WAITING_LIVE)
    assert [round_(tmp_path, waits, upload=True)[1] for _ in range(5)] == [[["uploading"]]] * 5
    assert "stopped" not in json.loads(ar.ledger_path(tmp_path).read_text())["clips"]["uploading"]


def test_a_clip_whose_model_gave_no_answer_is_asked_again_every_round_and_listed(tmp_path):
    clip(tmp_path, "unanswered")
    clip(tmp_path, "answered")
    def run(cid):          # the same step and reason every round; only one of them is the provider's doing
        calls = [{"call_id": "a", "rc": 0 if cid == "answered" else 1}, {"call_id": "b", "rc": 0}]
        stop(tmp_path, cid, "speaker", "SPEAKER_SCREEN_FAILED", cpa=calls)
    rounds = [round_(tmp_path, run) for _ in range(5)]
    assert [calls for _, calls in rounds] == [[["answered", "unanswered"]]] * 3 + [[["unanswered"]]] * 2
    assert all(result["waiting_provider"] == ["unanswered"] for result, _ in rounds)
    assert [s["cid"] for s in rounds[-1][0]["stuck"]] == ["answered"]
    assert "stopped" not in json.loads(ar.ledger_path(tmp_path).read_text())["clips"]["unanswered"]


def test_a_failed_call_the_step_went_on_without_does_not_make_a_stop_wait_for_the_provider(tmp_path):
    """Review step 6 goes on when its taste ranking gets no answer (step_io.ask_json goes_on=True) and may
    later stop for a reason of its own (no candidate passed both judges); that stop was read as the provider's doing,
    so the clip was run again every round and never listed as stuck."""
    clip(tmp_path, "unranked")
    def run(cid):
        calls = [{"call_id": "title-pick-r0", "rc": 1, "tolerated": True}, {"call_id": "title-judge-r0-q1", "rc": 0}]
        stop(tmp_path, cid, "title_cover", "TITLE_NOT_ACCEPTED", cpa=calls)
    rounds = [round_(tmp_path, run) for _ in range(4)]
    assert [calls for _, calls in rounds] == [[["unranked"]]] * 3 + [[]]
    assert all(result["waiting_provider"] == [] for result, _ in rounds)
    assert [s["cid"] for s in rounds[-1][0]["stuck"]] == ["unranked"]


def test_a_clip_that_is_not_about_the_host_is_not_waiting_for_the_model_and_ends_up_stuck(tmp_path):
    """Step 6's NOT_ABOUT_HOST (title_understanding.not_about_host) comes with every call answered: like
    TITLE_NOT_ACCEPTED it is the clip's own stop, run again until STUCK_AFTER and then listed, never waiting_provider."""
    clip(tmp_path, "others")
    def run(cid):
        calls = [{"call_id": c, "rc": 0} for c in ("title-read-1", "title-read-2", "title-merge")]
        stop(tmp_path, cid, "title_cover", "NOT_ABOUT_HOST", cpa=calls)
    rounds = [round_(tmp_path, run) for _ in range(4)]
    assert [calls for _, calls in rounds] == [[["others"]]] * 3 + [[]]
    assert all(result["waiting_provider"] == [] for result, _ in rounds)
    assert [(s["cid"], s["reason"]) for s in rounds[-1][0]["stuck"]] == [("others", "NOT_ABOUT_HOST")]


def test_a_second_round_at_the_same_time_leaves_at_once(tmp_path):
    clip(tmp_path, "slow")
    inner = []
    def run(cid):
        inner.append(ar.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False))
        finish(tmp_path, cid)
    result, _calls = round_(tmp_path, run)
    assert inner == [{"status": ar.BUSY}] and result["status"] == "ROUND_DONE"


def test_unattended_publishing_obeys_the_hosts_switch_and_never_publishes_on_a_guess(tmp_path):
    from fakes import FakeRemote
    from src.autoslice.manual_lane.adapters import RemoteResult

    def host(answer, rc=0):
        return FakeRemote(on_script=lambda name, body, remote: RemoteResult(rc, answer, ""))
    assert ar.publication_paused(host("PUBLISH_PAUSED\n"), "/opt/bilive/autoslice", repo_root=tmp_path) is True
    assert ar.publication_paused(host("PUBLISH_OPEN\n"), "/opt/bilive/autoslice", repo_root=tmp_path) is False
    assert ar.publication_paused(host("", rc=255), "/opt/bilive/autoslice", repo_root=tmp_path) is True          # the host could not be asked
    assert ar.publication_paused(host("something else"), "/opt/bilive/autoslice", repo_root=tmp_path) is True
    remote = host("PUBLISH_OPEN\n")
    ar.publication_paused(remote, "/opt/bilive/autoslice", repo_root=tmp_path)
    assert "/opt/bilive/autoslice/PUBLISH_PAUSED" in remote.scripts[0][1]


def test_shipped_repo_publish_paused_marker_keeps_unattended_publishing_paused_until_removed(tmp_path, monkeypatch, capsys):
    import argparse
    from fakes import FakeRemote
    from src.autoslice.manual_lane import cli, cover_guests, discover, song_day, step10_rules
    from src.autoslice.manual_lane.adapters import RemoteResult

    def host(answer, rc=0):
        return FakeRemote(on_script=lambda name, body, remote: RemoteResult(rc, answer, ""))

    marker = tmp_path / ar.PAUSE_MARKER
    marker.write_text("paused on fresh clone\n", encoding="utf-8")
    open_host = host("PUBLISH_OPEN\n")
    assert ar.publication_paused(open_host, "/opt/bilive/autoslice", repo_root=tmp_path) is True
    assert open_host.scripts == []

    # Reachability via normal CLI entry `cmd_auto` without monkeypatching `publication_paused`:
    clip(tmp_path, "fresh")
    calls = []
    monkeypatch.setattr(ar, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cli, "_adapters_for", lambda on_host: lambda path: argparse.Namespace(remote=host("PUBLISH_OPEN\n")))
    monkeypatch.setattr(discover, "discover", lambda **kw: argparse.Namespace(days=[], deferred=[], failures=[]))
    monkeypatch.setattr(song_day, "enabled", lambda: False)
    monkeypatch.setattr(cover_guests, "wanted", lambda task: [])
    monkeypatch.setattr(step10_rules, "load", lambda: argparse.Namespace(first_publication=argparse.Namespace(quote="standing")))
    monkeypatch.setattr(cli, "_guests_lagging", lambda task, cids, on_media_host: list(cids))
    monkeypatch.setattr(cli, "_run_clip_cid", lambda args, task, cid, progress: calls.append((cid, args.upload)) or 0)
    monkeypatch.setattr(cli, "run_many", lambda cids, run_one, **kw: sum(run_one(cid, None) for cid in cids))
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["publication"] == "PAUSED_BY_HOST_SWITCH" and calls == [("fresh", False)]

    marker.unlink()
    assert ar.publication_paused(host("PUBLISH_OPEN\n"), "/opt/bilive/autoslice", repo_root=tmp_path) is False
    assert ar.publication_paused(host("PUBLISH_PAUSED\n"), "/opt/bilive/autoslice", repo_root=tmp_path) is True


def _released(task, cid, *, kind="first_publication", release=True):
    path = task / "clips" / cid / "upload" / "upload_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": "manual-lane.upload-state.v1", "route": {"kind": kind}}
    if release:
        data["human_release"] = {"initiator": "human", "at": "2026-11-28T00:00:00Z", "manifest_sha256": "a" * 64}
    path.write_text(json.dumps(data), encoding="utf-8")


def _auto_cli(monkeypatch, *, paused, on_run=None):
    import argparse
    from src.autoslice.manual_lane import cli, cover_guests, discover, song_day, step10_rules

    calls = []
    monkeypatch.setattr(ar, "publication_paused", lambda remote, base: paused)
    monkeypatch.setattr(cli, "_adapters_for", lambda on_host: lambda path: argparse.Namespace(remote=None))
    monkeypatch.setattr(discover, "discover", lambda **kw: argparse.Namespace(days=[], deferred=[], failures=[]))
    monkeypatch.setattr(song_day, "enabled", lambda: False)
    monkeypatch.setattr(cover_guests, "wanted", lambda task: [])
    monkeypatch.setattr(step10_rules, "load", lambda: argparse.Namespace(first_publication=argparse.Namespace(quote="standing")))
    monkeypatch.setattr(cli, "_guests_lagging", lambda task, cids, on_media_host: list(cids))

    def run_one(args, task, cid, progress):
        calls.append((cid, args.upload, getattr(args, "unattended", False), getattr(args, "continue_released", False)))
        if on_run:
            on_run(task, cid)
        return 0

    def run_many(cids, run_one_clip, **kwargs):
        for cid in cids:
            run_one_clip(cid, None)
        return 0

    monkeypatch.setattr(cli, "_run_clip_cid", run_one)
    monkeypatch.setattr(cli, "run_many", run_many)
    return calls


def test_paused_auto_continues_only_released_first_publications_waiting_for_platform(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import cli

    for cid, reason in (("quota", ar.WAITING_QUOTA), ("live", ar.WAITING_LIVE), ("lock", ar.WAITING_LOCK),
                        ("unreleased", ar.WAITING_QUOTA), ("held", ar.WAITING_LOCK), ("replaced", ar.WAITING_LIVE),
                        ("revision", ar.WAITING_LIVE)):
        state = clip(tmp_path, cid, {"review": {"status": "DONE"}, "upload": {"status": "STOPPED", "reason": reason}},
                     status="SUPERSEDED" if cid == "replaced" else None)
        if cid == "quota":
            state.data["session"]["guest_evidence"] = {"test": True}
            state.save()
        _released(tmp_path, cid, release=cid != "unreleased", kind="replace_video" if cid == "revision" else "first_publication")
    hold = tmp_path / "clips/held/upload/HOLD"
    hold.write_text("held", encoding="utf-8")
    clip(tmp_path, "fresh")
    calls = _auto_cli(monkeypatch, paused=True)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert sorted(calls) == [("fresh", False, True, False), ("live", True, True, True),
                             ("lock", True, True, True), ("quota", True, True, True)]
    assert report["continued_released"] == ["live", "lock", "quota"]
    assert report["publication"] == "PAUSED_BY_HOST_SWITCH"
    assert report["release_stale"] == []


def test_paused_auto_reports_stale_release_and_does_not_select_it_again(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import cli

    state = clip(tmp_path, "changed", {"review": {"status": "DONE"},
                                       "upload": {"status": "STOPPED", "reason": ar.WAITING_QUOTA}})
    state.data["session"]["guest_evidence"] = {"test": True}
    state.save()
    _released(tmp_path, "changed")
    calls = _auto_cli(monkeypatch, paused=True, on_run=lambda task, cid: stop(task, cid, "upload", "UPLOAD_RELEASE_STALE"))
    args = argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)
    assert cli.cmd_auto(args) == 0
    first = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert first["continued_released"] == ["changed"] and first["release_stale"] == ["changed"]
    ledger = json.loads(ar.ledger_path(tmp_path).read_text(encoding="utf-8"))
    assert ledger["clips"]["changed"]["stopped"]["reason"] == "UPLOAD_RELEASE_STALE"
    assert cli.cmd_auto(args) == 0
    second = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert calls == [("changed", True, True, True)]
    assert second["continued_released"] == [] and second["release_stale"] == ["changed"]
    assert any(row["cid"] == "changed" and row["reason"] == "UPLOAD_RELEASE_STALE" for row in second["stuck"])


def test_open_auto_uses_normal_upload_path_without_released_continuation(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import cli

    for cid in ("released", "unreleased"):
        clip(tmp_path, cid, {"review": {"status": "DONE"}, "upload": {"status": "STOPPED", "reason": ar.WAITING_QUOTA}})
        _released(tmp_path, cid, release=cid == "released")
    calls = _auto_cli(monkeypatch, paused=False)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["continued_released"] == []
    assert sorted(calls) == [("released", True, True, False), ("unreleased", True, True, False)]


def test_auto_without_upload_request_does_not_continue_released(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import cli

    clip(tmp_path, "released", {"review": {"status": "DONE"}, "upload": {"status": "STOPPED", "reason": ar.WAITING_QUOTA}})
    _released(tmp_path, "released")
    calls = _auto_cli(monkeypatch, paused=True)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=False)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["continued_released"] == [] and calls == []


@pytest.mark.parametrize("change", ["hold", "supersede", "reason"])
def test_released_candidate_that_changes_before_clip_lock_is_skipped_without_counting_a_run(tmp_path, monkeypatch, capsys, change):
    import argparse
    from src.autoslice.manual_lane import cli

    clip(tmp_path, "candidate", {"review": {"status": "DONE"},
                                 "upload": {"status": "STOPPED", "reason": ar.WAITING_QUOTA}})
    _released(tmp_path, "candidate")
    actual_run = cli._run_clip_cid
    _auto_cli(monkeypatch, paused=True)
    monkeypatch.setattr(cli, "_run_clip_cid", actual_run)

    def run_after_change(cids, run_one, **kwargs):
        if change == "hold":
            (tmp_path / "clips/candidate/upload/HOLD").write_text("held", encoding="utf-8")
        elif change == "supersede":
            state = ClipState.load(tmp_path / "state/candidate.json")
            state.data["clip"]["status"] = "SUPERSEDED"
            state.save()
        else:
            stop(tmp_path, "candidate", "upload", "UPLOAD_OTHER_STOP")
        return max((run_one(cid, None) for cid in cids), default=0)

    monkeypatch.setattr(cli, "run_many", run_after_change)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["skipped_released"] == ["candidate"]
    assert report["continued_released"] == [] and report["ran"] == []
    ledger = json.loads(ar.ledger_path(tmp_path).read_text(encoding="utf-8"))
    assert "candidate" not in ledger["clips"]


def test_the_media_of_a_clip_that_is_online_is_reclaimed_and_nothing_else_is(tmp_path, monkeypatch):
    import os
    import subprocess

    from fakes import FakeRemote
    from src.autoslice.manual_lane.adapters import RemoteResult

    work = tmp_path / "host/online"
    for cid, steps in (("online", {"upload": {"status": "DONE"}}), ("waiting", {"review": {"status": "DONE"}})):
        state = clip(tmp_path, cid, steps)
        state.data["clip"]["remote_dir"] = str(tmp_path / "host" / cid)
        state.save()
        for rel, size in (("fmr_source/source.mp4", 2_000_000), ("pkg/final.mp4", 2_000_000), ("pkg/final.srt", 50),
                          ("fmr/out/x/final.mp4", 2_000_000), ("pkg/cover.png", 2_000_000)):
            path = tmp_path / "clips" / cid / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"0" * size)
        for rel, size in (("cut/cut.mp4", 2_000_000), ("burn/a.wav", 2_000_000), ("subs/final.srt", 50), ("cut/small.mp4", 10)):
            path = tmp_path / "host" / cid / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"0" * size)
    register(monkeypatch, tmp_path, [{"cid": "online", "date": "2026-11-09", "reconciled_at": "2026-11-09T00:00:00+00:00"}])

    def host(name, body, remote):          # the media host runs the script for real, in this test's directory
        done = subprocess.run(["bash", "-c", body], capture_output=True, text=True)
        return RemoteResult(done.returncode, done.stdout, done.stderr)
    remote = FakeRemote(on_script=host)
    now = datetime.fromisoformat("2026-11-09T00:00:00+00:00").timestamp()     # the registry row's reconciled_at: the clock of the package's video
    first = ar.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False, remote=remote, now=now + 3600)
    assert first["reclaimed"] == [{"cid": "online", "what": "intermediates", "local_files": 1}]
    left = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file() and "online" in p.parts and p.suffix in (".mp4", ".wav"))
    assert left == ["clips/online/fmr/out/x/final.mp4", "clips/online/pkg/final.mp4", "host/online/cut/small.mp4"]    # the package's video stays for now
    assert (work / "subs/final.srt").exists() and (tmp_path / "clips/online/pkg/cover.png").exists()
    assert len(list((tmp_path / "host/waiting").rglob("*.mp4"))) == 2 and (tmp_path / "clips/waiting/fmr_source/source.mp4").exists()
    again = ar.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False, remote=remote, now=now + 7200)
    assert again["reclaimed"] == [] and len([s for s in remote.scripts if not s[0].endswith("leftovers")]) == 1                      # noted in the ledger: asked once
    week = ar.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False, remote=remote, now=now + 8 * 86400)
    assert week["reclaimed"] == [{"cid": "online", "what": "final", "local_files": 2}]
    assert not (tmp_path / "clips/online/pkg/final.mp4").exists() and (tmp_path / "clips/online/pkg/final.srt").exists()
    assert os.path.exists(tmp_path / "clips/waiting/pkg/final.mp4")


def test_a_stop_that_is_the_surroundings_doing_is_waited_out_too(tmp_path):
    # the first unattended round : a redeploy under the round, and a free recogniser's rate limit
    notes = {"redeployed": "RuntimeError: RUNTIME_VERSION_CHANGED_WITHIN_TASK\n",
             "limited": "FREE_ASR bcut OK\nFREE_ASR jianying RATE_LIMITED\nASR_MISSING\n", "broken": "ffmpeg: no such file",
             # 12-09/12-10: a recogniser that failed four answers in a row is down for every clip, not this clip's fault
             "down": "FREE_ASR bcut OK\nFREE_ASR jianying PROVIDER_DOWN\nASR_MISSING\n",
             # 11-18: step 8's audio witness was not given (bcut failed), a revision stopped on it
             "witness": "FAIL 没留下 record，复审后无法 attest：A4   FAIL               FMR_A4_AUDIO_WITNESS_UNAVAILABLE"}
    for cid in notes:
        clip(tmp_path, cid)
    def run(cid):
        state = ClipState.load(tmp_path / "state" / f"{cid}.json")
        state.data["steps"]["burn"] = {"status": "STOPPED", "reason": "BURN_FAILED_RC13", "note": notes[cid]}
        state.save()
    rounds = [round_(tmp_path, run) for _ in range(5)]
    assert all(result["waiting_provider"] == ["down", "limited", "redeployed", "witness"] for result, _ in rounds)
    assert [s["cid"] for s in rounds[-1][0]["stuck"]] == ["broken"]
    assert rounds[-1][1] == [["down", "limited", "redeployed", "witness"]]


def test_a_clip_superseded_by_one_that_is_online_is_reclaimed_with_it(tmp_path, monkeypatch):
    # a trimmed or revised clip's original kept its media for ever
    from fakes import FakeRemote
    from src.autoslice.manual_lane.adapters import RemoteResult

    for cid, after, steps in (("orig", "orig_trim", {"review": {"status": "DONE"}}),
                              ("orig_trim", None, {"upload": {"status": "DONE"}}),
                              ("held", "held_trim", {"review": {"status": "DONE"}}),
                              ("held_trim", None, {"review": {"status": "DONE"}})):
        state = clip(tmp_path, cid, steps)
        state.data["clip"].update(remote_dir=str(tmp_path / "host" / cid), **({"superseded_by": after} if after else {}))
        state.save()
        media = tmp_path / "clips" / cid / "pkg/final.mp4"
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"0" * 2_000_000)
    register(monkeypatch, tmp_path, [{"cid": "orig", "date": "2026-11-09"}])     # the manuscript's row: orig_trim, which finished its own upload, is published by it
    remote = FakeRemote(on_script=lambda name, body, remote: RemoteResult(0, "RECLAIMED\n", ""))
    now = datetime.fromisoformat("2026-11-09T00:00:00+00:00").timestamp() + 8 * 86400
    reclaimed = ar.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False, remote=remote,
                              now=now)["reclaimed"]
    assert sorted((r["cid"], r["what"]) for r in reclaimed if "cid" in r) == [("orig", "final"), ("orig", "intermediates"),
                                                                ("orig_trim", "final"), ("orig_trim", "intermediates")]
    assert not (tmp_path / "clips/orig/pkg/final.mp4").exists()
    assert (tmp_path / "clips/held/pkg/final.mp4").exists() and (tmp_path / "clips/held_trim/pkg/final.mp4").exists()


def test_a_stuck_clip_is_run_once_more_when_another_version_is_deployed(tmp_path, monkeypatch):
    # 1084420 stayed stuck at step 8 after the fix for it was deployed
    clip(tmp_path, "bad")
    def run(cid):
        stop(tmp_path, cid, "package", "FMR_CHECK_FAILED")
    monkeypatch.setattr(ar, "deployed_version", lambda: "v1")
    assert [round_(tmp_path, run)[1] for _ in range(4)] == [[["bad"]], [["bad"]], [["bad"]], []]
    monkeypatch.setattr(ar, "deployed_version", lambda: "v2")
    assert round_(tmp_path, run)[1] == [["bad"]]                       # the new version may hold the fix
    assert json.loads(ar.ledger_path(tmp_path).read_text())["clips"]["bad"]["stopped"] == {
        "step": "package", "reason": "FMR_CHECK_FAILED", "times": ar.STUCK_AFTER, "version": "v2"}
    # it did not; it is left alone again at once, not run STUCK_AFTER more rounds per deploy
    result, ran = round_(tmp_path, run)
    assert ran == [] and [s["cid"] for s in result["stuck"]] == ["bad"]


def test_a_retried_clip_that_stops_elsewhere_on_the_new_version_counts_afresh(tmp_path, monkeypatch):
    clip(tmp_path, "moved")
    where = {"step": "package", "reason": "FMR_CHECK_FAILED"}
    def run(cid):
        state = ClipState.load(tmp_path / "state" / f"{cid}.json")
        state.data["steps"] = {where["step"]: {"status": "STOPPED", "reason": where["reason"]}}
        state.save()
    monkeypatch.setattr(ar, "deployed_version", lambda: "v1")
    for _ in range(4):
        round_(tmp_path, run)
    monkeypatch.setattr(ar, "deployed_version", lambda: "v2")
    where.update(step="review", reason="TITLE_NOT_ACCEPTED")           # the fix worked; the clip got further
    assert [round_(tmp_path, run)[1] for _ in range(4)] == [[["moved"]], [["moved"]], [["moved"]], []]


def _days(tmp_path, statuses):
    from src.autoslice.manual_lane import discover

    path = discover.ledger_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": {d: {"status": s} for d, s in statuses.items()}}))


def test_a_days_recordings_are_released_once_its_clips_are_online_or_kept_back(tmp_path, monkeypatch):
    # the channel's request
    for cid, date, steps in (("on", "2026-11-15", {"upload": {"status": "DONE"}}),
                             ("held", "2026-11-15", {"review": {"status": "DONE"}}),
                             ("making", "2026-11-16", {"review": {"status": "DONE"}})):
        state = clip(tmp_path, cid, steps)
        state.data["clip"]["recording_date"] = date
        state.save()
    register(monkeypatch, tmp_path, [{"cid": "on", "date": "2026-11-15"}])
    (tmp_path / "clips/held/upload/HOLD").parent.mkdir(parents=True)
    (tmp_path / "clips/held/upload/HOLD").write_text("kept")
    gap = {"recording_coverage": {"gaps": [{"status": "OPEN"}]}}
    days = {"2026-11-15": {"status": "COMPLETE", **gap}, "2026-11-16": {"status": "COMPLETE", **gap},
            "2026-11-17": {"status": "NO_CONTENT"}, "2026-11-18": {"status": "PARTIAL"},
            "2026-11-19": {"status": "COMPLETE"}}
    states = ar._states(tmp_path)
    assert ar.recordings_released(tmp_path, days, states, ar._published(None, states), now=time.time()) == ["2026-11-15", "2026-11-17", "2026-11-19"]


def test_recordings_of_a_reopened_day_can_be_reclaimed_again(tmp_path):
    from fakes import FakeRemote
    from src.autoslice.manual_lane import discover
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.discover_media import direct_room

    date = "2026-11-15"
    _days(tmp_path, {date: "COMPLETE"})
    doc = discover.load_ledger(tmp_path)
    doc["days"][date]["segments"] = [{"path": f"{direct_room()}/{date}/late.flv"}]
    discover.ledger_path(tmp_path).write_text(json.dumps(doc))
    ledger = {"clips": {}, "recordings_reclaimed": {date: {"deleted": ["old.flv"]}}}

    def host(name, body, remote):
        if name.endswith("leftovers"):
            return RemoteResult(0, "SWEEP_OK\n", "")
        assert name == f"auto-reclaim-recordings-{date}"
        assert "late.flv" in body and "old.flv" not in body
        assert ' "$as" = "$s" ' in body and 'fuser -f "$f"' in body and '! -e "$h"' in body
        return RemoteResult(0, "DELETED late.flv 2000000\nRECLAIM_DONE\n", "")

    remote = FakeRemote(on_script=host)
    assert ar.reclaim_recordings(tmp_path, ledger, remote)[0]["deleted"] == ["late.flv"]
    assert ar.reclaim_recordings(tmp_path, ledger, remote) == []


def test_a_released_days_videos_go_only_once_115_has_them_and_the_spool_let_go(tmp_path, monkeypatch):
    import shutil
    import subprocess

    import pytest

    from fakes import FakeRemote
    from src.autoslice.manual_lane import discover_media
    from src.autoslice.manual_lane.adapters import RemoteResult

    if not shutil.which("fuser"):
        pytest.skip("needs fuser (the media host)")
    date, after = "2026-11-15", "2026-11-16"
    direct, arch, spool = (tmp_path / name / "room" for name in ("direct", "archive", "spool"))
    for root in (direct, arch, spool):
        (root / date).mkdir(parents=True)
        (root / after).mkdir(parents=True)
    big = b"0" * 2_000_000
    (direct / after / "late.flv").write_bytes(big)            # U429: the stream ran past midnight, its file is the day's too
    (arch / after / "late.flv").write_bytes(big)
    (direct / date / "early.flv").write_bytes(big)            # the small hours of the day before: another day's, not touched
    (arch / date / "early.flv").write_bytes(big)
    (direct / date / "done.flv").write_bytes(big)
    (arch / date / "done.flv").write_bytes(big)
    (direct / date / "done.xml").write_bytes(b"<x/>")
    (direct / date / "short.flv").write_bytes(big)            # 115 has only part of it
    (arch / date / "short.flv").write_bytes(big[:-1])
    (direct / date / "held.mp4").write_bytes(big)             # the mover still holds it (not proven on both drives)
    (arch / date / "held.mp4").write_bytes(big)
    (spool / date / "held.mp4").write_bytes(big)
    (direct / date / "stub.flv").write_bytes(b"0" * 100)        # a reconnect stub 115 never gets
    _days(tmp_path, {date: "COMPLETE"})
    from src.autoslice.manual_lane import discover
    doc = json.loads(discover.ledger_path(tmp_path).read_text())
    doc["days"][date]["recording_coverage"] = {"gaps": [{"status": "OPEN"}]}
    doc["days"][date]["segments"] = [{"path": str(direct / day / name)} for day, name in
                                     ((date, "done.flv"), (date, "short.flv"), (date, "held.mp4"), (date, "stub.flv"), (after, "late.flv"))]
    discover.ledger_path(tmp_path).write_text(json.dumps(doc))
    topology = tmp_path / "topology.json"
    topology.write_text(json.dumps({"spool_root": str(tmp_path / "spool")}))
    monkeypatch.setattr(ar, "TOPOLOGY_FILE", topology)
    monkeypatch.setattr(ar, "layout", lambda: type("L", (), {"room_id": "room"})())
    monkeypatch.setattr(discover_media, "direct_room", lambda: str(direct))
    monkeypatch.setattr(discover_media, "archive_dir", lambda d: f"{arch}/{d}")
    monkeypatch.setattr(ar, "root_script", lambda cmd, env: cmd.replace("'\\''", "'") + "\n")

    def host(name, body, remote):
        done = subprocess.run(["bash", "-c", body], capture_output=True, text=True)
        return RemoteResult(done.returncode, done.stdout, done.stderr)
    ledger = {"clips": {}}
    first = ar.reclaim_recordings(tmp_path, ledger, FakeRemote(on_script=host))
    assert first[0]["deleted"] == ["done.flv", "late.flv"] and date not in ledger.get("recordings_reclaimed", {})
    assert discover.load_ledger(tmp_path)["days"][date]["recordings_reclaimed"]     # marked before anything went
    assert sorted(p.name for p in (direct / date).iterdir()) == ["done.xml", "early.flv", "held.mp4", "short.flv", "stub.flv"]
    (spool / date / "held.mp4").unlink()                       # proven on 115 and 123: the mover let go
    (arch / date / "short.flv").write_bytes(big)
    second = ar.reclaim_recordings(tmp_path, ledger, FakeRemote(on_script=host))
    assert sorted(second[0]["deleted"]) == ["held.mp4", "short.flv"]
    assert date in ledger["recordings_reclaimed"]
    assert sorted(p.name for p in (direct / date).iterdir()) == ["done.xml", "early.flv", "stub.flv"]
    assert not (direct / after).exists()                          # nothing left in it, and its day is released: the directory goes too
    third = ar.reclaim_recordings(tmp_path, ledger, FakeRemote(on_script=host))
    assert [e["status"] for e in third] == ["KEPT_OLD_DAY"] and third[0]["date"] == date           # nothing more to delete; the directory is still here, and says why


def test_a_reviewed_clip_not_online_whose_days_guests_grew_is_run_again_by_a_round_that_does_not_upload(tmp_path):
    """, publishing paused: the day's reviewed clips were finished for the round, so the ones named before
    安晚awa joined the day's list were never redone.  Only reviewed clips that are not online, not kept back and named
    from the day's record are looked at."""
    for cid in ("named", "named_ok", "by_hand", "online", "kept"):
        clip(tmp_path, cid, {"review": {"status": "DONE"}, **({"upload": {"status": "DONE"}} if cid == "online" else {})})
        if cid != "by_hand":
            state = ClipState.load(tmp_path / "state" / f"{cid}.json")
            state.data["session"] = {**state.data["session"], "guest_evidence": {"guests": ["礼墨Sumi"]}}
            state.save()
    hold = tmp_path / "clips/kept/upload/HOLD"
    hold.parent.mkdir(parents=True)
    hold.write_text("the owner picked its title")
    asked = []

    def lagging(cids):
        asked.append(list(cids))
        return [c for c in cids if c == "named"]
    result = ar.auto_round(tmp_path, discover_days=lambda: {"days": []}, run_clips=lambda cids: 0, upload=False, lagging=lagging)
    assert asked == [["named", "named_ok"]] and result["ran"] == ["named"]
    assert ar.pending(tmp_path, ar._load(tmp_path), upload=False)[0] == []        # without the check: as before


def test_paused_released_incomplete_is_resumed_four_times_then_stuck(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import cli

    reason = "UPLOAD_RECHECK_INCOMPLETE"
    clip(tmp_path, "candidate", {"review": {"status": "DONE"}, "upload": {"status": "STOPPED", "reason": reason}})
    _released(tmp_path, "candidate")
    calls = _auto_cli(monkeypatch, paused=True, on_run=lambda task, cid: stop(task, cid, "upload", reason))
    args = argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)
    reports = []
    for _ in range(5):
        assert cli.cmd_auto(args) == 0
        reports.append(json.loads(capsys.readouterr().out.splitlines()[-1]))
    assert len(calls) == 4
    assert all(report["continued_released"] == ["candidate"] for report in reports[:4])
    assert reports[3]["stuck"][0]["reason"] == reason and reports[3]["stuck"][0]["times"] == 4
    assert reports[4]["continued_released"] == [] and reports[4]["stuck"][0]["times"] == 4


def _stuck_rounds(tmp_path, monkeypatch, capsys, completed_counts):
    """Rounds of a released clip stopping at UPLOAD_RECHECK_INCOMPLETE; `completed_counts` is what each round has compared by its end."""
    import argparse
    from src.autoslice.manual_lane import cli

    reason = "UPLOAD_RECHECK_INCOMPLETE"
    clip(tmp_path, "candidate", {"review": {"status": "DONE"}, "upload": {"status": "STOPPED", "reason": reason}})
    _released(tmp_path, "candidate")
    counts = iter(completed_counts)

    def on_run(task, cid):
        stop(task, cid, "upload", reason)
        path = task / "clips" / cid / "upload" / "upload_state.json"
        data = json.loads(path.read_text())
        data["recheck"] = {"decision": "INCOMPLETE", "completed_count": next(counts), "completed_parts": 0}
        path.write_text(json.dumps(data))

    calls = _auto_cli(monkeypatch, paused=True, on_run=on_run)
    args = argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)
    reports = []
    for _ in range(len(completed_counts) + 1):
        assert cli.cmd_auto(args) == 0
        reports.append(json.loads(capsys.readouterr().out.splitlines()[-1]))
    return calls, reports


def test_the_stuck_count_of_an_unfinished_recheck_starts_again_when_it_compared_more(tmp_path, monkeypatch, capsys):
    calls, reports = _stuck_rounds(tmp_path, monkeypatch, capsys, [1, 2, 3, 3, 3, 3, 3, 3])
    assert len(calls) == 6                                   # three rounds of progress, then four without: stuck after the sixth
    assert reports[5]["stuck"][0]["times"] == 4 and reports[4]["stuck"] == []
    assert reports[6]["continued_released"] == [] and reports[6]["stuck"][0]["times"] == 4


def test_the_stuck_count_of_an_unfinished_recheck_goes_on_while_it_compares_nothing_more(tmp_path, monkeypatch, capsys):
    calls, reports = _stuck_rounds(tmp_path, monkeypatch, capsys, [2, 2, 2, 2, 2])
    assert len(calls) == 4 and reports[3]["stuck"][0]["times"] == 4 and reports[4]["continued_released"] == []


@pytest.mark.parametrize("partial", [False, True])
def test_discovery_outage_does_not_block_prepared_clips_or_reclaim_recordings(tmp_path, monkeypatch, partial):
    from fakes import FakeRemote
    from src.autoslice.manual_lane.discover_media import DiscoverError

    clip(tmp_path, "prepared", {"cut": {"status": "DONE"}})
    clip(tmp_path, "held")
    hold = tmp_path / "clips/held/upload/HOLD"
    hold.parent.mkdir(parents=True)
    hold.write_text("kept for review")
    clip(tmp_path, "done", {"review": {"status": "DONE"}})
    events = []

    def discover():
        if partial:
            clip(tmp_path, "newly_prepared", {"cut": {"status": "DONE"}})
        raise DiscoverError("ARCHIVE_LISTING_FAILED", "temporary archive outage")

    def run(cids):
        events.append(("clips", cids))
        for cid in cids:
            finish(tmp_path, cid)
        return 0

    monkeypatch.setattr(ar, "reclaim", lambda *a, **kw: events.append(("clip_gc", [])) or [])
    monkeypatch.setattr(ar, "reclaim_recordings", lambda *a, **kw: pytest.fail("discovery inventory incomplete"))
    result = ar.auto_round(tmp_path, discover_days=discover, run_clips=run, upload=False, remote=FakeRemote())
    expected = ["newly_prepared", "prepared"] if partial else ["prepared"]
    assert events == [("clips", expected), ("clip_gc", [])]
    assert result["ran"] == result["finished"] == expected
    assert result["discover"] == {"days": [], "deferred": [], "failures": [
        {"date": "", "segment": "", "code": "ARCHIVE_LISTING_FAILED",
         "detail": "ARCHIVE_LISTING_FAILED: temporary archive outage"}]}
    assert result["recording_reclaim_skipped"] == "DISCOVERY_INCOMPLETE"
    assert hold.read_text() == "kept for review"
    # The task lock is released; the next healthy round sees completed clips and can reclaim normally.
    monkeypatch.setattr(ar, "reclaim_recordings", lambda *a, **kw: ["normal_recording_gc"])
    resumed = ar.auto_round(tmp_path, discover_days=lambda: {"days": []}, run_clips=run,
                            upload=False, remote=FakeRemote())
    assert resumed["ran"] == []
    assert resumed["reclaimed"] == ["normal_recording_gc"]
    assert "recording_reclaim_skipped" not in resumed


def test_unexpected_discovery_error_is_not_hidden_as_an_outage(tmp_path):
    def discover():
        raise RuntimeError("programming defect")

    with pytest.raises(RuntimeError, match="programming defect"):
        ar.auto_round(tmp_path, discover_days=discover,
                      run_clips=lambda cids: pytest.fail("must not hide an unexpected failure"), upload=False)


def test_round_reports_only_current_self_reference_notices(tmp_path):
    state = clip(tmp_path, "fresh")
    state.put("review", {"self_reference_notices": ["自称提醒"]})
    assert state.self_reference_notices() == []
    result, _ = round_(tmp_path, lambda cid: finish(tmp_path, cid))
    assert result["self_reference_notices"] == {"fresh": ["自称提醒"]}
    assert result["finished"] == ["fresh"]
    assert "self_reference_notices" not in round_(tmp_path, lambda cid: None)[0]
