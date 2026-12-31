"""When a clip is over, and whether its day is done with it: one definition (admin, terminal-stops).

Three functions of `auto_run` (the round's choice of clips, the day's recordings, the day's discovery media) and `status` each
carried their own list of what ends a clip, and they disagreed: `recordings_released` let a held clip go and `reclaim_discover`
did not; a clip whose pipeline had judged "this is not made" (`COVERED_BY_EXTERNAL_CLIP`, 12-02: 1373260) was run again every
round and kept its whole day's media for ever, because nothing knew a decision not to make is an answer.  They all ask here.

What ends a clip (`ends`; read from the clip's state and products, nothing is stored, so a clip that already ended needs no
migration, and `redo` to an earlier step forgets the stop or the review and the clip is ordinary again):

- `SUPERSEDED`: a successor replaced it; nothing reads it again.
- `UNDECIDABLE` 「定不下」: the review is done and a sentence is still held after every listening level (`undecidable.py`).
- `DECLINED` 判定不做: the pipeline, by its current rules, judged "this clip is not made / not sent" and stopped: another
  uploader's clip covers it in full (§4 他人已发切片全覆盖我方不传, H62) or has already covered the window with nothing new to
  add (§4 同时刻已有人切须出新意, U76/U222), or a story under 60 s that is not a must-cut and could not be widened
  (`BOUNDARY_TOO_SHORT_NOT_MUST_CUT`, 30-boundary).  That is an answer, not a failure: it is not run again, not counted stuck.

Anything else that stops a clip is 没做完 (`STOPS` says why for every gate code; a code nobody classified is 没做完 too, the
safe side: the clip is run again): a tool failed, an input is missing, the quota or the model gave no answer, or the model's
product did not pass (the boundary was not adopted).  Those are run again, then listed as stuck after `STUCK_AFTER` rounds;
a day whose such clip has had no write for `stale_days` (lane_rules `auto`) and can be rebuilt from the recording on 115 gives up
its discovery media anyway (`abandoned`).

Whether a day is done with a clip (`day_done`): it is published (the registry's verified row, `published`), or it is over
(`ends`; a 「定不下」 clip only while its own package is still there: the owner can still redo it from the package), or
someone kept it back (`upload/HOLD`).  A kept-back clip needs neither the day's recordings (every reader of a recording asks
`source_read.find_recording`: this machine's copy, else 115's copy of the day, held to the size the selection recorded) nor its
discovery media: no step of a clip reads `<work>/<date>/discover/` (only `discover` itself, which has finished the day); `redo`
and `run` read the clip's own work directory, the recording where `find_recording` says and the task's text.

Whether a clip still holds its day's seat (`seat_end`, one more reader of the same definition; admin, gap-seats): a
clip that will never be published gives the seat back the same day - it ended in an answer (`ends`: 定不下, 判定不做, or
superseded with no successor still going), or its HOLD says in its own words that it is not processed again (`不再处理`, the
words 1540's HOLD carries).  A clip that is only kept back for now, or superseded by one that is still going, keeps it.

Checks of this definition are CI tests (`tests/manual_lane/test_terminal_stops.py`), not a gate of the running pipeline: a new gate
code that nobody classified turns the test red.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from . import undecidable as undecidable_module
from .lane_rules import rules
from .reselect import SUPERSEDED
from .stages import STEPS
from .step10_check import HOLD_FILE

if TYPE_CHECKING:
    from .state import ClipState


class Stop(NamedTuple):
    terminal: bool          # True: 判定不做 (an answer); False: 没做完 (to be run again, or fixed)
    basis: str              # the rule or the fact that puts it in its class


# Every reason code a gate (`gates.Verdict.failed`, the gate constants) can give, and the pre-upload recheck's.  CI: a code in
# gates.py that is not here turns `test_terminal_stops` red.  Not here = 没做完.
STOPS: dict[str, Stop] = {
    "DEDUPE_FULL_DUPLICATE": Stop(True, "§4 他人已发切片全覆盖我方不传（H62，the channel's request）"),
    "COVERED_BY_EXTERNAL_CLIP": Stop(True, "§4 同时刻已有人切须出新意（U76/U222）；20-selection §2b：只多不到 3 句、不到 30 秒，没有新意不做"),
    "UPLOAD_EXTERNAL_FULL_DUPLICATE": Stop(True, "同 H62：上传前复查他人切片完整包含本片，不传"),
    "BOUNDARY_SHORT_QUEUED": Stop(False, "不足 60 秒的必切片排进晚间合集（short_queue），合集还要读当天的录像，是等待，不是答案"),
    "TRIM_SHORT_QUEUED": Stop(False, "片中剪除无关话题后净时长不足 60 秒，排进同场短片合集队列（short_queue），不单独成片"),
    "BOUNDARY_NOT_ACCEPTED": Stop(False, "边界判官驳回、重试用完，模型产出不合格；行政裁定：不是终态"),
    "BOUNDARY_OUTSIDE_SEGMENT": Stop(False, "模型给的切点不在本段里：模型产出不合格"),
    "BOUNDARY_TOO_SHORT_NOT_MUST_CUT": Stop(True, "不足 60 秒、非必切、短片扩展后仍不足：至少 1 分钟的规则判了不做（频道的要求，SEL-07）；扩展调用失败是 CPA_CALL_FAILED，不在此"),
    "BOUNDARY_LENGTH_UNREASONABLE": Stop(False, "切出的长度超过 10 分钟：模型产出不合格；不足 60 秒的另有 BOUNDARY_TOO_SHORT_NOT_MUST_CUT / BOUNDARY_SHORT_QUEUED"),
    "CUT_DURATION_MISMATCH": Stop(False, "剪出来的长度与预期不符：工具输出出错，重剪"),
    "DOUBT_STATE_MISSING": Stop(False, "疑点没有状态：上游产物缺字段，工具/模型失败"),
    "DOUBT_UNRESOLVED": Stop(False, "CPA 没给出可用答案（TASK-5）：工具失败，不是判断；判断层面的拦截是 HOLD_RULE=定不下"),
    "REVIEWER_LABEL_STALE": Stop(False, "频道主的听音标注找不到对应字幕句：缺输入，等人或重导"),
    "SPEAKER_MODE_NO_ENABLEMENT_EVIDENCE": Stop(False, "分人配色缺人工启用记录：缺输入"),
    "SPEAKER_MODE_UNKNOWN": Stop(False, "说话人模式未知：配置/输入缺失"),
    "INTRO_NOT_PREPENDED": Stop(False, "片头没接上：工具失败"),
    "INTRO_ID_MISSING": Stop(False, "片头回执没有 id：工具失败"),
    "UPLOAD_HELD": Stop(False, "被留下不发（upload/HOLD）：由 `held` 判，不是流水线的答案；挡不挡当天回收见 `day_done`"),
    "UPLOAD_SUPERSEDED": Stop(False, "片已被替代：由 SUPERSEDED 状态判（`ends`），这条停止记录本身不单独算"),
    "TIGHTEN_GROUPED_FORBIDDEN": Stop(False, "已归并或锁定候选禁止在预起题封阶段盲目收缩窗口"),
    "TIGHTEN_BELOW_MIN_DURATION": Stop(False, "单候选收紧后窗口越界或时长低于 60 秒下限，已拒收收缩并保留原窗"),
    "TIGHTEN_PRIMARY_PEAK_LOST": Stop(False, "单候选收紧切丢原主落点或试图伪造峰值，已拒收收缩并保留原窗"),
    "TIGHTEN_TIER_EVIDENCE_LOST": Stop(False, "单候选收紧切丢评分卡准入证据句，已拒收收缩并保留原窗"),
    "PIECE_OUTSIDE_MEMBER_WINDOW": Stop(False, "合集子段裁剪超出成员原窗或切点无效，拆回独立单条"),
    "PIECE_MISSING_THETA_PEAK": Stop(False, "合集子段缺少共同主题核心落点，拆回独立单条"),
    "PIECE_BREAKS_SETUP_CLOSURE": Stop(False, "合集子段切断面破坏跨句指代前因闭包，拆回独立单条"),
    "PIECE_RETAINS_UNRELATED_SPAN": Stop(False, "合集子段残留与共同主题无关的邻接片段，拆回独立单条"),
    "PIECE_OVERLAP_OR_ORDER_INVALID": Stop(False, "合集子段不足两段或同录像子段重叠乱序，拆回独立单条"),
    "COMPILATION_DURATION_OUT_OF_RANGE": Stop(False, "合集裁剪后总时长不在 60-600 秒有效范围内，拆回独立单条"),
    "COHERENCE_SHAPE_INVALID": Stop(False, "跨时段连贯性输入结构或总时长不合法，拆回独立单条"),
    "COHERENCE_PARTITION_INVALID": Stop(False, "跨时段连贯性后段铺垫/主题划分不完备、重叠或时长异常，拆回独立单条"),
    "COHERENCE_C1_NO_PROPOSITION_ADVANCE": Stop(False, "跨时段接缝未构成命题递进/反转/回收/升级或锚点无效，拆回独立单条"),
    "COHERENCE_C2_SEAM_NOT_SELF_ORIENTING": Stop(False, "纯硬切接缝开头不能自明交代语境或存在悬空指代，拆回独立单条"),
    "COHERENCE_C3_EXTRANEOUS_SETUP_EXCEEDS_ENGAGE": Stop(False, "跨时段后段异质背景铺垫时长超过主题互动时长，拆回独立单条"),
    "REVIEW_STRUCTURAL_HOLD": Stop(False, "复审判定单条核心包袱/前因残缺或合集跨段结构断裂，阻断 attest 与封存待重切"),
    "COMPLIANCE_HIGH_RISK": Stop(True, "合规风险扫描检出高危红线（真实隐私泄露/涉政违法/极端失控网暴），硬阻断不制作不发布"),
    "UPLOAD_COMPLIANCE_BLOCKED": Stop(True, "上传前纵深复核确认成片命中高危合规阻断，严禁上传"),
    "COMPLIANCE_SCAN_INCOMPLETE": Stop(False, "合规风险扫描未完成或返回未锚定无效输出，待重试或修复后重跑"),
    "UPLOAD_COMPLIANCE_UNVERIFIED": Stop(False, "成片缺少有效或与当前包摘要一致的合规扫描回执，重跑打包/复审核验前不发"),
}

EndKind = Literal["SUPERSEDED", "UNDECIDABLE", "DECLINED"]


class End(NamedTuple):
    kind: EndKind
    code: str        # DECLINED: the stop's reason code; else ""
    detail: str      # what status says of it


def stopped_at(state: ClipState) -> tuple[str, str] | None:
    """The first step of the clip that stopped, with its reason; None when nothing stopped."""
    for step in STEPS:
        rec = state.step(step.key)
        if rec.get("status") == "STOPPED":
            return step.key, str(rec.get("reason") or "")
    return None


def is_terminal_stop(reason: str) -> bool:
    return STOPS[reason].terminal if reason in STOPS else False


def _trim_short_queue_end(state: ClipState, clip_dir: Path) -> End | None:
    """A non-must-cut `TRIM_SHORT_QUEUED` clip on a settled COMPLETE day whose `short_queue` ruled it permanently
    ungroupable (`NO_THEME` from mid-clip trim) can never be auto-compiled, so it ends as `DECLINED` and releases the
    day's media.  Owner-marked / must-cut clips (including `NOT_A_THEME`) and any malformed ledger fail closed (None)."""
    if clip_dir.parent.name != "clips":
        return None
    task = clip_dir.parent.parent
    date = str(state.data["clip"].get("recording_date") or "")
    cid = str(state.data["clip"].get("cid") or clip_dir.name)
    if not date or not cid:
        return None
    from . import discover, short_queue
    from .state import StateError

    if short_queue.is_must_cut_clip(state):
        return None
    if not discover.ledger_path(task).is_file():
        return None
    try:
        ledger = discover.load_ledger(task)
        if not isinstance(ledger, Mapping):
            return None
        days = ledger.get("days")
        if not isinstance(days, Mapping):
            return None
        why = short_queue.settled_ungroupable_reason(days.get(date), cid)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StateError):
        return None
    return End("DECLINED", "TRIM_SHORT_QUEUED", why) if why is not None else None


