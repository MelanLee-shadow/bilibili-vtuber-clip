"""Per-session / per-clip validated dynamic hot words for MAI-2.5 window re-listening."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from src.autoslice.profile.channel_profile import load_channel_profile
from src.autoslice.text.acoustic_pinyin import phrase_words

from . import knowledge_observe, name_match, references, step3_text_classes, text_overlap
from .lane_rules import rules
from .runner import Ctx

_HOTWORDS_ASSET_KEY = "mai_hotwords"
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_GLUED_RE = re.compile(r"[\u4e00-\u9fff]{2,}[A-Za-z]{2,}|[A-Za-z]{2,}[\u4e00-\u9fff]{2,}")
_STICKER_RE = re.compile(r"\[[\u4e00-\u9fffA-Za-z0-9]{1,12}_[\u4e00-\u9fffA-Za-z0-9]{1,12}\]")


def _channel_hotword_sets(repo_root: Path) -> tuple[set[str], frozenset[str]]:
    profile = load_channel_profile(repo_root)
    if _HOTWORDS_ASSET_KEY not in profile.asset_files:
        return set(), frozenset()
    doc = json.loads(profile.asset_file(_HOTWORDS_ASSET_KEY).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        return set(), frozenset()
    phrases = {str(p).strip() for p in (doc.get("phrases") or ()) if str(p).strip()}
    never = doc.get("never")
    never_set = frozenset(str(k) for k in never) if isinstance(never, dict) else frozenset()
    return phrases, never_set


def _valid_phrase(word: str, never: frozenset[str]) -> bool:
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


def dynamic_mai_hotwords(ctx: Ctx, *, include_settled_subtitles: bool = False) -> list[str]:
    """Collect validated per-session / per-clip hot words for MAI-2.5 window re-listening from:
    1) session participants & screen/room work_context names,
    2) structured clip references (`context/references.json`),
    3) multi-session learned observations & mishearing targets (`knowledge_observe`),
    4) established channel/work proper nouns & 《...》 titles mentioned in this clip's danmaku/SCs,
    5) (when `include_settled_subtitles=True`, e.g. wide_held) established proper nouns & 《...》 titles in high-confidence Step 3 rows."""
    repo_root = Path(__file__).resolve().parents[3]
    base, never = _channel_hotword_sets(repo_root)
    if not base:
        return []
    phrases_dict = phrase_words()

    def clean_parts(term: str) -> list[str]:
        t = str(term or "").strip()
        if not t:
            return []
        cands = [t] if _valid_phrase(t, never) else re.findall(r"[\u4e00-\u9fff]{2,10}|[A-Za-z]{4,16}", t)
        return [c for c in cands if c not in base and _valid_phrase(c, never)
                and c not in phrases_dict and not (len(c) <= 3 and name_match._is_common_word_span(c))]

    ordered: list[str] = []
    seen: set[str] = {b.casefold() for b in base}

    def add(term: str) -> None:
        for part in clean_parts(term):
            low = part.casefold()
            if low not in seen:
                seen.add(low)
                ordered.append(part)

    for group in ctx.session.get("participants") or ():
        for p in (group if isinstance(group, (list, tuple)) else [group]):
            add(str(p))
    wc_path = ctx.clip_dir / "context/work.json"
    if wc_path.is_file():
        try:
            wc = json.loads(wc_path.read_text(encoding="utf-8"))
            if isinstance(wc, dict):
                add(str(wc.get("work") or ""))
                for nm in wc.get("names") or ():
                    add(str(nm))
        except ValueError:
            pass

    for ref in references.load(ctx).values():
        for k in ("canonical", "name", "term"):
            if ref.get("status") != "UNFOUND" or k != "term":
                add(str(ref.get(k) or ""))

    task_dir = ctx.clip_dir.parent.parent
    for pair in knowledge_observe.observed_mishearing_pairs(task_dir):
        add(str(pair.get("standard") or ""))
    try:
        ko_cfg = cast(Mapping[str, Any], rules("knowledge_observe"))
        least = int(ko_cfg["observed_min_sessions"])
        for row in knowledge_observe.load(task_dir):
            if not row.get("kept_as_said") and len({str(w.get("session") or "") for w in row.get("witnesses") or () if isinstance(w, dict)}) >= least:
                if row.get("type") in ("entity", "alias"):
                    add(str(row.get("name") or ""))
    except (OSError, ValueError, KeyError, TypeError):
        pass

    known_pool: list[str] = []
    for name, aliases in name_match.entries(ctx.session.get("participants") or []):
        known_pool.extend([name, *aliases])
    for srow in step3_text_classes.spelling_rows():
        known_pool.append(str(srow.get("canonical") or ""))

    blobs: list[str] = []
    dm_path = ctx.clip_dir / "danmaku/lines.json"
    if dm_path.is_file():
        try:
            dm_rows = json.loads(dm_path.read_text(encoding="utf-8"))
            blobs.append("\n".join(_STICKER_RE.sub("", str(r.get("text") or "")) for r in dm_rows if isinstance(r, dict)))
        except ValueError:
            pass

    if include_settled_subtitles:
        doubts_path = ctx.clip_dir / "subs/doubts.json"
        if doubts_path.is_file():
            try:
                d_rows = json.loads(doubts_path.read_text(encoding="utf-8"))
                blobs.append("\n".join(str(r.get("final_text") or "") for r in d_rows
                                        if isinstance(r, dict) and r.get("confidence") == "高"))
            except ValueError:
                pass

    if blobs:
        full_blob = "\n".join(blobs)
        norm_blob = text_overlap.key(full_blob).casefold()
        for title in re.findall(r"《([^《》]{2,14})》", full_blob):
            add(title)
        for term in sorted(set(known_pool), key=lambda x: (-len(x), x)):
            tk = text_overlap.key(term).casefold()
            if len(tk) >= 2 and text_overlap.stands(tk, norm_blob):
                add(term)

    return ordered
