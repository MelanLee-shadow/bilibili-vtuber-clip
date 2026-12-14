"""What lets a name into the knowledge graph, and how far a name may be used (维护者/11).

Evidence is text a person typed, and nothing else.  The finished subtitles are written by a model: they say which word
is worth looking up (an observation), never that it is right.  Typed evidence (`Typed`), by kind:

- `owner`: the owner said so.                                    enough alone
- `title`: a stream title the streamer typed.                    enough alone
- `wiki`: an encyclopedia or Bangumi page.                       enough alone
- `chat`: viewers' chat or super chats, channel emote codes taken out first (`strip_emotes`): at least
  `typed_min_sessions` live sessions and `typed_min_viewers` different viewers.
- `external`: another uploader's video title or comment: at least `typed_min_uploaders` different uploaders, our own
  uploads left out (`own`).                                      enough together

What the evidence allows is the tier (`tier`), enforced where names enter a recogniser's hot-word list or a prompt:
HOTWORD (settled, and rare or heard wrong before: may be a hot word, may change a word) / KNOWN (settled, the recogniser
already writes it right: stays in the graph for titles, tags and who-is-who, not in hot words or listening hints) /
LEAD (some typed evidence, not enough: shown only when this clip's own chat, title or recogniser result has it, never
changes a word) / RETAINED (no typed evidence: kept, not shown).  Generic: no channel words here.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from .lane_rules import rules

HOTWORD, KNOWN, LEAD, RETAINED = "hotword", "known", "lead", "retained"
KINDS = ("owner", "title", "wiki", "chat", "external")
_EMOTE = re.compile(r"\[[^\[\]]*\]")        # a channel emote code such as [某某_大笑]: not a viewer naming anyone


def strip_emotes(text: str) -> str:
    """The text without its emote codes (the one definition: the observer, the hot words and the evidence read chat this way)."""
    return _EMOTE.sub("", text)


@dataclass(frozen=True)
class Typed:
    kind: str                 # one of KINDS
    session: str = ""         # live session (recording date) for chat and title; the page or video for the others
    who: str = ""             # the typist: viewer id, uploader id; "" when the source does not say
    own: bool = False         # our own upload: never evidence


def typed_from(rows: Iterable[Mapping[str, Any]]) -> list[Typed]:
    """Typed evidence from stored rows ({kind, session, who, own}); a row of an unknown kind is no evidence."""
    return [Typed(str(r["kind"]), str(r.get("session") or ""), str(r.get("who") or ""), bool(r.get("own")))
            for r in rows if isinstance(r, Mapping) and r.get("kind") in KINDS]


def enough(items: Iterable[Typed]) -> bool:
    """Whether the typed evidence lets the name into the graph."""
    cfg = cast("Mapping[str, Mapping[str, int]]", rules("knowledge_observe"))["typed"]
    items = [t for t in items if not t.own]
    if any(t.kind in ("owner", "title", "wiki") for t in items):
        return True
    chat = [t for t in items if t.kind == "chat"]
    viewers = {t.who for t in chat if t.who}
    anonymous_ok = not viewers and len(chat) >= 2 * int(cfg["min_sessions"])     # no viewer ids: two lines per session stand for two viewers
    if len({t.session for t in chat}) >= int(cfg["min_sessions"]) and (len(viewers) >= int(cfg["min_viewers"]) or anonymous_ok):
        return True
    return len({t.who for t in items if t.kind == "external" and t.who}) >= int(cfg["min_uploaders"])


def some(items: Iterable[Typed]) -> bool:
    return any(not t.own for t in items)


def tier(items: Iterable[Typed], *, heard_right: bool = False) -> str:
    """HOTWORD / KNOWN / LEAD / RETAINED for a name with this typed evidence.  `heard_right`: the recogniser already writes
    the name right (an ordinary word or name it never gets wrong), so a hot word would only push it onto other words."""
    items = list(items)
    if enough(items):
        return KNOWN if heard_right else HOTWORD
    return LEAD if some(items) else RETAINED
