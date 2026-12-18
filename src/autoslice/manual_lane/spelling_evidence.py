"""Factual evidence for same-sound spelling decisions in the existing review."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypedDict, cast

from ..knowledge.knowledge_graph import Graph, Node, Source
from ..text import name_initials
from . import (chat_window, doubt_policy, gift_names, graph_context, name_evidence, name_match, name_sound,
               playbook_vote, spelling_doubts, step3_text_classes, subtitle_track, text_overlap)
from .evidence_attach import DANMAKU_BEFORE_S
from .recorder_events import session_lookback_s
from .runner import Ctx

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonValue

_HAN_SEQ = re.compile(r"[\u4e00-\u9fff]+")
_PURE_NOISE_CHAT = re.compile(r"^[哈呵嘿嘻呜啊哦嗯草艹wW233666？?！!。，,~～.…\s]+$")
MAX_CHAT_SECTION_LINES = 180


class LookupEntry(TypedDict):
    spelling: str
    query: str
    title: str
    url: str


def _sources(sources: Sequence[Source]) -> list[dict[str, str | None]]:
    return [{"kind": s.kind, "ref": s.ref, "at": s.at} for s in sources]


def _sound_alike_nodes(graph: Graph, texts: Sequence[str]) -> list[Node]:
    """Graph surfaces matching a target's whole contiguous span by unblurred, toned pinyin."""
    flattened = [text_overlap.key(t) for t in texts]
    by_width: dict[int, dict[tuple[str, ...], set[str]]] = {}

    def windows(width: int) -> dict[tuple[str, ...], set[str]]:
        if width not in by_width:
            index: dict[tuple[str, ...], set[str]] = {}
            for text in flattened:
                for i in range(len(text) - width + 1):
                    span = text[i:i + width]
                    if key := name_match.sound_key(span):
                        index.setdefault(key, set()).add(span)
            by_width[width] = index
        return by_width[width]

    found = []
    for node in graph.nodes.values():
        if node.status == "retired" or (node.subtitle or {}).get("detection_name") is False:
            continue
        for surface in node.surfaces():
            term = text_overlap.key(surface)
            if len(term) < 2 or not (key := name_match.sound_key(term)):
                continue
            if any(spelling_doubts.same_pronunciation([term, span]) for span in windows(len(term)).get(key, ())):
                found.append(node)
                break
    return found


def _match_in_title(title: str, term: str) -> str:
    """Find a same-sound or blurred near-sound spelling of `term` inside a retrieved title."""
    hit = name_initials.written(title, term)
    if hit:
        return hit
    clean = term.strip()
    n = len(clean)
    if n < 2 or not _HAN_SEQ.fullmatch(clean):
        return ""
    want = name_match.sound_key(clean)
    if not want:
        return ""
    for run in _HAN_SEQ.findall(title):
        if len(run) < n:
            continue
        for i in range(len(run) - n + 1):
            sub = run[i:i + n]
            if name_match._is_common_word_span(sub):
                continue
            if name_match.sound_key(sub) == want or (n >= 3 and playbook_vote._near_name(sub, clean)):
                return sub
    return ""


def saved_lookup_entries(clip_dir: Any) -> list[LookupEntry]:
    path = clip_dir / "subs/name_consistency.json"
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw = doc.get("lookup") if isinstance(doc, Mapping) else None
    if not isinstance(raw, list):
        return []
    out: list[LookupEntry] = []
    for item in raw:
        if isinstance(item, Mapping) and isinstance(item.get("spelling"), str) and isinstance(item.get("title"), str):
            out.append({
                "spelling": str(item["spelling"]),
                "query": str(item.get("query") or ""),
                "title": str(item["title"]),
                "url": str(item.get("url") or ""),
            })
    return out


def rename_question(row: object, old: str, new: str) -> None:
    """Keep the questioned word aligned after name_consistency without altering sentence confidence or meaning."""
    if not isinstance(row, dict):
        return
    questions = row.get("noun_questions")
    if isinstance(questions, list) and str(row.get("final_text") or "").count(old) == 1:
        for q in questions:
            if isinstance(q, dict) and q.get("text") == old:
                q["text"] = new


