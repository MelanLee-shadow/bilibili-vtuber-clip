"""Factual evidence for same-sound spelling decisions in the existing review."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..knowledge.knowledge_graph import Graph, Node, Source
from . import channel_facts, graph_context, name_match, spelling_doubts, step3_text_classes, text_overlap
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


def _self_reference_review(ctx: Ctx, doubts: Sequence[Mapping[str, Any]], numbers: Mapping[str, list[int]],
                           track: Sequence[Mapping[str, Any]]) -> str:
    """Show the existing reviewer a disputed change of an identified self-reference, never a proposed edit."""
    from . import chat_window, sentence_history, speaker_v8

    names = {text_overlap.key(n): n for n in channel_facts.self_references() if text_overlap.key(n)}
    changed = []
    for d in doubts:
        owned = numbers.get(str(d.get("id")), [])
        if not owned or d.get("read_aloud") or d.get("reply_to") or any(
            not 1 <= n <= len(track) or track[n - 1].get("speaker") not in (None, "", speaker_v8.HOST) for n in owned
        ):
            continue
        for q in d.get("noun_questions") or ():
            if not isinstance(q, dict) or q.get("kind") != "person":
                continue
            # The prompt now asks for the role up front. Older traces spell it out in the explanation.
            if not re.search(r"(?:^|(?<!不)是)主播自称", str(q.get("why")).strip()):
                continue
            word = str(q.get("text") or "")
            text = d.get("final_text") or ""
            key = text_overlap.key(word)
            if not key or key in names or not any(key in text_overlap.key(part) for part in channel_facts.outside_quotes(text)):
                continue
            changed.append((d["id"], word, text_overlap.key(text)))
    if not changed:
        return ""
    readouts = chat_window.read_aloud_records(ctx.clip_dir, track)
    changed = [(did, word, text) for did, word, text in changed if not any(n in readouts for n in numbers[did])]
    if not changed:
        return ""

    # Read only the drafts of completed runs, never the rejected or archived traces.
    vote = ctx.clip_dir / "subs/agent-vote.json"
    ballot = sentence_history._json(vote) if vote.is_file() else {"runs": [{"tag": "", "status": "COMPLETE"}]}
    if not isinstance(ballot, dict) or not isinstance(ballot.get("runs"), list):
        return ""
    conflicts = []
    for run in ballot["runs"]:
        if not isinstance(run, dict) or run.get("status") != "COMPLETE":
            continue
        path = sentence_history.trace_path(ctx.clip_dir, run.get("tag") or "")
        trace = sentence_history._json(path)
        if not isinstance(trace, dict):
            continue
        _, draft = sentence_history._plan_and_draft(trace)
        for did, word, selected in changed:
            row = draft.get(did) or {}
            before = text_overlap.key(row.get("final_text") or "")
            if not before or row.get("drop") or row.get("reply_to"):
                continue
            for key, name in names.items():
                if before != selected and selected.replace(text_overlap.key(word), key, 1) == before:
                    conflicts.append({"id": did, "final_cues": numbers[did], "初稿": name, "当前": word,
                                      "初稿理由": row.get("reason")})
                    break
    if not conflicts:
        return ""
    return ("\n\n## 主播自称的改稿疑点\n" + channel_facts.SELF_REFERENCE_NOTE
            + "请按现有复审规则核对改稿依据，不要只看指代是否改变。初稿本身不算独立听音，未提供音频时不能声称复听。\n"
            + json.dumps(conflicts, ensure_ascii=False))


def for_review(ctx: Ctx, doubts: Sequence[Mapping[str, Any]], numbers: Mapping[str, list[int]],
               track: Sequence[Mapping[str, Any]]) -> str:
    self_reference = _self_reference_review(ctx, doubts, numbers, track)
    selected = [d for d in doubts if spelling_doubts.is_explicit_homophone(d)]
    if not selected:
        return self_reference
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
    return (self_reference + "\n\n## 同音写法疑点的文字证据\n这些候选同音，音频无法区分；按规范写法、念读原文和全片上下文定。"
            "候选图谱和附近记录只是线索，不自行认定指代或正在念读。\n" + json.dumps(body, ensure_ascii=False, indent=1))
