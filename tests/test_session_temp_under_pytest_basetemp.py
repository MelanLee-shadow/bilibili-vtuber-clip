"""What a test session pins and leaves behind lives in a numbered directory of pytest's own (`pytest-of-<user>/pytest-N`), which
pytest removes by its retention rule; and the pins stand before the first src import, however pytest was started.

, first: conftest.py made `autoslice-default-base-*` (read-only) and `autoslice-lane-host-*` straight in the system
temp directory and removed them from an atexit handler; a session that was killed left them there for good.  The relation:
every directory the suite pins (AUTOSLICE_DEFAULT_BASE's holder, the lane's host root) and the default temp directory of the
process (what mkdtemp/TemporaryDirectory/gettempdir and the child processes' TMPDIR give) is inside such a directory.

, second: the pins were moved into pytest_configure to reach pytest's base temp directory.  With a directory named on
the command line, pytest loads that directory's conftest.py (tests/manual_lane/conftest.py, which imports src) before
pytest_configure: the lane's layout constants were read at import with the production defaults (SPEAKER_V8_ENV naming
/opt/bilive/speaker-env/v8, 23 new failures at the merge gate; a full run, which loads that conftest late, did not show it).
The relation: whatever way pytest is started, the first src import already sees the environment.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _pytest_session_dir(path) -> Path | None:
    """The `pytest-N` directory (a child of `pytest-of-<user>`) that `path` lies in."""
    return next((p for p in Path(path).resolve().parents if p.name.startswith("pytest-") and p.parent.name.startswith("pytest-of-")),
                None)


def test_the_default_temp_directory_is_inside_a_pytest_session_directory():
    assert _pytest_session_dir(tempfile.gettempdir()) is not None, tempfile.gettempdir()
    assert _pytest_session_dir(os.environ["TMPDIR"]) is not None       # children made by a test start with it
    assert _pytest_session_dir(tempfile.mkdtemp()) is not None


def test_the_default_base_and_the_lane_host_root_are_inside_a_pytest_session_directory():
    for name in ("AUTOSLICE_DEFAULT_BASE", "AUTOSLICE_TEST_LANE_HOST"):
        assert _pytest_session_dir(os.environ[name]) is not None, (name, os.environ[name])
    assert _pytest_session_dir(os.environ["AUTOSLICE_DEFAULT_BASE"]) == _pytest_session_dir(os.environ["AUTOSLICE_TEST_LANE_HOST"])


def test_the_default_base_is_still_a_path_that_does_not_exist_and_cannot_be_made():
    absent = Path(os.environ["AUTOSLICE_DEFAULT_BASE"])
    assert not absent.exists()
    if os.geteuid() != 0:                                # root writes anywhere; the guarantee is for the ordinary user
        try:
            absent.mkdir()
        except PermissionError:
            pass
        else:
            absent.rmdir()
            raise AssertionError(f"{absent} could be made")


def _fresh_environment() -> dict:
    """The environment of a shell that has not run this suite: nothing the suite pinned is in it (a child that inherited the
    pins would only reuse them and prove nothing about its own start)."""
    drop = ("AUTOSLICE_TEST_LANE_HOST", "AUTOSLICE_DEFAULT_BASE", "TMPDIR")
    return {k: v for k, v in os.environ.items()
            if k not in drop and not k.startswith(("MANUAL_LANE_", "SPEAKER_V8_", "PYTEST_XDIST"))}


# the ways a developer or a tool starts pytest on the lane's tests: the directory's own conftest.py is an initial conftest of
# every one that names something under tests/manual_lane (the case that failed), and of none that names only the root
@pytest.mark.parametrize("target", [
    "tests/manual_lane/test_host_isolation.py::test_what_modules_read_from_the_layout_at_import_is_the_fixtures_too",
    "tests/manual_lane/test_host_isolation.py",
    "tests/manual_lane/test_host_isolation.py tests/test_pytest_arg_grouping_separator.py",
], ids=["one-case", "one-file", "file-and-a-file-of-another-directory"])
def test_a_pytest_started_on_a_named_lane_test_has_the_environment_before_its_first_src_import(target):
    done = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", "-x", *target.split()],
        cwd=ROOT, env=_fresh_environment(), capture_output=True, text=True, timeout=600, check=False)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1000:]
