"""Formal spellings of the names a clip's subtitles mention, for the title (step 6).

The proper-noun table (the channel's proper_nouns.json, channel.name_table) gives each name a `canonical` spelling and the
`variants` it is also written as.  For one clip, the entries whose canonical or any variant occurs in the final
subtitles (a one-character canonical is ignored), plus the session's participants, are the names the title prompt
gives as "write it this way, not that way".  Two things are then checked on a candidate title:

- a spelling that differs from a formal name only in letter case is corrected to the formal one (`fix_case`);
- a non-formal variant (two characters or longer) in the body is a self-check failure (`non_formal`).

`prefix_repeat` only records that a partner already named in the prefix is named again in the body.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, TypedDict

from src.autoslice.knowledge.knowledge_graph import Graph

from . import channel, graph_context, name_match

NO_NAMES = "按字幕里的写法"


class NameFix(TypedDict):
    written: str
    formal: str


class NonFormal(TypedDict):
    written: str
    formal: str


@dataclass(frozen=True)
class NameEntry:
    canonical: str
    others: tuple[str, ...]      # the other spellings of the name: "do not write it as"


def _load_table_from_path(path: Any) -> tuple[NameEntry, ...]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return tuple(NameEntry(str(r["canonical"]), tuple(str(v) for v in r.get("variants") or [] if v != r["canonical"]))
                 for r in rows)


def _table_uncached() -> tuple[NameEntry, ...]:
    return _load_table_from_path(name_match.PROPER_NOUNS)


@lru_cache(maxsize=8)
def _table_cached(path_str: str, _mtime_ns: int, _size: int) -> tuple[NameEntry, ...]:
    return _load_table_from_path(Path(path_str))


class _TitleTableLookup:
    __name__ = "_table"
    __qualname__ = "_table"
    __wrapped__ = staticmethod(_table_uncached)

    def __call__(self) -> tuple[NameEntry, ...]:
        path = name_match.PROPER_NOUNS
        if not isinstance(path, Path):
            return _load_table_from_path(path)
        return _table_cached(*channel.file_cache_key(path))

    def cache_clear(self) -> None:
        _table_cached.cache_clear()

    def cache_info(self) -> Any:
        return _table_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return channel.lru_cache_parameters(_table_cached)


_table = _TitleTableLookup()


def _ascii_edges(name: str) -> tuple[str, str]:
    """Look-arounds that keep an ASCII-edged name from matching inside a longer Latin word."""
    word = "A-Za-z0-9"
    return (f"(?<![{word}])" if re.match(f"[{word}]", name[0]) else "",
            f"(?![{word}])" if re.match(f"[{word}]", name[-1]) else "")


@dataclass(frozen=True)
class CanonicalNames:
    entries: tuple[NameEntry, ...]

    def prompt_text(self) -> str:
        if not self.entries:
            return NO_NAMES
        return "；".join(e.canonical + (f"（不要写成：{'、'.join(e.others)}）" if e.others else "")
                         for e in self.entries)

    def fix_case(self, text: str) -> tuple[str, list[NameFix]]:
        """Every spelling in `text` equal to a formal name ignoring case, but written differently, becomes the formal one."""
        fixes: list[NameFix] = []
        for entry in self.entries:
            before, after = _ascii_edges(entry.canonical)
            pattern = re.compile(before + re.escape(entry.canonical) + after, re.IGNORECASE)

            def replace(match: re.Match[str], formal: str = entry.canonical) -> str:
                if match.group(0) != formal:
                    fixes.append({"written": match.group(0), "formal": formal})
                return formal
            text = pattern.sub(replace, text)
        return text, fixes

    def non_formal(self, body: str) -> list[NonFormal]:
        """The non-formal spellings (two characters or longer) of a selected name found in `body`.  A spelling that
        is only a part of the formal one counts where it stands outside the formal spelling."""
        hits: list[NonFormal] = []
        for entry in self.entries:
            outside = body.replace(entry.canonical, "")
            for other in entry.others:
                if len(other) < 2:
                    continue
                if other in (outside if other in entry.canonical else body):
                    hits.append({"written": other, "formal": entry.canonical})
        return hits


_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")


def _subtitle_code(entry: NameEntry) -> bool:
    """The table is the subtitles' spelling authority.  Where its canonical is a Latin/digit code and a variant is a
    Chinese name (xxsk for 星汐, 142 for 伊索尔), the code is how the subtitles write what she says, not how a title
    names the person: such an entry gives the title no formal spelling."""
    return not _CJK_RUN.search(entry.canonical) and entry.canonical.isascii() and any(_CJK_RUN.search(v) for v in entry.others)


def canonical_names(subtitle_text: str, participants: Iterable[str]) -> CanonicalNames:
    """The formal names for one clip: the table's entries mentioned in `subtitle_text`, then the participants' names."""
    table = _table()
    chosen: list[NameEntry] = []
    for entry in table:
        if len(entry.canonical) == 1 or _subtitle_code(entry):
            continue
        if entry.canonical in subtitle_text or any(v in subtitle_text for v in entry.others):
            chosen.append(entry)
    seen = {e.canonical for e in chosen}
    by_canonical = {e.canonical: e for e in table}
    for name in participants:
        if name in seen:
            continue
        chosen.append(by_canonical.get(name) or NameEntry(name, ()))
        seen.add(name)
    return CanonicalNames(tuple(chosen))


_ORIG_LOAD_REPO = graph_context.load_repo
_ORIG_LOAD_GRAPH = graph_context.load_graph
_ORIG_LOAD_LAYERS = graph_context.load_layers
_graph_generation = 0
_GraphStamps = tuple[str, str, tuple[tuple[str, int, int], ...]]


def _graph_file_stamps() -> _GraphStamps | None:
    """Identity key for the active repository graph, so profile switches, file edits, or test monkeypatches never leak stale graphs."""
    if (
        graph_context.load_repo is not _ORIG_LOAD_REPO
        or graph_context.load_graph is not _ORIG_LOAD_GRAPH
        or graph_context.load_layers is not _ORIG_LOAD_LAYERS
    ):
        return None
    try:
        repo_root = graph_context.load_channel_profile(graph_context.REPO_ROOT).asset_root
    except (OSError, ValueError, KeyError, AttributeError, RuntimeError):
        return None
    stamps: list[tuple[str, int, int]] = []
    for base in (graph_context.SHARED_ROOT, repo_root):
        for rel in (graph_context.NODES_FILE, graph_context.EDGES_FILE):
            p = base / rel
            try:
                st = p.stat()
                stamps.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                stamps.append((str(p), -1, -1))
    return (str(graph_context.SHARED_ROOT), str(repo_root), tuple(stamps))


def _channel_graph_uncached() -> Graph | None:
    """Only stable, repository names may identify people outside the clip's context."""
    return graph_context.load_repo().graph