def name_candidates(
    doubts: Sequence[doubt_policy.FinalDoubt],
    answers: Mapping[str, Mapping[str, JsonValue]],
    titles: Sequence[tuple[str, str]],
    peer_rows: Sequence[Sequence[Mapping[str, JsonValue]]] = (),
) -> tuple[dict[int | str | None, list[str]], list[str], list[LookupEntry]]:
    """Harvest cross-run candidates and same/near-sound retrieved title spellings without deciding identity."""
    extra: dict[int | str | None, list[str]] = {}
    sources: dict[str, None] = {}
    entries: list[LookupEntry] = []
    seen_entry: set[tuple[str, str]] = set()
    peer_by_did: dict[str, list[str]] = {}
    for rows in peer_rows:
        for pr in rows:
            if isinstance(pr, Mapping) and not pr.get("drop") and isinstance(pr.get("final_text"), str):
                peer_by_did.setdefault(str(pr.get("id") or ""), []).append(str(pr["final_text"]))
    for d in doubts:
        did = str(d.get("id") or "")
        row = answers.get(did) or {}
        candidates: list[str] = []
        probe_terms: list[str] = []
        for key in ("noun_questions", "vote_conflicts"):
            items = row.get(key)
            if not isinstance(items, Sequence) or isinstance(items, str):
                continue
            for item in items:
                if not isinstance(item, Mapping) or item.get("split_vote"):
                    continue
                raw_forms = item.get("candidates")
                forms = [str(c) for c in raw_forms if isinstance(c, str) and c] if isinstance(raw_forms, Sequence) and not isinstance(raw_forms, str) else []
                candidates.extend(forms)
                qtxt = str(item.get("text") or "").strip()
                probe_terms.extend([qtxt, *forms] if qtxt else forms)
        for ptxt in peer_by_did.get(did, ()):
            for term in list(probe_terms):
                if hit := _match_in_title(ptxt, term):
                    if hit != term and hit not in candidates:
                        candidates.append(hit)
                        probe_terms.append(hit)
        for term in dict.fromkeys(t for t in probe_terms if t):
            for title, url in titles:
                if spelling := _match_in_title(title, term):
                    candidates.append(spelling)
                    line = f"[检索标题] {title} {url}".strip()
                    sources[line] = None
                    ek = (spelling, url or title)
                    if ek not in seen_entry:
                        seen_entry.add(ek)
                        entries.append({"spelling": spelling, "query": term, "title": title, "url": url})
        if candidates:
            extra[d.get("cue_id")] = list(dict.fromkeys(candidates))
    return extra, list(sources), entries


def _is_focus_doubt(d: Any, narrow_only: bool) -> bool:
    if not narrow_only:
        return True
    if d.get("confidence") == "低" or spelling_doubts.is_explicit_homophone(d):
        return True
    if d.get("vote_pending") or d.get("affects_meaning") is True:
        return True
    return bool(d.get("noun_questions") or d.get("vote_conflicts"))


def _sender_matches_terms(sender: str, terms: Iterable[str]) -> bool:
    s_key = text_overlap.key(sender)
    if len(s_key) < 2:
        return False
    for raw in terms:
        t = str(raw or "").strip()
        if not t:
            continue
        t_key = text_overlap.key(t)
        if len(t_key) < 2:
            continue
        if text_overlap.shared(t_key, s_key) >= 2 or name_sound.near_sound(t, sender) or name_sound.near_sound(sender, t):
            return True
        probes = [t, *(s for s, _off, _sl in gift_names.sender_slots(t))]
        if len(t_key) <= 20:
            for run in _HAN_SEQ.findall(t):
                for w in range(2, min(4, len(run)) + 1):
                    for i in range(len(run) - w + 1):
                        probes.append(run[i:i + w])
        if any(gift_names.sender_candidates_of(sender, p) for p in dict.fromkeys(probes) if len(text_overlap.key(p)) >= 2):
            return True
    return False


