"""Pre-burn semantic challenge orchestration, trim/revise attestation carry, and Step 9 edit hook."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from src.autoslice.base.cpa_gemini_client import JsonObject, JsonValue
from src.autoslice.knowledge.knowledge_graph import Graph

from . import (
    chat_window,
    doubt_policy,
    entity_pronoun as ep,
    entity_settle,
    semantic_challenge_round as scr,
    spelling_doubts,
    step_io,
    subtitle_track as st,
    writing_canon,
)
from .runner import Ctx, StepOutcome
from .srt_text import parse_srt

if TYPE_CHECKING:
    from .state import CpaEvent
    from .step_import import ImportRecord
    from .subtitle_track import DoubtTime, TrackCue


class ReviewEditLog(TypedDict):
    cpa: list[CpaEvent]
    skipped: list[str]


LookupFn = Callable[[entity_settle.Obj, Sequence[str]], list[entity_settle.Evidence]]
MAX_ROUNDS = scr.MAX_ROUNDS
def _pronoun_attest_key(cue_no: int, ordinal_in_cue: int, before: str, sentence: str) -> tuple[int, int, str, str]:
    return (cue_no, ordinal_in_cue, before, sentence)


def _stamp_binding_attestations(bindings: Sequence[JsonObject], attested_keys: Mapping[tuple[int, int, str, str], JsonObject]) -> int:
    per_cue_ord: dict[int, int] = {}
    stamped = 0
    for b in bindings:
        cue_no = scr._as_int(b.get("cue"))
        ord_idx = per_cue_ord.get(cue_no, 0)
        per_cue_ord[cue_no] = ord_idx + 1
        tok = str(b.get("before") or b.get("token") or "")
        sent = str(b.get("sentence") or "")
        meta = attested_keys.get(_pronoun_attest_key(cue_no, ord_idx, tok, sent)) or attested_keys.get(_pronoun_attest_key(cue_no, ord_idx, "*", sent))
        if meta:
            b["attested_harmless"] = True
            b["attestation"] = meta
            stamped += 1
    return stamped


def _refresh_playbook_accounting(clip_dir: Path, doubts: Sequence[JsonObject], cleared_count: int) -> None:
    acc_path = clip_dir / "subs/playbook-accounting.json"
    if not acc_path.is_file():
        return
    try:
        doc = json.loads(acc_path.read_text(encoding="utf-8"))
    except ValueError:
        return
    if not isinstance(doc, dict):
        return
    remaining_holds = doubt_policy.holds(cast("Sequence[doubt_policy.DecisionView]", doubts))
    doc["holds"] = [
        {"id": d.get("id"), "text": d.get("final_text"), "current": d.get("current")}
        for d in remaining_holds
    ]
    doc["semantic_challenge_cleared"] = cleared_count
    step_io._write_atomic(acc_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")


def _inherit_verbatim_attestations(ctx: Ctx) -> None:
    """Carry over `attested_harmless` pronoun stamps from a verbatim trim parent (`import/entity_settle.json`) for
    sentences that survived word-for-word, making zero extra CPA calls.
    If identical sentences appear multiple times in the parent clip with mixed verdicts (one attested, one unattested),
    refuses blind inheritance for that key so an unattested duplicate can never be cross-stamped."""
    src_path = ctx.clip_dir / "import/entity_settle.json"
    dst_path = ctx.clip_dir / "subs/entity_settle.json"
    if not src_path.is_file() or not dst_path.is_file():
        return
    src_rec = json.loads(src_path.read_text(encoding="utf-8"))
    dst_rec = json.loads(dst_path.read_text(encoding="utf-8"))
    if not isinstance(src_rec, dict) or not isinstance(dst_rec, dict):
        return
    per_key: dict[tuple[int, str, str], list[JsonObject | None]] = {}
    for b in entity_settle.active_bindings(src_rec):
        token = str(b.get("before") or b.get("token") or "")
        if b.get("state") == entity_settle.OPEN and b.get("affects_meaning") and not ep.is_plural(token):
            key = (scr._as_int(b.get("ordinal"), 1), token, str(b.get("sentence") or ""))
            att = b.get("attestation")
            per_key.setdefault(key, []).append(att if (b.get("attested_harmless") and isinstance(att, dict)) else None)

    safe_queues: dict[tuple[int, str, str], list[JsonObject]] = {
        k: [m for m in metas if m is not None]
        for k, metas in per_key.items()
        if metas and all(m is not None for m in metas)
    }
    if not safe_queues:
        return
    final_p = ctx.clip_dir / "subs/final.srt"
    dst_flat = [writing_canon.join_lines(str(c["text"])) for c in st.parse_blocks(final_p.read_text(encoding="utf-8"))] if final_p.is_file() else []
    dst_chat = [str(r.get("text") or "") for r in chat_window.rows(ctx.clip_dir) if r.get("text")]
    stamped = False
    dst_bindings = dst_rec.get("bindings")
    if isinstance(dst_bindings, list):
        for b in dst_bindings:
            if not isinstance(b, dict):
                continue
            tok = str(b.get("before") or b.get("token") or "")
            if not (b.get("state") == entity_settle.OPEN and b.get("affects_meaning") and not ep.is_plural(tok)):
                continue
            key = (scr._as_int(b.get("ordinal"), 1), tok, str(b.get("sentence") or ""))
            q = safe_queues.get(key)
            if q:
                meta = q.pop(0)
                ev = meta.get("evidence")
                if isinstance(ev, list) and ev and dst_flat:
                    ev_ok = all(
                        isinstance(e, Mapping)
                        and len(str(e.get("quote") or "").strip()) >= 2
                        and (
                            any(str(e["quote"]).strip() in s for s in dst_flat)
                            if e.get("kind") == "cue"
                            else any(str(e["quote"]).strip() in s for s in dst_chat)
                        )
                        for e in ev
                    )
                    if not ev_ok:
                        continue
                b["attested_harmless"] = True
                b["attestation"] = {**meta, "inherited": True}
                stamped = True
    if stamped:
        entity_settle.save(ctx.clip_dir, dst_rec)


def _clear_doubt_noun_conflicts(d: JsonObject) -> None:
    d["affects_meaning"] = False
    nqs = d.get("noun_questions")
    if isinstance(nqs, list):
        for q in nqs:
            if isinstance(q, dict):
                q["affects_meaning"] = False
    vcs = d.get("vote_conflicts")
    if isinstance(vcs, list) and vcs:
        kept = [c for c in vcs if not (isinstance(c, Mapping) and c.get("from_noun_question"))]
        if not kept:
            d.pop("vote_conflicts", None)
            d.pop("vote_pending", None)
        else:
            d["vote_conflicts"] = kept
            d["vote_pending"] = not spelling_doubts.vote_is_homophone(dict(d))


def _meta_to_json(cid: str, res: scr.ApprovedDecision) -> JsonObject:
    ev_list: list[JsonValue] = [cast("JsonValue", dict(e)) for e in res.get("evidence", [])]
    rd = res.get("reviewer_reading")
    rd_json: JsonValue = cast("JsonValue", dict(rd)) if isinstance(rd, Mapping) else {}
    return {
        "challenge_id": cid,
        "category": res.get("harmless_category", ""),
        "explanation": res.get("explanation", ""),
        "evidence": ev_list,
        "reviewer_reading": rd_json,
        "reviewer_critique": res.get("reviewer_critique", ""),
        "round": res.get("round", 1),
    }


def settle_step3(
    ctx: Ctx,
    outcome: StepOutcome,
    *,
    imported: ImportRecord | None,
    graph: Graph,
    lookup: LookupFn | None = None,
) -> StepOutcome:
    """Run the pre-burn semantic challenge & independent skeptical review loop at the end of Step 3."""
    if not outcome.ok:
        return outcome
    if imported is not None:
        if imported.get("verbatim"):
            _inherit_verbatim_attestations(ctx)
        return outcome

    final_path = ctx.clip_dir / "subs/final.srt"
    doubts_path = ctx.clip_dir / "subs/doubts.json"
    es_path = ctx.clip_dir / "subs/entity_settle.json"
    save_path = ctx.clip_dir / "subs/semantic_challenge.json"
    if not final_path.is_file():
        return outcome

    orig_srt_text = final_path.read_text(encoding="utf-8")
    cues = st.parse_blocks(orig_srt_text)
    flat_cues = [writing_canon.join_lines(str(c["text"])) for c in cues]
    raw_doubts: JsonValue = json.loads(doubts_path.read_text(encoding="utf-8")) if doubts_path.is_file() else []
    doubts: list[JsonObject] = []
    if isinstance(raw_doubts, list):
        doubts = [d for d in raw_doubts if isinstance(d, dict)]
    elif isinstance(raw_doubts, dict) and isinstance(raw_doubts.get("doubts"), list):
        doubts = [d for d in cast("list[JsonValue]", raw_doubts["doubts"]) if isinstance(d, dict)]
    raw_es: JsonValue = json.loads(es_path.read_text(encoding="utf-8")) if es_path.is_file() else None
    es_record: JsonObject | None = raw_es if isinstance(raw_es, dict) else None

    from .lane_rules import primary_asr_srt_path
    bcut_srt_path = primary_asr_srt_path(ctx.clip_dir)
    bcut_cues = parse_srt(bcut_srt_path.read_text(encoding="utf-8")) if bcut_srt_path.is_file() else []
    clip = step_io._clip(ctx)
    doubt_to_finals = st.doubt_finals(cast("Sequence[DoubtTime]", doubts), cues, bcut_cues, int(clip.get("start_ms") or 0))

    copied_cues = set(writing_canon._copied_positions(ctx.clip_dir, cues).keys())
    locked_cues = set(entity_settle.human_cues(ctx, imported, cues))
    for did in scr._reviewer_label_doubt_ids(ctx, doubts):
        locked_cues.update(doubt_to_finals.get(did, ()))
    no_rewrite_cues = locked_cues | copied_cues

    items = scr._collect_items(
        flat_cues=flat_cues,
        doubts=doubts,
        doubt_to_finals=doubt_to_finals,
        es_record=es_record,
        locked_cues=locked_cues,
        no_rewrite_cues=no_rewrite_cues,
    )
    if not items:
        save_path.unlink(missing_ok=True)
        return outcome

    approved, audit_rounds, cpa_events, fail_code, err = scr._run_challenge_rounds(
        ctx, call_prefix="semantic-challenge", items=items, cues=cues, max_rounds=MAX_ROUNDS
    )
    if err:
        return step_io._fail(
            fail_code or "SEMANTIC_CHALLENGE_SUSPENDED",
            err,
            cpa=[*outcome.cpa, *cpa_events],
            process=outcome.process,
        )

    rewritten_cues: set[int] = set()
    cleared_doubts = 0
    attested_by_slot: list[tuple[int, int, str, JsonObject]] = []
    process_notes: list[str] = []

    all_ord_by_obj_id: dict[int, int] = {}
    if es_record and isinstance(es_record.get("bindings"), list):
        per_cue_ord: dict[int, int] = {}
        for b in cast("list[JsonValue]", es_record["bindings"]):
            if isinstance(b, dict):
                c_no = scr._as_int(b.get("cue"))
                o_idx = per_cue_ord.get(c_no, 0)
                per_cue_ord[c_no] = o_idx + 1
                all_ord_by_obj_id[id(b)] = o_idx

    for it in items:
        cid = it.challenge_id
        res = approved.get(cid)
        if not res or res.get("action") == "hold":
            process_notes.append(f"语义质询保留挂起：句{','.join(str(c) for c in it.cues)}（{cid}）未通过双模型消警，维持原阻塞/复听")
            continue

        if res.get("action") == "rewrite":
            cue_no = it.cues[0]
            cues[cue_no - 1]["text"] = str(res.get("wrapped_text", ""))
            new_flat = writing_canon.join_lines(str(res.get("wrapped_text", "")))
            flat_cues[cue_no - 1] = new_flat
            rewritten_cues.add(cue_no)
            rw_meta = {**_meta_to_json(cid, res), "action": "rewrite"}
            for b in it.bindings:
                c_no = scr._as_int(b.get("cue"))
                o_idx = all_ord_by_obj_id.get(id(b), 0)
                attested_by_slot.append((c_no, o_idx, "*", rw_meta))
            for d in it.doubts:
                d["final_text"] = new_flat
                if d.get("state") == "KEEP" and new_flat != str(d.get("current") or ""):
                    d["state"] = "ADOPT"
                _clear_doubt_noun_conflicts(d)
                d["semantic_challenge"] = {
                    "id": cid,
                    "action": "rewrite",
                    "round": res.get("round", 1),
                    "reviewer": res.get("reviewer_critique", ""),
                }
                cleared_doubts += 1
            process_notes.append(f"语义质询改写通过：句{cue_no}（第{res.get('round', 1)}轮经独立复议签字）")

        elif res.get("action") == "explain_harmless":
            meta = _meta_to_json(cid, res)
            for b in it.bindings:
                c_no = scr._as_int(b.get("cue"))
                o_idx = all_ord_by_obj_id.get(id(b), 0)
                attested_by_slot.append((c_no, o_idx, str(b.get("before") or b.get("token") or ""), meta))
            for d in it.doubts:
                _clear_doubt_noun_conflicts(d)
                d["semantic_challenge"] = meta
                cleared_doubts += 1
            process_notes.append(
                f"语义质询解释放行：句{','.join(str(c) for c in it.cues)}（{res.get('harmless_category', '')}，第{res.get('round', 1)}轮经独立复议核准）"
            )

    outcome.cpa.extend(cpa_events)

    touched_cues = set(rewritten_cues)
    es_mutated_cues: set[int] = set()
    if rewritten_cues:
        step_io._write_atomic(final_path, st.format_blocks(cues, labels=True))
        outcome = writing_canon.settle_step3(ctx, outcome, verbatim=False)
        if not outcome.ok:
            step_io._write_atomic(final_path, orig_srt_text)
            return outcome
        cues = st.parse_blocks(final_path.read_text(encoding="utf-8"))
        flat_cues = [writing_canon.join_lines(str(c["text"])) for c in cues]

    stamped_count = 0
    if es_record is not None:
        if rewritten_cues:
            defaults = ep.load_class_defaults(step_io.PKG_ROOT)
            try:
                res_es = entity_settle.settle(
                    ctx,
                    flat_cues,
                    entity_settle.object_table(ctx, flat_cues, graph),
                    defaults,
                    lookup=lookup,
                    human=entity_settle.human_cues(ctx, imported, cues),
                    graph=graph,
                    read=entity_settle.readings(ctx.clip_dir, cues),
                    senders=chat_window.senders(ctx.clip_dir),
                )
                changed_es = [n for n, (was, now) in enumerate(zip(flat_cues, res_es.texts, strict=True)) if was != now]
                wrapped_es = {n: writing_canon._wrap(res_es.texts[n], n + 1) for n in changed_es}
            except entity_settle.EntitySettleFailed as exc:
                step_io._write_atomic(final_path, orig_srt_text)
                return entity_settle.suspended(ctx, exc, outcome)
            except writing_canon.WritingCanonFailed as exc:
                step_io._write_atomic(final_path, orig_srt_text)
                entity_settle.save(
                    ctx.clip_dir,
                    {
                        "schema": entity_settle.SCHEMA,
                        "version": entity_settle.RECORD_VERSION,
                        "status": "suspended",
                        "objects": [],
                        "bindings": [],
                        "changes": [],
                        "questions": [],
                        "calls": [],
                        "error": exc.detail,
                    },
                )
                return step_io._fail(entity_settle.FAILED, exc.detail, cpa=outcome.cpa, process=outcome.process)
            for n, lines in wrapped_es.items():
                cues[n]["text"] = "\n".join(lines)
                touched_cues.add(n + 1)
                es_mutated_cues.add(n + 1)
            if changed_es:
                step_io._write_atomic(final_path, st.format_blocks(cues, labels=True))
                flat_cues = [writing_canon.join_lines(str(c["text"])) for c in cues]
            outcome.cpa.extend(res_es.cpa)
            es_record = cast("JsonObject", res_es.record)

        if attested_by_slot and isinstance(es_record.get("bindings"), list):
            attested_pronouns: dict[tuple[int, int, str, str], JsonObject] = {
                _pronoun_attest_key(c_no, o_idx, tok, flat_cues[c_no - 1]): meta
                for c_no, o_idx, tok, meta in attested_by_slot
                if (1 <= c_no <= len(flat_cues))
                and (c_no not in es_mutated_cues)
                and (tok == "*" or c_no not in touched_cues)
            }
            es_bindings = [b for b in cast("list[JsonValue]", es_record["bindings"]) if isinstance(b, dict)]
            stamped_count = _stamp_binding_attestations(es_bindings, attested_pronouns)

        entity_settle.save(ctx.clip_dir, dict(es_record))
        outcome.process[:] = [ln for ln in outcome.process if not ln.startswith("实体定案")]
        outcome.process.extend(entity_settle.process_lines(dict(es_record)))

    if touched_cues:
        for d in doubts:
            did = str(d.get("id") or "")
            owned = [n for n in doubt_to_finals.get(did, []) if 1 <= n <= len(flat_cues)]
            if owned and any(n in touched_cues for n in owned):
                d["final_text"] = flat_cues[owned[0] - 1] if len(owned) == 1 else " / ".join(flat_cues[n - 1] for n in owned)
                if d.get("state") == "KEEP" and d["final_text"] != str(d.get("current") or ""):
                    d["state"] = "ADOPT"

    if doubts_path.is_file() and (cleared_doubts or touched_cues):
        doubts_json: list[JsonValue] = [cast("JsonValue", d) for d in doubts]
        out_doubts: JsonValue = doubts_json if isinstance(raw_doubts, list) else {**(raw_doubts if isinstance(raw_doubts, dict) else {}), "doubts": doubts_json}
        step_io._write_atomic(doubts_path, json.dumps(out_doubts, ensure_ascii=False, indent=2) + "\n")
        _refresh_playbook_accounting(ctx.clip_dir, doubts, cleared_doubts)

    rounds_json: list[JsonValue] = [cast("JsonValue", r) for r in audit_rounds]
    rewritten_json: list[JsonValue] = [c for c in sorted(rewritten_cues)]
    audit_doc: JsonObject = {
        "version": 1,
        "challenges": len(items),
        "approved": len([r for r in approved.values() if r.get("action") != "hold"]),
        "rewritten_cues": rewritten_json,
        "cleared_doubts": cleared_doubts,
        "attested_pronouns": stamped_count,
        "rounds": rounds_json,
    }
    step_io._write_atomic(save_path, json.dumps(audit_doc, ensure_ascii=False, indent=2) + "\n")

    outcome.products["final_srt"] = str(final_path)
    outcome.products["semantic_challenge"] = str(save_path)
    outcome.process.extend(process_notes)
    return outcome


def attest_review_edits(
    ctx: Ctx,
    edited: Mapping[int, TrackCue],
    track: Sequence[TrackCue],
    changed: ReviewEditLog,
) -> None:
    """Step 9 companion hook (`allow_rewrite=False`): if a Step 9 review rewrite introduced an `OPEN` singular pronoun,
    give Responder + Independent Reviewer 1 round to attest `explain_harmless` without mutating text after `guard_unheard_review_edits`."""
    es_path = ctx.clip_dir / "subs/entity_settle.json"
    if not edited or not es_path.is_file():
        return
    record = json.loads(es_path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        return
    reviews = record.get("review")
    if not isinstance(reviews, list) or not reviews:
        return
    latest = reviews[-1]
    if not isinstance(latest, dict):
        return
    raw_cues = latest.get("cues")
    numbers = {scr._as_int(c) for c in (raw_cues if isinstance(raw_cues, list) else [])} & set(edited.keys())
    cues: list[TrackCue] = [
        cast("TrackCue", {
            **c,
            "text": str((edited[i] if i in edited else c)["text"]),
        })
        for i, c in enumerate(track, 1)
    ]
    flat_cues = [writing_canon.join_lines(str(c["text"])) for c in cues]
    objects_by_id: dict[str, JsonObject] = {}
    raw_objs = record.get("objects")
    if isinstance(raw_objs, list):
        for o in raw_objs:
            if isinstance(o, dict) and o.get("id"):
                objects_by_id[str(o["id"])] = o

    latest_bindings_raw = latest.get("bindings")
    latest_bindings: list[JsonObject] = [
        b for b in (latest_bindings_raw if isinstance(latest_bindings_raw, list) else []) if isinstance(b, dict)
    ]
    blocking_by_cue: dict[int, list[JsonObject]] = {}
    for b in latest_bindings:
        cue_no = scr._as_int(b.get("cue"))
        if cue_no in numbers and entity_settle._binding_blocks(b, current_sentence=flat_cues[cue_no - 1]):
            blocking_by_cue.setdefault(cue_no, []).append(b)
    if not blocking_by_cue:
        return

    items = [
        scr.ChallengeItem(
            challenge_id=f"rvh{idx:03d}",
            cues=[cue_no],
            current_text=flat_cues[cue_no - 1],
            allow_rewrite=False,
            bindings=bs,
            doubts=[],
            objects_by_id=objects_by_id,
        )
        for idx, (cue_no, bs) in enumerate(sorted(blocking_by_cue.items()), 1)
    ]
    call_idx = len(reviews)
    approved, _rounds, cpa_events, _code, err = scr._run_challenge_rounds(
        ctx, call_prefix=f"semantic-challenge-edit-{call_idx}", items=items, cues=cues, max_rounds=1,
    )
    changed["cpa"].extend(step_io._log(c) for c in cpa_events)
    if err or not approved:
        return

    per_cue_ord: dict[int, int] = {}
    ord_map: dict[int, int] = {}
    for b in latest_bindings:
        c_no = scr._as_int(b.get("cue"))
        o_idx = per_cue_ord.get(c_no, 0)
        per_cue_ord[c_no] = o_idx + 1
        ord_map[id(b)] = o_idx

    attested: dict[tuple[int, int, str, str], JsonObject] = {}
    for it in items:
        res = approved.get(it.challenge_id)
        if res and res.get("action") == "explain_harmless":
            meta = _meta_to_json(it.challenge_id, res)
            for b in it.bindings:
                c_no = scr._as_int(b.get("cue"))
                key = _pronoun_attest_key(c_no, ord_map.get(id(b), 0), str(b.get("before") or b.get("token") or ""), str(b.get("sentence") or ""))
                attested[key] = meta
            changed["skipped"].append(f"句{it.cues[0]}语义质询复议放行（{res.get('harmless_category', '')}）")

    if attested:
        _stamp_binding_attestations(latest_bindings, attested)
        entity_settle.save(ctx.clip_dir, record)
