"""The channel's hot words for MAI-Transcribe (`definition.phraseList.phrases`) and the identity of the list.

A channel with a `mai_hotwords` asset sends exactly that list with every MAI request; a stored MAI result is reusable
only for the list it was heard with (`hotwords_sha256`).  The rules for what may be on the list are in
docs/pipeline/40-subtitle-text.md and enforced by tests/test_mai_hotwords.py.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Sequence

from src.autoslice.profile.channel_profile import load_channel_profile

HOTWORDS_ASSET_KEY = "mai_hotwords"  # the profile's asset key; a channel without it has no list


class MaiHotwordsError(ValueError):
    """The channel names a hot-word file that cannot be used; never replaced by "no hot words"."""


def hotwords_sha256(phrases: Sequence[str]) -> str | None:
    """The one identity of a hot-word list: sha256 of its phrases, in order, as canonical JSON.  None means no list:
    the request then has no `phraseList` and is byte-identical to one made before lists existed."""
    if not phrases:
        return None
    canonical = json.dumps(list(phrases), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def hotword_kwargs(provider: str, channel_hotwords: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """The one rule for which provider takes the channel's list: a MAI call always gets `hotwords` (an empty list is the
    explicit "no list"), any other provider never does.  The request and the stored identity both come from this."""
    return {"hotwords": tuple(channel_hotwords)} if provider == "mai" else {}


def hotwords_identity(provider: str, channel_hotwords: Sequence[str]) -> str | None:
    """The identity (hotwords_sha256) of the list a call to `provider` carries."""
    return hotwords_sha256(hotword_kwargs(provider, channel_hotwords).get("hotwords", ()))


def read_hotwords_file(path: Path) -> tuple[str, ...]:
    """The phrases of one hot-word file.  The file is {"phrases": [...], "never": {phrase: reason}, "measured_phrases_sha256"};
    anything else, or an unreadable file, is an error."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MaiHotwordsError(f"MAI hot-word file {path} cannot be read: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {"phrases", "never", "measured_phrases_sha256"}:
        raise MaiHotwordsError(f"MAI hot-word file {path} must hold exactly phrases, never, measured_phrases_sha256")
    phrases = document["phrases"]
    if not isinstance(phrases, list) or not phrases or any(not isinstance(p, str) or not p.strip() for p in phrases):
        raise MaiHotwordsError(f"MAI hot-word file {path}: phrases must be a non-empty list of non-empty strings")
    return tuple(phrases)


def channel_hotwords(repo_root: Path) -> tuple[str, ...]:
    """The hot words of the channel this process works for (the profile in `repo_root`); () when the profile registers none."""
    profile = load_channel_profile(repo_root)
    if HOTWORDS_ASSET_KEY not in profile.asset_files:
        return ()
    return read_hotwords_file(profile.asset_file(HOTWORDS_ASSET_KEY))


MAX_HOTWORDS = 80
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_GLUED_RE = re.compile(r"[\u4e00-\u9fff]{2,}[A-Za-z]{2,}|[A-Za-z]{2,}[\u4e00-\u9fff]{2,}")


def read_never_file(path: Path) -> frozenset[str]:
    document = json.loads(path.read_text(encoding="utf-8"))
    never = document.get("never") if isinstance(document, dict) else None
    return frozenset(str(k) for k in never) if isinstance(never, dict) else frozenset()


def channel_never(repo_root: Path) -> frozenset[str]:
    """ phrases explicitly barred from MAI hot-word lists for the active channel."""
    profile = load_channel_profile(repo_root)
    if HOTWORDS_ASSET_KEY not in profile.asset_files:
        return frozenset()
    return read_never_file(profile.asset_file(HOTWORDS_ASSET_KEY))


def valid_context_phrase(word: str, never: frozenset[str] | set[str] = frozenset()) -> bool:
    """Same admission rules as tests/test_mai_hotwords.py: no underscores/digits, no glued CJK>=2+Latin>=2,
    pure Latin >=4 letters, pure CJK >=2 chars, length <=16, and not in `never`."""
    w = word.strip()
    if not w or len(w) > 16 or w in never:
        return False
    if "_" in w or re.search(r"\d", w) or _GLUED_RE.search(w):
        return False
    has_han = bool(_HAN_RE.search(w))
    has_lat = bool(_LATIN_RE.search(w))
    if not has_han and len(re.sub(r"[^A-Za-z]", "", w)) < 4:
        return False
    if has_han and not has_lat and len(re.findall(r"[\u4e00-\u9fff]", w)) < 2:
        return False
    return True


def merge_context_hotwords(base: Sequence[str], extra: Sequence[str], *,
                           never: frozenset[str] | set[str] = frozenset()) -> tuple[str, ...]:
    """Append validated session/danmaku/clip context hot words after `base`, deduplicated and capped at MAX_HOTWORDS."""
    if not extra:
        return tuple(base)
    seen = {p.casefold() for p in base}
    never_low = {n.casefold() for n in never}
    out = list(base)
    for raw in extra:
        if len(out) >= MAX_HOTWORDS:
            break
        w = str(raw or "").strip()
        if not w or w.casefold() in seen or w.casefold() in never_low:
            continue
        if valid_context_phrase(w, never):
            seen.add(w.casefold())
            out.append(w)
    return tuple(out)
