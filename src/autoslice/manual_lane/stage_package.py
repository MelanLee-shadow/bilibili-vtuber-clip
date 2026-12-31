"""Steps 8-10: the finished-clip package, the finished-media lane (FMR), CPA review with automatic revision, upload switch.
FMR needs a sealed package and attested PASS for upload; pilot calls init -> check -> attest -> seal.
Check's FLAG and FAIL findings are recorded, not blocking.
Review (TASK-9) adopts CPA's fixes and rebuilds affected products without another general review. Existing or new holds
go through doubt_policy; a held package is finished but not sealed. Step 10 stays behind the upload switch.
"""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
from collections.abc import MutableMapping, Sequence, Set
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, TypedDict, cast
from src.autoslice.channel_envelope import ENVELOPE_OPENER, EnvelopeError, parse_talk_title
from src.autoslice.finished_media_review.common import AUTO_CHECKS_NAME, EVIDENCE_DIR
from src.autoslice.upload_description import description_for_title
from . import (anomaly_sheet, answer_context, cover_blocks, call_budget, channel, compilation, context_single_char, cover_import, curse_rule, dissent_register, doubt_policy, focused_retry, gates, graph_context, guest_identity, normalize,
               package_guards, person_colours, playbook_vote, publication_id, read_aloud_copy, review_cover, review_owner, review_reach,
               prelisten_dispatch, presence, review_pair_objection, revision_authority, speaker_v8, spelling_doubts, spelling_evidence,
               settle_review, step5_burn, step10_run, step_io, subtitle_track, title_authority, title_understanding, writing_canon)
from .adapters import recover_cpa_terminal
from .compilation_coherence_gate import _normalize_structural_fields, structural_seal_gate
from .written_cover_review import optional_json_object, written_cover_review
from .compilation import MemberPiece
from .config import participant_description, participant_names, placeholder_as_person
from .layout import effective_mai_gate_dir, layout
from .runner import Ctx, StepOutcome, StepStopped
from .review_owner import cue_number as _cue_number
from .review_owner import subtitle_edits as _subtitle_edits
from .review_reach import ReviewApplied, ReviewCounts, ReviewRecord
from .state import bcut_source_zero_ms
from .step_import import owner_decided
from .step7_tags import review_tags
from .step_io import _cache_cpa_answer, _cpa_cache_path, _cpa_settings_of, _record_cpa_files, _write_atomic, focused_route_valid, set_aside_focused_call
from .srt_text import SrtCue, _json_object_from_text
from .stage_impl import _ask_cpa, _cpa_ok, _fail, _log, _render, linked_session, parse_srt
if TYPE_CHECKING:
    from src.autoslice.cpa_gemini_client import JsonValue
    from .state import ClipState, CpaEvent
    from .wide_held import WideProgress, WideRound


class ReviewDoubt(doubt_policy.DecisionView, total=False):
    cue_id: int | None
    current: str
    start_s: float
    end_s: float
    abs_start_ms: int
    abs_end_ms: int
    maintained: bool
    basis: str | None
    reason: str | None
    source: str
    candidates: list[doubt_policy.Candidate]
    alternatives: list[str]
    readings: dict[str, str]
    reasons: list[str]
    danmaku: list[str]
    asr_notes: list[str]
    speaker_note: str
    read_aloud: str
    review_note: str


class ReviewFix(speaker_v8.SpeakerReview, total=False):
    cue_id: int | str | None
    text: str | None


class ReviewHold(TypedDict, total=False):
    cue_id: int | str | None
    reason: str | None

class ReviewDoubtDecision(TypedDict, total=False):
    id: str
    confidence: str
    affects_meaning: bool
    reason: str


class ReviewFixes(TypedDict, total=False):
    subtitles: list[ReviewFix | None]
    speakers: list[ReviewFix | None]
    title: str | None
    cover: JsonValue
    title_cover: JsonValue     # the objection that sends the pair back (review_pair_objection; title, cover: suggestions)
    tags: JsonValue


class ReviewNote(TypedDict, total=False):
    item: JsonValue
    cue_id: JsonValue
    text: JsonValue
    severity: JsonValue


class ReviewPromptCandidate(TypedDict, total=False):
    text: str | None
    source: str | None
    sources: list[str] | None
    families: list[str]
    supporters: int


class ReviewPromptDoubt(TypedDict, total=False):
    id: str | None
    final_cues: list[int]
    final_text: str | None
    state: str | None
    confidence: str | None
    affects_meaning: bool | None
    held: bool
    basis: str | None
    reason: str | None
    readings: dict[str, str]
    current: str | None
    reasons: list[str]
    danmaku: list[str]
    asr_notes: list[str]
    speaker_note: str | None
    read_aloud: str | None
    candidates: list[ReviewPromptCandidate]


class ReviewAnswer(TypedDict, total=False):
    fixes: ReviewFixes
    holds: list[ReviewHold]
    doubt_decisions: list[ReviewDoubtDecision]
    notes: list[ReviewNote]
    findings: list[ReviewNote]
    review_md: str | None
    story_or_compilation_intact: bool
    structural_fault_kind: str | None
    structural_reason: str | None


class DedupeDetail(gates.DedupeResult, total=False):
    block_upload: JsonValue
    reason: JsonValue


class MemberDoubt(TypedDict):
    id: str
    grade: str
    cue_index: int | None
    final_text: str | None
    basis: str


class MemberContextSrt(TypedDict):
    path: str
    source_zero_srt_ms: int


class MemberSource(TypedDict):
    pieces: list[MemberPiece]
    context_srt: MemberContextSrt


class MemberMaker(TypedDict):
    kind: str
    id: str


class MemberCoverClaims(TypedDict):
    lines: list[str]


class MemberDuplicate(TypedDict):
    status: str | None
    block_upload: bool
    reason: JsonValue
    result_json: str


class MemberNames(TypedDict, total=False):
    speaker_names: dict[str, str]     # speaker.srt cue number -> who says it by name (a linked clip)
    context_verified_cue_numbers: list[int]


class Member(MemberNames):
    schema_version: str
    member_slug: str
    recording_date: str
    maker: MemberMaker
    files: dict[str, str]
    source: MemberSource
    selection_hook: str
    doubts: list[MemberDoubt]
    cover_claims: MemberCoverClaims
    speaker_claims: list[str]
    burn: dict[str, Any]          # which lines were burned and how (burned_subtitles; FMR A3)
    duplicate_check: MemberDuplicate
    owner_cue_numbers: list[int]
    subtitle_duration_ms: int

REPO_ROOT = Path(__file__).resolve().parents[3]
FMR_SCRIPT = REPO_ROOT / "scripts" / "finished_media_review.py"
MAKER_PREFIX = "manual-lane-maker"
REVIEWER_PREFIX = "cpa-review"
PKG = "pkg"
REVIEW_KEY: Final = "review"
# Rewind targets invalidated by applied fixes (subtitles/speakers -> burn+tags+pkg+review; title -> tags+pkg+review; tags -> pkg+review).
REWIND_SUBTITLES = ("burn", "tags", "package", "review")
REWIND_TITLE = ("tags", "package", "review")
REWIND_TAGS = ("package", "review")


def maker_id(ctx: Ctx) -> str:
    return f"{MAKER_PREFIX}-{ctx.state.data['clip']['cid']}"


def reviewer_id(model: str | None = None) -> str:
    return f"{REVIEWER_PREFIX}-{model or _cpa_settings_of('review')[0]}"


def _pkg(ctx: Ctx) -> Path:
    return ctx.clip_dir / PKG


def member_slug(cid: str) -> str:
    """The lane's slug rule is [a-z0-9][a-z0-9-]{0,40}; the manuscript's clip id (a trimmed successor's is its original's) maps onto it one to one."""
    return publication_id.publication_cid(cid).lower().replace("_", "-")


def grade_of(row: ReviewDoubt) -> str:
    """The lane wants A-D per doubt.  The pipeline's own evidence tier: A = two independent witnesses agree
    (maintained); B = CPA settled it from the context (ADOPT or FIT_CONTEXT); C = kept as is; D = held under
    doubt_policy.HOLD_RULE (定不下且影响意思; the same definition as step 3 and the review) or still UNRESOLVED."""
    if doubt_policy.is_hold(row) or row.get("state") == "UNRESOLVED":
        return "D"
    if row.get("maintained"):
        return "A"
    return "B" if row.get("state") in {"ADOPT", "FIT_CONTEXT"} else "C"


def package_dir(ctx: Ctx) -> Path:
    """Where the lane writes the package, as in the pilot clips: out/<recording_date>/fm-<date>-<slug>."""
    date = ctx.session["recording_date"]
    return ctx.clip_dir / "fmr" / "out" / date / f"fm-{date.replace('-', '')}-{member_slug(ctx.state.data['clip']['cid'])}"


def _fmr(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "FREE_ASR_COOLDOWN_DIR": (pace := layout().free_asr_state_dir), "FREE_ASR_SERIAL_LOCK_DIR": pace}
    return subprocess.run([sys.executable, str(FMR_SCRIPT), *args], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=3600, check=False)


def _fmr_flags(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if " FLAG" in ln or " FAIL" in ln or ln.startswith("FAIL")]


def description_text(title: str) -> str:
    """Render publish description via `description_for_title` (shared with FMR A9 and uploader drift check)."""
    return description_for_title(title)


def _missing(paths: dict[str, Path]) -> list[str]:
    return [name for name, p in paths.items() if not p.exists()]


def _bcut(ctx: Ctx) -> list[SrtCue]:
    path = __import__("src.autoslice.manual_lane.lane_rules", fromlist=["primary_asr_srt_path"]).primary_asr_srt_path(ctx.clip_dir)
    return parse_srt(path.read_text(encoding="utf-8")) if path.exists() else []


def doubt_numbers(ctx: Ctx, doubts: Sequence[ReviewDoubt]) -> dict[str, list[int]]:
    """{doubt id: final.srt numbers} for the current final subtitles (subtitle_track.doubt_finals)."""
    final = subtitle_track.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    return subtitle_track.doubt_finals(cast(Sequence[subtitle_track.DoubtTime], doubts), final, _bcut(ctx),
                                       int(ctx.state.data["clip"]["start_ms"]))


