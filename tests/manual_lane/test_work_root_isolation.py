"""A run whose task directory lies outside the production work root keeps every cache, journal and replay record in the
work root that follows its task directory (layout.bind_task_work_root); a run on a production task is unchanged; a work
root pinned to production from outside it is refused before anything is written.  12-05: two measurement sandboxes,
run without MANUAL_LANE_WORK_ROOT, replayed each other's and production's CPA text answers through the one journal."""

from __future__ import annotations

import dataclasses
import json
import re
import shlex
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters, cli, listen
from src.autoslice.manual_lane import layout as layout_mod
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge
from src.autoslice.manual_lane.clip_init import clip_from_entry
from src.autoslice.manual_lane.layout import layout
from src.autoslice.manual_lane.step_io import put_pick_frame


class _Host:
    """The media host's side of a CPA text call: the client creates its journal directory, as cpa_text.py does."""

    def __init__(self) -> None:
        self.journals: list[str] = []
        self.puts: list[str] = []
        self.scripts: list[str] = []

    def put(self, local, remote_path):
        self.puts.append(str(remote_path))

    def get(self, remote_path, local):
        Path(local).write_bytes(b"")

    def run_script(self, *, name, body, timeout):
        self.scripts.append(body)
        for found in re.findall(r"--journal-dir (\S+)", body):
            self.journals.append(found)
            Path(shlex.split(found)[0]).mkdir(parents=True, exist_ok=True)
        return RemoteResult(0, "", "")


@pytest.fixture
def world(tmp_path, monkeypatch, real_production_root):
    """A production work root (an existing directory on this host) and the profile layout that names it."""
    prod = tmp_path / "manual-work"
    prod.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    doc = json.loads((Path(layout_mod.REPO_ROOT) / "profiles/lidousha/manual_lane.json").read_text(encoding="utf-8"))
    doc["work_root"] = str(prod)
    (profile / layout_mod.LAYOUT_FILE).write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.delenv("MANUAL_LANE_WORK_ROOT", raising=False)
    monkeypatch.setenv("MANUAL_LANE_ROOM_ID", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda env: profile)
    layout_mod.layout.cache_clear()
    # the one place the lane used to read its production root from (import time), pointed at the same simulated root
    monkeypatch.setattr(adapters, "_LAYOUT", dataclasses.replace(adapters._LAYOUT, work_root=str(prod)))
    return prod


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _journal_of_a_call(task: Path) -> str:
    """Start a command on `task` (it binds its work root), then make one CPA text call; the journal it names."""
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    host = _Host()
    SshCpaJudge(host).ask(call_id="t1", prompt_text="hello", remote_dir=str(task / "remote"))
    assert len(host.journals) == 1
    return host.journals[0]


def test_a_sandbox_task_journals_into_its_own_work_root_and_leaves_production_alone(world, tmp_path):
    before = _tree(world)
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    journal = _journal_of_a_call(task)
    assert journal == f"{task.resolve()}/.work-root/.cpa-text-journal"
    assert _tree(world) == before                       # old code: <production>/.cpa-text-journal appeared here


def test_a_task_under_production_keeps_the_production_paths_byte_for_byte(world):
    task = world / "lane" / "task"
    task.mkdir(parents=True)
    assert _journal_of_a_call(task) == f"{world}/.cpa-text-journal"
    assert layout().work_root == str(world) and layout().speaker_v8_root == f"{world}/speaker-v8"
    assert layout().free_asr_state_dir == f"{world}/.free-asr-pace" and layout().session_root("2026-12-05") == f"{world}/2026-12-05"
    assert not (task / ".work-root").exists()


def test_production_pinned_from_outside_production_is_refused_before_anything_is_written(world, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(world))
    before = _tree(world)
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 2
    assert "WORK_ROOT_REFUSED" in capsys.readouterr().out
    assert _tree(world) == before and not (task / ".work-root").exists()
    assert layout_mod._task_root is None


def test_a_work_root_chosen_for_the_run_is_kept(world, tmp_path, monkeypatch):
    mine = tmp_path / "mine"
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(mine))
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    assert layout().work_root == str(mine) and not (task / ".work-root").exists()


def test_a_host_without_the_production_root_has_no_such_relation(world, tmp_path):
    world.rmdir()                                         # the controller driving the media host over ssh
    task = tmp_path / "task"
    task.mkdir()
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    assert layout().work_root == str(world) and not (task / ".work-root").exists()


