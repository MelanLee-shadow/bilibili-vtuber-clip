"""Shared syntactic frames (bilateral, prefix-only, suffix-only) and cross-lingual phonetic slot matching.

Channel-neutral mechanical evidence for step 3: isolates substituted referential noun slots across danmaku/SC replies
and adjacent parallel spoken clauses, and scores foreign/romaji/mixed proper-noun pronunciations under cross-lingual
voicing/aspiration neutralization and Mandarin phonotactic-gap degradation.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
import re

from . import name_match, syllable_confusion, text_overlap

_HAN_RUN = re.compile(r"[\u4e00-\u9fff]+")
_MIXED_SEG = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z]+")
_BRACKET_EMOTE = re.compile(r"\[[^\[\]]+\]")
_CLAUSE_SPLIT = re.compile(r"[，,。！？!?；;：:\r\n]+")
_TRAIL_MODAL = frozenset("啊呀呢吧啦嘛哦噢喔诶欸")
_NOISE_CHARS = frozenset("哈呵嘻嘿咳嗯呃啊呀哦噢喔诶欸额")
_LEAD_CONNECTIVES = ("不是", "其实", "而且", "但是", "所以", "就是", "然后", "那")
_REFERENTIAL_TERMS = frozenset({
    "我", "你", "你们", "他", "她", "它", "他们", "她们", "大家", "观众", "粉丝", "弹幕", "主播", "主包",
    "猪", "小猪", "小狗", "狗", "修狗", "猫", "小猫", "熊", "小熊", "熊猫", "笨蛋", "傻瓜", "坏蛋",
    "美女", "温柔美女", "老婆", "老公", "妈妈", "宝宝", "主人", "宠物", "电子宠物", "老东西", "坏女人", "小孩",
})


def spoken_syllables_of_surface(surface: str) -> tuple[str, ...] | None:
    """Extract spoken syllable sequence for a foreign, romaji, or Latin+CJK mixed proper-noun surface.
    Returns None for pure CJK surfaces or vowel-less initialisms."""
    parts = _MIXED_SEG.findall(surface)
    if not parts or not any(p.isascii() and p.isalpha() for p in parts):
        return None
    out: list[str] = []
    for part in parts:
        if part.isascii():
            foreign = syllable_confusion.split_foreign_word(part)
            if foreign is None:
                return None
            out.extend(foreign)
        else:
            py = name_match.raw_pinyin(part)
            if py is None:
                return None
            out.extend(py)
    return tuple(out) if 2 <= len(out) <= 6 else None


@lru_cache(maxsize=16)
def _templates_cached(
    spelling_key: tuple[tuple[str, tuple[str, ...]], ...],
    table_key: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    found: list[tuple[str, str, tuple[str, ...]]] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()

    def _collect(canon: str, surfaces: Iterable[str]) -> None:
        for surf in surfaces:
            syls = spoken_syllables_of_surface(surf)
            if syls and (canon, syls) not in seen:
                seen.add((canon, syls))
                found.append((canon, surf, syls))

    for canon, variants in spelling_key:
        _collect(canon, (canon, *variants))
    for name, aliases in table_key:
        _collect(name, (name, *aliases))
    return tuple(found)


def channel_foreign_templates() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """(canonical, spoken_surface, syllables) for channel spelling_rows and proper-noun table entries carrying
    pronounceable Latin/romaji/mixed surfaces, keyed on live table contents for multi-profile safety."""
    from . import step3_text_classes

    sp_key = tuple(
        (canon, tuple(str(v) for v in (row.get("variants") or ())))
        for row in step3_text_classes.spelling_rows()
        if (canon := str(row.get("canonical") or "").strip())
    )
    tb_key = tuple((row["name"], tuple(row["aliases"])) for row in name_match.table_rows())
    return _templates_cached(sp_key, tb_key)


def cross_lingual_matches(
    texts: Sequence[str],
    names: Sequence[tuple[str, Sequence[str]]] = (),
    *,
    active_names: frozenset[str] | set[str] = frozenset(),
    slot_only: bool = False,
) -> list[dict[str, object]]:
    """Scan `texts` for spans acoustically matching foreign/romaji/mixed proper-noun pronunciations under cross-lingual
    stop/voicing neutralization and Mandarin phonotactic-gap degradation."""
    templates = list(channel_foreign_templates())
    known_pairs = {(c, s) for c, _, s in templates}
    for canon, aliases in names:
        for surf in (canon, *aliases):
            syls = spoken_syllables_of_surface(surf)
            if syls and (canon, syls) not in known_pairs:
                known_pairs.add((canon, syls))
                templates.append((canon, surf, syls))
    if not templates:
        return []
    active_low = {a.casefold() for a in active_names}
    best_by_name: dict[str, dict[str, object]] = {}
    for raw_text in texts:
        if not raw_text:
            continue
        runs = ["".join(_HAN_RUN.findall(raw_text))] if slot_only else _HAN_RUN.findall(raw_text)
        for run in runs:
            if len(run) < 2:
                continue
            py = name_match.raw_pinyin(run)
            if py is None:
                continue
            windows = [(0, len(run))] if slot_only else [
                (i, i + w) for w in range(2, min(5, len(run)) + 1) for i in range(len(run) - w + 1)
            ]
            for a, b in windows:
                span = run[a:b]
                span_py = py[a:b]
                for canon, surf, t_syls in templates:
                    if canon.casefold() in raw_text.casefold():
                        continue
                    is_active = canon.casefold() in active_low
                    if not slot_only and name_match._is_common_word_span(span) and not is_active:
                        continue
                    cap = 0.38 if (slot_only or is_active) else 0.28
                    cost = syllable_confusion.cross_lingual_sequence_cost(t_syls, span_py, max_mean=cap)
                    if cost is None:
                        continue
                    prev = best_by_name.get(canon)
                    if prev is None or float(prev["cost"]) > cost:  # type: ignore[arg-type]
                        best_by_name[canon] = {
                            "name": canon,
                            "spoken_form": surf,
                            "spoken_syllables": "-".join(t_syls),
                            "heard": span,
                            "heard_syllables": "-".join(span_py),
                            "cost": cost,
                            "chat_active": is_active,
                        }
    return sorted(best_by_name.values(), key=lambda r: (not bool(r["chat_active"]), float(r["cost"])))  # type: ignore[arg-type]


def _clauses_for_skeleton(raw: str) -> list[str]:
    clean = _BRACKET_EMOTE.sub("", raw or "").strip()
    if not clean:
        return []
    out: list[str] = []
    whole = text_overlap.key(clean)
    if len(whole) >= 4:
        out.append(whole)
    parts = [text_overlap.key(p) for p in _CLAUSE_SPLIT.split(clean) if p.strip()]
    for p in parts:
        if len(p) >= 4 and p not in out:
            out.append(p)
    for i in range(len(parts) - 1):
        joined = parts[i] + parts[i + 1]
        if 4 <= len(joined) <= 24 and joined not in out:
            out.append(joined)
    for s in list(out):
        if len(s) >= 5 and s[-1] in _TRAIL_MODAL and s[:-1] not in out:
            out.append(s[:-1])
    return out


def _validate_decomposition(prefix: str, suffix: str, ref_slot: str, cur_slot: str) -> tuple[str, str, str, str, str] | None:
    if not prefix and len(suffix) >= 3 and len(cur_slot) > 6:
        for conn in _LEAD_CONNECTIVES:
            if cur_slot.startswith(conn) and 1 <= len(cur_slot) - len(conn) <= 6:
                cur_slot = cur_slot[len(conn):]
                break
    if not ref_slot or not cur_slot or ref_slot.casefold() == cur_slot.casefold():
        return None
    if not (1 <= len(ref_slot) <= 8 and 1 <= len(cur_slot) <= 8):
        return None
    han_runs = _HAN_RUN.findall(cur_slot)
    if (max(len(h) for h in han_runs) > 6) if han_runs else (len(cur_slot) > 10):
        return None
    if prefix and prefix[-1].isascii() and prefix[-1].isalpha() and (ref_slot[0].isascii() or cur_slot[0].isascii()):
        return None
    if suffix and suffix[0].isascii() and suffix[0].isalpha() and (ref_slot[-1].isascii() or cur_slot[-1].isascii()):
        return None
    frame_chars = prefix + suffix
    if sum(ch not in _NOISE_CHARS for ch in frame_chars) < 2:
        return None
    common = name_match.COMMON_CHARS
    if prefix and suffix:
        if len(prefix) >= 2 and len(suffix) >= 2 and len(frame_chars) >= 4:
            return ("both_sides", prefix, suffix, ref_slot, cur_slot)
        return None
    if prefix and not suffix:
        if len(prefix) >= 4 or (len(prefix) == 3 and sum(ch not in common for ch in prefix) >= 2):
            return ("prefix_only", prefix, "", ref_slot, cur_slot)
    if suffix and not prefix:
        if len(suffix) >= 4 or (len(suffix) == 3 and sum(ch not in common for ch in suffix) >= 2):
            return ("suffix_only", "", suffix, ref_slot, cur_slot)
    return None


def extract_skeleton_candidates(ref: str, cur: str) -> list[tuple[str, str, str, str, str]]:
    """Return all valid (kind, prefix, suffix, ref_slot, cur_slot) decompositions for `ref` vs `cur`.
    Prevents a 1..2-char accidental character overlap inside proper nouns (e.g. '李豆沙怎么这样' vs '李默怎么这样')
    from tearing the single-sided slot apart."""
    if ref == cur or len(ref) < 4 or len(cur) < 4:
        return []
    lcp = 0
    lim = min(len(ref), len(cur))
    while lcp < lim and ref[lcp] == cur[lcp]:
        lcp += 1
    ref_start, cur_start, prefix = lcp, lcp, ref[:lcp]
    if 1 <= lcp <= 2:
        if cur_start < len(cur) and cur[cur_start] in "是的了":
            ext = 0
            while (ref_start + ext < len(ref) and cur_start + 1 + ext < len(cur)
                   and ref[ref_start + ext] == cur[cur_start + 1 + ext]):
                ext += 1
            if lcp + ext >= 3:
                prefix = cur[:cur_start + 1 + ext]
                ref_start, cur_start = ref_start + ext, cur_start + 1 + ext
        elif ref_start < len(ref) and ref[ref_start] in "是的了":
            ext = 0
            while (ref_start + 1 + ext < len(ref) and cur_start + ext < len(cur)
                   and ref[ref_start + 1 + ext] == cur[cur_start + ext]):
                ext += 1
            if lcp + ext >= 3:
                prefix = ref[:ref_start + 1 + ext]
                ref_start, cur_start = ref_start + 1 + ext, cur_start + ext
    rem_r, rem_c = ref[ref_start:], cur[cur_start:]
    lcs = 0
    lim_s = min(len(rem_r), len(rem_c))
    while lcs < lim_s and rem_r[len(rem_r) - 1 - lcs] == rem_c[len(rem_c) - 1 - lcs]:
        lcs += 1
    suffix = rem_r[len(rem_r) - lcs:] if lcs else ""
    ref_slot = rem_r[:len(rem_r) - lcs] if lcs else rem_r
    cur_slot = rem_c[:len(rem_c) - lcs] if lcs else rem_c

    out: list[tuple[str, str, str, str, str]] = []
    primary = _validate_decomposition(prefix, suffix, ref_slot, cur_slot)
    if primary is not None:
        out.append(primary)
    # If greedy lcp was only 1..2 chars while suffix >= 3, also evaluate suffix_only with full leading noun slot
    if 1 <= len(prefix) <= 2 and lcs >= 3:
        suf_hit = _validate_decomposition("", ref[len(ref) - lcs:], ref[:len(ref) - lcs], cur[:len(cur) - lcs])
        if suf_hit is not None and suf_hit not in out:
            out.append(suf_hit)
    # Symmetrically, if greedy lcs was only 1..2 chars while prefix >= 3, also evaluate prefix_only with full trailing slot
    if 1 <= lcs <= 2 and len(prefix) >= 3:
        pre_hit = _validate_decomposition(prefix, "", rem_r, rem_c)
        if pre_hit is not None and pre_hit not in out:
            out.append(pre_hit)
    return out


def extract_skeleton(ref: str, cur: str) -> tuple[str, str, str, str, str] | None:
    """Return primary (kind, prefix, suffix, ref_slot, cur_slot) for bilateral, prefix-only, or suffix-only frames."""
    hits = extract_skeleton_candidates(ref, cur)
    return hits[0] if hits else None


def shared_skeleton_slots(
    by_cue_list: dict[int, list[str]],
    cue_order: list[int],
    rows: list[dict],
    names: Sequence[tuple[str, Sequence[str]]],
    *,
    cues: Sequence[Mapping[str, object]] = (),
) -> dict[int, list[dict]]:
    """Detect bilateral, prefix-only, and suffix-only shared syntactic frames across danmaku/SC (-90s..+5s) and
    adjacent spoken cues (including adjacent <=0.35s short-cue merges)."""
    if not cue_order:
        return {}
    cue_times = {
        int(c["id"]): (float(c["start_s"]), float(c["end_s"]))
        for c in cues if "id" in c and "start_s" in c and "end_s" in c
    }  # type: ignore[arg-type]
    known_surfaces: dict[str, str] = {}
    host_surfaces: set[str] = set()
    for t_row in name_match.table_rows():
        if "主播" in t_row.get("role", ""):
            for sp in (t_row["name"], *t_row["aliases"]):
                if k := text_overlap.key(sp).casefold():
                    host_surfaces.add(k)
    for idx, (canon, aliases) in enumerate(names):
        for sp in (canon, *aliases):
            k = text_overlap.key(sp).casefold()
            if k:
                known_surfaces.setdefault(k, canon)
                if not host_surfaces and idx == 0:
                    host_surfaces.add(k)
    clean_chat = [
        (float(r.get("t_s", 0.0)), str(r.get("text") or ""), str(r.get("sender") or ""), _clauses_for_skeleton(str(r.get("text") or "")))
        for r in rows if isinstance(r, Mapping) and str(r.get("text") or "").strip()
    ]
    cue_clauses = {cid: [c for r in by_cue_list.get(cid, ()) for c in _clauses_for_skeleton(r)] for cid in cue_order}
    merged_views: dict[int, list[tuple[tuple[int, ...], str]]] = {cid: [((cid,), c) for c in cue_clauses[cid]] for cid in cue_order}
    for idx in range(len(cue_order) - 1):
        c1, c2 = cue_order[idx], cue_order[idx + 1]
        r1s, r2s = by_cue_list.get(c1, ()), by_cue_list.get(c2, ())
        if not r1s or not r2s:
            continue
        if cue_times and (c1 not in cue_times or c2 not in cue_times or cue_times[c2][0] - cue_times[c1][1] > 0.35):
            continue
        if min(len(text_overlap.key(r1s[0])), len(text_overlap.key(r2s[0]))) <= 6:
            for a in r1s[:2]:
                for b in r2s[:2]:
                    comb = text_overlap.key(a) + text_overlap.key(b)
                    if 5 <= len(comb) <= 26:
                        merged_views[c1].append(((c1, c2), comb))
                        merged_views[c2].append(((c1, c2), comb))

    def _is_ref_noun(slot: str, near_senders: set[str]) -> bool:
        low = slot.casefold()
        if low in _REFERENTIAL_TERMS or low in known_surfaces or low in near_senders:
            return True
        return len(low) <= 6 and any(len(ks) >= 2 and ks in low for ks in known_surfaces)

    found: dict[int, list[dict]] = {}
    for idx, cid in enumerate(cue_order):
        t_start, t_end = cue_times.get(cid, (-1e9, 1e9))
        near_chat = [(ts, raw, snd, cls) for ts, raw, snd, cls in clean_chat if t_start - 90.0 <= ts <= t_end + 5.0]
        near_senders = {text_overlap.key(snd).casefold() for _, _, snd, _ in near_chat if snd}
        near_blob = "\n".join(_BRACKET_EMOTE.sub("", raw).casefold() for _, raw, _, _ in near_chat)
        active_names = {
            canon for surf_low, canon in known_surfaces.items()
            if len(surf_low) >= 2 and text_overlap.stands(surf_low, text_overlap.key(near_blob).casefold())
        }
        refs: list[tuple[str, str, str]] = []
        for _ts, raw, _snd, cls in near_chat:
            for cl in cls:
                refs.append(("danmaku", raw.strip(), cl))
        for n_idx in range(max(0, idx - 3), min(len(cue_order), idx + 4)):
            other_cid = cue_order[n_idx]
            if other_cid == cid:
                continue
            for cl in cue_clauses.get(other_cid, ()):
                refs.append((f"cue:{other_cid}", cl, cl))
        grouped: dict[tuple[str, str, str, str], dict] = {}
        cue_own_keys = [text_overlap.key(r) for r in by_cue_list.get(cid, ()) if r]
        for owners, cur_cl in merged_views.get(cid, ()):
            for src_kind, ref_disp, ref_cl in refs:
                for kind, pre, suf, r_slot, c_slot in extract_skeleton_candidates(ref_cl, cur_cl):
                    if not _is_ref_noun(r_slot, near_senders):
                        continue
                    if len(owners) > 1 and cue_own_keys and not any(c_slot in ok or ok in c_slot for ok in cue_own_keys):
                        continue
                    gkey = (kind, pre, suf, r_slot)
                    entry = grouped.get(gkey)
                    if entry is None:
                        entry = {
                            "kind": kind,
                            "frame": f"{pre}〔槽位〕{suf}",
                            "source": "danmaku" if src_kind == "danmaku" else "adjacent_cue",
                            "ref_text": ref_disp[:40],
                            "ref_slot": r_slot,
                            "heard_slots": [],
                            **({"merged_cues": list(owners)} if len(owners) > 1 else {}),
                        }
                        grouped[gkey] = entry
                    if c_slot not in entry["heard_slots"]:
                        entry["heard_slots"].append(c_slot)
        if not grouped:
            continue
        rows_out: list[dict] = []
        for entry in grouped.values():
            phon = cross_lingual_matches(entry["heard_slots"], names, active_names=active_names, slot_only=True)
            if len(entry["frame"].replace("〔槽位〕", "")) == 3 and not phon:
                continue
            if phon:
                entry["phonetic_candidates"] = phon[:3]
            if entry["ref_slot"].casefold() in host_surfaces and active_names:
                counter = sorted(n for n in active_names if text_overlap.key(n).casefold() not in host_surfaces)
                if counter:
                    entry["counterpart_active_names"] = counter[:4]
            rows_out.append(entry)
        if rows_out:
            rows_out.sort(key=lambda e: (not bool(e.get("phonetic_candidates")), e["kind"] != "both_sides"))
            found[cid] = rows_out[:4]
    return found
