"""Every test sees the media-host scripts (assets/manual_lane/remote/*.py) freshly loaded, and leaves none behind.

The scripts import each other by bare name (`import pick_frame`), so a test that loads one leaves `pick_frame`,
`frame_batch`, ... in sys.modules, and the remote directory on sys.path.  A later test that patches `pick_frame` then
patches an object `frame_batch` no longer holds (witness: test_look_at_frames_prescans_local_ocr_hints... failed with
KeyError 'deferred_to_agent' in the lane batch, depending on which tests the worker had run before it).  This fixture is
the one place that closes it: a test starts with none of them loaded, and what it loaded is dropped (and what was
loaded before it, e.g. by a test file at import time, put back) when it ends.  What is touched: modules from that directory,
and what stands under a script's bare name (a stand-in a test put in sys.modules, a copy of the script a test put elsewhere).
"""

import os
import sys
from pathlib import Path

import pytest

REMOTE_DIR = Path(__file__).resolve().parents[1] / "assets" / "manual_lane" / "remote"
_REMOTE_STEMS = frozenset(p.stem for p in REMOTE_DIR.glob("*.py"))
_REMOTE_PREFIXES = tuple({str(REMOTE_DIR) + os.sep, os.path.join(os.path.abspath(REMOTE_DIR), "")})


def _loaded_from_remote() -> dict:
    """What is in sys.modules from the scripts' directory, under any name; and under a script's bare name, a stand-in (no file)
    or a copy of the script that a test put elsewhere (no script's name is that of a standard-library or installed module)."""
    out = {}
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if name in _REMOTE_STEMS and (origin is None or os.path.basename(str(origin)) == name + ".py"):
            out[name] = module
        elif isinstance(origin, str) and origin.startswith(_REMOTE_PREFIXES):
            out[name] = module
    return out


def _is_remote_dir(entry) -> bool:
    return isinstance(entry, str) and (entry + os.sep) in _REMOTE_PREFIXES


@pytest.fixture(autouse=True)
def _remote_scripts_loaded_fresh_per_test():
    held = _loaded_from_remote()
    held_path = [p for p in sys.path if _is_remote_dir(p)]
    for name in held:
        del sys.modules[name]
    yield
    for name in _loaded_from_remote():
        del sys.modules[name]
    sys.modules.update(held)
    surplus = sum(map(_is_remote_dir, sys.path)) - len(held_path)
    for index in reversed([i for i, p in enumerate(sys.path) if _is_remote_dir(p)][:max(surplus, 0)]):
        del sys.path[index]                              # the test's own copies (the front ones: they insert at 0)
