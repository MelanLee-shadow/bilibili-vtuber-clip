"""Guards at the start of the package step (step 8), before anything is built or deleted.

SPEECH_WITHOUT_SUBTITLES  a finished clip must not carry a stretch of real speech that has no subtitle (incident:
    the owner marked gift-thanks sentences 删, the import kept only the rest, the video was not cut, and the video went out with
    seconds of speech and no subtitle).  The machine dictation of the clip (asr/bcut.srt, the clip's clock) is held against
    subs/final.srt: between two neighbouring subtitles, a gap of GAP_S or more that holds, whole, dictation with at least
    MIN_SPOKEN_CHARS characters of speech (laughter and filler sounds do not count) fails the step - unless the subtitle
    step was asked about that very stretch and kept it without a line (subs/unsubtitled.json: sung lyrics, a background voice).  The stretch before the
    first and after the last subtitle is not looked at (head and tail belong to the boundary step).  A trim (片中剪除的后继片,
    whose subtitles are imported and on which no ASR runs) inherits the clip it was cut from: that clip's dictation and
    decided stretches through the kept pieces (`inherited`).  No dictation to hold against: SPEECH_CHECK_INPUT_MISSING
    stops the step, naming what is missing; the check is never skipped (15 trims had skipped it).
PUBLISHED_PACKAGE_PROTECTED  a package that is sealed (review_manifest.json) and was used online must not be deleted or
    overwritten: the publication evidence binds the package by path and hash.  Used online is: the package of the clip that is
    the published manuscript itself (its first publication), or - for a successor clip (`<cid>_r<N>`, `<cid>_trim`), whose package
    carries the manuscript's name in its own directory - a package that a manifest of the manuscript's receipt chain attests (the
    first publication, or a completed same-BV video or cover repair).  A successor's package that was sealed but never went
    online is not protected and is made again.  Redoing a used package is done in another directory (a successor clip:
    `revise`, or trim_run).  The registry or the chain cannot be read: also stops (cannot confirm).
FINAL_NOT_LANDSCAPE  a finished clip is 16:9 landscape (1920x1080): burn/final.mp4 narrower than 16:9 fails the step (package_frame;
    a phone stream is staged by step 5, 维护者).
AUDIO_SILENT_UNDER_SUBTITLE  a finished clip must have sound under its subtitles: a subtitle of at least a second whose whole
    time is digital silence in burn/final.mp4 (intro included) fails the step, naming the line and its time (package_audio;
    numbers and their evidence: lane_rules.json audio_under_subtitle).  Where the silence came from does not matter.
REVISION_AUTHORITY_UNBUILT  a successor of a published manuscript gets its same-BV repair authority here (revision_authority);
    when it cannot be built the step stops, so that no package is made that cannot be used for the revision.
ENTITY_UNSETTLED  the clip's entity settlement (subs/entity_settle.json) must have run: a call that failed or suspended the
    clip, a review settlement that failed, or a step 3 that never wrote the record on a clip that holds pronouns stops the
    step (entity_settle.unsettled).  Open items (a pronoun kept as written, a gender not found) do not stop it: they go to
    the question list.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from collections.abc import Mapping
from typing import Any, NamedTuple, TypedDict

from . import doubt_policy, normalize, package_audio, package_frame, revision_authority, subtitle_track, title_acceptance, title_history
from src.autoslice.text.audience_text import assert_subtitle_cues
from src.autoslice.base.contract_rejection import ContractRejection
from .publication_id import publication_cid
from .runner import Ctx, StepOutcome
from .srt_text import SrtCue, parse_srt
from .state import TRANSCRIPT_CUT_MISMATCH as TRANSCRIPT_CUT_MISMATCH
from .step_io import _fail
from .transcript_cut_guard import (
    CUT_DURATION_TOLERANCE_S as CUT_DURATION_TOLERANCE_S,
    transcript_cut_guard as transcript_cut_guard,
    transcript_cut_mismatch as transcript_cut_mismatch,
)

SPEECH_WITHOUT_SUBTITLES = "SPEECH_WITHOUT_SUBTITLES"
SPEECH_CHECK_INPUT_MISSING = "SPEECH_CHECK_INPUT_MISSING"
PUBLISHED_PACKAGE_PROTECTED = "PUBLISHED_PACKAGE_PROTECTED"
GAP_S = 3.0              # a stretch between two neighbouring subtitles at least this long is looked at
MIN_SPOKEN_CHARS = 4     # speech in such a stretch (dictation, laughter and fillers left out) of at least this many characters stops the step
SEAL_FILE = "review_manifest.json"


class Gap(TypedDict):
    start_s: float
    end_s: float
    text: str


def spoken_chars(text: str) -> int:
    """The characters of real speech in a dictation line: no laughter, no filler sounds, no punctuation."""
    return len(doubt_policy.sim_key(normalize.strip_laughter(text)))


def gaps_with_speech(final: list[subtitle_track.TrackCue], dictation: list[SrtCue]) -> list[Gap]:
    """The gaps of `GAP_S` or more between two neighbouring final cues that hold at least `MIN_SPOKEN_CHARS` characters of
    speech, as the dictation lines that lie whole inside the gap (start, end and their text)."""
    out: list[Gap] = []
    for before, after in zip(final, final[1:]):
        low, high = float(before["end_s"]), float(after["start_s"])
        if high - low < GAP_S:
            continue
        inside = [c for c in dictation if low <= float(c["start_s"]) and float(c["end_s"]) <= high]
        if sum(spoken_chars(str(c["text"])) for c in inside) >= MIN_SPOKEN_CHARS:
            out.append({"start_s": low, "end_s": high, "text": " ".join(str(c["text"]).strip() for c in inside)})
    return out


DECIDED_FILE = "subs/unsubtitled.json"


def record_decided(clip_dir: Path, gaps: list[Gap], decided: list[Gap]) -> None:
    """The stretches of `gaps` (what the final subtitles leave without a line) that the subtitle step was asked about
    by name and kept without a subtitle, giving its reason (sung lyrics of an existing song, a voice in the background):
    written for the package step, which does not stop for them.  Nothing decided: the file is removed."""
    kept = [g for g in gaps if any(d["start_s"] < g["end_s"] and g["start_s"] < d["end_s"] for d in decided)]
    path = clip_dir / DECIDED_FILE
    if kept:
        path.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


OWNER_DECIDED_FILE = "subs/not_subtitled.json"      # in a push: [{start_s, end_s, text, reason}] on the clip's clock


def record_owner_decided(clip_dir: Path, decided: list[dict]) -> list[dict]:
    """A push the owner decided (`import-subtitles --decided-by owner`) that names lines he decided to leave without a
    subtitle (OWNER_DECIDED_FILE, with his note as the reason: 系统音、效果音, owner U469): recorded as
    `record_left_out` records them."""
    return record_left_out(clip_dir, decided, "频道主决定不出字幕")


def record_left_out(clip_dir: Path, decided: list[dict], by: str) -> list[dict]:
    """Lines `decided` ([{start_s, end_s, text, reason}] on the clip's clock) that were left out of the final subtitles on
    purpose -- by the owner, or step 3's game-sound check (game_sound.py) -- `by` saying who: the gaps of the final
    subtitles that hold those lines are recorded as decided (DECIDED_FILE, the reason kept), as step 3 records the
    stretches it was asked about, so the package step does not stop for them.  A gap is decided only when what the dictation
    holds in it outside those lines is not speech by itself (under MIN_SPOKEN_CHARS): a gap that also holds speech nobody
    decided on still stops step 8.  Returns the decided gaps; no dictation (asr/bcut.srt): nothing is recorded (step 8 does
    not look either)."""
    from .lane_rules import primary_asr_srt_path

    dictation_file = primary_asr_srt_path(clip_dir)
    if not dictation_file.is_file():
        return []
    final = subtitle_track.parse_blocks((clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    dictation = parse_srt(dictation_file.read_text(encoding="utf-8"))

    def his(start: float, end: float) -> dict | None:
        return next((d for d in decided if float(d["start_s"]) < end and start < float(d["end_s"])), None)
    kept = []
    for gap in gaps_with_speech(final, dictation):
        inside = [c for c in dictation if gap["start_s"] <= float(c["start_s"]) and float(c["end_s"]) <= gap["end_s"]]
        rest = sum(spoken_chars(str(c["text"])) for c in inside if his(float(c["start_s"]), float(c["end_s"])) is None)
        line = his(gap["start_s"], gap["end_s"])
        if line is not None and rest < MIN_SPOKEN_CHARS:
            kept.append({**gap, "reason": f"{by}：{line.get('reason') or ''}（「{line.get('text') or ''}」）"})
    path = clip_dir / DECIDED_FILE
    if kept:        # beside what the subtitle step decided before (a revision carries its predecessor's)
        before = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        path.write_text(json.dumps([*undecided_of(before, kept), *kept], ensure_ascii=False, indent=1), encoding="utf-8")
    return kept


def undecided_of(rows: list, decided: list) -> list:
    """`rows` without those `decided` covers (same stretch, within half a second)."""
    return [g for g in rows if not any(abs(g["start_s"] - d["start_s"]) <= 0.5 and abs(g["end_s"] - d["end_s"]) <= 0.5
                                       for d in decided)]


def undecided(clip_dir: Path, gaps: list[Gap]) -> list[Gap]:
    """`gaps` without the ones the subtitle step decided on (record_decided): same stretch, within half a second."""
    path = clip_dir / DECIDED_FILE
    return undecided_of(gaps, json.loads(path.read_text(encoding="utf-8")) if path.is_file() else [])


class Inherited(NamedTuple):
    origin: str                 # the cid of the clip the trim was cut from
    dictation: list[SrtCue]     # its dictation on the trim's clock
    decided: list[Gap]          # its decided stretches (DECIDED_FILE) on the trim's clock


def inherited(clip_dir: Path, clip: Mapping[str, Any]) -> Inherited | None:
    """What a trim inherits for this check from the clip it was cut from (compilation.json `origin`): that clip's
    asr/bcut.srt and DECIDED_FILE moved through the kept pieces the way trim_run moved its subtitles (each piece at its
    measured length, `trim.moved_bcut`), then onto the trim's cut (`clip` start/end), clipped to it.  None: not a trim.
    ValueError naming the file when the origin's state or dictation cannot be read."""
    from . import compilation, trim

    manifest = compilation.load_manifest(clip_dir)
    if manifest is None or manifest.get("kind") != compilation.KIND_TRIM:
        return None
    origin = str(manifest["origin"]["cid"])
    task = clip_dir.parent.parent
    state = task / "state" / f"{origin}.json"
    from .lane_rules import primary_asr_srt_path

    asr = primary_asr_srt_path(task / "clips" / origin)
    for path in (state, asr):
        if not path.is_file():
            raise ValueError(f"片中剪除的原片 {origin} 缺 {path.relative_to(task)}")
    x_ms = int(json.loads(state.read_text(encoding="utf-8"))["clip"]["start_ms"])
    windows = [((p["source_start_ms"] - x_ms) / 1000,
                (p["source_start_ms"] - x_ms + p["compiled_end_ms"] - p["compiled_start_ms"]) / 1000)
               for p in manifest["pieces"]]
    offset, length = clip["start_ms"] / 1000, (clip["end_ms"] - clip["start_ms"]) / 1000

    def on_cut(rows: list[Any]) -> list[Any]:
        out = []
        for r in trim.moved_bcut(rows, windows):
            start, end = max(0.0, float(r["start_s"]) - offset), min(length, float(r["end_s"]) - offset)
            if end > start:
                out.append({**r, "start_s": round(start, 3), "end_s": round(end, 3)})
        return out
    decided = task / "clips" / origin / DECIDED_FILE
    return Inherited(origin, on_cut(parse_srt(asr.read_text(encoding="utf-8"))),
                     on_cut(json.loads(decided.read_text(encoding="utf-8"))) if decided.is_file() else [])


def _attested(old_package: Path, used: list[dict]) -> bool:
    """Whether `old_package` is one of the `used` packages (title_history.used_packages): its directory is a package_root, or its
    seal is the review manifest a publication attested, by path or by sha256."""
    seal = old_package / SEAL_FILE
    digest = hashlib.sha256(seal.read_bytes()).hexdigest()
    here = {os.path.normpath(p) for p in (old_package, old_package.resolve())}
    seals = {os.path.normpath(p) for p in (seal, seal.resolve())}
    for package in used:
        sealed = package.get("review_manifest")
        if os.path.normpath(package["package_root"]) in here or (
                sealed and (os.path.normpath(sealed["path"]) in seals or sealed["sha256"].removeprefix("sha256:") == digest)):
            return True
    return False


def protected(ctx: Ctx, old_package: Path) -> StepOutcome | None:
    """PUBLISHED_PACKAGE_PROTECTED when `old_package` is sealed and was used online (or that cannot be told), else None.  The one
    definition: step 8 and `redo` both ask it.  Used online: the clip is the published manuscript itself, or (a successor clip)
    the package is attested by the manuscript's receipt chain."""
    clip_cid = str(ctx.state.data["clip"]["cid"])
    cid = publication_cid(clip_cid)
    if not (old_package / SEAL_FILE).is_file():
        return None
    try:
        published = title_history.published_status(ctx, cid)
    except (OSError, ValueError, RuntimeError) as exc:
        return _fail(PUBLISHED_PACKAGE_PROTECTED, f"{old_package} 已封存，读不到出版登记，无法确认「{cid}」是否已发布，"
                     f"不删旧包：{type(exc).__name__}: {exc!s:.200}")
    if not published:
        return None
    if clip_cid != cid:         # a successor: its package carries the manuscript's name but is its own; only a package that went online is protected
        try:
            online = _attested(old_package, title_history.used_packages(ctx, cid))
        except (OSError, ValueError, RuntimeError) as exc:
            return _fail(PUBLISHED_PACKAGE_PROTECTED, f"{old_package} 已封存且「{cid}」已发布，读不到出版登记的回执链，无法判定这个包是否用于过线上，"
                         f"不删旧包：{type(exc).__name__}: {exc!s:.600}")
        if not online:
            return None
        return _fail(PUBLISHED_PACKAGE_PROTECTED, f"{old_package} 已封存，且是「{cid}」线上版本（首发或某次已完成的换视频/换封面）所用的包："
                     f"已发布的包不许覆盖，要改请先 `revise` 建后继片，再在后继片上重做")
    return _fail(PUBLISHED_PACKAGE_PROTECTED, f"{old_package} 已封存且「{cid}」已发布：已发布的包不许覆盖，"
                 f"已发布的片请先 `revise` 建后继片，再在后继片上重做")


def _finished_video(ctx: Ctx) -> tuple[StepOutcome | None, list[str]]:
    """The clip itself, as burned: sound under every subtitle (AUDIO_SILENT_UNDER_SUBTITLE), then 16:9 landscape (FINAL_NOT_LANDSCAPE)."""
    notes: list[str] = []
    for check in (package_audio.check, package_frame.check):
        refused, got = check(ctx)
        if refused:
            return refused, []
        notes += got
    return None, notes


def _load_dictation_for_speech_guard(ctx: Ctx) -> tuple[StepOutcome | None, list[SrtCue], list[Gap], list[str]]:
    """Load clip dictation (or inherited trim dictation + decided gaps) for the speech-without-subtitles guard."""
    from .lane_rules import primary_asr_srt_path

    dictation_file = primary_asr_srt_path(ctx.clip_dir)
    if dictation_file.is_file():
        return None, parse_srt(dictation_file.read_text(encoding="utf-8")), [], []
    try:
        got = inherited(ctx.clip_dir, ctx.state.data["clip"])
    except (OSError, ValueError, KeyError) as exc:
        return _fail(SPEECH_CHECK_INPUT_MISSING, f"没有机器听写（asr/bcut.srt），继承原片识别稿失败：{exc!s:.300}"), [], [], []
    if got is None:
        return (
            _fail(
                SPEECH_CHECK_INPUT_MISSING,
                "没有机器听写（asr/bcut.srt），也不是能继承原片识别稿的片中剪除后继片，做不了有声无字幕检查",
            ),
            [],
            [],
            [],
        )
    note = (
        f"有声无字幕检查：片中剪除的后继片，用原片 {got.origin} 的识别稿按保留区间映射（{len(got.dictation)} 句）"
        + (f"，原片已决定不出字幕的 {len(got.decided)} 段同样映射" if got.decided else "")
    )
    return None, got.dictation, got.decided, [note]


def _check_compliance_guard(ctx: Ctx, notes: list[str]) -> tuple[StepOutcome | None, list[str]]:
    """Run the Step 8 read-only orthogonal compliance guard and merge its PROCESS notes."""
    from . import compliance_gate

    comp_refused, comp_notes = compliance_gate.run_step8_compliance_guard(ctx)
    if comp_refused is not None:
        return comp_refused, []
    return None, [*notes, *comp_notes]


def check(ctx: Ctx, old_package: Path) -> tuple[StepOutcome | None, list[str]]:
    """(the failure that stops step 8, or None; PROCESS lines to add to the step's own).  `old_package`: where the lane
    will build this clip's package, which step 8 deletes first when it is there."""
    if (ctx.clip_dir / "cover/review-transaction/pending.json").exists():
        return _fail("REVIEW_COVER_INCOMPLETE", "复审封面修改中断；先重跑复审以恢复或完成重建"), []
    from . import review_cover

    if (refused := protected(ctx, old_package)) is not None:
        return refused, []
    if refused := review_cover.pending_guard(ctx, active=True):
        return refused, []
    from .cover_layout_feedback import forced_guard
    if refused := forced_guard(ctx):
        return refused, []
    refused, notes = revision_authority.prepare(ctx, old_package.name)
    if refused:
        return refused, []
    refused, video_notes = _finished_video(ctx)
    if refused:
        return refused, []
    notes = [*notes, *video_notes]
    if why := title_acceptance.problem(ctx.clip_dir):      # the title went out only if both judges passed (skill 八.3-4)
        return _fail(title_acceptance.NOT_ACCEPTED, why), []
    if refused := transcript_cut_guard(ctx.clip_dir):
        return refused, []
    from . import entity_settle

    if why := entity_settle.unsettled(ctx):
        return _fail(entity_settle.UNSETTLED, why), []
    refused, dictation, decided, inherit_notes = _load_dictation_for_speech_guard(ctx)
    if refused is not None:
        return refused, []
    notes = [*notes, *inherit_notes]
    final = subtitle_track.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    try:                                                    # the subtitle as it will be burnt: no internal or editorial text
        assert_subtitle_cues(c["text"] for c in final)
    except ContractRejection as exc:
        return _fail(exc.reason_code, exc.detail), []
    found = gaps_with_speech(final, dictation)
    gaps = undecided_of(undecided(ctx.clip_dir, found), decided)
    if len(gaps) < len(found):
        notes = [*notes, f"有声无字幕检查：{len(found) - len(gaps)} 段是字幕步骤被点名问过后决定不出字幕的（{DECIDED_FILE}），不拦"]
    if gaps:
        return _fail(SPEECH_WITHOUT_SUBTITLES, f"两句字幕之间空了 {GAP_S:g} 秒以上而有实际说话内容，共 {len(gaps)} 段："
                     + "；".join(f"{g['start_s']:.1f}-{g['end_s']:.1f}s「{g['text']}」" for g in gaps)), []
    return _check_compliance_guard(ctx, notes)
