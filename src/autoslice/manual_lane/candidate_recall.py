"""Read-only Step 3 recall and corroborated MAI hotword selection for runtime candidate graph nodes.

The news/event crawler maintains unverified `status == "candidate"` nodes under
`{layout().news_graph_root}/knowledge/nodes.jsonl`.  Step 3 uses high-signal candidate spellings
strictly as read-only phonetic hints (`source="candidate", weak=True`, never blind replacement and
never masking `unknown_latin`), and admits a candidate spelling into `dynamic_mai_hotwords` only
when corroborated by the clip's own chat (`danmaku/lines.json`) or session work/room title.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from src.autoslice.knowledge.knowledge_graph import NODES_FILE
from src.autoslice.text.acoustic_pinyin import phrase_words, text_pinyin_tokens

from . import collab_guests, name_match, syllable_confusion, text_overlap
from .adapters import LocalRemote
from .lane_rules import rules
from .layout import PRODUCTION_HOST_ROOT, layout

if TYPE_CHECKING:
    from .runner import Ctx

CANDIDATE_KINDS = frozenset({"person", "group", "project", "work", "character", "term", "game"})
CACHE_REL = "context/runtime_candidates.json"
_HAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def _latin_common_words() -> frozenset[str]:
    try:
        cfg = rules("detection")
    except Exception:  # noqa: BLE001
        return frozenset()
    return frozenset(str(w).casefold() for w in (cfg.get("latin_common_words") or ()))


_FUNCTION_EDGE_PREFIX = frozenset("不没很太真在有去来要会能可别都也还就才只把被给让和跟与")
_FUNCTION_EDGE_SUFFIX = frozenset("的地得了着过吗呢吧啊呀哦嗯们")


def _is_common_han_candidate(han: str, phrases: frozenset[str] | set[str]) -> bool:
    if han in phrases or name_match._is_common_word_span(han):
        return True
    if len(han) == 3:
        if han[0] in _FUNCTION_EDGE_PREFIX and han[1:] in phrases:
            return True
        if han[-1] in _FUNCTION_EDGE_SUFFIX and han[:-1] in phrases:
            return True
    return False


def valid_candidate_surface(surface: str, *, latin_common: frozenset[str] | None = None) -> bool:
    """True for 3+ contiguous-Han surfaces or 4+ letter ASCII Latin surfaces that are not common words."""
    s = surface.strip()
    if not s or len(s) > 40 or any(ch in s for ch in "\r\n\t"):
        return False
    phrases = phrase_words()
    if s in phrases or s.casefold() in phrases:
        return False
    han = name_match._single_han(s)
    if len(han) >= 3:
        return not _is_common_han_candidate(han, phrases)
    if _HAN_RE.search(s) or not s.isascii():
        return False
    letters = sum(ch.isalpha() for ch in s)
    if letters < 4:
        return False
    common = _latin_common_words() if latin_common is None else latin_common
    low = s.casefold()
    if low in common:
        return False
    words = [w.casefold() for w in _LATIN_WORD_RE.findall(s)]
    return bool(words) and not all(w in common for w in words)


def parse_candidate_nodes_text(raw_text: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Extract `(canonical, aliases)` entries from a `knowledge/nodes.jsonl` payload."""
    common = _latin_common_words()
    out: list[tuple[str, tuple[str, ...]]] = []
    for line in raw_text.splitlines():
        if not line.strip():
            continue
        try:
            node = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(node, dict):
            continue
        if node.get("status") != "candidate" or node.get("kind") not in CANDIDATE_KINDS:
            continue
        subtitle = node.get("subtitle")
        if isinstance(subtitle, dict) and subtitle.get("detection_name") is False:
            continue
        names = node.get("names")
        if not isinstance(names, dict) or not isinstance(names.get("display"), str):
            continue
        display = names["display"].strip()
        if not display:
            continue
        aliases = node.get("aliases") or []
        if not isinstance(aliases, list):
            continue
        raw_surfaces = [
            display,
            *(v.strip() for v in names.values() if isinstance(v, str) and v.strip()),
            *(a.strip() for a in aliases if isinstance(a, str) and a.strip()),
        ]
        kept = [
            s
            for s in dict.fromkeys(raw_surfaces)
            if valid_candidate_surface(s, latin_common=common)
        ]
        if not kept:
            continue
        canon = kept[0]
        extra = tuple(s for s in kept[1:] if s != canon)
        out.append((canon, extra))
    return tuple(out)


@lru_cache(maxsize=8)
def _read_disk_cached(path_str: str, _mtime_ns: int, _size: int) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return parse_candidate_nodes_text(Path(path_str).read_text(encoding="utf-8"))


