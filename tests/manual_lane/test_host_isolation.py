"""In a test process every host path of the lane's layout() is the test's own, and a test that touches a production root
fails (root conftest.py: _lane_host_in_the_test_tmp_root and the guard).  12-05 17:17Z: OCI3's CI candidate tree wrote
the production work root (speaker-v8/clip-chunks) from test_redo_recut_subtitles, whose harness runs speaker_v8_run.sh
through a real LocalRemote in the workdir layout().speaker_v8_root names, with the profile's production paths."""

from __future__ import annotations

import dataclasses
import importlib.util
import os
import shlex
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters, layout as layout_mod, session_voices, step3_evidence, step4_speaker, step6_cover
from src.autoslice.manual_lane.adapters import LocalRemote
from src.autoslice.manual_lane.layout import layout

_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("root_conftest_for_host_isolation", _ROOT / "conftest.py")  # "conftest" is ambiguous
assert _spec and _spec.loader
_conf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_conf)         # a re-run reuses the session's host root and hook (the module is idempotent)

PRODUCTION = str(layout_mod._read_doc({}, None).get("work_root") or "/opt/bilive")


def _roots():
    return _conf._production_roots()


def test_the_production_roots_are_the_profiles_and_the_registered_one():
    assert PRODUCTION in _roots() and "/opt/bilive" in _roots()


def test_every_host_path_of_the_layout_is_this_tests_own():
    lay = layout()
    work = Path(lay.work_root)
    assert work.name == "manual-work" and work.parent.name.startswith("lane-host")      # the fixture's directory
    assert _conf._layout_off_production(lay, _roots()) == []
    # everything derived from work_root follows it
    for derived in (lay.speaker_v8_root, lay.cpa_journal_dir, lay.free_asr_state_dir, lay.session_root("2026-01-01"),
                    lay.intro_dir, lay.people_dir, lay.host_shared_root):
        assert derived == str(work) or derived.startswith(f"{work}/"), derived
    # A bundled font lives under the isolated media repo, a local font under work_root.
    assert Path(lay.cover_font).is_relative_to(work) or Path(lay.cover_font).is_relative_to(lay.remote_repo)
    # the profile's host paths come from the fixture too
    frozen = Path(os.environ[_conf._LANE_HOST_VAR])
    assert all(v.startswith(f"{frozen}/") for v in lay.speaker_v8.values()), dict(lay.speaker_v8)
    assert lay.autoslice_base.startswith(f"{frozen}/") and lay.archive_room_dir.startswith(f"{frozen}/")


def test_what_modules_read_from_the_layout_at_import_is_the_fixtures_too():
    imported = {
        "SPEAKER_V8_ENV": step4_speaker.SPEAKER_V8_ENV, "COVER_FONT_REMOTE": step6_cover.COVER_FONT_REMOTE,
        "DANMAKU_XML_ROOT": step3_evidence.DANMAKU_XML_ROOT, "REMOTE_REPO": adapters.REMOTE_REPO,
        "REMOTE_PY": adapters.REMOTE_PY, "PROFILE_ENV": adapters.PROFILE_ENV}
    for name, value in imported.items():
        assert _conf._mentions_root(value, _roots()) is None, (name, value)
    assert step4_speaker.SPEAKER_V8_ENV == session_voices.env_line(layout().speaker_v8)


def test_shell_speaker_variables_are_isolated_as_well(monkeypatch):
    monkeypatch.setenv("SPEAKER_V8_CODE_DIR", "/opt/bilive/speaker-env/v8")
    env = _conf._lane_host_env(Path("/w"), Path("/f"))
    assert env["SPEAKER_V8_CODE_DIR"] is None and env["MANUAL_LANE_SPEAKER_V8_CODE_DIR"] == "/f/speaker-env/v8"
    assert env["MANUAL_LANE_WORK_ROOT"] == "/w"


def test_the_speaker_run_of_a_chunk_workdir_lands_in_the_tests_work_root(tmp_path):
    """The incident, directly: step 4's own command (workdir from layout, SPEAKER_V8_* from layout) through a real
    LocalRemote.  The frozen workspace of the fixture holds nothing, so the script stops after making its workdir."""
    work = Path(layout().work_root)
    workdir = f"{layout().speaker_v8_root}/clip-chunks"
    remote = LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    result = remote.run_script(
        name="s3-speaker-chunks",
        body=f"{step4_speaker.SPEAKER_V8_ENV}bash {shlex.quote(str(step4_speaker.SPEAKER_V8_SCRIPT))} clip "
             f"{tmp_path / 'cut.mp4'} {workdir} {tmp_path / 'units.json'}\n", timeout=60)
    assert result.rc != 0 and "SPEAKER_V8_DONE" not in result.stdout
    assert (work / "speaker-v8/clip-chunks/in").is_dir()


