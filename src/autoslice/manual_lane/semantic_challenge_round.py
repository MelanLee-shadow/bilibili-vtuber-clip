"""Pre-burn semantic challenge, explanation/rewrite, and independent skeptical review loop.

Replaces brittle phrasing whitelists (such as gift-thanks pattern matching) and blind step-8 hard stops on colloquial
singular pronouns with an abstract two-model protocol executed at the end of Step 3 (before Step 5 FFmpeg burn):
  1. Deterministic Python code collects unresolved semantic challenges (blocking singular pronouns from `entity_settle`
     and non-audio-conflict low-confidence meaning holds from `subs/doubts.json`), mapped accurately onto `subs/final.srt`
     via `subtitle_track.doubt_finals`.
  2. Responder (`semantic-challenge`) chooses per item: `rewrite` (when cue is unlocked), `explain_harmless` (backed by
     structured verbatim `evidence` quotes), or `hold`.
  3. Deterministic Python guardrails reject hallucinated syllables, illegal line wraps/reading speed, unverified quotes,
     or multi-person pronoun ambiguity before review.
  4. A fresh zero-draft Independent Reviewer (`semantic-challenge-review`) performs blind-first referent reading and
     skeptical verification (`approve` / `reject`), allowing at most 2 rounds before leaving remaining items as holds.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict, cast

from src.autoslice.base.cpa_gemini_client import JsonObject, JsonValue
from src.autoslice.subtitle_validation import validate_srt_text

from . import (
    chat_window,
    doubt_policy,
    entity_settle,
    normalize,
    spelling_doubts,
    step3_evidence,
    step_io,
    subtitle_track as st,
    writing_canon,
)
from .runner import Ctx
from .srt_text import TimedText, _json_object_from_text

if TYPE_CHECKING:
    from .state import CpaEvent
    from .subtitle_track import TrackCue

ANSWER_PROMPT = "semantic_challenge_answer.md"
REVIEW_PROMPT = "semantic_challenge_review.md"
ANSWER_PURPOSE = "semantic-challenge"
REVIEW_PURPOSE = "semantic-challenge-review"
MAX_ROUNDS = 2
class EvidenceQuote(TypedDict, total=False):
    kind: str
    cue: int
    quote: str


class ReviewerReading(TypedDict):
    referent_or_role: str
    distinct_people_confusable: bool
    stance_changed: bool


class ApprovedDecision(TypedDict, total=False):
    action: str
    harmless_category: str
    explanation: str
    evidence: list[EvidenceQuote]
    wrapped_text: str
    reviewer_reading: ReviewerReading
    reviewer_critique: str
    round: int


@dataclass
class ChallengeItem:
    challenge_id: str
    cues: list[int]
    current_text: str
    allow_rewrite: bool
    bindings: list[JsonObject]
    doubts: list[JsonObject]
    objects_by_id: dict[str, JsonObject]


def _as_int(v: JsonValue, default: int = 0) -> int:
    if isinstance(v, bool):
        return default
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.lstrip("-").isdigit():
        return int(v)
    return default


def _noun_only_vote_conflicts(doubt: Mapping[str, JsonValue]) -> bool:
    """True when every non-homophone vote conflict on `doubt` came solely from self-reported `noun_questions`, never
    from mechanical audio-required gates (`near_sound_terms`, `self_reference`, `gift_names`, `sibling_misheard`, `split_vote`)."""
    conflicts = doubt.get("vote_conflicts")
    if not isinstance(conflicts, list) or not conflicts:
        return True
    for c in conflicts:
        if not isinstance(c, Mapping):
            return False
        if c.get("phonetic") == "same":
            continue
        if not c.get("from_noun_question"):
            return False
    return True


def _has_open_noun_question(doubt: Mapping[str, JsonValue]) -> bool:
    nqs = doubt.get("noun_questions")
    if not isinstance(nqs, list):
        return False
    return any(isinstance(q, Mapping) and q.get("affects_meaning") is not False for q in nqs)


def _non_homophone_confined_to_nouns(doubt: Mapping[str, JsonValue]) -> bool:
    """True when multi-run consensus (`runs_same >= 2`) or `noun_forced_meaning` confirms the rest of the sentence is
    settled, OR when masking the `noun_questions` span leaves only homophonic readings."""
    runs_same = doubt.get("runs_same")
    if (isinstance(runs_same, int) and not isinstance(runs_same, bool) and runs_same >= 2) or doubt.get("noun_forced_meaning") is True:
        return True
    spans: set[str] = set()
    nqs = doubt.get("noun_questions")
    if isinstance(nqs, list):
        for q in nqs:
            if isinstance(q, Mapping) and q.get("affects_meaning") is not False:
                if str(q.get("text") or "").strip():
                    spans.add(str(q["text"]).strip())
                raw_c = q.get("candidates")
                if isinstance(raw_c, list):
                    spans.update(str(c).strip() for c in raw_c if str(c).strip())
    vcs = doubt.get("vote_conflicts")
    if isinstance(vcs, list):
        for vc in vcs:
            if isinstance(vc, Mapping) and vc.get("from_noun_question") and isinstance(vc.get("candidates"), list):
                spans.update(str(c).strip() for c in cast("list[JsonValue]", vc["candidates"]) if str(c).strip())
    if not spans:
        return False
    ordered = sorted(spans, key=len, reverse=True)
    readings = doubt.get("readings")
    whole_texts = [str(v) for v in (readings.values() if isinstance(readings, Mapping) else ()) if isinstance(v, str) and v.strip()]
    whole_texts.append(str(doubt.get("final_text") or ""))
    masked: list[str] = []
    for wt_s in whole_texts:
        m_s = wt_s
        for sp in ordered:
            m_s = m_s.replace(sp, "某")
        if m_s.strip():
            masked.append(m_s)
    return len(masked) < 2 or all(spelling_doubts.review_same_sound(masked[0], m) for m in masked[1:])


def _eligible_doubt(doubt: Mapping[str, JsonValue]) -> bool:
    """Audio-vs-text boundary: text-only semantic challenge may only adjudicate same-sound homophone holds or
    declared referent/entity `noun_questions` holds whose non-homophone variance is confined to that noun slot."""
    view = cast("doubt_policy.DecisionView", doubt)
    if not doubt_policy.is_hold(view):
        return False
    if doubt.get("source") == step3_evidence.REVIEWER_SOURCE or doubt.get("unsettled"):
        return False
    if not str(doubt.get("final_text") or "").strip():
        return False
    d_dict = dict(doubt)
    if spelling_doubts.vote_needs_audio(d_dict) and not _noun_only_vote_conflicts(doubt):
        return False
    if spelling_doubts.is_homophone(d_dict):
        return True
    return _has_open_noun_question(doubt) and _non_homophone_confined_to_nouns(doubt)


def _reviewer_label_doubt_ids(ctx: Ctx, doubts: Sequence[Mapping[str, JsonValue]]) -> set[str]:
    rows = step3_evidence.reviewer_label_rows(ctx.state.data.get("reviewer_labels"))
    labeled_keys: set[str] = set()
    for r in rows:
        for k in ("doubt_id", "cue_id"):
            val = str(r.get(k) or "").strip()
            if val:
                labeled_keys.add(val)
    out: set[str] = set()
    for d in doubts:
        did = str(d.get("id") or "")
        cid = str(d.get("cue_id") or "")
        if d.get("source") == step3_evidence.REVIEWER_SOURCE or (did and did in labeled_keys) or (cid and cid in labeled_keys):
            out.add(did)
    return out


def _collect_items(
    *,
    flat_cues: Sequence[str],
    doubts: Sequence[JsonObject],
    doubt_to_finals: Mapping[str, list[int]],
    es_record: JsonObject | None,
    locked_cues: set[int],
    no_rewrite_cues: set[int],
) -> list[ChallengeItem]:
    objects_by_id: dict[str, JsonObject] = {}
    bindings_by_cue: dict[int, list[JsonObject]] = {}
    if es_record and _as_int(es_record.get("version"), 1) >= entity_settle.RECORD_VERSION:
        raw_objs = es_record.get("objects")
        if isinstance(raw_objs, list):
            for o in raw_objs:
                if isinstance(o, dict) and o.get("id"):
                    objects_by_id[str(o["id"])] = o
        for b in entity_settle.active_bindings(es_record):
            cue_no = _as_int(b.get("cue"))
            cur_sent = flat_cues[cue_no - 1] if 1 <= cue_no <= len(flat_cues) else None
            if cue_no not in locked_cues and entity_settle._binding_blocks(b, current_sentence=cur_sent):
                bindings_by_cue.setdefault(cue_no, []).append(b)

    doubts_by_cue: dict[int, list[JsonObject]] = {}
    multi_cue_doubts: list[tuple[list[int], JsonObject]] = []
    audio_locked_cues: set[int] = set()
    for d in doubts:
        did = str(d.get("id") or "")
        owned = [n for n in doubt_to_finals.get(did, []) if 1 <= n <= len(flat_cues)]
        if not _eligible_doubt(d):
            if doubt_policy.is_hold(cast("doubt_policy.DecisionView", d)) or d.get("unsettled"):
                audio_locked_cues.update(owned)
            continue
        if not spelling_doubts.is_homophone(dict(d)):
            audio_locked_cues.update(owned)
        if not owned or any(n in locked_cues for n in owned):
            continue
        if len(owned) == 1:
            doubts_by_cue.setdefault(owned[0], []).append(d)
        else:
            multi_cue_doubts.append((owned, d))

    items: list[ChallengeItem] = []
    idx = 1
    for cue_no in sorted(set(bindings_by_cue) | set(doubts_by_cue)):
        cue_bindings = bindings_by_cue.get(cue_no, [])
        cue_doubts = doubts_by_cue.get(cue_no, [])
        allow_rw = (cue_no not in no_rewrite_cues) and (cue_no not in audio_locked_cues) and (len(cue_doubts) <= 1)
        items.append(ChallengeItem(
            challenge_id=f"ch{idx:03d}",
            cues=[cue_no],
            current_text=flat_cues[cue_no - 1],
            allow_rewrite=allow_rw,
            bindings=cue_bindings,
            doubts=cue_doubts,
            objects_by_id=objects_by_id,
        ))
        idx += 1

    for owned, d in multi_cue_doubts:
        items.append(ChallengeItem(
            challenge_id=f"ch{idx:03d}",
            cues=owned,
            current_text=" / ".join(flat_cues[n - 1] for n in owned),
            allow_rewrite=False,
            bindings=[],
            doubts=[d],
            objects_by_id=objects_by_id,
        ))
        idx += 1
    return items


def _verify_evidence(
    evidence: JsonValue,
    flat_cues: Sequence[str],
    chat_texts: Sequence[str],
) -> tuple[bool, str, list[EvidenceQuote]]:
    if not isinstance(evidence, list) or not evidence:
        return False, "explain_harmless 缺少非空 evidence 引文列表", []
    cleaned: list[EvidenceQuote] = []
    for ev in evidence:
        if not isinstance(ev, Mapping):
            return False, "evidence 条目不是对象", []
        kind = str(ev.get("kind") or "").strip()
        quote = str(ev.get("quote") or "").strip()
        if len(quote) < 2:
            return False, f"evidence 引文「{quote}」不足 2 个字符", []
        if kind == "cue":
            cue_no = ev.get("cue")
            if not isinstance(cue_no, int) or isinstance(cue_no, bool) or not (1 <= cue_no <= len(flat_cues)):
                return False, f"evidence 引用了不存在的句号 {cue_no!r}", []
            if quote not in flat_cues[cue_no - 1]:
                return False, f"句 {cue_no} 中不存在逐字引文「{quote}」", []
            cleaned.append({"kind": "cue", "cue": cue_no, "quote": quote})
        elif kind == "chat":
            if not any(quote in t for t in chat_texts):
                return False, f"弹幕/SC 记录中不存在逐字引文「{quote}」", []
            cleaned.append({"kind": "chat", "quote": quote})
        else:
            return False, f"未知的 evidence.kind={kind!r}（只允许 cue 或 chat）", []
    return True, "", cleaned


def _validate_rewrite(
    item: ChallengeItem,
    raw_new_text: str,
    cues: Sequence[TrackCue],
) -> tuple[bool, str, str]:
    if not item.allow_rewrite:
        return False, "该条目处于锁定状态（allow_rewrite=false），不允许改写字面", ""
    joined = writing_canon.join_lines(raw_new_text).strip()
    if not joined or not doubt_policy.voiced(joined):
        return False, "rewritten_text 为空或不含有效口播文字", ""
    cue_no = item.cues[0]
    canon_text, _ = normalize.canon_text(joined)
    try:
        wrapped_lines = writing_canon._wrap(canon_text, cue_no)
    except writing_canon.WritingCanonFailed as exc:
        return False, f"改写后单句版式/行宽不合法（{exc.detail}）", ""
    wrapped = "\n".join(wrapped_lines)
    orig_cue = cues[cue_no - 1]
    timed: TimedText = {"start_s": float(orig_cue["start_s"]), "end_s": float(orig_cue["end_s"]), "text": canon_text}
    try:
        shaped_pieces = normalize.shape_decided_cues([timed])
    except ValueError as exc:
        return False, f"改写后单句无法按发布版式排入单条字幕（{exc}）", ""
    if len(shaped_pieces) != 1:
        return False, "改写后文本过长触发自动拆条，单句改写不得改变字幕总句数", ""
    trial_cue = cast("TrackCue", {**orig_cue, "text": wrapped})
    verdict = validate_srt_text(st.format_blocks([trial_cue], labels=False))
    if verdict["errors"]:
        codes = ", ".join(str(e.get("code") or "") for e in verdict["errors"])
        return False, f"改写后单句字幕校验未通过（{codes}）：{canon_text}", ""

    # Universal acoustic fidelity invariant: text-only challenge has no audio and may only adjust homophone glyphs (incl. 他/她/它/TA)
    if not spelling_doubts.review_same_sound(item.current_text, canon_text):
        return False, "改写改变了原句口播音节（纯文本质询无权更改读音或把代词替换为名字，仅允许同音字/同音代词他/她/它/TA修正）", ""
    return True, "", wrapped


MAX_CHALLENGE_CHAT_ROWS = 160


def _select_challenge_chat_rows(
    chat_rows: Sequence[Mapping[str, JsonValue]],
    items: Sequence[ChallengeItem],
    cues: Sequence[TrackCue],
    *,
    limit: int = MAX_CHALLENGE_CHAT_ROWS,
) -> list[Mapping[str, JsonValue]]:
    """Full-clip chat selector (no head-80 truncation): keeps all SCs, rows within +/-45s of challenged cues, and uniform
    20s bucket samples across the full clip while deduplicating consecutive identical spam."""
    spans: list[tuple[float, float]] = [
        (float(cues[n - 1]["start_s"]), float(cues[n - 1]["end_s"]))
        for it in items
        for n in it.cues
        if 1 <= n <= len(cues)
    ]
    deduped: list[tuple[int, float, int, Mapping[str, JsonValue]]] = []
    last_text = ""
    for idx, r in enumerate(chat_rows):
        txt = str(r.get("text") or "").strip()
        if not txt:
            continue
        is_sc = r.get("type") == "sc"
        if not is_sc and txt == last_text:
            continue
        last_text = txt
        raw_ts = r.get("t_s", r.get("offset_s"))
        t = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else -1.0
        near = t >= 0.0 and any(a - 45.0 <= t <= b + 45.0 for a, b in spans)
        tier = 0 if is_sc else (1 if near else 2)
        deduped.append((tier, t, idx, r))
    if len(deduped) <= limit:
        return [r for _, _, _, r in deduped]

    chosen_idx: set[int] = {idx for tier, _, idx, _ in deduped if tier == 0}
    tier1 = [item for item in deduped if item[0] == 1]
    tier2 = [item for item in deduped if item[0] == 2]

    def _fill_uniform(pool: list[tuple[int, float, int, Mapping[str, JsonValue]]], budget: int) -> None:
        if budget <= 0 or not pool:
            return
        if len(pool) <= budget:
            chosen_idx.update(idx for _, _, idx, _ in pool)
            return
        by_bucket: dict[int, list[int]] = {}
        for _, t, idx, _ in pool:
            b_key = int(t // 20.0) if t >= 0.0 else -1
            by_bucket.setdefault(b_key, []).append(idx)
        buckets = [by_bucket[k] for k in sorted(by_bucket)]
        added = 0
        pos = 0
        while added < budget:
            progressed = False
            for b_list in buckets:
                if pos < len(b_list):
                    chosen_idx.add(b_list[pos])
                    added += 1
                    progressed = True
                    if added >= budget:
                        break
            if not progressed:
                break
            pos += 1

    _fill_uniform(tier1, limit - len(chosen_idx))
    _fill_uniform(tier2, limit - len(chosen_idx))
    return [r for _, _, idx, r in deduped if idx in chosen_idx]


def _format_materials(
    items: Sequence[ChallengeItem],
    flat_cues: Sequence[str],
    cues: Sequence[TrackCue],
    chat_rows: Sequence[Mapping[str, JsonValue]],
    prior_critiques: Mapping[str, str],
    *,
    for_reviewer: bool = False,
    proposals: Mapping[str, ApprovedDecision] | None = None,
) -> str:
    parts: list[str] = ["## 全片当前成品字幕（1 起句号）\n"]
    parts.extend(f"[{i}] {t}" for i, t in enumerate(flat_cues, 1))
    if chat_rows:
        parts.append("\n## 片内弹幕与 SC 摘要\n")
        for r in _select_challenge_chat_rows(chat_rows, items, cues):
            ts = r.get("t_s", r.get("offset_s"))
            prefix = f"[{float(ts):.1f}s] " if isinstance(ts, (int, float)) and not isinstance(ts, bool) else ""
            parts.append(f"- {prefix}{r.get('text', '')}")
    parts.append("\n## 待处理质询单\n")
    payload: list[JsonObject] = []
    for it in items:
        cid = it.challenge_id
        objs = it.objects_by_id
        entry: JsonObject = {
            "challenge_id": cid,
            "cues": list(it.cues),
            "current_text": it.current_text,
            "allow_rewrite": it.allow_rewrite,
        }
        if it.bindings:
            p_list: list[JsonValue] = []
            for b in it.bindings:
                also_raw = b.get("also")
                also_ids = also_raw if isinstance(also_raw, list) else []
                p_list.append({
                    "token": b.get("before") or b.get("token"),
                    "kept_reason": b.get("kept"),
                    "primary_object": objs.get(str(b.get("object") or ""), {"id": b.get("object")}),
                    "competing_objects": [objs.get(str(oid), {"id": oid}) for oid in also_ids],
                })
            entry["pronoun_challenges"] = p_list
        if it.doubts:
            d_list: list[JsonValue] = [
                {
                    "doubt_id": d.get("id"),
                    "confidence": d.get("confidence"),
                    "readings": d.get("readings") or {},
                    "noun_questions": d.get("noun_questions") or [],
                    "vote_conflicts": d.get("vote_conflicts") or [],
                    "nearby_chat": d.get("nearby_chat") or [],
                }
                for d in it.doubts
            ]
            entry["doubt_challenges"] = d_list
        if not for_reviewer and cid in prior_critiques:
            entry["previous_round_rejection"] = prior_critiques[cid]
        if for_reviewer and proposals and cid in proposals:
            p = proposals[cid]
            ev_json: list[JsonValue] = [cast("JsonValue", dict(e)) for e in p.get("evidence", [])]
            entry["responder_proposal"] = {
                "action": p.get("action", ""),
                "rewritten_text": writing_canon.join_lines(str(p.get("wrapped_text", ""))) if p.get("action") == "rewrite" else "",
                "harmless_category": p.get("harmless_category", ""),
                "explanation": p.get("explanation", ""),
                "evidence": ev_json,
            }
        payload.append(entry)
    parts.append(json.dumps(payload, ensure_ascii=False, indent=2))
    return "\n".join(parts)


def _run_challenge_rounds(
    ctx: Ctx,
    *,
    call_prefix: str,
    items: Sequence[ChallengeItem],
    cues: Sequence[TrackCue],
    max_rounds: int,
) -> tuple[dict[str, ApprovedDecision], list[JsonObject], list[CpaEvent], str, str]:
    flat_cues = [writing_canon.join_lines(str(c["text"])) for c in cues]
    c_rows = cast("Sequence[Mapping[str, JsonValue]]", chat_window.rows(ctx.clip_dir))
    chat_texts = [str(r.get("text") or "") for r in c_rows if r.get("text")]

    approved: dict[str, ApprovedDecision] = {}
    critiques: dict[str, str] = {}
    audit_rounds: list[JsonObject] = []
    cpa_events: list[CpaEvent] = []

    pending = list(items)
    for rnd in range(1, max_rounds + 1):
        if not pending:
            break
        ans_prompt = step_io._render(ANSWER_PROMPT) + "\n\n" + _format_materials(
            pending, flat_cues, cues, c_rows, critiques, for_reviewer=False
        )
        ans_rec = step_io._ask_cpa(
            ctx, f"{call_prefix}-answer-r{rnd}", ans_prompt, purpose=ANSWER_PURPOSE, json_object=True
        )
        cpa_events.append(ans_rec)
        if not step_io._cpa_ok(ans_rec):
            return {}, audit_rounds, cpa_events, "SEMANTIC_CHALLENGE_SUSPENDED", f"semantic-challenge CPA 调用失败: {ans_rec.get('error') or ans_rec.get('rc')}"
        try:
            ans_obj = _json_object_from_text(str(ans_rec.get("response_text") or ""))
        except ValueError as exc:
            step_io._mark_unparseable_rejected(ans_rec)
            return {}, audit_rounds, cpa_events, "CPA_RESPONSE_UNPARSEABLE", f"semantic-challenge JSON 解析失败: {exc}"

        raw_answers = ans_obj.get("answers") if isinstance(ans_obj, Mapping) else None
        by_id: dict[str, JsonObject] = {}
        if isinstance(raw_answers, list):
            for row in raw_answers:
                if isinstance(row, dict) and row.get("challenge_id"):
                    by_id[str(row["challenge_id"])] = row

        valid_proposals: dict[str, ApprovedDecision] = {}
        round_items: JsonObject = {}

        for it in pending:
            cid = it.challenge_id
            ans = by_id.get(cid)
            if not ans:
                critiques[cid] = "上一轮漏答了该 challenge_id"
                round_items[cid] = {"status": "missing_answer"}
                continue
            action = str(ans.get("action") or "").strip()
            if action == "hold":
                approved[cid] = {"action": "hold", "explanation": str(ans.get("explanation") or "").strip()}
                round_items[cid] = {"action": "hold", "status": "held_by_responder"}
                continue
            if action == "explain_harmless":
                cat = str(ans.get("harmless_category") or "context_harmless").strip() or "context_harmless"
                expl = str(ans.get("explanation") or "").strip()
                if not expl:
                    critiques[cid] = "explain_harmless 必须写出具体的语境判断理由（explanation）"
                    round_items[cid] = {"action": action, "status": "mechanical_reject", "why": critiques[cid]}
                    continue
                ok_ev, why_ev, clean_ev = _verify_evidence(ans.get("evidence"), flat_cues, chat_texts)
                if not ok_ev:
                    critiques[cid] = why_ev
                    round_items[cid] = {"action": action, "status": "mechanical_reject", "why": why_ev}
                    continue
                valid_proposals[cid] = {
                    "action": "explain_harmless",
                    "harmless_category": cat,
                    "explanation": expl,
                    "evidence": clean_ev,
                    "wrapped_text": "",
                }
            elif action == "rewrite":
                ok_rw, why_rw, wrapped = _validate_rewrite(it, str(ans.get("rewritten_text") or ""), cues)
                if not ok_rw:
                    critiques[cid] = why_rw
                    round_items[cid] = {"action": action, "status": "mechanical_reject", "why": why_rw}
                    continue
                valid_proposals[cid] = {
                    "action": "rewrite",
                    "harmless_category": "",
                    "explanation": str(ans.get("explanation") or "").strip(),
                    "evidence": [],
                    "wrapped_text": wrapped,
                }
            else:
                critiques[cid] = f"未知的 action={action!r}"
                round_items[cid] = {"action": action, "status": "mechanical_reject", "why": critiques[cid]}

        if valid_proposals:
            to_review = [it for it in pending if it.challenge_id in valid_proposals]
            trial_flat = list(flat_cues)
            for it in to_review:
                p = valid_proposals[it.challenge_id]
                if p.get("action") == "rewrite":
                    trial_flat[it.cues[0] - 1] = writing_canon.join_lines(str(p.get("wrapped_text", "")))
            rev_prompt = step_io._render(REVIEW_PROMPT) + "\n\n" + _format_materials(
                to_review, trial_flat, cues, c_rows, {}, for_reviewer=True, proposals=valid_proposals
            )
            rev_rec = step_io._ask_cpa(
                ctx, f"{call_prefix}-review-r{rnd}", rev_prompt, purpose=REVIEW_PURPOSE, json_object=True
            )
            cpa_events.append(rev_rec)
            if not step_io._cpa_ok(rev_rec):
                return {}, audit_rounds, cpa_events, "SEMANTIC_CHALLENGE_SUSPENDED", f"semantic-challenge-review CPA 调用失败: {rev_rec.get('error') or rev_rec.get('rc')}"
            try:
                rev_obj = _json_object_from_text(str(rev_rec.get("response_text") or ""))
            except ValueError as exc:
                step_io._mark_unparseable_rejected(rev_rec)
                return {}, audit_rounds, cpa_events, "CPA_RESPONSE_UNPARSEABLE", f"semantic-challenge-review JSON 解析失败: {exc}"

            raw_reviews = rev_obj.get("reviews") if isinstance(rev_obj, Mapping) else None
            rev_by_id: dict[str, JsonObject] = {}
            if isinstance(raw_reviews, list):
                for row in raw_reviews:
                    if isinstance(row, dict) and row.get("challenge_id"):
                        rev_by_id[str(row["challenge_id"])] = row

            for it in to_review:
                cid = it.challenge_id
                prop = valid_proposals[cid]
                rev = rev_by_id.get(cid)
                if not rev:
                    critiques[cid] = "独立复议漏评该条目"
                    round_items[cid] = {"action": prop.get("action", ""), "status": "review_missing"}
                    continue
                ind = rev.get("independent_reading")
                ind_map = ind if isinstance(ind, Mapping) else {}
                confusable = ind_map.get("distinct_people_confusable") is not False if "distinct_people_confusable" in ind_map else True
                stance_bad = ind_map.get("stance_changed") is not False if "stance_changed" in ind_map else True
                referent = str(ind_map.get("referent_or_role") or "").strip()
                verdict = str(rev.get("verdict") or "").strip()
                note = str(rev.get("critique") or "").strip()

                if verdict == "approve" and not confusable and not stance_bad and referent and note:
                    reading: ReviewerReading = {
                        "referent_or_role": referent,
                        "distinct_people_confusable": False,
                        "stance_changed": False,
                    }
                    dec: ApprovedDecision = {
                        **prop,
                        "reviewer_reading": reading,
                        "reviewer_critique": note,
                        "round": rnd,
                    }
                    approved[cid] = dec
                    round_items[cid] = {"action": prop.get("action", ""), "status": "approved", "round": rnd, "critique": note}
                else:
                    why_rej = note or "独立复议判定仍存在人物混淆或语义偏移风险"
                    if verdict == "approve" and (confusable or stance_bad or not referent):
                        why_rej = f"独立复议盲判字段未通过机械一致性核验（confusable={confusable}, stance_changed={stance_bad}）: {why_rej}"
                    critiques[cid] = why_rej
                    round_items[cid] = {"action": prop.get("action", ""), "status": "rejected_by_reviewer", "critique": why_rej}

        audit_rounds.append({"round": rnd, "items": round_items})
        pending = [it for it in pending if it.challenge_id not in approved]

    return approved, audit_rounds, cpa_events, "", ""