def ends(state: ClipState, clip_dir: Path) -> End | None:
    """Why the clip needs no more rounds (the answer it ended in), or None while it is unfinished."""
    if state.data["clip"].get("status") == SUPERSEDED:
        return End("SUPERSEDED", "", "已被替代")
    if held := undecidable_module.undecidable(state, clip_dir):
        return End("UNDECIDABLE", "", "、".join(f"{d['id']}「{d['sentence']}」" for d in held))
    stop = stopped_at(state)
    if stop is not None and is_terminal_stop(stop[1]):
        return End("DECLINED", stop[1], str(state.step(stop[0]).get("note") or STOPS[stop[1]].basis))
    if stop == ("burn", "TRIM_SHORT_QUEUED") and (end := _trim_short_queue_end(state, clip_dir)) is not None:
        return end
    return None


def held(clip_dir: Path) -> bool:
    """Whether someone kept the clip back (`upload/HOLD`): not run, not sent."""
    return (clip_dir / HOLD_FILE).is_file()


# A HOLD file is free text (`step10_check.held`: who and why).  One that ends the clip says so in a sentence of its own that begins
# with these words; a hold "until X" or "after Y is redone" does not, so it keeps its seat.
HOLD_FOR_GOOD = re.compile(r"(?:^|[。；;\n])\s*不再处理")


