"""The media-host scripts (assets/manual_lane/remote/*.py, which import each other by bare name) are freshly loaded for
every test and left behind by none (the autouse fixture in tests/remote_script_modules.py)."""
import importlib
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest
from remote_script_modules import REMOTE_DIR, _loaded_from_remote

REPO = REMOTE_DIR.parents[2]
WITNESS = "tests/manual_lane/test_screen_danmaku_ocr.py::test_look_at_frames_prescans_local_ocr_hints_and_attaches_image_for_complex_panel_or_mixed_queries"
_before_the_loading_test: dict = {}


def _remote_entries_of_path() -> list:
    return [p for p in sys.path if p == str(REMOTE_DIR)]


def test_a_test_that_loads_the_scripts_starts_with_none_of_them_loaded(monkeypatch: pytest.MonkeyPatch):
    assert _loaded_from_remote() == {}
    _before_the_loading_test["remote_path"] = _remote_entries_of_path()
    sys.path.insert(0, str(REMOTE_DIR))                      # as several tests do, with no cleanup of their own
    frame_batch = importlib.import_module("frame_batch")
    assert set(_loaded_from_remote()) >= {"frame_batch", "pick_frame"}
    assert frame_batch.pick_frame is sys.modules["pick_frame"]


def test_the_test_after_it_starts_with_none_of_them_loaded_and_the_path_as_it_was():
    """Needs to run after the test above in the same process (file order); run alone it checks the start state only."""
    assert _loaded_from_remote() == {}
    if "remote_path" in _before_the_loading_test:
        assert _remote_entries_of_path() == _before_the_loading_test["remote_path"]


def test_a_stand_in_a_copy_and_a_script_under_another_name_do_not_survive_their_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(REMOTE_DIR))
    sys.modules["lane_dead_panel_by_another_name"] = importlib.import_module("cover_dead_panel")
    sys.modules["pick_frame"] = types.SimpleNamespace()      # a stand-in with no file
    del sys.modules["cover_dead_panel"]
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / "cover_dead_panel.py").write_text((REMOTE_DIR / "cover_dead_panel.py").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "copy"))
    importlib.import_module("cover_dead_panel")              # a copy of a script, as the tests that put them in a work directory load it
    assert set(_loaded_from_remote()) == {"lane_dead_panel_by_another_name", "pick_frame", "cover_dead_panel"}


def test_the_test_after_those_sees_none_of_them():
    assert _loaded_from_remote() == {}
    assert not {"lane_dead_panel_by_another_name", "pick_frame", "cover_dead_panel"} & set(sys.modules)


def test_a_script_set_left_half_replaced_by_an_earlier_test_does_not_reach_the_next_one(tmp_path: Path):
    """Witness: the lane batch failed this test with KeyError 'deferred_to_agent' when an earlier test of the worker had left
    `frame_batch` in sys.modules holding a `pick_frame` that was no longer the one there.  The plugin leaves exactly that
    just before the witness starts (before its fixtures are set up), in a separate pytest process."""
    plugin = tmp_path / "leave_half_replaced_scripts.py"
    plugin.write_text(textwrap.dedent(f"""
        import importlib, sys
        import pytest

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_setup(item):
            sys.path.insert(0, {str(REMOTE_DIR)!r})
            importlib.import_module("frame_batch")
            del sys.modules["pick_frame"]
            yield
    """), encoding="utf-8")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "leave_half_replaced_scripts", "-p", "no:cacheprovider", "-q", "--no-header", WITNESS],
        cwd=REPO, capture_output=True, text=True, env={**os.environ,"PYTHONPATH": str(tmp_path)})
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1000:]
    assert "1 passed" in run.stdout