def test_the_listening_and_vision_members_follow_the_task_work_root_too(world, tmp_path):
    """Members that were not looked at when the rule was made: the listening queue's audio and the vision client's
    frames are kept under the clip's work directory, which the session default derives from the work root."""
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    selection = tmp_path / "sel.json"
    selection.write_text("{}", encoding="utf-8")
    entry = {"cid": "c1", "start_ms": 0, "end_ms": 5000, "cue_ids": [1, 2], "segment_path": "/x/a.flv"}
    clip = clip_from_entry(entry, cid="c1", recording_date="2026-12-05", bcut_srt=tmp_path / "b.srt", bcut_source_zero_ms=0,
                           remote_root=None, source_dir=None, selection_file=selection)
    root = f"{task.resolve()}/.work-root"
    assert clip["remote_dir"] == f"{root}/2026-12-05/c1"

    host = _Host()
    item = {"audio_start_s": 0.0, "audio_dur_s": 1.0, "audio_file": "d1.mp3"}
    plan = {"cid": "c1", "remote_dir": clip["remote_dir"], "cut_remote": f"{clip['remote_dir']}/cut/cut.mp4", "items": [item]}
    host.run_script = lambda *, name, body, timeout: (host.scripts.append(body), RemoteResult(0, "AUDIO_DONE", ""))[1]
    listen.cut_audio(host, plan, tmp_path / "audio")
    assert host.scripts and all(f"{world}" not in s and root in s for s in host.scripts)

    put_pick_frame(type("C", (), {"adapters": type("A", (), {"remote": host})()})(), f"{clip['remote_dir']}/speaker")
    assert host.puts and all(p.startswith(root) and str(world) not in p for p in host.puts)


def test_speaker_workspaces_follow_the_task_work_root_and_the_shared_inputs_stay(world, tmp_path):
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    assert layout().speaker_v8_root == f"{task.resolve()}/.work-root/speaker-v8"
    assert layout().intro_dir == f"{world}/assets/intro"        # the shared inputs are not records: they stay


def test_what_paces_a_shared_provider_stays_on_the_production_root_while_the_replay_records_follow_the_task(world, tmp_path, monkeypatch):
    """Two kinds of state: records one run hands to another (isolated) and the pacing of the free ASR providers, which
    a sandbox and production share because the provider is one (host-shared: never separate, or the limits add up)."""
    from src.autoslice.manual_lane import step3_subtitles

    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    root = f"{task.resolve()}/.work-root"
    assert layout().work_root == root and layout().host_shared_root == str(world)
    assert layout().free_asr_state_dir == f"{world}/.free-asr-pace"
    body, _timeout = step3_subtitles.free_asr_body(f"{root}/2026-12-05/c1")
    assert f"{world}/.free-asr-pace" in body and f"{root}/.free-asr-pace" not in body
    assert layout().cpa_journal_dir == f"{root}/.cpa-text-journal"
    # a work root chosen for the run moves the records, not the pacing
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(tmp_path / "mine"))
    assert layout_mod.load_layout().work_root == str(tmp_path / "mine")
    assert layout_mod.load_layout().free_asr_state_dir == f"{world}/.free-asr-pace"


def test_the_cover_history_and_the_lock_that_serialises_its_readers_follow_the_task(world, tmp_path, monkeypatch):
    """.cover-batch.lock guards the read-pick-record of step 6 against `.cover-history-<profile>.jsonl`, the covers the
    other clips of the batch were given: a result store that steers the next pick, so a sandbox neither reads nor feeds
    production's.  The directory exists in the task work root (shared_root refuses a missing one)."""
    from src.autoslice.manual_lane import cover_scope
    from src.autoslice.manual_lane.adapters import LocalRemote

    monkeypatch.setattr(cover_scope, "layout", layout)      # the suite's conftest points it at a scratch root
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    clip_dir = task / "clips" / "c1"
    assert cover_scope.shared_root(clip_dir, LocalRemote(scripts_dir=str(task / ".work-root" / "s"))) == Path(f"{task.resolve()}/.work-root/lane")
    assert not (world / "lane").exists()


def test_a_host_that_has_no_production_root_paces_under_its_own_work_root(world):
    world.rmdir()
    assert layout().host_shared_root == layout().work_root == str(world)


def test_a_sandbox_under_the_production_root_keeps_its_own_records_lock_and_cover_history(world):
    """12-12: sandboxes at <root>/lane/sandbox-*/task wrote five rows into production's cover history and waited on its
    lock.  Production's task is <root>/lane/task; every other task directory follows its own work root."""
    sandbox = world / "lane" / "sandbox-x" / "task"
    sandbox.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(sandbox)]) == 0
    assert layout().work_root == f"{sandbox.resolve()}/.work-root"
    production = world / "lane" / "task"
    production.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(production)]) == 0
    assert layout().work_root == str(world)


def test_a_layout_cached_before_the_task_was_bound_does_not_outlive_the_binding(world, tmp_path):
    assert layout().work_root == str(world)                  # cached here, as every module that read it earlier has
    task = tmp_path / "sandbox" / "task"
    task.mkdir(parents=True)
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    assert layout().work_root == f"{task.resolve()}/.work-root"
    layout_mod.unbind_task_work_root()                       # the one reset entry (the suite's conftest calls it after each test)
    assert layout().work_root == str(world) and layout_mod.bound_task_dir() is None