def held_for_good(clip_dir: Path) -> bool:
    """Whether the clip's HOLD says it will not be processed again (`HOLD_FOR_GOOD`)."""
    path = clip_dir / HOLD_FILE
    return path.is_file() and HOLD_FOR_GOOD.search(path.read_text(encoding="utf-8")) is not None


def seat_end(state: ClipState, clip_dir: Path, *, state_of: Callable[[str], ClipState | None]) -> str | None:
    """Why the clip no longer holds its day's seat (an `ends` kind, `SUPERSEDED` with no successor, `HELD_FOR_GOOD`), or None
    while it holds it.  A superseded clip stands for its successor: it holds the seat while the successor (`state_of(cid)`, None
    when it has no state) does, down the chain."""
    seen: set[str] = set()
    while True:
        cid = state.data["clip"]["cid"]
        seen.add(cid)
        end = ends(state, clip_dir)
        if end is None or end.kind != "SUPERSEDED":
            break
        successor = state_of(str(state.data["clip"].get("superseded_by") or ""))
        if successor is None or successor.data["clip"]["cid"] in seen:
            return end.kind
        state, clip_dir = successor, clip_dir.parent / successor.data["clip"]["cid"]
    if end is not None:
        return end.kind
    return "HELD_FOR_GOOD" if held_for_good(clip_dir) else None


