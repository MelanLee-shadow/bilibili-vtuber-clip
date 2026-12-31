"""Per-session / per-clip validated dynamic hot words for MAI-2.5 window re-listening."""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.autoslice.profile.channel_profile import load_channel_profile
from src.autoslice.text.acoustic_pinyin import phrase_words

from . import candidate_recall, circle_context, knowledge_observe, name_evidence, name_match, noun_common, references, step3_text_classes, text_overlap
from .runner import Ctx

_HOTWORDS_ASSET_KEY = "mai_hotwords"
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_GLUED_RE = re.compile(r"[\u4e00-\u9fff]{2,}[A-Za-z]{2,}|[A-Za-z]{2,}[\u4e00-\u9fff]{2,}")


def channel_hotwords(repo_root: Path) -> tuple[str, ...]:
    """Channel MAI hot-word phrases for the active profile in `repo_root`; `()` when unconfigured."""
    profile = load_channel_profile(repo_root)
    if _HOTWORDS_ASSET_KEY not in profile.asset_files:
        return ()
    path = profile.asset_file(_HOTWORDS_ASSET_KEY)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"MAI hot-word file {path} cannot be read: {exc}") from exc
    if not isinstance(doc, dict) or set(doc) != {"phrases", "never", "measured_phrases_sha256"}:
        raise ValueError(f"MAI hot-word file {path} must hold exactly phrases, never, measured_phrases_sha256")
    phrases = doc["phrases"]
    if not isinstance(phrases, list) or not phrases or any(not isinstance(p, str) or not p.strip() for p in phrases):
        raise ValueError(f"MAI hot-word file {path}: phrases must be a non-empty list of non-empty strings")
    return tuple(phrases)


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
    2) the looked-up wording of the clip's FOUND references (`context/references.json`; the draft's spelling of a reference,
       `term`, is never a hot word, found or not: a hot word pulls the recogniser toward exactly that spelling),
    3) learned mishearing targets and the observed names a tier lets in (`knowledge_observe`, `name_evidence.tier`: a name with
       enough human-typed evidence is a hot word unless the recogniser already writes it right; one with some is a hot word only
       where this clip's own chat has it; one with none is not),
    4) established channel/work proper nouns & 《...》 titles mentioned in this clip's danmaku/SCs,
    5) (when `include_settled_subtitles=True`, e.g. wide_held) established proper nouns & 《...》 titles in high-confidence Step 3 rows."""
    from . import channel_facts

    repo_root = Path(__file__).resolve().parents[3]
    base, never = _channel_hotword_sets(repo_root)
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

    for sr in channel_facts.self_references():
        add(str(sr))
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
        if ref.get("status") == circle_context.FOUND:       # `term` is the draft's own (maybe misheard) spelling: never sent
            add(str(ref.get("wording") or "").strip().strip("《》"))   # 《年轮》: the title marks are not spoken
    from . import spelling_evidence
    for att in spelling_evidence.saved_lookup_entries(ctx.clip_dir):
        add(att["spelling"])

    task_dir = ctx.clip_dir.parent.parent
    for pair in knowledge_observe.observed_mishearing_pairs(task_dir):
        add(str(pair.get("standard") or ""))
    dm_rows = knowledge_observe.chat_rows(ctx)
    dm_texts = [name_evidence.strip_emotes(str(r["text"])) for r in dm_rows]
    here = "\n".join(text_overlap.key(t).casefold() for t in dm_texts)
    for row in knowledge_observe.load(task_dir):
        if row.get("type") not in ("entity", "alias") or row.get("kept_as_said"):
            continue
        name = str(row.get("name") or "")
        level = name_evidence.tier(knowledge_observe.typed(row), heard_right=noun_common.is_common(name))
        if level == name_evidence.HOTWORD or (level == name_evidence.LEAD and text_overlap.key(name).casefold() in here):
            add(name)
    for cand in candidate_recall.corroborated_candidate_hotwords(ctx, dm_texts):
        add(cand)

    known_pool: list[str] = []
    for name, aliases in name_match.entries(ctx.session.get("participants") or []):
        known_pool.extend([name, *aliases])
    for srow in step3_text_classes.spelling_rows():
        known_pool.append(str(srow.get("canonical") or ""))

    blobs: list[str] = []
    if dm_texts:
        blobs.append("\n".join(dm_texts))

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
