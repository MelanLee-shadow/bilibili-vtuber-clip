"""The finished-media review tests run on a synthetic clip (fmr_support.py), made once per pytest run.

`fmr_media`: the clip's media are made by the first process that needs them and read by every pytest-xdist worker of the
run, under the session's base temp directory (the directory pytest removes by its retention rule), behind a file lock; each
test still writes only into its own package.  `_the_channels_roster_is_the_synthetic_one`: the intro roster the lane's A6
check holds a receipt against is the channel's own, and differs from tree to tree (the public export ships it switched off);
these tests judge the check, not the roster, so each module sees the synthetic roster of fmr_support.roster().
"""

import fcntl
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fmr_support as fs


@pytest.fixture(scope="session", autouse=True)
def fmr_media(tmp_path_factory):
    base = tmp_path_factory.getbasetemp().resolve()
    shared = base.parent if base.name.startswith("popen-gw") else base          # the controller's root: one for all workers
    directory, done = shared / "fmr-media", shared / "fmr-media.done"
    with open(shared / "fmr-media.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.exists():
            fs.build_media(directory)
            done.write_text("ok")
    return fs.use_media(directory)


@pytest.fixture(scope="module", autouse=True)
def _the_channels_roster_is_the_synthetic_one():
    from src.autoslice import branding_intro as _first_import_binds_the_real_one  # noqa: F401  (a from-import made inside the patch would keep the fake)
    from src.autoslice.profile import branding_intro

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(branding_intro, "load_branding_intro_policy", lambda _path: fs.roster())
        yield
