"""Where the operator-installed private title-cover assets live: one root, defined once.

The cover font binding and the shabutton catalog are files under this root.  The root is read when asked for, so a
test (conftest) or another host points every consumer at its own directory with one setting; no module spells the
production path itself.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT_ENV = "LIDOUSHA_TITLE_COVER_PRIVATE_ROOT"
DEFAULT_ROOT = Path("/opt/bilive/private/title-cover")


def private_root() -> Path:
    return Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT)