@lru_cache(maxsize=8)
def _channel_graph_cached(
    _profile_key: tuple[str | None, str | None, str | None, str | None],
    _stamps: _GraphStamps,
) -> Graph | None:
    return _channel_graph_uncached()


class _ChannelGraphLookup:
    """Only stable, repository names may identify people outside the clip's context."""

    __name__ = "channel_graph"
    __qualname__ = "channel_graph"
    __wrapped__ = staticmethod(_channel_graph_uncached)

    def __call__(self) -> Graph | None:
        stamps = _graph_file_stamps()
        if stamps is None:
            return graph_context.load_repo().graph
        return _channel_graph_cached(channel.profile_cache_key(), stamps)

    def cache_clear(self) -> None:
        global _graph_generation
        _graph_generation += 1
        _channel_graph_cached.cache_clear()
        _spellings_cached.cache_clear()

    def cache_info(self) -> Any:
        return _channel_graph_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return channel.lru_cache_parameters(_channel_graph_cached)


channel_graph = _ChannelGraphLookup()
_ORIG_CHANNEL_GRAPH = channel_graph


def _spellings_uncached(name: str) -> tuple[str, ...]:
    graph = channel_graph()
    people = [n for n in graph.referents(name) if n.kind == "person"] if graph else []
    if graph is None or len(people) != 1:
        return (name,)
    return tuple(s for s in graph.names_of(people[0].id) if len(graph.referents(s)) == 1)


@lru_cache(maxsize=256)
def _spellings_cached(
    _profile_key: tuple[str | None, str | None, str | None, str | None],
    _stamps: _GraphStamps,
    _generation: int,
    name: str,
) -> tuple[str, ...]:
    return _spellings_uncached(name)


class _SpellingsLookup:
    """The accepted names of a single person. Ambiguous nicknames do not identify them."""

    __name__ = "spellings"
    __qualname__ = "spellings"
    __wrapped__ = staticmethod(_spellings_uncached)

    def __call__(self, name: str) -> tuple[str, ...]:
        stamps = _graph_file_stamps()
        if channel_graph is not _ORIG_CHANNEL_GRAPH or stamps is None:
            return _spellings_uncached(name)
        return _spellings_cached(channel.profile_cache_key(), stamps, _graph_generation, name)

    def cache_clear(self) -> None:
        _spellings_cached.cache_clear()

    def cache_info(self) -> Any:
        return _spellings_cached.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return channel.lru_cache_parameters(_spellings_cached)


spellings = _SpellingsLookup()


def named_in(name: str, text: str) -> bool:
    """A person mentioned in the body may go by a registered name. The prefix still needs the full name."""
    for spelling in spellings(name):
        before, after = _ascii_edges(spelling)
        if re.search(before + re.escape(spelling) + after, text, re.IGNORECASE):
            return True
    return False


def host_label(label: str, host: str) -> bool:
    return bool(label and host and label.strip().casefold().endswith(tuple(s.casefold() for s in spellings(host))))


def prefix_repeat(partners: Sequence[str], body: str) -> bool:
    """A partner named in the prefix whose full formal name is written again in the body."""
    return any(p and p in body for p in partners)