def day_done(state: ClipState, clip_dir: Path, published: Mapping[str, object]) -> str | None:
    """Why the clip's day need wait for it no longer (`PUBLISHED`, an `ends` kind, or `HELD`), or None while it is still
    needed.  `published` is `title_history.published_clips`: the registry's verified rows, the one definition of online."""
    if state.data["clip"]["cid"] in published:
        return "PUBLISHED"
    end = ends(state, clip_dir)
    if end is not None:
        return None if end.kind == "UNDECIDABLE" and not undecidable_module.kept_for_redo(state, clip_dir) else end.kind
    return "HELD" if held(clip_dir) else None


def last_write(state: ClipState, clip_dir: Path) -> float:
    """The newest write to the clip: its state file or anything under its directory (epoch seconds)."""
    newest = state.path.stat().st_mtime
    for root, _dirs, files in os.walk(clip_dir):
        for name in files:
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                continue          # gone while walking: a writer is at work, and its next write is newer anyway
    return newest


def stale_days() -> float:
    return float(rules("auto")["stale_days"])


def abandoned(state: ClipState, clip_dir: Path, *, now: float) -> bool:
    """An unfinished clip nobody has written to for `stale_days` whose work can be rebuilt from the recording by its interval:
    the interval and the whole-recording subtitles are still here (the recording itself is asked of 115 by the day)."""
    clip = state.data["clip"]
    rebuildable = (clip.get("start_ms") is not None and clip.get("end_ms") is not None and bool(clip.get("source_name"))
                   and bool(clip.get("mac_bcut_srt")) and Path(str(clip["mac_bcut_srt"])).is_file())
    return rebuildable and now - last_write(state, clip_dir) >= stale_days() * 86400


def waiting_clips(task: Path, states: Mapping[str, ClipState], published: Mapping[str, object], *, now: float) -> dict[str, list[str]]:
    """The clips each recording day is still waited for on: not done with (`day_done`) and not given up (`abandoned`: no write for
    `stale_days`, rebuildable from the recording on 115 - what `reclaim_discover` gives up on too)."""
    out: dict[str, list[str]] = {}
    for cid, state in states.items():
        clip_dir = task / "clips" / cid
        if day_done(state, clip_dir, published) is None and not abandoned(state, clip_dir, now=now):
            out.setdefault(str(state.data["clip"].get("recording_date")), []).append(cid)
    return out