def test_a_well_isolated_real_executor_test_passes_the_guard(tmp_path):
    """Control: a real LocalRemote run that stays in its own directory is neither blocked nor reported."""
    remote = LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    result = remote.run_script(name="ok", body=f"mkdir -p {tmp_path}/w && echo hi > {tmp_path}/w/f\n", timeout=60)
    assert result.rc == 0 and (tmp_path / "w/f").read_text() == "hi\n"
    assert _conf._GUARD["on"] and _conf._GUARD["hits"] == []


def test_a_real_executor_naming_a_production_root_is_refused_and_reported(tmp_path, monkeypatch):
    monkeypatch.setitem(_conf._GUARD, "roots", (str(tmp_path / "prod"),))
    remote = LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    with pytest.raises(PermissionError, match="TEST_PRODUCTION_ROOT_BLOCKED"):
        remote.run_script(name="bad", body=f"mkdir -p {tmp_path}/prod/speaker-v8/clip-chunks\n", timeout=60)
    assert not (tmp_path / "prod").exists()
    assert len(_conf._GUARD["hits"]) == 1
    _conf._GUARD["hits"].clear()                         # expected here: the call-phase verdict must not fail this test


def test_in_process_writes_to_a_production_root_are_refused_and_reads_are_not(tmp_path, monkeypatch):
    prod = tmp_path / "prod"
    prod.mkdir()
    (prod / "seen").write_text("x", encoding="utf-8")
    monkeypatch.setitem(_conf._GUARD, "roots", (str(prod),))
    assert (prod / "seen").read_text(encoding="utf-8") == "x" and list(prod.iterdir())      # reading is not touching
    for attempt in (lambda: (prod / "new").write_text("y"), lambda: (prod / "d").mkdir(), lambda: (prod / "seen").unlink(),
                    lambda: os.rename(prod / "seen", tmp_path / "moved")):
        with pytest.raises(PermissionError, match="TEST_PRODUCTION_ROOT_BLOCKED"):
            attempt()
    assert sorted(p.name for p in prod.iterdir()) == ["seen"]
    assert len(_conf._GUARD["hits"]) == 4
    _conf._GUARD["hits"].clear()


def test_the_touch_judgement_on_each_kind_of_event():
    roots = ("/prod/work", "/opt/bilive")
    judge = lambda event, *args: _conf._production_touch(event, args, roots)
    assert judge("open", "/prod/work/x", "w", os.O_WRONLY | os.O_CREAT) and judge("open", "/prod/work/x", "a", os.O_APPEND | os.O_WRONLY)
    assert judge("open", "/prod/work/x", "r", os.O_RDONLY) is None and judge("open", 7, "w", os.O_WRONLY) is None
    assert judge("open", "/elsewhere/x", "w", os.O_WRONLY) is None and judge("open", "/prod/workshop/x", "w", os.O_WRONLY) is None
    assert judge("os.mkdir", "/prod/work/a/b", 0o777, None) and judge("shutil.copyfile", "/prod/work/src", "/elsewhere/dst") is None
    assert judge("shutil.copyfile", "/elsewhere/src", "/opt/bilive/dst") and judge("os.rename", "/elsewhere/a", "/prod/work/b", None, None)
    assert judge("subprocess.Popen", "/bin/bash", ["bash", "/prod/work/run.sh"], None, None)
    assert judge("subprocess.Popen", "/bin/bash", ["bash", "-c", "x"], "/opt/bilive/app", None)      # running there is touching it
    assert judge("subprocess.Popen", "/bin/tool", ["tool", "--out=/prod/work/x"], None, None)
    assert judge("subprocess.Popen", "/bin/bash", ["bash", "/opt/bilive-other/run.sh"], None, None) is None   # another directory
    assert judge("subprocess.Popen", "/bin/bash", ["bash", "/tmp/t/opt/bilive/run.sh"], None, None) is None   # a mirror in a tmp tree
    assert judge("subprocess.Popen", "/bin/bash", ["bash", "-c", "cd /opt/bilive; ls"], None, None) is None  # inlined text: not judged


def test_a_layout_that_resolves_to_production_is_reported():
    lay = layout()
    assert _conf._layout_off_production(lay, _roots()) == []
    bad = dataclasses.replace(lay, work_root=f"{PRODUCTION}/x", speaker_v8={**lay.speaker_v8, "python": "/opt/bilive/speaker-env/v8/venv/bin/python"})
    assert _conf._layout_off_production(bad, _roots()) == [f"work_root={PRODUCTION}/x",
                                                          "speaker_v8.python=/opt/bilive/speaker-env/v8/venv/bin/python"]