def current_doubts(ctx: Ctx) -> tuple[list[ReviewDoubt], dict[str, list[int]]]:
    """Read doubts.json with final_text synchronized to current final.srt cues (does not mutate disk)."""
    doubts = cast(list[ReviewDoubt], json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8")))
    numbers = doubt_numbers(ctx, doubts)
    track = subtitle_track.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    for d in doubts:
        owned = [n for n in numbers.get(str(d["id"]), []) if 1 <= n <= len(track)]
        if owned:
            d["final_text"] = "".join(subtitle_track.plain_text(track[n - 1]["text"]) for n in owned)
    return doubts, numbers


def _selection_context(hook: str, chosen: object) -> tuple[str, str]:
    """Use the original selection hook, or the chosen CPA title candidate's existing punchline."""
    if hook.strip():
        return hook, "原始选片 clip.hook"
    punchline = chosen.get("punchline") if isinstance(chosen, dict) else None
    if isinstance(punchline, str) and punchline.strip():
        return punchline, "CPA 已选候选 chosen.punchline"
    return hook, "缺失"


def _member(ctx: Ctx, *, files: dict[str, str], cover_lines: list[str], dedup: DedupeDetail,
            cut_local: Path, duration_ms: int, selection_hook: str) -> Member:
    """Build finished-media-member.v1 JSON payload for FMR checks."""
    clip = ctx.state.data["clip"]
    doubts, numbers = current_doubts(ctx)
    manifest = compilation.load_manifest(ctx.clip_dir)
    pieces: list[MemberPiece] = ([{"path": str(cut_local), "start_ms": 0, "end_ms": duration_ms}] if manifest is None
              else compilation.member_pieces(manifest, str(cut_local), clip["start_ms"], duration_ms))
    if manifest is not None:
        recordings = {r["name"]: r for r in manifest["recordings"]}
        for piece in pieces:
            recording = recordings[piece["recording"]]
            piece["recording_context_srt"] = {
                "path": str(compilation.recording_bcut_path(ctx.clip_dir, recording)),
                "source_zero_srt_ms": -recording["bcut_source_zero_ms"]}
    track = subtitle_track.read_track(ctx.clip_dir)
    names = guest_identity.speaker_names(ctx.clip_dir, track) if linked_session(ctx.session) else []
    owned: list[int] = sorted(n if (n := review_owner._owner_numbers(ctx, track)) is not None else range(1, len(track) + 1)) if owner_decided(ctx) else []
    cvs = context_single_char.verified_cue_numbers(ctx.clip_dir, track)
    name_fields: MemberNames = {**({"speaker_names": {str(i): n for i, n in enumerate(names, 1) if n}} if any(names) else {}),
                                **({"context_verified_cue_numbers": sorted(cvs)} if cvs else {})}
    return {
        **name_fields,
        "schema_version": "finished-media-member.v1", "member_slug": member_slug(clip["cid"]),
        "recording_date": ctx.session["recording_date"],
        "maker": {"kind": "AGENT", "id": maker_id(ctx)},
        "files": {**files, "intro_receipt": str(ctx.clip_dir / "burn/intro_result.json")},
        "source": {
            "pieces": pieces, "context_srt": {"path": clip["mac_bcut_srt"],
                                              "source_zero_srt_ms": clip["start_ms"] - bcut_source_zero_ms(clip)}},
        "selection_hook": selection_hook,
        "doubts": [{"id": d["id"], "grade": grade_of(d),
                    "cue_index": (cast(Sequence[int | None], numbers.get(str(d["id"]), [])) or [None])[0],
                    "final_text": d.get("final_text"),
                    "basis": (d.get("basis") or "").strip() or f"{d.get('state')}（CPA 按上下文判定）"}
                   for d in doubts],
        "cover_claims": {"lines": cover_lines},
        "speaker_claims": [], "burn": step5_burn.burned_member(ctx),
        "owner_cue_numbers": owned,
        "subtitle_duration_ms": duration_ms,
        "duplicate_check": {"status": dedup.get("decision"), "block_upload": bool(dedup.get("block_upload")),
                            "reason": dedup.get("reason"), "result_json": str(ctx.clip_dir / "dedup/result.json")},
    }


def step8_package(ctx: Ctx) -> StepOutcome:
    rd = ctx.remote_dir
    needed = {
        "title": ctx.clip_dir / "title/title.txt",
        "cover": ctx.clip_dir / "cover/cover.png",
        "final_srt": ctx.clip_dir / "subs/final.srt",
        "speaker_srt": ctx.clip_dir / "speaker/speaker.srt",
        "tags": ctx.clip_dir / "tags/tags.json",
        "intro": ctx.clip_dir / "burn/intro_result.json",
        "dedup": ctx.clip_dir / "dedup/result.json",
        "cut_probe": ctx.clip_dir / "cut/probe.json",
    }
    missing = _missing(needed)
    if missing:
        return _fail("PACKAGE_INPUT_MISSING", f"missing products: {', '.join(missing)}")
    if bad := writing_canon.not_canonical(ctx):     # a writing of the table's words left without a verdict
        return _fail("WRITING_NOT_CANONICAL", bad)
    refused, guard_notes = package_guards.check(ctx, package := package_dir(ctx))     # before anything is built or deleted
    if refused:
        return refused
    from .step6_title import title_current

    title_cpa: list[CpaEvent] = []
    rejudged = title_current(ctx, title_cpa)       # a title judged by an older skill is judged by the current one
    if isinstance(rejudged, StepOutcome):
        return rejudged
    (pkg := _pkg(ctx)).mkdir(parents=True, exist_ok=True)
    ctx.adapters.remote.get(f"{rd}/burn/final.mp4", pkg / "final.mp4")
    ctx.adapters.remote.get(f"{rd}/burn/final.ass", pkg / "final.ass")
    cut_local = ctx.clip_dir / "fmr_source" / "cut.mp4"
    if not cut_local.exists():
        cut_local.parent.mkdir(parents=True, exist_ok=True)
        ctx.adapters.remote.get(f"{rd}/cut/cut.mp4", cut_local)
    for name, src in (("final.srt", needed["final_srt"]), ("speaker.srt", needed["speaker_srt"]),
                      ("title.txt", needed["title"]), ("cover.png", needed["cover"]),
                      ("tags.json", needed["tags"])):
        shutil.copyfile(src, pkg / name)
    title = (pkg / "title.txt").read_text(encoding="utf-8").strip()
    try:
        description = description_text(title)
    except EnvelopeError as exc:  # a partner the reviewed registry does not know: the uploader refuses it as well
        return _fail("DESCRIPTION_ENVELOPE_UNRESOLVED", f"{exc!s:.200}")
    except Exception as exc:  # noqa: BLE001 - the uploader's builder is outside the lane: any failure of it stops
        # this step with its own reason (the package is not built), as the uploader would refuse it
        return _fail("DESCRIPTION_FAILED", f"{type(exc).__name__}: {exc!s:.200}")
    (pkg / "description.txt").write_text(description, encoding="utf-8")
    candidates = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    cover_lines = cover_blocks.shown_cover_lines(ctx.clip_dir, candidates.get("cover_lines") or [])
    selection_hook, hook_origin = _selection_context(ctx.state.data["clip"]["hook"], candidates.get("chosen"))
    duration_ms = int(round(float(json.loads(needed["cut_probe"].read_text(encoding="utf-8"))["format"]["duration"]) * 1000))
    files = {"video": str(pkg / "final.mp4"), "srt": str(pkg / "final.srt"), "speaker_srt": str(pkg / "speaker.srt"),
             "ass": str(pkg / "final.ass"), "cover": str(pkg / "cover.png"), "title": str(pkg / "title.txt"),
             "description": str(pkg / "description.txt")}
    dedup = cast(DedupeDetail, json.loads(needed["dedup"].read_text(encoding="utf-8")))
    member = _member(ctx, files=files, cover_lines=cover_lines, dedup=dedup, cut_local=cut_local,
                     duration_ms=duration_ms, selection_hook=selection_hook)
    member_path = pkg / f"{ctx.state.data['clip']['cid']}.member.json"
    member_path.write_text(json.dumps(member, ensure_ascii=False, indent=2), encoding="utf-8")

    from . import fmr_witness_reuse as fwr
    init, check = fwr.init_and_check(_fmr, ctx, package=package, member_path=member_path, cut_local=cut_local, final_video=pkg / "final.mp4", intro_path=needed["intro"], rev_args=revision_authority.fmr_args(ctx))
    if init.returncode != 0:
        return _fail("FMR_INIT_REFUSED", (init.stdout + init.stderr)[-400:])
    if check is None:
        return _fail("FMR_PACKAGE_MISSING", f"init did not create {package}")
    check_log = pkg / "fmr_check.log"
    check_log.write_text(check.stdout + check.stderr, encoding="utf-8")
    # 1 = findings (recorded below), else refused; a crashed check exits 1 without results; a FAIL with no record (1084420, 11-15: A4) can't be attested
    if check.returncode not in (0, 1) or not (package / EVIDENCE_DIR / AUTO_CHECKS_NAME).is_file():
        return _fail("FMR_CHECK_REFUSED" if check.returncode not in (0, 1) else "FMR_CHECK_DID_NOT_FINISH",
                     (check.stdout + check.stderr)[-400:])
    if not (package / f"{package.name}.record.json").is_file():
        return _fail("FMR_CHECK_FAILED", "FAIL 没留下 record，复审后无法 attest：" + "；".join(f for f in _fmr_flags(check.stdout) if "FAIL" in f)[:600])
    flags, findings = _fmr_flags(check.stdout), package / "findings.md"
    products = {"package": str(pkg / "final.mp4"), "member": str(member_path), "fmr_check": str(check_log),
                "fmr_package": str(package), **revision_authority.record(ctx, pkg, guard_notes),
                **({"fmr_findings": str(findings)} if findings.exists() else {})}
    return StepOutcome(True, products=products, cpa=title_cpa,
                       note=f"FMR check rc={check.returncode}，记录 {len(flags)} 条 FLAG/FAIL（不拦）",
                       process=[f"成片包已组装：{title}",
                                f"本片看点来源：{hook_origin}",
                                *([rejudged] if rejudged else []),
                                "FMR init 完成，check 完成（结果写入 fmr_check.log；FLAG/FAIL 只记录）"]
                       + guard_notes + [f"FMR {line[:200]}" for line in flags[:20]])


# ----- review: one reading, fixes adopted in place, then attest/seal -----------------------------------------------

def _review_doubts(doubts: Sequence[ReviewDoubt], numbers: dict[str, list[int]]) -> list[ReviewPromptDoubt]:
    """What the reviewer sees of the doubt table: the rows a producer decided (not the unsuspicious BCUT cues), named by
    their final.srt numbers, with the decision, its confidence and basis and the candidates."""
    out: list[ReviewPromptDoubt] = []
    for d in doubts:
        if d.get("source") in {"NOT_SUSPICIOUS", "FILLER_KEPT"} and not doubt_policy.is_hold(d) and not spelling_doubts.is_explicit_homophone(d):
            continue
        row: ReviewPromptDoubt = {"id": d.get("id"), "final_cues": numbers.get(str(d.get("id")), []), "final_text": d.get("final_text"),
               "state": d.get("state"), "confidence": d.get("confidence"), "affects_meaning": d.get("affects_meaning"),
               "held": doubt_policy.is_hold(d), "basis": d.get("basis"), "reason": d.get("reason"),
               "current": d.get("current"), "readings": d.get("readings", {}),
               "reasons": d.get("reasons", []), "danmaku": d.get("danmaku", []),
               "asr_notes": d.get("asr_notes", []), "speaker_note": d.get("speaker_note"),
               "read_aloud": d.get("read_aloud"),
               "candidates": [cast(ReviewPromptCandidate, dict(c)) for c in d.get("candidates") or []]
               or [{"text": a} for a in d.get("alternatives") or []]}
        out.append(cast(ReviewPromptDoubt,
                        {k: v for k, v in row.items() if v not in (None, "", [])} | {"final_cues": row["final_cues"]}))
    return out


def _track_lines(cues: Sequence[subtitle_track.TrackCue], labels: Sequence[str | None] | None) -> str:
    """`序号 时间 [说话人] 文字`, the speaker by name where `labels` names one (guest_identity.speaker_names), else the
    cue's own label; no speaker when `labels` is None (a single-speaker session)."""
    return "\n".join(f"{i} {subtitle_track.fmt_ts(float(c['start_s']))} "
                     + (f"[{labels[i - 1] or c.get('speaker') or '?'}] " if labels is not None else "")
                     + subtitle_track.plain_text(c["text"])
                     for i, c in enumerate(cues, 1))


def _cover_review_materials(clip_dir: Path) -> tuple[str, str]:
    candidates = optional_json_object(clip_dir / "title/candidates.json")
    lines = cover_blocks.shown_cover_lines(clip_dir, candidates["cover_lines"]) if isinstance(candidates.get("cover_lines"), list) else candidates.get("cover_lines")
    cover_text = (json.dumps(lines, ensure_ascii=False) if isinstance(lines, list) and lines
                  and all(isinstance(line, str) for line in lines) else "未提供（没有可用的封面字记录）")
    return cover_text, written_cover_review(clip_dir)


def _review_materials(ctx: Ctx, *, focused: bool) -> tuple[str, str, str]:
    """One factual material rendering for the ordinary and focused reviews (`focused`: after listening)."""
    pkg = _pkg(ctx)
    package = package_dir(ctx)
    doubts, numbers = current_doubts(ctx)
    linked = linked_session(ctx.session)
    track = subtitle_track.read_track(ctx.clip_dir)
    has_nonhost = any(c.get("speaker") not in (None, "", speaker_v8.HOST) for c in track)
    names = participant_description(ctx.session)
    labels: list[str | None] | None = None
    if linked:
        guests = [n for n in participant_names(ctx.session) if n != speaker_v8.HOST]
        labels = guest_identity.speaker_names(ctx.clip_dir, track)
        session_line = (f"本场是联动，参与者：{names}。最终字幕每句前写着说话人：[{speaker_v8.HOST}] 是{channel.HOST}本人；"
                        + (f"[{'] / ['.join(guests)}] 是第 4 步定到这位嘉宾的句子；" if guests else "")
                        + f"[{speaker_v8.GUEST_LABEL}] 是定不到具体哪位的嘉宾句。这份说话人就是烧进成片的那份，"
                        + person_colours.legend(speaker_v8.HOST, guests) + "。标题、封面字里谁说了什么，也按这份人名核对。"
                        + ("本片的说话人是频道主逐句标过的，是定论：你对某句的说话人有不同看法，照样写进 fixes.speakers"
                           "（写出依据），它只记成异议交给频道主，不改字幕。" if guest_identity.state_owner_rows(ctx.state) else "")
                        + "要按上下文复审说话人。")
        speaker_item = ("2. 说话人：标签来自声音证据（第 4 步已按语境复核过声音打平的句子），是默认值。只有这一句里有明确的"
                        "内容证据才写进 fixes.speakers：说话人自称、自报身份，或者说的是只有这一方才会说的、关于自己的事；"
                        f"evidence 写「{'」或「'.join(speaker_v8.EVIDENCE_KINDS)}」，quote 从这一句原文里逐字摘出说话人说自己"
                        "的那几个字。称呼某人、谁在提问谁在回答、前后句是谁、评论或调侃的口吻、用第三人称提到某人、念弹幕，"
                        "都可能另有解释，不能据此改。拿不准不写（说话人不确定不拦）。speaker 写主播名、嘉宾的名字，"
                        f"或者定不到是哪位嘉宾时写 {speaker_v8.GUEST_LABEL}。")
    elif has_nonhost:
        labels, (session_line, speaker_item) = [None] * len(track), presence.unlinked_review_header(ctx.clip_dir, names, speaker_v8.HOST, channel.HOST, speaker_v8.GUEST_LABEL, speaker_v8.EVIDENCE_KINDS)
    else:
        session_line = f"本场只有主播一人（{names}），所有台词都是主播，不分说话人。"
        speaker_item = "2. 说话人：单人场次，不查。"
    findings = (package / "findings.md").read_text(encoding="utf-8") if (package / "findings.md").exists() else ""
    hook = ctx.state.data["clip"]["hook"]
    chosen = None
    if not hook.strip():
        candidates = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
        chosen = candidates.get("chosen")
    selection_hook, hook_origin = _selection_context(hook, chosen)
    cover_text, image_review = _cover_review_materials(ctx.clip_dir)
    materials = "\n\n".join([
        anomaly_sheet.review_section(ctx.clip_dir, linked=bool(linked)), "## FMR 检查（findings.md，仅供参考）\n" + findings,
        f"## 本片看点（来源：{hook_origin}）\n" + selection_hook,
        "## 标题\n" + (pkg / "title.txt").read_text(encoding="utf-8"),
        "## 封面字（title/candidates.json）\n" + cover_text,
        "## 选中封面既有 CPA 图像判读（cover/cand/choose.json；本次文字复审未独立看图）\n" + image_review,
        "## 简介\n" + (pkg / "description.txt").read_text(encoding="utf-8"), "## 标签\n" + review_tags(json.loads((pkg / "tags.json").read_text(encoding="utf-8"))),
        *filter(None, [graph_context.review_section(ctx, track), spelling_evidence.clip_chat_section(ctx, doubts, numbers, track), answer_context.review_section(ctx, doubts, numbers, track, linked=bool(linked), focused=focused)]),  # background; what a reply answers (U756)
        "## 字幕疑点（final_cues 是最终字幕里的序号）\n" + json.dumps(_review_doubts(doubts, numbers), ensure_ascii=False, indent=1)
        + spelling_evidence.for_review(ctx, doubts, numbers, track) + prelisten_dispatch.review_note(ctx),
        "## 最终字幕（序号 时间 " + ("[说话人] " if labels is not None else "") + "文字）\n" + _track_lines(track, labels),
    ])
    return session_line, speaker_item, materials


def _with_review_materials(prompt: str, materials: str) -> str:
    # Insert evidence last so literal template tokens in a hook, reason, or subtitle are never expanded.
    before, marker, after = prompt.rpartition("{materials}")
    if not marker:
        raise ValueError("review prompt missing {materials}")
    return before + materials + after


def review_prompt(ctx: Ctx) -> str:
    """Review the current package using the shared factual materials and hold rule."""
    session_line, speaker_item, materials = _review_materials(ctx, focused=False)
    rules, _sources = title_authority.review_rules()   # U74: the skill's title rules, read now and put in last
    session_marker = "\x00SESSION\x00"
    context_marker = "\x00COMPILATION\x00"
    prompt = _render("review.md", session=session_marker, speaker_item=speaker_item, hold_rule=doubt_policy.HOLD_RULE,
                     compilation_context=context_marker, guest=speaker_v8.GUEST_LABEL,
                     host=speaker_v8.HOST, **review_pair_objection.prompt_fields(), pairing_line=title_understanding.clip_pairing_line(ctx)).replace("{title_rules}", rules).replace("{cover_fix}", cover_import.review_slot(ctx))
    from .step6_cover import _compilation_context

    prompt = prompt.replace(session_marker, session_line).replace(context_marker, _compilation_context(ctx))
    return _with_review_materials(prompt, materials)


def review_held_prompt(ctx: Ctx, held_ids: Sequence[str]) -> str:
    """Ask only for the missing legacy dispositions, using the same factual material rendering."""
    session_line, speaker_item, materials = _review_materials(ctx, focused=True)
    session_marker = "\x00SESSION\x00"
    context_marker = "\x00COMPILATION\x00"
    prompt = _render("review_held.md", session=session_marker, speaker_item=speaker_item,
                     hold_rule=doubt_policy.HOLD_RULE, compilation_context=context_marker,
                     guest=speaker_v8.GUEST_LABEL, host=speaker_v8.HOST)
    targets = "## 本次只处置的疑点 ID\n" + json.dumps(list(held_ids), ensure_ascii=False)
    from .step6_cover import _compilation_context

    prompt = prompt.replace(session_marker, session_line).replace(context_marker, _compilation_context(ctx))
    return _with_review_materials(prompt, targets + "\n\n" + materials)


def apply_fixes(ctx: Ctx, review: ReviewAnswer, *, audio_doubt_ids: Set[str] = frozenset()) -> ReviewApplied | StepOutcome:
    """Apply permitted review fixes and holds; counts describe actual changes.  A refused cover stops the review."""
    changed: ReviewApplied = {"subtitles": 0, "speakers": 0, "title": False, "cover": False, "tags": False, "holds": 0,
                              "decisions": 0, "skipped": [], "cpa": []}
    track = subtitle_track.read_track(ctx.clip_dir)
    review, dissent = review_owner.split(ctx, review, changed["skipped"])    # the owner's subtitles and title: not the review's
    if dissent is not None:
        changed["dissent"] = dissent
        dissent_register.add(ctx.state, dissent)      # kept in the clip's state until disposed of
    fixes = review.get("fixes") or {}
    changed["skipped"].extend(review_reach.unsupported(fixes))
    linked = linked_session(ctx.session)
    has_speakers = (ctx.clip_dir / "speaker/speaker.srt").exists() and all(c.get("speaker") for c in track)
    read_aloud: list[str] = []
    edited = read_aloud_copy.settle_edits(ctx.clip_dir, _subtitle_edits(fixes.get("subtitles") or [], track, changed["skipped"]), track, read_aloud)  # type: ignore[arg-type]
    pre_write_doubts, pre_write_numbers = current_doubts(ctx)
    blocked_edit_ids = playbook_vote.protect_review_edits(edited, (pre_write_doubts, pre_write_numbers), playbook_vote.audio_decisions(review, audio_doubt_ids), changed["skipped"], review.get("doubt_decisions"), audio_doubt_ids)
    unheard_ids = spelling_doubts.guard_unheard_review_edits(edited, track, (pre_write_doubts, pre_write_numbers), audio_doubt_ids, changed["skipped"])
    if read_aloud:
        changed["read_aloud"] = read_aloud
    reviewed = frozenset(spelling_doubts.reviewed_cues(edited, track, (pre_write_doubts, pre_write_numbers)))
    rejected_cues: set[int] = set()
    edited = settle_review.settle_edits(ctx, edited, track, changed, reviewed_cues=reviewed, rejected_cues=rejected_cues)
    blocked_edit_ids |= set(unheard_ids)
    if rejected_cues:
        blocked_edit_ids |= {
            str(d["id"])
            for d in pre_write_doubts
            if any(n in rejected_cues for n in pre_write_numbers.get(str(d["id"]), ()))
        }
    if has_speakers and (linked or any(c.get("speaker") != speaker_v8.HOST for c in track)):
        changed["speakers"] = _speaker_edits(fixes.get("speakers") or [], track, edited, changed["skipped"],
                                             guest_identity.speaker_names(ctx.clip_dir, track) if linked else [None] * len(track),
                                             [n for n in participant_names(ctx.session) if n != speaker_v8.HOST] if linked else [], ctx.clip_dir, linked=linked)
    elif fixes.get("speakers"):
        changed["skipped"].append("speaker fixes not applied: 单人场次或缺少完整说话人轨道")
    hold_rows = [h for h in review.get("holds") or [] if isinstance(h, dict)]
    pre_hold_owner = {n: did for did, ns in pre_write_numbers.items() for n in ns}
    resolved_holds: list[tuple[ReviewHold, int | None, str | None]] = []
    for hold in hold_rows:
        n = _cue_number(hold.get("cue_id"), len(track))
        resolved_holds.append((hold, n, pre_hold_owner.get(n) if n is not None else None))
    held_doubt_ids: set[str] = {did for _h, _n, did in resolved_holds if did is not None}
    if edited:
        changed["subtitles"] = _write_edits(ctx, track, edited, linked=linked, has_speakers=has_speakers, preserve_words=reviewed)
        if adopted := review_owner.adopted_lines(ctx, track, edited):
            changed["adopted"] = adopted
    if "doubt_decisions" in review:
        changed["decisions"] = _apply_doubt_decisions(
            ctx,
            review["doubt_decisions"],
            changed["skipped"],
            audio_doubt_ids,
            blocked_edit_ids=blocked_edit_ids,
            held_doubt_ids=held_doubt_ids,
        )
    if hold_rows:
        changed["holds"] = _add_review_holds(ctx, hold_rows, track, changed["skipped"], resolved=resolved_holds)
    if unheard_ids:
        changed["holds"] += spelling_doubts.escalate_unheard_holds(ctx.clip_dir, unheard_ids)
    changed["subtitles"] += sum(i.verdict.kind == "soften" for i in curse_rule.settle_ctx(ctx, rewrite=True))
    if refused := review_pair_objection.apply(ctx, fixes, changed):      # review objects; only step 6 writes the pair
        return refused
    changed["tags"] = _tags_fix(ctx, fixes["tags"], changed["skipped"]) if "tags" in fixes else False
    return changed


def _speaker_edits(fixes: Sequence[ReviewFix | None], track: Sequence[subtitle_track.TrackCue],
                   edited: dict[int, subtitle_track.TrackCue], skipped: list[str], names: Sequence[str | None],
                   guests: Sequence[str], clip_dir: Path, *, linked: bool = True) -> int:
    """Apply valid speaker fixes to `edited` (TASK-18, presence.solo_speaker_refusal); return changed count."""
    for fix in fixes:
        n = _cue_number((fix or {}).get("cue_id"), len(track))
        label = str((fix or {}).get("speaker") or "").strip()
        callin = presence.callin_guest_aliases(clip_dir, track[n - 1]["start_s"], track[n - 1]["end_s"], track=track) if n is not None else set()
        if n is None or label not in {speaker_v8.HOST, speaker_v8.GUEST_LABEL, *guests, *callin}:
            skipped.append(f"speaker fix not applied (no such cue or unknown label): {fix!r}"[:160])
            continue
        if label in guests and track[n - 1].get("speaker") == speaker_v8.GUEST_LABEL and names[n - 1] not in (None, label):
            skipped.append(f"speaker fix not applied (第 {n} 句复审认为是{label}，第 4 步定的是{names[n - 1]}；嘉宾之间是谁不在复审里改): {fix!r}"[:200])
            continue
        if label in guests or label in callin:
            label = speaker_v8.GUEST_LABEL
        why, need_content = presence.solo_speaker_refusal(clip_dir, linked, track[n - 1].get("speaker"), label, track[n - 1]["start_s"], track[n - 1]["end_s"])
        if why:
            skipped.append(f"speaker fix not applied (第 {n} 句，{why}): {fix!r:.80}")
            continue
        if track[n - 1].get("speaker") != label and need_content and (why := speaker_v8.content_evidence(fix, subtitle_track.plain_text(track[n - 1]["text"]))):
            skipped.append(f"speaker fix not applied ({why}): {fix!r}"[:160])
            continue
        if track[n - 1].get("speaker") != label:
            edited[n] = cast(subtitle_track.TrackCue, dict(edited.get(n, track[n - 1]), speaker=label))
        elif n in edited:
            edited[n] = cast(subtitle_track.TrackCue, dict(edited[n], speaker=label))
            if edited[n]["text"] == track[n - 1]["text"]:
                edited.pop(n)
    return sum(c.get("speaker") != track[n - 1].get("speaker") for n, c in edited.items())


def _write_edits(ctx: Ctx, track: Sequence[subtitle_track.TrackCue], edited: dict[int, subtitle_track.TrackCue], *, linked: bool,
                 has_speakers: bool, preserve_words: Set[int] = frozenset()) -> int:
    """Write the edited cues into the one cue list (rewritten texts canoned and shaped, the release shape over the
    whole track) and record the text fixes in the doubt table.  Returns how many cue texts changed."""
    texts = {n: c["text"] for n, c in edited.items() if c["text"] != track[n - 1]["text"]}
    _record_text_fixes(ctx, texts, track)   # before the renumbering: the doubt rows that own these cues
    masks = normalize.derive_protected_spans(ctx.clip_dir, [edited.get(i, c) for i, c in enumerate(track, 1)])
    out: list[subtitle_track.TrackCue] = []
    for n, cue in enumerate(track, 1):
        if n in texts:
            out.extend(writing_canon.shape_review_edit(edited[n], preserve_words=n in preserve_words,
                                                       protected_spans=masks[n - 1] if masks else None))
        else:
            out.append(edited.get(n, cue))
    shaped, lone = writing_canon.release_shape(ctx.clip_dir, out, one_speaker=not (linked or any(c.get("speaker") not in (None, "", speaker_v8.HOST) for c in out)))
    subtitle_track.write_track(ctx.clip_dir, shaped, speakers=has_speakers)
    from .stage_impl import record_lone
    record_lone(ctx.clip_dir, lone, fresh=False)
    return len(texts)


# what a review may have meant as a prefix (the envelope's opener or another bracket): such a title is not given a second one
_PREFIX_LIKE = (ENVELOPE_OPENER, "[", "［", "〔", "(", "（")


def _title_fix(ctx: Ctx, title: str, skipped: list[str], cpa_calls: list[CpaEvent], *,
               by: str = "review", reviewer: str | None = None, review_reason: str | None = None,
               call_id: str = "review-title-judge", judgments: list[dict[str, Any]] | None = None,
               prepared: dict[str, Any] | None = None, allow_published: bool = False,
               cover_override: list[str] | None = None) -> bool:
    """Adopt a canonical title only after the step-6 checks and whole-pair judgment.

    A body without a prefix inherits the current prefix; a supplied bracketed prefix is checked as written."""
    from . import title_acceptance, title_verdicts
    from .revise_run import keeps_title
    from .step6_title import (checks_on, cover_lines_on_cover, judged_whole, publish_gate_violations, title_inputs,
                              title_judge, with_cover_of)

    current_title = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip()
    if not title:
        return False
    receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt or {}
    if receipt.get("by") == "reviewer" and by != "reviewer":
        skipped.append("review title not applied: the named reviewer chose this title")
        return False
    cid = str(ctx.state.data["clip"].get("cid") or "")
    approved = title_verdicts.required().approved(cid) if receipt.get("by") != "owner" else None
    if receipt.get("by") == "owner" or approved:
        skipped.append("review title not applied: the channel owner chose this title")
        return False
    if keeps_title(ctx.state) and not allow_published:     # a revision changes title only through the published edit
        skipped.append("review title not applied: a revision keeps the published title (改题走只改标题的工具)")
        return False
    current_envelope = parse_talk_title(current_title)
    if current_envelope is not None and not title.lstrip().startswith(_PREFIX_LIKE):
        title = current_envelope.prefix + title.strip()    # a body alone: who is in the clip is the clip's, not the review's
    canon_title = normalize.canon_text(title)[0]
    broken = gates.title_banned(canon_title)
    if broken:
        skipped.append(f"title breaks 维护者's title rules {broken}")
        return False
    retry_reviewer = (by == "reviewer" and receipt.get("by") == "reviewer"
                      and receipt.get("reviewer") == reviewer and receipt.get("review_reason") == review_reason)
    if canon_title == current_title and not retry_reviewer:
        return False
    gate = publish_gate_violations(canon_title) + (["placeholder_identity"] if placeholder_as_person(ctx.session, canon_title) else [])
    if gate:
        skipped.append(f"review title fails the publish gate {gate}")
        return False
    names = participant_names(ctx.session)
    _track, lines, _srt = title_inputs(ctx, names)
    checks = checks_on(ctx, canon_title)
    if not checks["ok"]:
        skipped.append(f"review title fails step 6's title checks {checks['failed']}：" + "；".join(checks["reasons"])[:300])
        return False
    cover = cover_override if cover_override is not None else cover_lines_on_cover(ctx)
    imported = cover_import.imported_cover(ctx)
    shown_lines = imported["lines"] if imported is not None else (cover or [])
    judged = title_judge(ctx, call_id, lines, canon_title, shown_lines, cpa_calls, pair=True,
                         exaggeration_support=title_acceptance.support_of_receipt(receipt, canon_title))
    if isinstance(judged, StepOutcome):
        skipped.append(f"review title not judged (CPA call failed): {judged.note}"[:200])
        return False
    if judgments is not None:
        judgments.append(dict(judged))
    if why := judged_whole(judged):      # the cover is already rendered: the title goes out only if both hold
        skipped.append("review title fails the skill judge: " + "；".join(why)[:300])
        return False
    judged = with_cover_of(judged, cover)
    prior_receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt
    saved_cover = cover if (cover and isinstance(judged.get("cover"), dict) and judged["cover"].get("overall") == "PASS") else None
    raw_involved = prior_receipt.get("involved") if prior_receipt else None
    involved = [x for x in raw_involved if isinstance(x, str)] if isinstance(raw_involved, list) else None
    retitle_evidence = prior_receipt.get("retitle_evidence") if prior_receipt else None
    if prepared is not None:
        prepared.update(title=canon_title, judge=judged, cover_lines=saved_cover, involved=involved,
                        retitle_evidence=retitle_evidence if isinstance(retitle_evidence, str) else None)
        return True
    title_path = ctx.clip_dir / "title/title.txt"
    if by == "reviewer":
        from .reselect import SUPERSEDED
        from .state import ClipState, StateError

        if ClipState.load(ctx.state.path).data["clip"].get("status") == SUPERSEDED:
            raise StateError(f"{cid} is SUPERSEDED; retitle the replacement")
    if by != "reviewer":
        title_path.write_text(canon_title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, canon_title, by, judged, cover_lines=saved_cover, involved=involved,
                           retitle_evidence=retitle_evidence if isinstance(retitle_evidence, str) else None,
                           reviewer=reviewer, review_reason=review_reason, atomic=by == "reviewer")
    if by == "reviewer":
        from .step_io import _write_atomic

        _write_atomic(title_path, canon_title + "\n")
    return True


def _tags_fix(ctx: Ctx, tags: Any, skipped: list[str]) -> bool:
    from .step7_tags import apply_review_tags
    return apply_review_tags(ctx, tags, skipped=skipped)


def _record_text_fixes(ctx: Ctx, texts: dict[int, str], track: Sequence[subtitle_track.TrackCue]) -> None:
    """The doubt table follows the subtitles: a doubt row whose final cue the review rewrote carries the new text, and
    already-held rows keep their uncertainty until a valid explicit final decision says otherwise."""
    if not texts:
        return
    path = ctx.clip_dir / "subs/doubts.json"
    doubts = cast(list[ReviewDoubt], json.loads(path.read_text(encoding="utf-8")))
    numbers = doubt_numbers(ctx, doubts)
    for d in doubts:
        mine = [n for n in numbers.get(str(d["id"]), []) if n in texts]
        if mine:
            before = d.get("final_text")
            was_held = doubt_policy.is_hold(d)
            owned = numbers[str(d["id"])]
            d["final_text"] = "".join(subtitle_track.plain_text(texts.get(n, track[n - 1]["text"])) for n in owned)
            if not was_held:
                d["confidence"] = "高"
            d["review_note"] = f"复审改写（原为「{before}」）"
            if d.get("state") != "UNRESOLVED" or not was_held:
                d["state"] = "ADOPT"
    path.write_text(json.dumps(doubts, ensure_ascii=False, indent=2), encoding="utf-8")


def _apply_doubt_decisions(ctx: Ctx, decisions: object, skipped: list[str], audio_doubt_ids: Set[str] = frozenset(),
                           *, blocked_edit_ids: Set[str] = frozenset(),
                           held_doubt_ids: Set[str] = frozenset()) -> int:
    """Apply only unambiguous, fully specified CPA judgments to the existing doubt rows."""
    if not isinstance(decisions, list):
        skipped.append("doubt decisions not applied (expected a list)")
        return 0
    path = ctx.clip_dir / "subs/doubts.json"
    doubts = cast(list[ReviewDoubt], json.loads(path.read_text(encoding="utf-8")))
    by_id = {d["id"]: d for d in doubts}
    selected = {d["id"]: d for d in current_doubts(ctx)[0]}
    ids = [d.get("id") for d in decisions if isinstance(d, dict) and isinstance(d.get("id"), str)]
    count = 0
    for decision in decisions:
        if not isinstance(decision, dict):
            skipped.append(f"doubt decision not applied (not an object): {decision!r}"[:160])
            continue
        did, confidence = decision.get("id"), decision.get("confidence")
        affects, reason = decision.get("affects_meaning"), decision.get("reason")
        if (not isinstance(did, str) or not did or did not in by_id or ids.count(did) != 1
                or sum(d.get("id") == did for d in doubts) != 1
                or confidence not in ("高", "低") or type(affects) is not bool
                or not isinstance(reason, str) or not reason.strip()):
            skipped.append(f"doubt decision not applied (invalid or ambiguous): {decision!r}"[:160])
            continue
        if did in held_doubt_ids:
            skipped.append(f"doubt decision {did} not applied: same cue has an explicit review hold")
            continue
        row = by_id[did]
        selected_text = selected[did].get("final_text")
        if not playbook_vote.review_decision_allowed(
            row,
            did,
            confidence,
            audio_doubt_ids,
            skipped,
            affects_meaning=affects,
            edit_blocked=did in blocked_edit_ids,
            selected_text=selected_text,
        ):
            continue
        row["confidence"] = confidence
        row["affects_meaning"] = affects
        if row.get("state") == "UNRESOLVED" and confidence == "高" and str(selected_text or "").strip():
            row["state"] = "FIT_CONTEXT"
            row["final_text"] = selected_text
        row["review_note"] = f"复审最终判断：{reason.strip()}"
        count += 1
    if count:
        path.write_text(json.dumps(doubts, ensure_ascii=False, indent=2), encoding="utf-8")
    return count


def _add_review_holds(ctx: Ctx, holds: Sequence[ReviewHold], track: Sequence[subtitle_track.TrackCue],
                      skipped: list[str], *,
                      resolved: Sequence[tuple[ReviewHold, int | None, str | None]] | None = None) -> int:
    """A sentence the reviewer finds undecided and meaning-changing is held under the same rule as step 3's: the doubt
    rows of that final cue are marked low confidence and affecting the meaning, with the reviewer's reason; a cue with
    no doubt row gets one.  Returns the number of cues held."""
    from . import cue_renumber

    path = ctx.clip_dir / "subs/doubts.json"
    doubts = cast(list[ReviewDoubt], json.loads(path.read_text(encoding="utf-8")))
    by_id = {str(d["id"]): d for d in doubts}
    if resolved is None:
        numbers = doubt_numbers(ctx, doubts)
        owner = {n: did for did, ns in numbers.items() for n in ns}
        items: list[tuple[ReviewHold, int | None, str | None]] = [
            (h, (cn := _cue_number(h.get("cue_id"), len(track))), owner.get(cn) if cn is not None else None)
            for h in holds
        ]
    else:
        items = list(resolved)
    needs_post = any(n is not None and (did is None or did not in by_id) for _h, n, did in items)
    post_track: list[subtitle_track.TrackCue] = []
    cmap: cue_renumber.CueMap | None = None
    post_owner: dict[int, str] = {}
    if needs_post:
        post_track = subtitle_track.read_track(ctx.clip_dir)
        cmap = cue_renumber.number_map(track, post_track)
        post_owner = {cn: did for did, ns in doubt_numbers(ctx, doubts).items() for cn in ns}
    count = 0
    for hold, n, bound_did in items:
        if n is None:
            skipped.append(f"hold not applied (no such cue): {hold!r}"[:160])
            continue
        reason = str(hold.get("reason") or "").strip() or "复审：定不下且影响意思"
        row = by_id.get(bound_did) if bound_did is not None else None
        if row is None:
            mapped = cmap.get(n) if cmap is not None else None
            target_n = (mapped[0] if mapped else None) if cmap is not None else n
            if target_n is not None and post_owner.get(target_n) in by_id:
                row = by_id[post_owner[target_n]]
            else:
                cue = post_track[target_n - 1] if (target_n is not None and 1 <= target_n <= len(post_track)) else track[n - 1]
                base_n = target_n if target_n is not None else n
                rid = f"rv{base_n:03d}"
                suffix = 2
                while rid in by_id:
                    rid = f"rv{base_n:03d}_{suffix}"
                    suffix += 1
                row = {"id": rid, "cue_id": None, "start_s": cue["start_s"], "end_s": cue["end_s"],
                       "current": subtitle_track.plain_text(cue["text"]), "state": "KEEP",
                       "final_text": subtitle_track.plain_text(cue["text"]), "source": "CPA_REVIEW"}
                doubts.append(row)
                by_id[rid] = row
        spelling_doubts.add_review_candidates(row, hold)
        row["confidence"] = "低"
        row["affects_meaning"] = True
        row["review_note"] = f"复审：{reason}"
        count += 1
    path.write_text(json.dumps(doubts, ensure_ascii=False, indent=2), encoding="utf-8")
    return count


def _focused_review(ctx: Ctx, review: ReviewAnswer, held_ids: Sequence[str]) -> tuple[ReviewAnswer, list[str]]:
    """Keep a focused answer within the held IDs and their own final cues."""
    doubts, numbers = current_doubts(ctx)
    targets = set(held_ids)
    allowed_cues = {n for d in doubts if d["id"] in targets for n in numbers.get(d["id"], [])}
    count = len(subtitle_track.read_track(ctx.clip_dir))
    skipped: list[str] = []
    raw_fixes = review.get("fixes") or {}
    fixes: ReviewFixes = {}
    if not isinstance(raw_fixes, dict):
        skipped.append("focused fixes not applied (expected an object)")
        raw_fixes = {}
    skipped.extend(review_reach.unsupported(raw_fixes))
    for key in ("subtitles", "speakers"):
        rows = raw_fixes.get(key) or []
        if not isinstance(rows, list):
            skipped.append(f"focused {key} fixes not applied (expected a list)")
            continue
        selected: list[ReviewFix | None] = []
        for row in rows:
            if isinstance(row, dict) and _cue_number(row.get("cue_id"), count) in allowed_cues:
                selected.append(cast(ReviewFix, row))
            else:
                skipped.append(f"focused {key} fix outside the held cues: {row!r}"[:160])
        fixes[key] = selected
    raw_holds = review.get("holds") or []
    kept_holds: list[ReviewHold] = []
    outside_holds = False
    if isinstance(raw_holds, list):
        for hold in raw_holds:
            if isinstance(hold, dict) and _cue_number(hold.get("cue_id"), count) in allowed_cues:
                kept_holds.append(hold)
            else:
                outside_holds = True
    elif raw_holds:
        outside_holds = True
    if raw_fixes.get("title") or raw_fixes.get("cover") or raw_fixes.get("tags") or outside_holds:
        skipped.append("focused title, cover, tags, or new holds not applied (outside the held scope)")
    scoped: ReviewAnswer = {"fixes": fixes, "notes": review.get("notes") or [],
                            "review_md": review.get("review_md")}
    if kept_holds:
        scoped["holds"] = kept_holds
    if "doubt_decisions" in review:
        decisions: object = review["doubt_decisions"]
        if isinstance(decisions, list):
            keep = []
            for decision in decisions:
                if (isinstance(decision, dict) and isinstance(decision.get("id"), str)
                        and decision["id"] in targets):
                    keep.append(decision)
                else:
                    skipped.append(f"focused decision outside the held IDs: {decision!r}"[:160])
            scoped["doubt_decisions"] = cast(list[ReviewDoubtDecision], keep)
        else:
            skipped.append("focused doubt decisions not applied (expected a list)")
    return scoped, skipped


def _combine_reviews(main: ReviewAnswer, focused: ReviewAnswer) -> ReviewAnswer:
    """Apply the later focused answer over the main answer before touching the shared tracks."""
    combined = cast(ReviewAnswer, dict(main))
    fixes = cast(ReviewFixes, dict(main.get("fixes") or {}))
    later = focused.get("fixes") or {}
    # Keep both answers in order: the same shared validators decide which later fix can supersede the earlier one.
    fixes["subtitles"] = [*(fixes.get("subtitles") or []), *(later.get("subtitles") or [])]
    fixes["speakers"] = [*(fixes.get("speakers") or []), *(later.get("speakers") or [])]
    combined["fixes"] = fixes
    if focused.get("holds"):
        combined["holds"] = [*(main.get("holds") or []), *(focused.get("holds") or [])]
    if "doubt_decisions" in focused:
        later_decisions = focused["doubt_decisions"]
        earlier = main.get("doubt_decisions")
        if isinstance(later_decisions, list) and isinstance(earlier, list):
            ids = {d.get("id") for d in later_decisions if isinstance(d, dict) and isinstance(d.get("id"), str)}
            combined["doubt_decisions"] = [d for d in earlier if not isinstance(d, dict)
                                          or not isinstance(d.get("id"), str) or d.get("id") not in ids] \
                                          + later_decisions
        else:
            combined["doubt_decisions"] = later_decisions
    return combined


def _review_record(review: ReviewAnswer, applied: ReviewApplied, call: CpaEvent, *, calls: list[CpaEvent],
                   focused: ReviewAnswer | None = None, held_ids: list[str] | None = None) -> ReviewRecord:
    notes = [n for n in review.get("notes") or [] if isinstance(n, dict)]
    # an answer in the older shape (verdict / findings) loses nothing: its findings are kept as notes, marked
    notes += [{"item": f.get("item", ""), "cue_id": f.get("cue_id", "-"),
               "text": f"（旧格式 {f.get('severity', '')}）{f.get('text', '')}"}
              for f in review.get("findings") or [] if isinstance(f, dict)]
    if focused is not None:
        notes = [{**n, "text": f"（既有复审历史）{n.get('text', '')}"} for n in notes]
        notes += [{**n, "text": f"（遗留疑点处置）{n.get('text', '')}"}
                  for n in focused.get("notes") or [] if isinstance(n, dict)]
    record: ReviewRecord = {"call": call.get("call_id"), "cpa": [*calls, *applied["cpa"]],
                            "applied": cast(ReviewCounts, {k: v for k, v in applied.items()
                                                           if k not in {"skipped", "cpa", "dissent", "adopted", "read_aloud", "cover_notes"}}),
                            "skipped": applied["skipped"], "notes": notes, "rebuild": False}
    review_owner.carry(record, applied)
    _normalize_structural_fields(review, record)
    if held_ids is not None:
        record["held_ids"] = held_ids
    return record


def _write_review_md(ctx: Ctx, review: ReviewAnswer, record: ReviewRecord,
                     focused: ReviewAnswer | None = None) -> Path:
    """REVIEW.md = reviewer's report plus pipeline adoption record (applied fixes, holds, structural gate, notes)."""
    doubts, numbers = current_doubts(ctx)
    held = doubt_policy.holds(doubts)
    applied = record["applied"]
    struct_v = structural_seal_gate(record)
    struct_lines = [] if struct_v.ok else [f"- 结构门禁扣留（{struct_v.reason_code}）：{struct_v.detail}"]
    lines = [*step_io.review_fallback_lines(record["cpa"]), *(
        [str(review.get("review_md") or "").strip()] if focused is None else
        ["## 既有复审（历史记录，未含本次遗留疑点处置）", str(review.get("review_md") or "").strip(),
         "", "## 遗留疑点处置（仅指定疑点）", str(focused.get("review_md") or "").strip()]),
        "", "## 流水线采用记录",
        review_reach.adoption_summary(applied, record), *struct_lines,
        *(f"- 未采用：{s}" for s in record["skipped"]),
        *(f"- {s}" for s in review_reach.note_warnings(ctx, record["notes"], applied)),
        f"- {doubt_policy.hold_label(held)}：{len(held)} 句" + ("" if not held else "：" + doubt_policy.held_summary(held, numbers)),
        *doubt_policy.overruled_review_lines(doubts, held), *(f"- {line}" for line in call_budget.review_note(ctx.state.data, record, ctx.clip_dir)),
        *(f"- 最终疑点判断 {d['id']}：confidence={d.get('confidence')}，affects_meaning={d.get('affects_meaning')}；{d.get('review_note')}"
          for d in doubts if str(d.get("review_note") or "").startswith("复审最终判断：")),
        *(f"- 记录：{n.get('item', '')} 第 {n.get('cue_id', '-')} 句 {n.get('text', '')}" for n in record["notes"])]
    path = _pkg(ctx) / "REVIEW.md"
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return path


def _saved_review(record: ReviewRecord, call_id: str | None = None) -> CpaEvent | StepOutcome:
    call = call_id if call_id is not None else record.get("call")
    matches = [event for event in record.get("cpa", []) if event.get("call_id") == call]
    if not isinstance(call, str) or not call or len(matches) != 1:
        return _fail("CPA_CALL_FAILED", "saved review call is missing or ambiguous")
    original = matches[0]
    cache_path = original.get("cache_path")
    if not isinstance(cache_path, str) or not cache_path:
        return _fail("CPA_CALL_FAILED", "saved review cache path is missing", cpa=[original])
    try:
        raw = json.loads(Path(cache_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _fail("CPA_CALL_FAILED", f"saved review cache unreadable: {type(exc).__name__}", cpa=[original])
    if (not isinstance(raw, dict) or raw.get("complete") is not True or type(raw.get("rc")) is not int
            or raw["rc"] != 0 or not isinstance(raw.get("response_text"), str) or not raw["response_text"].strip()):
        return _fail("CPA_CALL_FAILED", "saved review cache is not a complete successful answer", cpa=[original])
    return cast("CpaEvent", {**raw, **original, "rc": raw["rc"], "complete": raw["complete"],
                             "response_text": raw["response_text"], "cached": True})


FOCUSED_CALL_FILES = ("review-held.*", "review-wide-held-*")
REVIEW_STATE_KEYS = ("review", "rewind", "revisions")


def forget_review(state: ClipState, clip_dir: Path) -> int:
    """Clear review state keys, wide_held artifacts, and saved focused prompts (state is not saved here)."""
    from . import cover_rewind, wide_held
    for key in REVIEW_STATE_KEYS:
        cast("MutableMapping[str, object]", state.data).pop(key, None)
    cover_rewind.forget_review(state)
    shutil.rmtree(clip_dir / wide_held.ROOT, ignore_errors=True)
    root, deleted = clip_dir.resolve(), 0
    for pattern in FOCUSED_CALL_FILES:
        for path in (clip_dir / "cpa").glob(pattern):
            if path.is_file() and path.resolve().is_relative_to(root):
                path.unlink()
                deleted += 1
    return deleted


def _prepare_focused_call(ctx: Ctx, record: ReviewRecord, held_ids: list[str],
                          call_id: str, *, target_key: str = "held_ids",
                          addition: str = "") -> tuple[CpaEvent, bool] | StepOutcome | None:
    """Preserve or verify the focused call identity and its original question before dispatch."""
    targets_store = cast(MutableMapping[str, list[str]], record)
    existing = [c for c in record.get("cpa", []) if c.get("call_id") == call_id]
    prompt_path = ctx.clip_dir / "cpa" / f"{call_id}.prompt.txt"
    completion_path = ctx.clip_dir / "cpa" / f"{call_id}.completion.txt"
    if existing:
        if len(existing) != 1:
            return _fail("CPA_CALL_FAILED", "saved focused review call is ambiguous", cpa=existing)
        if target_key not in targets_store:
            targets = focused_retry.held_targets_from_prompt(prompt_path.read_bytes().decode("utf-8")) if prompt_path.is_file() else None
            if not targets:
                return _fail("CPA_CALL_FAILED", "saved focused review targets are missing", cpa=existing)
            targets_store[target_key] = targets
        elif focused_retry.valid_held_targets(targets_store[target_key]) is None:
            return _fail("CPA_CALL_FAILED", "saved focused review targets are invalid", cpa=existing)
        if prompt_path.is_file() and focused_retry.held_targets_from_prompt(prompt_path.read_bytes().decode("utf-8")) != targets_store[target_key]:
            return _fail("CPA_CALL_FAILED", "saved focused review targets disagree with prompt", cpa=existing)
        return existing[0], True
    else:
        if not held_ids and not prompt_path.exists() and not completion_path.exists():
            return None
        recovering_request = False
        if prompt_path.exists():
            recovering_request = True
            prompt = prompt_path.read_bytes().decode("utf-8")
            targets = focused_retry.held_targets_from_prompt(prompt)
            if not targets:
                return _fail("CPA_CALL_FAILED", "saved focused review prompt has no usable targets")
        elif completion_path.exists():
            return _fail("CPA_CALL_FAILED", "saved focused review prompt is missing")
        else:
            if (targets := focused_retry.valid_held_targets(held_ids)) is None:
                return _fail("CPA_CALL_FAILED", "focused review targets are invalid")
            prompt = review_held_prompt(ctx, targets) + addition
            if bad := answer_context.missing_context(ctx, targets, prompt, *current_doubts(ctx), subtitle_track.read_track(ctx.clip_dir), linked=bool(linked_session(ctx.session))):
                return _fail("ANSWER_CONTEXT_MISSING", f"focused review of {bad}: a no-majority doubt in an answering position without its answer context")
            _write_atomic(prompt_path, prompt)
        primary_model, effort, _, _note = _cpa_settings_of("review")
        cache = _cpa_cache_path(ctx, prompt, effort=effort, model=primary_model)
        event: CpaEvent = {"call_id": call_id, "model": primary_model, "effort": effort, "stream": True,
                           "purpose": "review", "file": str(ctx.clip_dir / "cpa" / call_id), "cache_path": str(cache)}
        targets_store[target_key] = targets
        record["cpa"].append(event)
        ctx.state.put(REVIEW_KEY, record)
        return event, recovering_request


def _focused_terminal(ctx: Ctx, record: ReviewRecord, held_ids: list[str], *, call_id: str = "review-held",
                      target_key: str = "held_ids", addition: str = "") -> CpaEvent | StepOutcome | None:
    """Reuse a complete terminal, or resume a prepared request with its original prompt and call identity."""
    prepared = _prepare_focused_call(ctx, record, held_ids, call_id, target_key=target_key, addition=addition)
    if prepared is None or isinstance(prepared, StepOutcome):
        return prepared
    event, recovering_request = prepared
    prompt_path = ctx.clip_dir / "cpa" / f"{call_id}.prompt.txt"
    cache_path = event.get("cache_path")
    if not isinstance(cache_path, str) or not cache_path:
        return _fail("CPA_CALL_FAILED", "focused review cache path is missing", cpa=[event])
    if Path(cache_path).exists() or event.get("complete") is True:
        return _saved_review(record, call_id)
    if "rc" in event and not focused_retry.may_resume_focused(event):
        return _fail("CPA_CALL_FAILED", event.get("stderr_tail") or str(event.get("reason") or "focused call failed"), cpa=[event])
    if not prompt_path.is_file():
        return _fail("CPA_CALL_FAILED", "prepared focused review prompt is missing", cpa=[event])
    prompt, (primary_model, effort, _, _note) = prompt_path.read_bytes().decode("utf-8"), _cpa_settings_of("review")
    if not focused_route_valid(ctx, event, prompt, cache_path, primary_model, effort):    # a deploy changed the route: another request
        return _focused_terminal(ctx, record, set_aside_focused_call(ctx, record, event, target_key), call_id=call_id, target_key=target_key, addition=addition)
    if recovering_request and "rc" not in event:
        try:
            recovered = recover_cpa_terminal(ctx.adapters.remote, call_id=call_id, prompt_text=prompt,
                                             model=primary_model, effort=effort, remote_dir=ctx.remote_dir)
            if recovered is not None:
                answer = cast("CpaEvent", {**recovered, "cached": True, "purpose": "review"})
                _record_cpa_files(ctx, call_id, prompt, answer, Path(cache_path), only_missing=True)
                _cache_cpa_answer(Path(cache_path), answer, keep_http_log=True)
                index = next(i for i, c in enumerate(record["cpa"]) if c.get("call_id") == call_id)
                record["cpa"][index] = _log(answer)
                ctx.state.save()
                return answer
        except (OSError, ValueError, RuntimeError) as exc:
            return _fail("CPA_CALL_FAILED", f"focused terminal recovery failed: {exc}", cpa=[event])
    result = _ask_cpa(ctx, call_id, prompt, purpose="review", json_object=True)
    index = next(i for i, c in enumerate(record["cpa"]) if c.get("call_id") == call_id)
    record["cpa"][index] = _log(result)
    ctx.state.save()
    if result.get("complete") is not True or type(result.get("rc")) is not int or result["rc"] != 0:
        return _fail("CPA_CALL_FAILED", result.get("stderr_tail") or str(result.get("reason") or
                     "focused call has no complete terminal"), cpa=[result])
    return result


def _review_answer(call: CpaEvent, *, saved: bool) -> ReviewAnswer | StepOutcome:
    try:
        answer = cast(ReviewAnswer, _json_object_from_text(call["response_text"]))
    except ValueError:
        if saved:
            # _fail removes unparseable caches; recorded terminals must remain intact.
            return StepOutcome(False, reason="CPA_RESPONSE_UNPARSEABLE", note=call.get("file", ""), cpa=[_log(call)])
        return _fail("CPA_RESPONSE_UNPARSEABLE", call.get("file", ""), cpa=[call])
    return answer


def _replace_call(calls: list[CpaEvent], event: CpaEvent) -> list[CpaEvent]:
    logged = _log(event)
    return [logged if c.get("call_id") == event.get("call_id") else c for c in calls]


def _finish_rebuilt_review(ctx: Ctx, record: ReviewRecord, pkg: Path) -> StepOutcome | None:
    """Finish an adopted rebuild, or persist its end before handling a missing legacy disposition."""
    if not (record.get("rebuild") and ctx.state.data.get("rewind", {}).get("by") == "review"
            and (pkg / "REVIEW.md").is_file()):
        return None
    # A fresh review's own rebuild is not a second review.  An older interrupted rebuild may still have the
    # legacy missing disposition, so inspect its saved answer before taking the fast completion branch.
    has_focused = any(c.get("call_id") == "review-held" for c in record.get("cpa", []))
    needs_legacy = False
    if (not record.get("wide_held") and not record.get("fresh_rebuild") and not has_focused
            and doubt_policy.holds(current_doubts(ctx)[0])):
        saved_main = _saved_review(record)
        if isinstance(saved_main, StepOutcome):
            return saved_main
        saved_answer = _review_answer(saved_main, saved=True)
        if isinstance(saved_answer, StepOutcome):
            return saved_answer
        needs_legacy = "doubt_decisions" not in saved_answer
    if has_focused:
        stored_focused = _focused_terminal(ctx, record, [])
        if isinstance(stored_focused, StepOutcome):
            return stored_focused
        if stored_focused is None:
            return _fail("CPA_CALL_FAILED", "saved focused review is missing")
        answer = _review_answer(stored_focused, saved=True)
        if isinstance(answer, StepOutcome):
            return answer
    missing = review_reach.missing(ctx, record.get("reach", {}))
    if missing:
        return _fail("REVIEW_FIX_NOT_IN_PACKAGE", "；".join(missing) + "；不 attest、不封存", cpa=record["cpa"])
    if record.get("reach"):
        review_reach.confirm(pkg / "REVIEW.md")
    record["rebuild"] = False
    record.pop("pending_rewind", None)
    if not needs_legacy:
        record.pop("fresh_rebuild", None)
    ctx.state.save()
    if needs_legacy:
        return None
    # The earlier calls stay in this step's record even though rewind dropped the step entry.
    return _finish_or_wide(ctx, record,
                           ["复审要求的成片包重建已完成" + ("，已核对修改到达包内" if record.get("reach") else "") + "（未再次询问 CPA；调用记录保留）"])


def _focused_answer(ctx: Ctx, record: ReviewRecord, review: ReviewAnswer,
                    had_focused: bool) -> tuple[CpaEvent, ReviewAnswer] | StepOutcome | None:
    """Read the existing focused answer or obtain the one missing legacy disposition."""
    doubts, _numbers = current_doubts(ctx)
    legacy_ids = ([d["id"] for d in doubts if doubt_policy.is_hold(d)]
                  if "doubt_decisions" not in review and not record.get("fresh_rebuild") else [])
    result = (None if record.get("fresh_rebuild") and not had_focused
              else _focused_terminal(ctx, record, legacy_ids))
    if isinstance(result, StepOutcome) or result is None:
        return result
    if not _cpa_ok(result):
        return _fail("CPA_CALL_FAILED", result.get("stderr_tail", ""), cpa=[result])
    parsed = _review_answer(result, saved=True)
    if isinstance(parsed, StepOutcome):
        return parsed
    return result, parsed


def _review_rewind(ctx: Ctx, applied: ReviewApplied, before_grades: dict[str, str]) -> tuple[str, ...]:
    """Rebuild only the products invalidated by the adopted review."""
    rewind: tuple[str, ...]
    if applied["subtitles"] or applied["speakers"]:
        rewind = REWIND_SUBTITLES
    elif applied["title"]:
        rewind = REWIND_TITLE
    elif applied.get("cover") or applied["tags"]:
        rewind = REWIND_TAGS
    else:
        rewind = ()
    after_grades = {d["id"]: grade_of(d) for d in current_doubts(ctx)[0]}
    if before_grades != after_grades and not rewind:
        rewind = REWIND_TAGS     # the package's doubt grades changed: rebuild the package only
    return rewind


def _review_process(ctx: Ctx, record: ReviewRecord, applied: ReviewApplied, *, recovering: bool,
                    focused_call: CpaEvent | None, had_focused: bool) -> list[str]:
    """Describe the adopted review and the provenance of any focused disposition."""
    main_call = next((c for c in record.get("cpa", []) if c.get("call_id") == record.get("call")), None) or {}
    process = [review_reach.process_summary(applied, record, {**main_call, "model": main_call.get("model") or _cpa_settings_of("review")[0]})]
    if recovering:
        process.insert(0, "复用已记录的 CPA 复审终态（cached，未再次请求；新补材料未进入原复审）")
    if focused_call is not None:
        foc_fb = f"（{focused_call['fallback_note']}，待人工抽查）" if focused_call.get("fallback_note") else ""
        process.append("遗留疑点缺项处置：" + ("复用原 focused 终态" if had_focused or focused_call.get("cached") else "新增一次 focused 请求") + f"；范围仅指定疑点{foc_fb}")
    process.append(f"CPA 明确处置既有疑点 {applied['decisions']} 条")
    process += [f"最终疑点判断 {d['id']}：confidence={d.get('confidence')}，"
                f"affects_meaning={d.get('affects_meaning')}；{d.get('review_note')}"
                for d in current_doubts(ctx)[0]
                if str(d.get("review_note") or "").startswith("复审最终判断：")]
    process += [f"未采用：{s}" for s in applied["skipped"]] + review_owner.process_lines(applied.get("dissent")) + applied.get("adopted", []) + applied.get("read_aloud", []) + applied.get("cover_notes", [])
    process += review_reach.note_warnings(ctx, record["notes"], applied)
    process += [f"复审记录：{n.get('item', '')} 第 {n.get('cue_id', '-')} 句 {str(n.get('text', ''))[:160]}"
                for n in record["notes"]]
    return process


def _wide_round_snapshot(ctx: Ctx, number: int, *, restore: bool) -> None:
    """Restore a partially applied review to its pre-application text before replaying its saved terminal."""
    from . import wide_held

    root = ctx.clip_dir / wide_held.ROOT / f"round-{number}"
    for rel in ("subs/final.srt", "subs/doubts.json", "subs/entity_settle.json", "subs/semantic_challenge.json", "speaker/speaker.srt", "pkg/REVIEW.md"):
        current, saved = ctx.clip_dir / rel, root / rel
        if restore:
            if saved.exists():
                shutil.copyfile(saved, current)
        elif current.exists():
            saved.parent.mkdir(parents=True, exist_ok=True)
            if not saved.exists():
                shutil.copyfile(current, saved)


def _write_wide_review(ctx: Ctx, wide: WideProgress) -> None:
    from . import wide_held

    before = (ctx.clip_dir / wide_held.ROOT / "before/pkg/REVIEW.md").read_text(encoding="utf-8").rstrip()
    review = ctx.state.data.get("review")
    fb = step_io.review_fallback_lines((review.get("cpa") if review else None) or ())
    lines = ([*(line for line in fb if line and line not in before), ""] if fb and any(line and line not in before for line in fb) else []) + [before, "", "## 复审后加长窗口的疑点处置"]
    for number, row in enumerate(wide["rounds"], 1):
        if row.get("phase") == "applied":
            lines += [f"\n### 第 {number} 轮（仅指定疑点）", str(row.get("review_md") or "").strip(),
                      *(f"- 未采用：{s}" for s in row.get("skipped", []))]
    doubts, numbers = current_doubts(ctx)
    held = doubt_policy.holds(doubts)
    lines.append(f"\n- 当前{doubt_policy.hold_label(held)}：{len(held)} 句" + ("：" + doubt_policy.held_summary(held, numbers) if held else ""))
    _write_atomic(_pkg(ctx) / "REVIEW.md", "\n".join(lines).strip() + "\n")


def _finish_or_wide(ctx: Ctx, record: ReviewRecord, process: list[str]) -> StepOutcome:
    """Use the existing focused review and rewind path for at most two post-review listening rounds."""
    from src.autoslice.base import mai_gate_runtime as _mai_gate_rt
    from . import wide_held

    wide = record.get("wide_held")
    if wide and wide["rounds"] and wide["rounds"][-1].get("phase") == "applying":
        _wide_round_snapshot(ctx, len(wide["rounds"]), restore=True)
    doubts, numbers = current_doubts(ctx)
    held = doubt_policy.audio_holds(doubts)
    if wide is None:
        if not held:
            wide_held.snapshot_before(ctx)
            return _finish(ctx, cpa=record["cpa"], process=process +
                           ["复审后宽窗：" + ("无待补听疑点；" if doubt_policy.holds(doubts) else "hold 0 → 0；") + "窗口 0；MAI/MOSS/3.8/CPA 调用 0/0/0/0"])
        wide = wide_held.prepare(ctx, held, numbers)
        record["wide_held"] = wide
        ctx.state.save()
    if not (_pkg(ctx) / "REVIEW.md").exists():
        _write_wide_review(ctx, wide)
    row: WideRound
    allow_reentry = bool(wide["rounds"] and len(wide["rounds"]) >= wide_held.MAX_ROUNDS and wide["rounds"][-1].get("phase") == "applied")
    while held and (
        len(wide["rounds"]) < wide_held.MAX_ROUNDS
        or wide["rounds"][-1].get("phase") != "applied"
        or (allow_reentry and wide_held.has_incomplete_asr_for_holds(ctx.clip_dir, wide, held)
            and not _mai_gate_rt.is_quota_cooldown_active(gate_dir=effective_mai_gate_dir()))
    ):
        is_reentry = bool(wide["rounds"] and wide["rounds"][-1].get("phase") == "applied")
        if is_reentry:
            allow_reentry, row, number = False, wide["rounds"][-1], len(wide["rounds"])
        elif wide["rounds"] and wide["rounds"][-1].get("phase") != "applied":
            row, number = wide["rounds"][-1], len(wide["rounds"])
        else:
            number = len(wide["rounds"]) + 1
            row = {"phase": "collecting", "held_ids": [str(d["id"]) for d in held]}
            wide["rounds"].append(row)
            ctx.state.save()
        try:
            held_ids = wide_held.active_ids(row["held_ids"], held)
            addition, counts, audio_ids = wide_held.collect(ctx, wide, held_ids, number)
        except (wide_held.WideListeningError, StepStopped) as exc:
            return _fail(exc.reason, str(exc), cpa=record["cpa"])
        call_id, target_key = f"review-wide-held-{number}", f"wide_held_ids_{number}"
        if is_reentry:
            prompt_path = ctx.clip_dir / "cpa" / f"{call_id}.prompt.txt"
            if prompt_path.is_file() and prompt_path.read_bytes().decode("utf-8") == review_held_prompt(ctx, held_ids) + addition:
                break
            if (old_evt := next((c for c in record["cpa"] if c.get("call_id") == call_id), None)) is not None:
                set_aside_focused_call(ctx, record, old_evt, target_key)
        prior = next((c for c in record["cpa"] if c.get("call_id") == call_id and c.get("complete") is True), None)
        call = _focused_terminal(ctx, record, held_ids, call_id=call_id, target_key=target_key, addition=addition)
        if isinstance(call, StepOutcome):
            return call
        if call is None:
            return _fail("CPA_CALL_FAILED", "wide focused review is missing")
        answer = _review_answer(call, saved=True)
        if isinstance(answer, StepOutcome):
            return answer
        if row.get("phase") != "applying":
            _wide_round_snapshot(ctx, number, restore=False)
            row["phase"] = "applying"
            ctx.state.save()
        before_grades = {d["id"]: grade_of(d) for d in current_doubts(ctx)[0]}
        scoped, skipped = _focused_review(ctx, answer, held_ids)
        applied = apply_fixes(ctx, scoped, audio_doubt_ids=audio_ids)
        if isinstance(applied, StepOutcome):
            return review_cover.with_prior_calls(applied, record["cpa"])
        applied["skipped"].extend([*skipped, *review_owner.skipped_lines(applied)])
        process.extend(applied.get("adopted", []) + applied.get("read_aloud", []))
        review_owner.carry(record, applied)
        record["reach"] = {**record.get("reach", {}), **review_reach.snapshot(ctx, applied)}
        after = len(doubt_policy.audio_holds(current_doubts(ctx)[0]))
        rewind = _review_rewind(ctx, applied, before_grades)
        original_call = prior if prior is not None else call
        was_cached = bool(original_call.get("cached"))
        row.update({"phase": "applied", "after_holds": after, "counts": counts,
                    "review_md": answer.get("review_md"), "skipped": applied["skipped"], "cpa_cached": was_cached})
        record["cpa"] = _replace_call(record["cpa"], original_call)
        wide["pending_rewind"], record["rebuild"] = list(rewind), bool(rewind)
        _write_wide_review(ctx, wide)
        ctx.state.save()
        process.append(f"复审后宽窗第 {number} 轮：hold {len(held_ids)} → {after}；窗口 {counts['windows']}；"
                       f"MAI/MOSS/3.8 调用 {counts['mai']}/{counts['moss']}/{counts['38m']}；"
                       f"CPA {'缓存' if was_cached else '原始新调用'} 1 次"
                       + ("（续跑复用终态，未重发）" if prior is not None else ""))
        if rewind:
            return StepOutcome(True, products={"review": str(_pkg(ctx) / "REVIEW.md")}, cpa=record["cpa"],
                               rewind=rewind, note="宽窗复审修改已采用，重建受影响成片", process=process)
        doubts, numbers = current_doubts(ctx)
        held = doubt_policy.audio_holds(doubts)
    process.append(f"复审后宽窗汇总：hold {wide['before_holds']} → {len(held)}；完成 {len(wide['rounds'])} 轮")
    return _finish(ctx, cpa=record["cpa"], process=process)


def step9_review(ctx: Ctx) -> StepOutcome:
    """Step 9.  No batch lock: the review writes no cover and claims no composition (an objection to the pair goes back
    to step 6, which takes the cover lock where it claims, review_pair_objection), so the clips of a batch review at once."""
    pkg = _pkg(ctx)
    package = package_dir(ctx)
    if not package.is_dir() or not (pkg / "final.srt").exists():
        return _fail("PACKAGE_INPUT_MISSING", "step 8 package is missing")
    ctx.state.data.pop("revisions", None)          # the old revision counter (TASK-8 states): no longer used
    record = ctx.state.data.get(REVIEW_KEY)
    if not record or not record.get("rebuild"):
        review_cover.recover(ctx)
    if refused := review_cover.pending_guard(ctx):
        return refused
    if record:
        if record.get("rebuild") and record.get("pending_rewind") and ctx.state.data.get("rewind", {}).get("by") != "review":
            review_cover.finish(ctx)
            return StepOutcome(True, products={"review": str(pkg / "REVIEW.md")},
                               cpa=record["cpa"], rewind=tuple(record["pending_rewind"]), note="恢复复审要求的重建")
        finished = _finish_rebuilt_review(ctx, record, pkg)
        if finished is not None:
            return finished
        wide = record.get("wide_held")
        if wide:
            if record.get("rebuild") and wide.get("pending_rewind"):
                return StepOutcome(True, products={"review": str(pkg / "REVIEW.md")}, cpa=record["cpa"],
                                   rewind=tuple(wide["pending_rewind"]), note="恢复宽窗复审后的重建")
            return _finish_or_wide(ctx, record, ["恢复复审后宽窗的已有进度"])
    recovering = bool(record)
    rec = _saved_review(record) if record else review_cover.resumed_review(ctx) or _ask_cpa(ctx, "review", review_prompt(ctx), purpose="review", json_object=True)
    if isinstance(rec, StepOutcome):
        return rec
    if not _cpa_ok(rec):
        return _fail("CPA_CALL_FAILED", rec.get("stderr_tail", ""), cpa=[rec])
    review = _review_answer(rec, saved=recovering)
    if isinstance(review, StepOutcome):
        return review
    focused: ReviewAnswer | None = None
    focused_call: CpaEvent | None = None
    had_focused = bool(record and any(c.get("call_id") == "review-held" for c in record.get("cpa", [])))
    if record:
        result = _focused_answer(ctx, record, review, had_focused)
        if isinstance(result, StepOutcome):
            return result
        if result is not None:
            focused_call, focused = result
    before_grades = {d["id"]: grade_of(d) for d in current_doubts(ctx)[0]}
    scoped, skipped = _focused_review(ctx, focused, record.get("held_ids", [])) if focused is not None and record else ({}, [])
    applied = apply_fixes(ctx, _combine_reviews(review, scoped) if focused is not None and record else review)
    if isinstance(applied, StepOutcome):
        return review_cover.with_prior_calls(applied, list(record.get("cpa", [])) if record else [_log(rec)])
    applied["skipped"].extend(skipped)
    calls = list(record.get("cpa", [])) if record else [_log(rec)]
    calls = _replace_call(calls, rec)
    if focused_call is not None:
        calls = _replace_call(calls, focused_call)
    record = _review_record(review, applied, rec, calls=calls, focused=focused,
                            held_ids=record.get("held_ids") if record and focused is not None else None)
    record["reach"] = review_reach.snapshot(ctx, applied)
    _write_review_md(ctx, review, record, focused)
    process = _review_process(ctx, record, applied, recovering=recovering, focused_call=focused_call,
                              had_focused=had_focused)
    rewind = _review_rewind(ctx, applied, before_grades)
    ctx.state.put(REVIEW_KEY, record)
    if rewind:
        record["rebuild"] = True
        record["pending_rewind"] = list(rewind)
        if not recovering:
            record["fresh_rebuild"] = True
        ctx.state.save()
        review_cover.finish(ctx)
        return StepOutcome(True, products={"review": str(pkg / "REVIEW.md")}, cpa=record["cpa"], rewind=rewind,
                           note=f"复审修改已写入源文件，待重建并核对 {', '.join(r for r in rewind if r != 'review')}", process=process)
    ctx.state.save()
    return _finish_or_wide(ctx, record, process)


def _finish(ctx: Ctx, *, cpa: list[CpaEvent], process: list[str]) -> StepOutcome:
    """Attest PASS and seal unless structural_seal_gate or doubt_policy.HOLD_RULE holds the package."""
    pkg = _pkg(ctx)
    package = package_dir(ctx)
    review_md = pkg / "REVIEW.md"
    products = {"review": str(review_md)}
    dissent_register.write_section(ctx.state, review_md)
    process = process + dissent_register.process_lines(ctx.state) + curse_rule.process_lines(curse_rule.settle_ctx(ctx, rewrite=False))
    doubts, numbers = current_doubts(ctx)
    held = review_reach.record_notices_and_get_holds(ctx, process, doubts, numbers)
    unresolved = [d for d in doubts if d.get("state") == "UNRESOLVED" and d not in held]
    if unresolved:
        held = [*held, *unresolved]
    structural = structural_seal_gate(ctx.state.data.get(REVIEW_KEY))
    if not structural.ok:
        extra = (f"（同时含{doubt_policy.hold_label(held)} {len(held)} 句：" + "，".join(f"{d['id']}「{d.get('final_text')}」" for d in held) + "）") if held else ""
        msg = f"复审结构门禁扣留（{structural.reason_code}）：{structural.detail}{extra}；成片包已完成，不 attest、不封存"
        return StepOutcome(True, products=products, cpa=cpa, process=process + [msg],
                           note=f"复审结构扣留（{structural.reason_code}）：{structural.detail}，未封存")
    if held:     # #55: the note (what `status` shows) names the held lines, not only PROCESS.md
        lines = "，".join(f"{d['id']}「{d.get('final_text')}」" for d in held)
        process = process + [f"{doubt_policy.hold_label(held)} {len(held)} 句：成片包已完成，不 attest、不封存，保留待处理：{lines}"]
        return StepOutcome(True, products=products, cpa=cpa, process=process,
                           note=f"复审扣留：{doubt_policy.hold_label(held)} {len(held)} 句，未封存：{lines}")
    rid = reviewer_id(step_io.review_effective_model(cpa))
    attest = _fmr("attest", "--package", str(package), "--review", str(review_md),
                  "--reviewer-id", rid, "--verdict", "PASS", "--reviewer-kind", "AGENT")
    process = process + [f"FMR attest（reviewer {rid}，制作人 {maker_id(ctx)}）rc={attest.returncode}"]
    if attest.returncode == 2:
        return _fail("FMR_ATTEST_REFUSED", "复审放行（无扣留句），FMR attest 拒绝：" + (attest.stdout + attest.stderr)[-400:],
                     cpa=cpa, process=process)
    if attest.returncode != 0:
        return StepOutcome(True, products=products, cpa=cpa,
                           note="FMR attest 回执未通过（记录，未封存）", process=process + [attest.stdout[-300:]])
    seal = _fmr("seal", "--package", str(package), *revision_authority.fmr_args(ctx))
    process.append(f"FMR seal rc={seal.returncode}：{(seal.stdout + seal.stderr).strip()[-300:]}")
    if seal.returncode == 2:
        return _fail("FMR_SEAL_REFUSED", (seal.stdout + seal.stderr)[-400:], cpa=cpa, process=process)
    manifest = package / "review_manifest.json"
    if manifest.exists():
        products["review_manifest"] = str(manifest)
    sealed = seal.returncode == 0
    return StepOutcome(True, products=products, cpa=cpa,
                       note=("FMR 已封存（review_manifest.json）" if sealed
                             else "FMR seal 未通过（BLOCK 已记录，未封存，不能上传）"),
                       process=process)


def step10_upload(ctx: Ctx) -> StepOutcome:
    """Only reached with --upload and a non-empty quote (runner).  The whole step is step10_run.run."""
    return step10_run.run(ctx, package_dir(ctx))