def released_days(days: Mapping[str, Mapping[str, object]], waiting: Mapping[str, object]) -> list[str]:
    """The days discovery finished and no clip is waited for on: the days whose recordings may go (`auto_run.recordings_released`)."""
    from .discover import FINISHED

    return sorted(d for d, day in days.items() if day.get("status") in FINISHED and not waiting.get(d))


def structural_hold(state: ClipState, clip_dir: Path) -> str | None:
    """Return structural-hold detail when review=DONE was held unsealed by structural_seal_gate, else None."""
    if state.data["clip"].get("status") == SUPERSEDED or state.step("review").get("status") != "DONE":
        return None
    from . import compilation_coherence_gate as ccg
    from . import wide_held

    if wide_held._is_clip_sealed(clip_dir, state):
        return None
    rev = state.data.get("review")
    if isinstance(rev, Mapping):
        verdict = ccg.structural_seal_gate(rev)
        if not verdict.ok:
            return verdict.detail
    note = str(state.step("review").get("note") or "")
    if "REVIEW_STRUCTURAL_HOLD" in note:
        return note
    return None


def where(state: ClipState, clip_dir: Path, *, otherwise: str) -> str:
    """The place `status` gives for a clip: its own class when it ended in an answer, else the step it is at."""
    end = ends(state, clip_dir)
    if end is None or end.kind == "SUPERSEDED":
        if (detail := structural_hold(state, clip_dir)) is not None:
            return f"复审结构扣留（未封存，REVIEW_STRUCTURAL_HOLD）：{detail[:120]}"
        if state.data["clip"].get("status") != SUPERSEDED and state.step("review").get("status") == "DONE":
            from . import wide_held

            note = str(state.step("review").get("note") or "")
            if not wide_held._is_clip_sealed(clip_dir, state) and "未封存" in note:
                return f"复审未封存：{note[:120]}"
        return otherwise
    return f"定不下（不发）：{end.detail}" if end.kind == "UNDECIDABLE" else f"判定不做（不发）：{end.code}：{end.detail[:120]}"


def notes(state: ClipState, clip_dir: Path) -> list[str]:
    """What `status --cid` adds for the clip."""
    end = ends(state, clip_dir)
    if end is None or end.kind == "SUPERSEDED":
        if (detail := structural_hold(state, clip_dir)) is not None:
            return [f"复审结构扣留（未封存，REVIEW_STRUCTURAL_HOLD）：{detail}（{STOPS['REVIEW_STRUCTURAL_HOLD'].basis}；需重切或 redo --from 9）"]
        return []
    if end.kind == "UNDECIDABLE":
        return [f"定不下（不发）：{end.detail}（复审后听音已走完；终态，不再续跑；频道主愿意可在听音页定）"]
    basis = (
        "片中剪除后净时长不足 60 秒且非必切，当天选片已定局无法自动合集"
        if end.code == "TRIM_SHORT_QUEUED"
        else STOPS[end.code].basis
    )
    return [f"判定不做（不发）：{end.code}：{end.detail}（{basis}；终态，不再续跑，不挡当天回收；要重做 redo 到更早的步骤）"]


def lines(task_dir: Path) -> list[str]:
    """`status`'s class for the whole task: the clips that ended in an answer (定不下 / 判定不做), with the reason."""
    from .state import ClipState

    undecided, declined, struct_held = [], [], []
    for path in sorted((task_dir / "state").glob("*.json")):
        state = ClipState.load(path)
        clip_dir = task_dir / "clips" / path.stem
        end = ends(state, clip_dir)
        if end is not None and end.kind == "UNDECIDABLE":
            undecided.append(f"{path.stem}（{end.detail}）")
        elif end is not None and end.kind == "DECLINED":
            declined.append(f"{path.stem}（{end.code}）")
        elif (detail := structural_hold(state, clip_dir)) is not None:
            struct_held.append(f"{path.stem}（{detail[:60]}）")
    return ([f"定不下（不发）的片（复审后听音已走完，终态，不再续跑；频道主愿意可去听音页定）：{'、'.join(undecided)}"] if undecided else []) + (
        [f"判定不做（不发）的片（流水线按现行规则判了不做，终态，不再续跑、不算卡住、不挡当天回收；redo 到更早的步骤才重开）：{'、'.join(declined)}"]
        if declined else []) + (
        [f"复审结构扣留（未封存，REVIEW_STRUCTURAL_HOLD）的片（未 attest/封存，需重切或 redo --from 9）：{'、'.join(struct_held)}"]
        if struct_held else [])
