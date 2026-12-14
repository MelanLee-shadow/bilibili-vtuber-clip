"""Whether a frame step's record (cover/frames.json) may be reused on a rerun (step6_cover._pick_cover_frame), as far as the host's face is
concerned (h1212-cover-glyph-sticker item 3).

The media host's pick_frame now looks at far frames when the box reading of the chosen frame confirms no face of the host
(cover_host_frame_search.search_confirmed_face).  A record made before that, or one whose search did not finish (the vision service
unavailable), still names a frame without a confirmed face: reusing it would stop the first pass again where the finish-4 replays
stopped (1587650 at 110.85 s, 1501240 at 11.90 s)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def unsearched(doc: Mapping[str, Any]) -> bool:
    """The record's chosen frame has no confirmed face of the host (the box reading failed or gave an empty face list), it is not the
    signature move's frame (chosen without asking about her face), and no far search for a confirmed face finished on it; a frame
    that confirms she is absent or her face hidden, with no face read by the face question, keeps the emote exception and is reusable.
    A legacy record without a face list in its boxes is reusable as before."""
    boxes = doc.get("boxes")
    if boxes is not None and boxes.get("face") != []:
        return False
    if (doc.get("action") or {}).get("t") == doc.get("chosen"):
        return False
    search = doc.get("host_face_search") or {}
    if "far_looked" in search and search.get("status") != "SEARCH_INCOMPLETE":
        return False
    return not (search.get("status") in ("HOST_ABSENT", "FACE_HIDDEN") and not (doc.get("base") or {}).get("face"))
