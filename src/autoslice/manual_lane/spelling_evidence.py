"""Factual evidence for same-sound spelling decisions in the existing review."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from ..knowledge.knowledge_graph import Graph, Node, Source
from . import graph_context, name_match, spelling_doubts, step3_text_classes, text_overlap
from .evidence_attach import DANMAKU_BEFORE_S
from .recorder_events import event_lookback_s
from .runner import Ctx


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


def for_review(ctx: Ctx, doubts: Sequence[Mapping[str, Any]], numbers: Mapping[str, list[int]],
               track: Sequence[Mapping[str, Any]]) -> str:
    selected = [d for d in doubts if spelling_doubts.is_explicit_homophone(d)]
    if not selected:
        return ""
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
        hits = [{"type": r.get("type", "danmaku"), "t_s": r["t_s"], "原文": r["text"]}
                for r in chat if r.get("type") not in {"gift", "guard"} and r.get("text")
                and start - (event_lookback_s("sc") if r.get("type") == "sc" else DANMAKU_BEFORE_S) <= float(r["t_s"]) <= end
                and any(text_overlap.shared(text_overlap.key(t), text_overlap.key(r["text"])) >= 2 for t in relevant)]
        records.append({"id": doubt["id"], "候选记录": hits})
    body = {"疑点": [d["id"] for d in selected], "写法表": tables,
            "知识图节点": [{"id": n.id, "names": n.names, "aliases": n.aliases, "status": n.status,
                         "summary": n.summary, "sources": _sources(n.sources)} for n in nodes],
            "知识图别名关系": [{"from": e.from_id, "to": e.to_id, "status": e.status, "note": e.note,
                            "sources": _sources(e.sources)} for e in edges], "附近弹幕和SC原文": records}
    return ("\n\n## 同音写法疑点的文字证据\n这些候选同音，音频无法区分；按规范写法、念读原文和全片上下文定。"
            "候选图谱和附近记录只是线索，不自行认定指代或正在念读。\n" + json.dumps(body, ensure_ascii=False, indent=1))