def _read_disk_candidates(path: Path) -> tuple[tuple[str, tuple[str, ...]], ...] | None:
    try:
        if not path.is_file():
            return None
        st = path.stat()
        return _read_disk_cached(str(path), st.st_mtime_ns, st.st_size)
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _read_clip_cache(cache_path: Path) -> tuple[tuple[str, tuple[str, ...]], ...] | None:
    if not cache_path.is_file():
        return None
    try:
        doc = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, list):
        return None
    out: list[tuple[str, tuple[str, ...]]] = []
    for item in doc:
        if (
            isinstance(item, list)
            and len(item) == 2
            and isinstance(item[0], str)
            and isinstance(item[1], list)
            and all(isinstance(a, str) for a in item[1])
        ):
            out.append((item[0], tuple(item[1])))
        else:
            return None
    return tuple(out)


def _write_clip_cache(cache_path: Path, entries: Sequence[tuple[str, Sequence[str]]]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [[canon, list(aliases)] for canon, aliases in entries]
        tmp = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cache_path)
    except OSError:
        pass


def runtime_candidate_entries(ctx: Ctx | None = None) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Load high-signal runtime `candidate` entries safely; never raises or fails a step."""
    clip_dir = getattr(ctx, "clip_dir", None) if ctx is not None else None
    cache_path = (Path(clip_dir) / CACHE_REL) if isinstance(clip_dir, (str, Path)) else None
    if cache_path is not None:
        cached = _read_clip_cache(cache_path)
        if cached is not None:
            return cached

    try:
        news_root = layout().news_graph_root
    except Exception:  # noqa: BLE001
        return ()

    local_nodes = Path(news_root) / NODES_FILE
    remote = getattr(getattr(ctx, "adapters", None), "remote", None) if ctx is not None else None

    if ctx is None or isinstance(remote, LocalRemote):
        loaded = _read_disk_candidates(local_nodes)
        if loaded is None:
            return ()
        if cache_path is not None:
            _write_clip_cache(cache_path, loaded)
        return loaded

    raw_text: str | None = None
    if remote is not None:
        try:
            with tempfile.TemporaryDirectory(prefix="cand-recall-") as tmp:
                dst = Path(tmp) / "nodes.jsonl"
                remote.get(f"{news_root}/{NODES_FILE}", dst)
                raw_text = dst.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001 - missing on FakeRemote or unreachable host
            raw_text = None

    if raw_text is None:
        # Allow non-production local override paths (e.g. MANUAL_LANE_AUTOSLICE_BASE in tests)
        norm_root = os.path.normpath(str(news_root))
        allow_local = bool(os.environ.get("MANUAL_LANE_AUTOSLICE_BASE")) or not norm_root.startswith(
            PRODUCTION_HOST_ROOT + "/"
        )
        if allow_local:
            loaded = _read_disk_candidates(local_nodes)
            if loaded is not None:
                if cache_path is not None:
                    _write_clip_cache(cache_path, loaded)
                return loaded
        return ()

    entries = parse_candidate_nodes_text(raw_text)
    if cache_path is not None:
        _write_clip_cache(cache_path, entries)
    return entries


def _work_and_title_texts(ctx: Ctx) -> list[str]:
    out: list[str] = []
    clip_dir = getattr(ctx, "clip_dir", None)
    if isinstance(clip_dir, Path):
        title = collab_guests.room_title(clip_dir).strip()
        if title:
            out.append(title)
        for rel in ("context/work.json", "work/context.json"):
            path = clip_dir / rel
            if path.is_file():
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    doc = None
                if isinstance(doc, dict):
                    for key in ("work", "banner", "title"):
                        val = str(doc.get(key) or "").strip()
                        if val:
                            out.append(val)
                    for nm in doc.get("names") or ():
                        if isinstance(nm, str) and nm.strip():
                            out.append(nm.strip())
    session = getattr(ctx, "session", None)
    if isinstance(session, dict):
        for key in ("room_title", "title"):
            val = str(session.get(key) or "").strip()
            if val:
                out.append(val)
        wc = session.get("work_context")
        if isinstance(wc, str) and wc.strip():
            out.append(wc.strip())
        elif isinstance(wc, dict):
            for key in ("work", "banner", "title"):
                val = str(wc.get(key) or "").strip()
                if val:
                    out.append(val)
            for nm in wc.get("names") or ():
                if isinstance(nm, str) and nm.strip():
                    out.append(nm.strip())
    return out


def _stands_in_text(term: str, raw_blob: str, norm_blob: str) -> bool:
    if not raw_blob:
        return False
    if term.isascii():
        return (
            re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", raw_blob, re.IGNORECASE)
            is not None
        )
    tk = text_overlap.key(term).casefold()
    return len(tk) >= 2 and text_overlap.stands(tk, norm_blob)


def corroborated_candidate_hotwords(ctx: Ctx, dm_texts: Sequence[str]) -> list[str]:
    """Candidate spellings corroborated by this clip's own danmaku (exact or close 3+ syllable match)
    or by session `work_context` / room title."""
    entries = step3_graph_entries(ctx)
    if not entries:
        return []

    dm_raw = "\n".join(t for t in dm_texts if t)
    dm_norm = text_overlap.key(dm_raw).casefold() if dm_raw else ""
    work_raw = "\n".join(_work_and_title_texts(ctx))
    work_norm = text_overlap.key(work_raw).casefold() if work_raw else ""
    if not dm_raw and not work_raw:
        return []

    dm_runs: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    if dm_raw:
        for run in dict.fromkeys(_HAN_RE.findall(dm_raw)):
            if len(run) < 2:
                continue
            tokens = text_pinyin_tokens(run) or []
            if len(tokens) == len(run):
                dm_runs.append((run, tuple(name_match._blur(t) for t in tokens), tuple(tokens)))
    confusion = syllable_confusion.model() if dm_runs else None

    def close_in_danmaku(term: str) -> bool:
        if _stands_in_text(term, dm_raw, dm_norm):
            return True
        if not dm_runs:
            return False
        if term.isascii() and term.isalpha() and len(term) >= 4:
            return name_match._spelled_out(dm_raw, term)
        han = name_match._single_han(term)
        if len(han) < 3:
            return False
        want_raw = name_match.raw_pinyin(han)
        if want_raw is None or len(want_raw) != len(han):
            return False
        want_blur = tuple(name_match._blur(s) for s in want_raw)
        drop_keys = name_match._drop_fuse_keys(han)
        w = len(han)
        for run, got_blur, got_raw in dm_runs:
            if len(run) >= w:
                for i in range(len(run) - w + 1):
                    span = run[i : i + w]
                    if name_match._is_common_word_span(span):
                        continue
                    win_blur = got_blur[i : i + w]
                    if win_blur == want_blur:
                        return True
                    diffs = [k for k in range(w) if win_blur[k] != want_blur[k]]
                    if (
                        len(diffs) == 1
                        and confusion is not None
                        and confusion.close(want_raw[diffs[0]], got_raw[i + diffs[0]])
                    ):
                        return True
            if drop_keys and len(run) >= w - 1:
                sw = w - 1
                for i in range(len(run) - sw + 1):
                    span = run[i : i + sw]
                    if got_blur[i : i + sw] in drop_keys and not name_match._is_common_word_span(span):
                        return True
        return False

    out: list[str] = []
    seen: set[str] = set()
    for canon, aliases in entries:
        for surface in (canon, *aliases):
            key = surface.casefold()
            if key in seen:
                continue
            if _stands_in_text(surface, work_raw, work_norm) or close_in_danmaku(surface):
                seen.add(key)
                out.append(surface)
    return out


@lru_cache(maxsize=4)
def _read_accepted_graph_cached(path_str: str, _mtime_ns: int, _size: int) -> tuple[tuple[str, tuple[str, ...]], ...]:
    common = _latin_common_words()
    out: list[tuple[str, tuple[str, ...]]] = []
    for line in Path(path_str).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            node = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(node, dict) or node.get("status") != "accepted" or node.get("kind") not in CANDIDATE_KINDS:
            continue
        subtitle = node.get("subtitle")
        if isinstance(subtitle, dict) and subtitle.get("detection_name") is False:
            continue
        names = node.get("names")
        if not isinstance(names, dict) or not isinstance(names.get("display"), str):
            continue
        raw_surfaces = [
            names["display"].strip(),
            *(v.strip() for v in names.values() if isinstance(v, str) and v.strip()),
            *(a.strip() for a in (node.get("aliases") or ()) if isinstance(a, str) and a.strip()),
        ]
        kept = [s for s in dict.fromkeys(raw_surfaces) if valid_candidate_surface(s, latin_common=common)]
        if kept:
            out.append((kept[0], tuple(s for s in kept[1:] if s != kept[0])))
    return tuple(out)


def accepted_graph_entries() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """High-signal accepted nodes from the active channel's repository knowledge graph."""
    from . import channel
    try:
        nodes_path = channel.profile().asset_root / NODES_FILE
        if not nodes_path.is_file():
            return ()
        st = nodes_path.stat()
        return _read_accepted_graph_cached(str(nodes_path), st.st_mtime_ns, st.st_size)
    except Exception:  # noqa: BLE001
        return ()


def step3_graph_entries(ctx: Ctx | None = None) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Combined repository accepted graph entries (not already in proper_nouns.json) + runtime candidate entries."""
    return (*accepted_graph_entries(), *runtime_candidate_entries(ctx))