def clip_chat_section(
    ctx: Ctx,
    doubts: Sequence[Any],
    numbers: Mapping[str, Sequence[int]] | None = None,
    track: Sequence[Any] = (),
    *,
    terms: Iterable[str] = (),
) -> str:
    """Select all SCs, keyword/initialism hits across the full clip, +/-45s around focus doubts, and uniform time buckets."""
    rows = chat_window.rows(ctx.clip_dir)
    if not rows:
        return ""
    spans: list[tuple[float, float]] = []
    names = {str(t).strip() for t in terms if str(t).strip()}
    narrow = numbers is not None
    for d in doubts:
        nqs = d.get("noun_questions")
        if isinstance(nqs, Sequence) and not isinstance(nqs, str):
            for q in nqs:
                if isinstance(q, Mapping) and isinstance(q.get("text"), str) and q["text"].strip():
                    names.add(q["text"].strip())
        vcs = d.get("vote_conflicts")
        if isinstance(vcs, Sequence) and not isinstance(vcs, str):
            for vc in vcs:
                if isinstance(vc, Mapping) and isinstance(vc.get("candidates"), Sequence):
                    names.update(str(c).strip() for c in cast(Sequence[object], vc["candidates"]) if str(c).strip())
        if not _is_focus_doubt(d, narrow):
            continue
        owned = (numbers or {}).get(str(d.get("id") or ""), ())
        if owned:
            spans.extend((float(track[n - 1]["start_s"]), float(track[n - 1]["end_s"]))
                         for n in owned if 1 <= n <= len(track))
        elif numbers is None:
            start = int((ctx.state.data.get("clip") or {}).get("start_ms") or 0)
            if clock := subtitle_track.doubt_span(cast(subtitle_track.DoubtTime, d), {}, start):
                spans.append(clock)
    context_texts = [str(c.get("text") or "") for c in track] + [str(r.get("text") or "") for r in rows if r.get("type") == "sc"]
    words = {w.casefold() for t in context_texts for w in re.findall(r"(?=([\u4e00-\u9fff]{2}))", t)
             if not name_match._is_common_word_span(w)}
    words.update(n.casefold() for n in names if len(n) >= 2)
    initials = {name_initials.letters(n) for n in names} - {""}
    for t in context_texts:
        for run in _HAN_SEQ.findall(t):
            for width in range(name_initials.MIN_CHARS, min(name_initials.MAX_CHARS, len(run)) + 1):
                for idx in range(len(run) - width + 1):
                    span = run[idx:idx + width]
                    if not name_match._is_common_word_span(span) and (ini := name_initials.letters(span)):
                        initials.add(ini)
        initials.update(w.lower() for w in re.findall(r"[A-Za-z]{2,}", t))

    active_spans = spans or (
        [(min(float(c["start_s"]) for c in track), max(float(c["end_s"]) for c in track))] if track else []
    )
    gift_tier2_budget = 48
    grouped: dict[tuple[str, str], tuple[float, int, int]] = {}
    for row in rows:
        if not isinstance(row.get("t_s"), (int, float)):
            continue
        rtype = row.get("type")
        t = float(row["t_s"])
        if rtype in ("gift", "guard"):
            sender = " ".join(str(row.get("sender") or "").split())
            gname = str(row.get("gift_name") or ("舰长" if rtype == "guard" else "")).strip()
            if not sender or not gname:
                continue
            lookback = session_lookback_s(str(rtype))
            if active_spans and not any(a - lookback <= t <= b + 45.0 for a, b in active_spans):
                continue
            count = int(row.get("count") or 1)
            cleaned = f"{sender} 送出 {gname} ×{count}"
            lower = cleaned.casefold()
            kw_hit = (
                any(w in lower for w in words)
                or bool(initials.intersection(re.findall(r"[a-z]{2,6}", lower)))
                or _sender_matches_terms(sender, names)
            )
            near_hit = any(a - 45.0 <= t <= b + 45.0 for a, b in active_spans) if active_spans else True
            tier = 1 if kw_hit else 2 if (near_hit or gift_tier2_budget > 0) else 3
            if tier == 2 and not near_hit:
                gift_tier2_budget -= 1
            key = ("礼物" if rtype == "gift" else "舰长", cleaned)
            if key in grouped:
                t0, best_tier, cnt = grouped[key]
                grouped[key] = (min(t0, t), min(best_tier, tier), cnt + 1)
            else:
                grouped[key] = (t, tier, 1)
            continue
        sc = rtype == "sc"
        raw_txt = str(row.get("text") or "").strip()
        cleaned = raw_txt if sc else name_evidence.strip_emotes(raw_txt).strip()
        if not cleaned:
            continue
        lower = cleaned.casefold()
        kw_hit = any(w in lower for w in words) or bool(initials.intersection(re.findall(r"[a-z]{2,6}", lower)))
        near_hit = any(a - 45.0 <= t <= b + 45.0 for a, b in spans)
        substantive = len(cleaned) >= 4 and not _PURE_NOISE_CHAT.fullmatch(cleaned)
        tier = 0 if sc else 1 if kw_hit else 2 if (near_hit and substantive) else 3 if near_hit else 4 if substantive else 5
        if tier == 5:
            continue
        key = ("SC" if sc else "弹幕", cleaned)
        if key in grouped:
            t0, best_tier, cnt = grouped[key]
            grouped[key] = (min(t0, t), min(best_tier, tier), cnt + 1)
        else:
            grouped[key] = (t, tier, 1)
    if not grouped:
        return ""
    must_keep: list[tuple[float, str]] = []
    pool_near: list[tuple[float, str]] = []
    pool_scene: dict[int, list[tuple[float, str]]] = {}
    for (kind, txt), (t, tier, cnt) in grouped.items():
        rendered = f"[{t:.2f}s {kind}] {txt}" + (f" ×{cnt}" if cnt > 1 else "")
        if tier <= 2:
            must_keep.append((t, rendered))
        elif tier == 3:
            pool_near.append((t, rendered))
        else:
            pool_scene.setdefault(int(t // 20.0), []).append((t, rendered))
    chosen = list(must_keep)
    buckets = [sorted(v, key=lambda x: -len(x[1])) for _, v in sorted(pool_scene.items())]
    round_idx = 0
    while len(chosen) < MAX_CHAT_SECTION_LINES and any(round_idx < len(b) for b in buckets):
        for b in buckets:
            if round_idx < len(b) and len(chosen) < MAX_CHAT_SECTION_LINES:
                chosen.append(b[round_idx])
        round_idx += 1
    for item in sorted(pool_near, key=lambda x: x[0]):
        if len(chosen) >= MAX_CHAT_SECTION_LINES:
            break
        chosen.append(item)
    if not chosen:
        return ""
    return "同期弹幕与 SC（仅作语境，不能当作口播）\n" + "\n".join(line for _, line in sorted(chosen, key=lambda r: r[0]))


def for_review(ctx: Ctx, doubts: Sequence[Mapping[str, Any]], numbers: Mapping[str, list[int]],
               track: Sequence[Mapping[str, Any]]) -> str:
    lookup_rows = saved_lookup_entries(ctx.clip_dir)
    selected = [d for d in doubts if spelling_doubts.is_explicit_homophone(d)]
    if not selected and not lookup_rows:
        return ""
    if not selected:
        return "\n\n## 专名检索证据\n" + json.dumps(lookup_rows, ensure_ascii=False, indent=1)
    terms = list(dict.fromkeys(t for d in selected for t in [
        *spelling_doubts.candidate_texts(d), *(t for c in d.get("vote_conflicts") or [] for t in c.get("candidates") or [])] if t))
    graph = graph_context.load(ctx).graph
    target_texts = [str(track[n - 1]["text"]) for d in selected for n in numbers.get(str(d["id"]), [])]
    nodes = ([*graph_context.mentions(graph, terms), *_sound_alike_nodes(graph, [*terms, *target_texts])]
             if graph is not None else [])
    ids = {n.id for n in nodes}
    edges = [e for e in graph.edges if e.type == "alias_of" and e.status != "retired"
             and (e.from_id in ids or e.to_id in ids)] if graph is not None else []
    if graph is not None:
        ids.update(i for e in edges for i in (e.from_id, e.to_id))
        nodes = [n for n in graph.nodes.values() if n.id in ids and n.status != "retired"]
    tables = [r for r in step3_text_classes.spelling_rows()
              if any(len(s) >= 2 and any(s in term or term in s for term in terms)
                     for s in [r["canonical"], *r["variants"]])]
    path = ctx.clip_dir / "danmaku/lines.json"
    chat = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    records = []
    for doubt in selected:
        owned = numbers.get(str(doubt["id"]), [])
        if not owned:
            continue
        start = min(float(track[n - 1]["start_s"]) for n in owned)
        end = max(float(track[n - 1]["end_s"]) for n in owned)
        relevant = spelling_doubts.candidate_texts(doubt)
        relevant += [t for c in doubt.get("vote_conflicts") or [] for t in c.get("candidates") or []]
        hits: list[dict[str, Any]] = []
        for r in chat:
            if not isinstance(r.get("t_s"), (int, float)):
                continue
            rt = float(r["t_s"])
            rtype = r.get("type")
            if rtype in {"gift", "guard"}:
                sender = " ".join(str(r.get("sender") or "").split())
                gname = str(r.get("gift_name") or ("舰长" if rtype == "guard" else "")).strip()
                if (sender and gname
                        and start - session_lookback_s(str(rtype)) <= rt <= end + 45.0
                        and _sender_matches_terms(sender, relevant)):
                    hits.append({"type": rtype, "t_s": r["t_s"], "sender": sender, "gift_name": gname,
                                 "原文": f"{sender} 送出 {gname} ×{r.get('count', 1)}"})
            elif r.get("text") and (
                start - (session_lookback_s("sc") if rtype == "sc" else DANMAKU_BEFORE_S) <= rt <= end
                and any(text_overlap.shared(text_overlap.key(t), text_overlap.key(r["text"])) >= 2 for t in relevant)
            ):
                hits.append({"type": r.get("type", "danmaku"), "t_s": r["t_s"], "原文": r["text"]})
        records.append({"id": doubt["id"], "候选记录": hits})
    extra_lookup = {"专名检索证据": lookup_rows} if lookup_rows else {}
    body = {"疑点": [d["id"] for d in selected], "写法表": tables,
            "知识图节点": [{"id": n.id, "names": n.names, "aliases": n.aliases, "status": n.status,
                         "summary": n.summary, "sources": _sources(n.sources)} for n in nodes],
            "知识图别名关系": [{"from": e.from_id, "to": e.to_id, "status": e.status, "note": e.note,
                            "sources": _sources(e.sources)} for e in edges], "附近弹幕和SC原文": records, **extra_lookup}
    return ("\n\n## 同音写法疑点的文字证据\n这些候选同音，音频无法区分；按规范写法、念读原文和全片上下文定。"
            "候选图谱和附近记录只是线索，不自行认定指代或正在念读。\n" + json.dumps(body, ensure_ascii=False, indent=1))
