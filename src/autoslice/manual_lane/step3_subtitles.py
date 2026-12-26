"""Step 3 body: ASR, listening witnesses, doubts, CPA adjudication (variant C is variant_c.py).

Split out of stage_impl.py (TASK-13); stage_impl re-exports every name, so callers and tests keep
`stage_impl.<name>`.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, TypedDict, cast

from . import recogniser_witness, text_overlap
from . import (
    doubt_policy,
    entity_lookup,
    entity_settle,
    evidence_attach,
    game_sound,
    gates,
    knowledge_observe,
    lane_lines,
    name_consistency,
    parallel,
    read_aloud_copy,
    sound_events,
    step3_materials,
    variant_c,
    work_lookup,
    writing_canon,
)
from .adapters import remote_python
from .layout import layout
from .runner import Ctx, StepOutcome
from .srt_text import SrtCue, _context_lines, parse_srt
from .state import TRANSCRIPT_CUT_MISMATCH as TRANSCRIPT_CUT_MISMATCH, is_recut_pending
from .step3_adjudicate import (
    STRICT_RULES,
    _adjudicate_all,
    _attach_work_lookups,
    _corrected_cues,
    _lookup_process,
    adjudicate_mode,
    resolve_concatenation,
)
from .step3_doubts import (
    decided_doubt,
    doubt_entry,
    evidence_extra,
    gated_outcome,
    lone_and_holds,
    state_counts,
    write_subtitles,
)
from .step3_evidence import (
    LAST_LISTEN_STATS,
    _asr_witnesses,
    _audio_attach_line,
    _audio_lines,
    _danmaku_lines,
    _evidence_for_cue,
    _evidence_process,
    _reviewer_final,
    _listen_pass,
    reviewer_label_rows,
    listen_windows,
    upload_listen_tools,
)
from .step4_speaker import _mixed_by_cue, _speaker_chunks
from .step_import import _step3_import, imported
from .step_io import REMOTE_TOOLS, _ask_cpa, _clip, _fail, _local, _run_remote, linked_session, two_speaker_doubts
from .transcript_cut_guard import transcript_cut_guard, transcript_cut_mismatch

if TYPE_CHECKING:
    from .state import ClipInfo, CpaEvent
    from .step3_evidence import CueEvidence, MaintainerLabel, MaintainerSection


class SortedCues(TypedDict):
    doubts: list[doubt_policy.FinalDoubt]
    维护者: list[doubt_policy.FinalDoubt]
    no_vote: list[int]
    auto_keep: list[doubt_policy.FinalDoubt]
    read_aloud: list[int]


def step3_subtitles(ctx: Ctx) -> StepOutcome:
    """Step 3 for every adjudication mode, then the words of subs/final.srt written in the table's canonical form
    (writing_canon: an imported push too; a verbatim push takes over its source clip's verdicts).  Before that, on the
    lane's own subtitles, each reading of a chat record made its own sentence and copied as the record has it
    (read_aloud_copy) and the game's or the software's own words taken out (game_sound, U469).  Then every pronoun settled
    (entity_settle: a glyph is written only for one specific object whose gender has a source; the sentences a person decided
    in an import keep their own), and the sounds worth watching that are no words last (sound_events)."""
    rec = imported(ctx)
    outcome = _step3_decided(ctx)
    if outcome.ok:
        _chat_product(ctx, outcome.process)
        recogniser_witness.settle(ctx, outcome.process)     # a cloud recogniser asked and never heard in this clip: said, not silent
    if outcome.ok and not rec:      # an imported push is its own authority
        from . import arrival      # its letter times cut a reading from her own words (read_aloud_copy.own_sentences)

        read_aloud_copy.settle(ctx.clip_dir, outcome.process, lambda: arrival.clip_letters(ctx)[0])
        stop = game_sound.settle(ctx, outcome.process)
        if stop is not None:
            return dataclasses.replace(outcome, ok=False, reason=stop[0], note=stop[1])
    outcome = entity_settle.settle_step3(ctx, outcome, imported=rec, graph=knowledge_observe.graph(),
                                         lookup=entity_lookup.make(ctx))      # who each pronoun is: a glyph only with a source
    outcome = writing_canon.settle_step3(ctx, outcome, verbatim=bool(rec and rec.get("verbatim")))
    from . import semantic_challenge

    outcome = semantic_challenge.settle_step3(ctx, outcome, imported=rec, graph=knowledge_observe.graph(),
                                              lookup=entity_lookup.make(ctx))
    if outcome.ok and (why := transcript_cut_mismatch(ctx.clip_dir)):
        return dataclasses.replace(outcome, ok=False, reason=TRANSCRIPT_CUT_MISMATCH, note=why)
    if outcome.ok:          # beside the decided subtitles, which it does not change
        sound_events.settle(ctx, outcome.process)
    return outcome


def _chat_product(ctx: Ctx, process: list[str]) -> None:
    """danmaku/lines.json, the clip's chat on its clock, whichever way step 3 decided: the later steps read it (step 6's
    chat pool, trim_run's events).  An imported push never looked the chat up (11-18: no trim clip had it)."""
    if (ctx.clip_dir / "danmaku/lines.json").exists():
        return
    clip = ctx.state.data["clip"]
    try:
        _danmaku_lines(ctx, (clip["end_ms"] - clip["start_ms"]) / 1000)
    except (OSError, RuntimeError, ValueError) as exc:     # unknown, not empty: the later steps see no file
        process.append(f"- 本片弹幕读取失败，后面各步没有弹幕可用（{type(exc).__name__}: {str(exc)[:160]}）")


def _step3_decided(ctx: Ctx) -> StepOutcome:
    """The Gemini usage of the step (CPA ledger, read-only) goes to PROCESS on every exit path; above 500 000
    output+thinking tokens it writes a WARN line and never stops the step.  An imported push (state.imported) is step
    3's decided subtitles."""
    parallel.reset()          # the step's own account of its parallel calls (parallel_line reads it back)
    rec = imported(ctx)
    if rec:
        return _step3_import(ctx, rec)
    from . import compilation

    manifest = compilation.load_manifest(ctx.clip_dir)
    if manifest is not None and manifest.get("kind") == compilation.KIND_TRIM:


        return _fail("TRIM_WITHOUT_ORIGINAL_SUBTITLES",
                     "片中剪除的片要用原片定好的字幕（导入）；这条没有，不在剪过的片上重做字幕")
    adjudicate_mode()  # validate legacy mode even though unanchored single-speaker uses the agent
    from . import discover_guests

    discover_guests.sync_clip_session_before_step3(ctx)
    if (not linked_session(ctx.session) or step3_materials.linked_playbook_enabled()) and not reviewer_label_rows(ctx.state.data.get('reviewer_labels')):
        return _step3_body(ctx)   # per-call audio receipts, aggregate ledger read after the batch
    step_start = variant_c.now_iso()
    outcome = _step3_body(ctx)
    outcome.process.extend(variant_c.usage_lines(*variant_c.gemini_usage(ctx, step_start)))
    return outcome


FREE_ASR_TOOL = REMOTE_TOOLS / "free_asr_paced.py"
FREE_ASR_PROVIDERS = ("bcut", "jianying")
ASR_STAMP = "asr/interval.json"


def _asr_stamp(clip: ClipInfo) -> dict[str, str | int]:
    return {"source_name": str(clip["source_name"]), "start_ms": int(clip["start_ms"]), "end_ms": int(clip["end_ms"])}


def _asr_stamp_text(stamp: Mapping[str, str | int]) -> str:
    return json.dumps(stamp, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _stamp_from_output(stdout: str) -> dict[str, object] | None:
    for line in stdout.splitlines():
        if line.startswith("ASR_STAMP "):
            try:
                doc = json.loads(line.removeprefix("ASR_STAMP ").strip())
            except ValueError:
                return None
            if isinstance(doc, dict):
                return doc
    return None


def _has_nonempty_srt(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _asr_stamp_matches(clip_dir: Path, expected: dict[str, str | int]) -> bool | None:
    """Return True if `asr/interval.json` equals `expected`, None if missing, False if differing/corrupt."""
    stamp_path = clip_dir / ASR_STAMP
    if not stamp_path.is_file():
        return None
    try:
        doc = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(doc, dict)
            and doc.get("source_name") == expected["source_name"]
            and type(doc.get("start_ms")) is int and doc.get("start_ms") == expected["start_ms"]
            and type(doc.get("end_ms")) is int and doc.get("end_ms") == expected["end_ms"])


def _xasr_channel_hotwords() -> tuple[str, ...]:
    """Return channel hotwords for local_xasr if configured, or () when unavailable."""
    from src.autoslice import mai_hotwords

    repo_root = Path(__file__).resolve().parents[3]
    try:
        return mai_hotwords.channel_hotwords(repo_root)
    except (OSError, ValueError):
        return ()


def _write_roles_json(ctx: Ctx, pair: tuple[str, str], *, bcut_enabled: bool) -> None:
    roles_path = _local(ctx, "asr/roles.json")
    tmp = roles_path.with_name(f".{roles_path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps({"primary": pair[0], "secondary": pair[1], "bcut_enabled": bcut_enabled},
                   ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, roles_path)


def free_asr_body(rd: str, *, media: str | None = None,
                  providers: Sequence[str] | None = None,
                  stamp: Mapping[str, str | int] | None = None,
                  hotwords_path: str | None = None) -> tuple[str, int]:
    """The whole-clip ASR recognition on the media host, paced (U152; free_asr_paced.py).
    When `stamp` is supplied, the remote script itself checks `<rd>/asr/interval.json`: on mismatch or absence it
    removes stale provider outputs and writes the stamp before fetching only non-empty-missing providers."""
    from .lane_rules import resolve_asr_plan

    active_providers = tuple(resolve_asr_plan().step3_pair) if providers is None else tuple(providers)
    uses_local_xasr = any("local_xasr" in (tok.strip() for tok in p.split(",")) for p in active_providers)
    xasr_dir = (os.environ.get("FREE_ASR_XASR_MODEL_DIR") or layout().xasr_model_dir) if uses_local_xasr else ""
    xasr_env = f"FREE_ASR_XASR_MODEL_DIR={shlex.quote(xasr_dir)} " if xasr_dir else ""
    pace = layout().free_asr
    hw_opt = f" --hotwords {shlex.quote(hotwords_path)}" if hotwords_path else ""
    base_cmd = (f"{rd}/tools/free_asr_paced.py {media or f'{rd}/cut/cut.mp4'} {rd}/asr "
                f"{layout().free_asr_state_dir} "
                f"{pace.min_interval_s:g} {pace.rate_limit_cooldown_s:g} {pace.attempts} "
                f"{pace.rate_limit_attempts}{hw_opt}")
    if stamp is None:
        slots = [p.split(",", 1)[0].strip() for p in active_providers]
        body = (f"mkdir -p {rd}/asr {rd}/tools\n"
                + xasr_env + remote_python(f"{base_cmd} {' '.join(active_providers)}") + "\n"
                + "if " + " && ".join(f"test -s {rd}/asr/{s}.srt" for s in slots)
                + "; then echo ASR_OK; else echo ASR_MISSING; fi\n")
        return body, 3600 + int(pace.rate_limit_attempts * pace.rate_limit_cooldown_s)

    want_stamp = _asr_stamp_text(stamp)
    stale_names = tuple(dict.fromkeys((*FREE_ASR_PROVIDERS, "local_xasr", *(p.split(",", 1)[0].strip() for p in active_providers))))
    all_stale = " ".join(f"{rd}/asr/{p}.srt {rd}/asr/{p}.json" for p in stale_names)
    body = (f"mkdir -p {rd}/asr {rd}/tools\n"
            f"want_stamp={shlex.quote(want_stamp)}\n"
            f"stamp_file={shlex.quote(f'{rd}/{ASR_STAMP}')}\n"
            'if [ ! -f "$stamp_file" ] || [ "$(cat "$stamp_file" 2>/dev/null)" != "$want_stamp" ]; then\n'
            f"  rm -f {all_stale}\n"
            '  printf \'%s\\n\' "$want_stamp" > "$stamp_file"\n'
            "fi\n"
            'printf \'ASR_STAMP %s\\n\' "$want_stamp"\n'
            'missing=""\n'
            f"for p in {' '.join(active_providers)}; do\n"
            f'  if [ ! -s {shlex.quote(rd)}/asr/"$p".srt ]; then\n'
            '    missing="${missing:+$missing }$p"\n'
            "  fi\n"
            "done\n"
            'if [ -n "$missing" ]; then\n'
            "  " + xasr_env + remote_python(f"{base_cmd} $missing") + "\n"
            "fi\n"
            + "if " + " && ".join(f"test -s {rd}/asr/{p}.srt" for p in active_providers)
            + "; then echo ASR_OK; else echo ASR_MISSING; fi\n")
    return body, 3600 + int(pace.rate_limit_attempts * pace.rate_limit_cooldown_s)


def _fetch_provider_outputs(ctx: Ctx, rd: str, name: str) -> None:
    dest = _local(ctx, f"asr/{name}.srt")
    ctx.adapters.remote.get(f"{rd}/asr/{name}.srt", dest)
    if not _has_nonempty_srt(dest):
        dest.unlink(missing_ok=True)
        return
    from contextlib import suppress

    with suppress(Exception):
        ctx.adapters.remote.get(f"{rd}/asr/{name}.json", _local(ctx, f"asr/{name}.json"))


def _stage_xasr_hotwords(ctx: Ctx, rd: str, providers: Sequence[str]) -> str | None:
    if not any("local_xasr" in p.split(",") for p in providers):
        return None
    hw = _xasr_channel_hotwords()
    if not hw:
        return None
    local_hw = _local(ctx, "asr/hotwords.txt")
    local_hw.write_text("\n".join(hw) + "\n", encoding="utf-8")
    hw_remote = f"{rd}/tools/hotwords.txt"
    ctx.adapters.remote.put(local_hw, hw_remote)
    return hw_remote


def _refresh_cached_asr(ctx: Ctx, rd: str, pair: tuple[str, str], *, bcut_enabled: bool) -> None:
    from contextlib import suppress

    for name in pair:
        if not (ctx.clip_dir / f"asr/{name}.json").is_file():
            with suppress(Exception):
                ctx.adapters.remote.get(f"{rd}/asr/{name}.json", _local(ctx, f"asr/{name}.json"))
    _write_roles_json(ctx, pair, bcut_enabled=bcut_enabled)


def _fetch_free_asr(ctx: Ctx) -> StepOutcome | None:
    """Whole-clip primary + secondary ASR: accumulate non-empty outputs across attempts for the same remote/local
    interval stamp, reuse an unstamped legacy pair when no re-cut is pending, and restamp locally only after remote execution."""
    from .lane_rules import resolve_asr_plan

    plan = resolve_asr_plan()
    pair = plan.step3_pair
    rd = ctx.remote_dir
    expected = _asr_stamp(_clip(ctx))
    stamp_match = _asr_stamp_matches(ctx.clip_dir, expected)
    pending = is_recut_pending(ctx.state.data)
    if stamp_match is None and not pending and (
        all(_has_nonempty_srt(ctx.clip_dir / f"asr/{p}.srt") for p in pair)
        or (not (ctx.clip_dir / "asr/roles.json").is_file()
            and all(_has_nonempty_srt(ctx.clip_dir / f"asr/{p}.srt") for p in FREE_ASR_PROVIDERS))
    ):
        return None
    keep_existing = (stamp_match is True and not pending)
    if keep_existing:
        missing = [p for p in pair if not _has_nonempty_srt(ctx.clip_dir / f"asr/{p}.srt")]
        for name in missing:
            (ctx.clip_dir / f"asr/{name}.srt").unlink(missing_ok=True)
            (ctx.clip_dir / f"asr/{name}.json").unlink(missing_ok=True)
        if not missing:
            _refresh_cached_asr(ctx, rd, pair, bcut_enabled=plan.bcut_enabled)
            return None
        providers: tuple[str, ...] = tuple(missing)
    else:
        for name in dict.fromkeys((*FREE_ASR_PROVIDERS, "local_xasr", *pair)):
            (ctx.clip_dir / f"asr/{name}.srt").unlink(missing_ok=True)
            (ctx.clip_dir / f"asr/{name}.json").unlink(missing_ok=True)
        (ctx.clip_dir / ASR_STAMP).unlink(missing_ok=True)
        (ctx.clip_dir / "asr/roles.json").unlink(missing_ok=True)
        providers = pair
    ctx.adapters.remote.put(FREE_ASR_TOOL, f"{rd}/tools/free_asr_paced.py")
    hw_remote = _stage_xasr_hotwords(ctx, rd, providers)
    body, timeout = free_asr_body(rd, providers=providers, stamp=expected, hotwords_path=hw_remote)
    res = _run_remote(ctx, "s3-asr", body, timeout=timeout)
    remote_stamp = _stamp_from_output(res.stdout)
    if remote_stamp is not None and remote_stamp != expected:
        return _fail("ASR_MISSING_SOURCE", f"remote stamp mismatch: got={remote_stamp!r} want={expected!r}")
    if "ASR_OK" not in res.stdout:
        if remote_stamp == expected:
            _local(ctx, ASR_STAMP).write_text(_asr_stamp_text(expected) + "\n", encoding="utf-8")
        for name in providers:
            if f"FREE_ASR {name} OK" in res.stdout:
                _fetch_provider_outputs(ctx, rd, name)
        return _fail("ASR_MISSING_SOURCE", f"rc={res.rc} stdout={res.stdout[-200:]} stderr={res.stderr[-300:]}")
    for name in providers:
        _fetch_provider_outputs(ctx, rd, name)
    if not all(_has_nonempty_srt(ctx.clip_dir / f"asr/{p}.srt") for p in pair):
        return _fail("ASR_MISSING_SOURCE", "recogniser returned an empty transcript")
    _write_roles_json(ctx, pair, bcut_enabled=plan.bcut_enabled)
    _local(ctx, ASR_STAMP).write_text(_asr_stamp_text(expected) + "\n", encoding="utf-8")
    return None


def _step3_body(ctx: Ctx) -> StepOutcome:
    from .lane_rules import asr_roles

    failure = _fetch_free_asr(ctx)
    if failure is not None:
        return failure
    if mismatch := transcript_cut_guard(ctx.clip_dir, include_final=False):
        return mismatch
    primary_p, secondary_p = asr_roles(ctx.clip_dir)
    bcut = parse_srt(_local(ctx, f"asr/{primary_p}.srt").read_text(encoding="utf-8"))
    jianying = parse_srt(_local(ctx, f"asr/{secondary_p}.srt").read_text(encoding="utf-8"))
    clip = _clip(ctx)
    cut_len = (clip["end_ms"] - clip["start_ms"]) / 1000


    reviewer_section = ctx.state.data.get("reviewer_labels") or {}
    anchor = gates.reviewer_label_gate(reviewer_label_rows(reviewer_section), bcut, source_offset_s=clip["start_ms"] / 1000)
    if not anchor.ok:
        return _fail(anchor.reason_code, anchor.detail)
    labels = cast("dict[int, MaintainerLabel]", dict(anchor.evidence["matched"].items()))
    mode = adjudicate_mode()
    if (not linked_session(ctx.session) or step3_materials.linked_playbook_enabled()) and not labels:
        from .playbook_step3 import run
        # the voiceprint's ~1.2 s chunks, before the lines are laid out: the same pass the batch path and variant C make
        # (step 4 scores a line by the chunks it overlaps, guest_identity names guests by them, the layout reads them)
        chunks, chunk_error = _speaker_chunks(ctx, bcut)
        outcome = run(ctx, bcut=bcut, jianying=jianying, clip=clip, cut_len=cut_len)
        if outcome.ok:
            outcome.process.append(f"声纹分段（v8，约 1.2 秒一段）：{sum(len(v) for v in chunks.values())} 段，句内像有两人的 "
                                   f"{len(_mixed_by_cue(chunks))} 句" + (f"；{chunk_error}" if chunk_error else ""))
        return outcome
    if mode == "C":   # multi-speaker attribution retains its existing flow
        return variant_c.run_step3(ctx, bcut=bcut, jianying=jianying, clip=clip, cut_len=cut_len, labels=labels)
    return _full_listening(ctx, bcut, jianying, clip, cut_len, labels, reviewer_section)


def parallel_line() -> str:
    """PROCESS: what the step's parallel calls actually did — each provider's calls, its allowance and its peak, and the
    wait (TASK-31: the speed test and any rerun read this line, not a claim)."""
    snap = parallel.snapshot()
    rows = "；".join(f"{name} 调用 {row['calls']}，放行 {'不设上限' if row['limit'] is None else row['limit']}，峰值并发 {row['peak']}，限流 {'暂停' if row['limit'] is None else '降档'} {row['drops']} 次"
                    for name, row in sorted(snap["providers"].items()))
    return (f"并行执行：{rows or '无 provider 调用'}（按量 API 请求不设并发上限、只认提供方自己的限流信号，订阅类与免费接口从起步值自适应，见 lane_rules concurrency；"
            f"429/配额的重试由 adapters 自己处理）")


def _full_listening(ctx: Ctx, bcut: Sequence[SrtCue], jianying: Sequence[SrtCue],
                    clip: ClipInfo, cut_len: float, labels: Mapping[int, MaintainerLabel],
                    reviewer_section: MaintainerSection) -> StepOutcome:
    """Modes full, A and B: every cue is listened to, then the doubts are adjudicated."""
    # Listening witnesses, one window per cue: the Gemini hearing (L2).  Audio is listened blind (no
    # current text is shown).  The 0.8x pass was dropped (TASK-5, provider throughput): it only added more readings of
    # families that are already counted, so family voting is unchanged.
    base = listen_windows(bcut, cut_len)
    # TASK-31: the listening passes and the whole-clip ASR witnesses wait on different providers, so the witness run
    # starts beside the L2 pass instead of after it.  Gemini L2 is required; the witnesses record their own status.
    upload_listen_tools(ctx)
    listen_stats: dict[str, dict[str, int]] = {}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="lane-listen") as pool:
        witness_job = pool.submit(contextvars.copy_context().run, _asr_witnesses, ctx)
        from .step3_evidence import m38_model
        records = _listen_pass(ctx, "L2", base, [m38_model()], stats=listen_stats.setdefault("L2", {}), prepared=True)
        asr_lines, asr_status = witness_job.result()
    if records is None:
        return _fail("LISTEN_TOOL_FAILED", "level 2 listening pass: remote tool failed")
    LAST_LISTEN_STATS.clear()
    LAST_LISTEN_STATS.update(listen_stats.get("L2", {}))
    danmaku = _danmaku_lines(ctx, cut_len)

    # Evidence attachment (evidence_attach): one rule for every producer and every mode.
    lines_by_source, audio_outside = _audio_lines(records or [], {w["win"]: w for w in base})
    witness_att = evidence_attach.own_witness_lines(bcut, asr_lines)
    lines_by_source.update(asr_lines)
    jy_att = evidence_attach.attach_asr(bcut, evidence_attach.segments_from_srt_cues(jianying), source="jianying")
    lines = lane_lines.plan(bcut, jy_att)

    chunks, chunk_error = _speaker_chunks(ctx, [*bcut, *lane_lines.chunk_cues(lines)])
    detected = _mixed_by_cue(chunks)
    mixed = detected if two_speaker_doubts() else {}   # measured: off by default (TASK-6 C5/C5b)
    witnesses = {"level2": "38m", "asr": asr_status, "danmaku_lines": len(danmaku)}
    _local(ctx, "subs/witnesses.json").write_text(json.dumps(witnesses, ensure_ascii=False, indent=2),
                                                 encoding="utf-8")
    mode = adjudicate_mode()
    sorted_cues = _sort_cues(bcut, clip, labels, reviewer_section, mode,
                             lambda index, cue: _evidence_for_cue(cue, index, bcut, jy_att, witness_att,
                                                                  lines_by_source, danmaku, mixed))
    doubts = sorted_cues["doubts"]

    cpa_calls: list[CpaEvent] = []
    lookup_cache: dict[str, work_lookup.LookupResult] = {}
    adjudicated, corrected, failure = _adjudicate_doubts(ctx, bcut, doubts, mode, cpa_calls, lookup_cache)
    if failure is not None:
        return failure
    concat_notes = _splice_guard(ctx, doubts, adjudicated, _context_lines(corrected), cpa_calls)
    final_doubts: list[doubt_policy.FinalDoubt] = []
    for d in doubts:
        row = adjudicated.get(d["id"])
        if row is None:
            return _fail("CPA_ROW_MISSING", f"CPA returned no row for doubt {d['id']}", cpa=cpa_calls)
        decided = doubt_policy.decide(row, d["current"], maintained=bool(d["maintenance"]["maintained"]))
        final_doubts.append(decided_doubt(d, decided, row))
    final_doubts.extend(sorted_cues["维护者"])
    final_doubts.extend(sorted_cues["auto_keep"])




    name_record = name_consistency.resolve(ctx, final_doubts, [c["id"] for c in bcut], ask=functools.partial(_ask_cpa, purpose="name-consistency"))
    cpa_calls.extend([cast("CpaEvent", name_record["cpa_call"])] if name_record.get("cpa_call") else [])

    counts = state_counts(final_doubts)
    maintained_n = sum(1 for d in final_doubts if d.get("maintained"))
    doubts_path, final_path, norm_log = write_subtitles(ctx, bcut, final_doubts, lines)
    norm_note = (f"字幕规范化（规范表 {len(norm_log['canon_replacements'])} 处替换，拆条 "
                 f"{norm_log['extra_cues_from_split']} 条，按 FMR 的行数与字数限制；相邻句开头重复（只记录，不删字） "
                 f"{len(norm_log['adjacent_repeats'])} 处：{norm_log['adjacent_repeats']}）")

    process = [f"证人：音频模型 3.8（基础窗口），"
               f"MOSS/MAI {asr_status}，弹幕 {len(danmaku)} 行（只作线索）",
               f"疑点 {len(final_doubts)} 条：维持（两家相同非现稿读法）{maintained_n} 条，"
               f"CPA 裁决 {len(cpa_calls)} 批，四态计数 {counts}"]
    process += _evidence_process(jy_att, witness_att, danmaku, sorted_cues["read_aloud"])
    process += lines.process_lines()
    process += _lookup_process(lookup_cache)
    process.append(f"声纹分段（v8，约 1.2 秒一段）：句内像有两人的 {len(detected)} 句"
                   + (f"：cue {sorted(detected)}" if detected else "") + (f"；{chunk_error}" if chunk_error else ""))
    process.append(_audio_attach_line(lines_by_source, audio_outside))
    process.append(parallel_line())
    process.append(name_consistency.summary_line(name_record))
    process.append(norm_note)
    no_vote = sorted_cues["no_vote"]
    lone_and_holds(ctx, norm_log, final_doubts, process, between=(
        [f"空文字或纯笑声（无任一来源的话语，U112），未送裁决、不出字幕：cue {no_vote}"] if no_vote else [])
        + concat_notes)
    return gated_outcome(ctx, final_doubts, cpa_calls, process,
                         products={"doubts": str(doubts_path), "final_srt": str(final_path)},
                         extra_products={"witnesses": str(_local(ctx, "subs/witnesses.json"))},
                         note=f"疑点 {len(final_doubts)} 条，四态 {counts}")


def _sort_cues(bcut: Sequence[SrtCue], clip: ClipInfo, labels: Mapping[int, MaintainerLabel],
               reviewer_section: MaintainerSection, mode: str,
               evidence: Callable[[int, SrtCue], CueEvidence]) -> SortedCues:
    """Every cue goes one way: 维护者's label (final), no speech, variant A's undisputed keep, or a doubt for CPA."""
    out: SortedCues = {"doubts": [], "维护者": [], "no_vote": [], "auto_keep": [], "read_aloud": []}
    for index, cue in enumerate(bcut):
        ev = evidence(index, cue)
        readings = ev["readings"]
        if ev.get("read_aloud"):
            out["read_aloud"].append(int(cue["id"]))
        differing = sorted(src for src, txt in readings.items()
                           if src != "bcut" and text_overlap.key(txt) != text_overlap.key(cue["text"]))
        if cue["id"] in labels:
            out["维护者"].append(_reviewer_final(cue, labels[cue["id"]], sha=str(reviewer_section.get("export_sha256", "")),
                                           readings=readings, differing=differing, danmaku_near=ev["danmaku"]))
        elif not doubt_policy.voiced(cue["text"]) and not any(doubt_policy.voiced(v) for v in readings.values()):
            # Empty and laughter-only material is not speech; spoken answers follow the normal mode path.
            out["no_vote"].append(cue["id"])
        else:
            entry = doubt_entry(cue, clip, ev, differing=differing, trail=evidence_extra(ev))
            if mode == "A" and not differing and not entry.get("asr_notes") and not entry.get("read_aloud") \
                    and not entry.get("speaker_note"):
                # variant A: a cue no witness disagrees with is not sent to CPA; it keeps its text
                out["auto_keep"].append(cast(doubt_policy.FinalDoubt, dict(entry, state="KEEP", final_text=cue["text"], affects_meaning=False,
                                             source="NO_WITNESS_DISAGREEMENT", maintained=False, confidence="高",
                                             reason_key=None, basis="证人无分歧，未送裁决（变体 A）", cpa_call=None)))
            else:
                out["doubts"].append(entry)
    return out


def _adjudicate_doubts(ctx: Ctx, bcut: Sequence[SrtCue], doubts: Sequence[doubt_policy.FinalDoubt], mode: str,
                       cpa_calls: list[CpaEvent], lookup_cache: dict[str, work_lookup.LookupResult]
                       ) -> tuple[dict[str, doubt_policy.CpaAnswer], Sequence[SrtCue], StepOutcome | None]:
    """CPA adjudication of every doubt, two passes (TASK-5 item 2): pass 1 reads BCUT's context; pass 2 reads the
    context as pass 1 corrected it, with pass 1's answer shown as a prior to re-check.  CPA's answer stands (item 3).
    Variant A: one pass; a doubt that received a work lookup is asked again with it (TASK-6 C).  Returns
    (adjudicated, the corrected cues, failure)."""
    rules = STRICT_RULES if mode == "B" else ""
    adjudicated, failure = _adjudicate_all(ctx, doubts, _context_lines(bcut), cpa_calls, tag="p1", rules=rules)
    if failure is not None:
        return adjudicated, bcut, failure
    fresh = _attach_work_lookups(ctx, doubts, adjudicated, lookup_cache)
    if mode == "A":
        again = [d for d in doubts if d["id"] in fresh]
        if again:
            rows, failure = _adjudicate_all(ctx, again, _context_lines(bcut), cpa_calls, tag="lookup", prior=adjudicated)
            if failure is not None:
                return adjudicated, bcut, failure
            adjudicated.update(rows)
        return adjudicated, bcut, None
    corrected = _corrected_cues(bcut, doubts, adjudicated)
    adjudicated, failure = _adjudicate_all(ctx, doubts, _context_lines(corrected), cpa_calls, tag="p2",
                                           prior=adjudicated, rules=rules)
    return adjudicated, corrected, failure


def _splice_guard(ctx: Ctx, doubts: Sequence[doubt_policy.FinalDoubt],
                  adjudicated: dict[str, doubt_policy.CpaAnswer], context: str,
                  cpa_calls: list[CpaEvent]) -> list[str]:
    """resolve_concatenation on every adjudicated doubt (in place); returns its PROCESS notes.

    TASK-31: the doubts are independent (each re-asks CPA about its own sentence, nothing reads another's answer), so
    they run at once (parallel.run, bound lane_rules concurrency.cpa).  Answers and notes are applied in doubt order."""
    notes: list[str] = []
    todo = [d for d in doubts if d["id"] in adjudicated]
    if not todo:
        return notes
    results = parallel.run(
        todo, lambda d: resolve_concatenation(ctx, d, adjudicated[d["id"]], call_prefix=f"concat-{d['id']}",
                                             context=context), provider="cpa")
    for d, (new_row, extra, note) in zip(todo, results, strict=True):
        cpa_calls.extend(extra)
        if note:
            notes.append(f"{d['id']}：{note}")
        adjudicated[d["id"]] = new_row
    return notes
