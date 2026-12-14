"""搬自旧模块 autoslice.term_authority：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/text.json)。"""

from __future__ import annotations
import json
from pathlib import Path
import re
from src.autoslice.profile.channel_profile import CanonicalSurfaceRule, load_channel_profile


REPO_ROOT = Path(__file__).resolve().parents[3]


CHANNEL_PROFILE = load_channel_profile(REPO_ROOT)


def spelling_equivalence_rules() -> tuple[CanonicalSurfaceRule, ...]:
    """Explicit spelling equivalences, separate from ASR confusables.

    The prose marker declares equality, unlike the nearby list of uncertain
    sound-alikes. Only its slash-delimited literal spellings are consumed.
    """
    if CHANNEL_PROFILE.spelling_table_path is not None:
        rows = json.loads(CHANNEL_PROFILE.spelling_table_path.read_text(encoding="utf-8"))
        return tuple(CanonicalSurfaceRule(surface=surface, canonical=row["canonical"],
                                          authority="lidousha-glossary-spelling-equivalence.v1")
                     for row in rows for surface in row.get("legacy_equivalences", ()))
    try:
        text = CHANNEL_PROFILE.asset_file("glossary").read_text(encoding="utf-8")
    except (OSError, UnicodeError, KeyError, ValueError):
        return ()
    rules = []
    for aliases, canonical in re.findall(
        r"(?:^|[。；])\s*([^。\n；]+/[^。\n；]+?)等写法统一为\s*([A-Za-z0-9]+)", text,
    ):
        for surface in aliases.split("/"):
            surface = surface.strip(" *`")
            if 2 <= len(surface) <= 32 and surface != canonical:
                rules.append(CanonicalSurfaceRule(
                    surface=surface, canonical=canonical,
                    authority=f"{CHANNEL_PROFILE.profile_id}-glossary-spelling-equivalence.v1",
                ))
    return tuple(rules)
