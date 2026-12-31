"""Post-review listening material for still-held doubts; never modifies the doubt evidence table."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypeVar, TypedDict, cast

from src.autoslice.base import mai_gate_runtime as _mai_gate_rt
from src.autoslice.base.mai_gate import is_terminal_window_asr_record as is_terminal_window_asr_record
from .layout import effective_mai_gate_dir

from . import channel_facts, compilation, spelling_doubts, step3_evidence, subtitle_track
from .runner import Ctx
from .step_io import _write_atomic

if TYPE_CHECKING:
    from .srt_text import SrtCue
    from .stage_package import ReviewDoubt


class WideTarget(TypedDict):
    id: str
    target_s: list[float]
    win: str
    self_reference: NotRequired[dict[str, list[str]]]


class WideRound(TypedDict, total=False):
    phase: str
    held_ids: list[str]
    after_holds: int
    counts: dict[str, int]
    review_md: str | None
    skipped: list[str]
    cpa_cached: bool


class WideProgress(TypedDict):
    targets: list[WideTarget]
    windows: list[step3_evidence.ListeningWindow]
    rounds: list[WideRound]
    before_holds: int
    pending_rewind: NotRequired[list[str]]


class AsrResult(TypedDict):
    records: list[step3_evidence.WindowAsrRecord]
    stats: dict[str, int]


class ListenResult(TypedDict):
    records: list[step3_evidence.ListeningRecord]
    stats: dict[str, int]


T = TypeVar("T")
ROOT = "listen/wide-held"     # every file of the review's post-review listening rounds; redo clears it with the review
MAX_ROUNDS = 1                # the listening levels after the review (38m); undecidable.py reads "none left" from it


class WideListeningError(RuntimeError):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def active_ids(requested: Sequence[str], held: Sequence[ReviewDoubt]) -> list[str]:
    """Resume only targets which still need audio, preserving the original target order."""
    current = {str(d["id"]) for d in held}
    active = [did for did in requested if did in current]
    if not active:
        raise WideListeningError("WIDE_REVIEW_SCOPE_CHANGED", "no original wide target still needs audio")
    return active


def _save(path: Path, value: object) -> None:
    _write_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def snapshot_before(ctx: Ctx) -> None:
    before = ctx.clip_dir / ROOT / "before"
    before.mkdir(parents=True, exist_ok=True)
    for rel in ("subs/final.srt", "subs/doubts.json", "subs/entity_settle.json", "subs/semantic_challenge.json", "speaker/speaker.srt", "pkg/REVIEW.md"):
        source = ctx.clip_dir / rel
        if source.exists():
            dest = before / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copyfile(source, dest)


def prepare(ctx: Ctx, held: Sequence[ReviewDoubt], numbers: dict[str, list[int]]) -> WideProgress:
    """Freeze one window per held doubt on the final track and the original pre-listening text files."""
    track = subtitle_track.read_track(ctx.clip_dir)
    clip = ctx.state.data["clip"]
    duration = (clip["end_ms"] - clip["start_ms"]) / 1000
    manifest = compilation.load_manifest(ctx.clip_dir)
    offset = clip["start_ms"] / 1000
    pieces = ([(max(0.0, p["compiled_start_ms"] / 1000 - offset),
                min(duration, p["compiled_end_ms"] / 1000 - offset))
               for p in manifest["pieces"] if p["compiled_end_ms"] / 1000 > offset
               and p["compiled_start_ms"] / 1000 < offset + duration]
              if manifest else [(0.0, duration)])
    bcut = step3_bcut(ctx)
    targets: list[WideTarget] = []
    windows: dict[str, step3_evidence.ListeningWindow] = {}
    for doubt in (d for d in held if not spelling_doubts.is_homophone(d)):
        did = str(doubt["id"])
        owned = numbers.get(did, [])
        if owned:
            first, last = min(owned), max(owned)
            start = float(track[first - 1]["start_s"])
            end = float(track[last - 1]["end_s"])
        else:
            span = subtitle_track.doubt_span(cast(subtitle_track.DoubtTime, doubt), bcut, int(clip["start_ms"]))
            if span is None:
                raise ValueError(f"held doubt {did} has no usable time span")
            start, end = span
            first, last = 1, 0
        if not (0 <= start < end <= duration):
            raise ValueError(f"held doubt {did} has an invalid cut-clock span")
        # Replace the possibly split target with one synthetic cue, leaving its neighbours as context.
        cues: list[SrtCue] = [{"id": n, "start_s": float(c["start_s"]), "end_s": float(c["end_s"]), "text": c["text"]}
                for n, c in enumerate(track, 1) if not first <= n <= last]
        cues.append({"id": -1, "start_s": start, "end_s": end, "text": ""})
        cues.sort(key=lambda c: (c["start_s"], c["end_s"], c["id"]))
        window = step3_evidence.wide_listen_windows(cues, {-1}, duration, pieces)[0]
        existing = windows.setdefault(window["win"], window)
        if existing["audio"] != window["audio"]:
            raise ValueError("wide window identity collision")
        target: WideTarget = {"id": did, "target_s": [start, end], "win": window["win"]}
        if "self_reference_drafts" in doubt:
            names = channel_facts.self_references()
            terms = {term for c in doubt.get("vote_conflicts", []) for term in c.get("candidates", [])}
            target["self_reference"] = {
                "登记称呼": list(names),
                "各遍初稿和自查记录（不是独立听写）": doubt["self_reference_drafts"],
                "本片其他位置的必剪底稿（按语境辨别是谁在称呼谁）": [
                    f'{c["start_s"]:.2f}s {c["text"]}' for c in bcut.values()
                    if (c["end_s"] <= start or c["start_s"] >= end) and any(t in c["text"] for t in terms)
                ][:8],
            }
        targets.append(target)
    snapshot_before(ctx)
    return {"targets": targets, "windows": list(windows.values()), "rounds": [], "before_holds": len(targets)}


def step3_bcut(ctx: Ctx) -> dict[int, SrtCue]:
    from .lane_rules import primary_asr_srt_path
    path = primary_asr_srt_path(ctx.clip_dir)
    if not path.exists():
        return {}
    from .srt_text import parse_srt

    return {c["id"]: c for c in parse_srt(path.read_text(encoding="utf-8"))}


def _load_or_run(path: Path, run: Callable[[], T]) -> T:
    if path.exists():
        return cast(T, json.loads(path.read_text(encoding="utf-8")))
    value = run()
    _save(path, value)
    return value


_PERMANENT_SKIP_REASONS = frozenset({"MAI_API_KEY_MISSING", "MOSS_API_KEY_MISSING", "EXCERPT_EMPTY"})


def _is_clip_sealed(clip_dir: Path, state: Any = None) -> bool:
    if state is not None:
        prod = (state.step("review").get("products") or {}).get("review_manifest")
        if isinstance(prod, str) and prod.strip() and Path(prod).is_file():
            return True
    pkg = clip_dir / "pkg"
    if (pkg / "review_manifest.json").is_file() or any(pkg.glob("*/review_manifest.json")):
        return True
    return any(clip_dir.glob("fmr/out/*/*/review_manifest.json"))


def has_incomplete_asr_for_holds(
    clip_dir: Path,
    wide: Mapping[str, Any] | None,
    audio_holds: Sequence[Mapping[str, Any]],
) -> bool:
    """True when an unsealed clip's held doubts still have non-terminal (win, provider) slots in asr-1.json."""
    if not wide or not audio_holds or _is_clip_sealed(clip_dir):
        return False
    asr_path = clip_dir / ROOT / "asr-1.json"
    if not asr_path.is_file():
        return False
    try:
        doc = json.loads(asr_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    records = doc.get("records") if isinstance(doc, Mapping) else None
    if not isinstance(records, list):
        return False
    held_ids = {str(d["id"]) for d in audio_holds if "id" in d}
    wanted_wins = {str(t["win"]) for t in (wide.get("targets") or ()) if str(t.get("id")) in held_ids and t.get("win")}
    if not wanted_wins:
        return False
    by_slot = {(str(r.get("win")), str(r.get("provider"))): r for r in records if isinstance(r, Mapping)}
    for win in wanted_wins:
        for prov in ("mai", "moss"):
            rec = by_slot.get((win, prov))
            if rec is None:
                return True
            if rec.get("reason_code") in _PERMANENT_SKIP_REASONS:
                continue
            if not is_terminal_window_asr_record(rec):
                return True
    return False


def needs_asr_reentry(state: Any, clip_dir: Path) -> bool:
    """True when Step 9 finished during cooldown on an unsealed clip and MAI is now eligible to re-enter."""
    if state.step("review").get("status") != "DONE":
        return False
    if (state.step("review").get("products") or {}).get("review_manifest") or _is_clip_sealed(clip_dir):
        return False
    review = state.data.get("review") or {}
    wide = review.get("wide_held")
    rounds = wide.get("rounds") if isinstance(wide, Mapping) else None
    if not isinstance(rounds, list) or len(rounds) < MAX_ROUNDS or rounds[-1].get("phase") != "applied":
        return False
    if _mai_gate_rt.is_quota_cooldown_active(gate_dir=effective_mai_gate_dir()):
        return False
    if not (clip_dir / "subs/doubts.json").is_file() or not (clip_dir / "subs/final.srt").is_file():
        return False
    from . import doubt_policy, stage_package as sp

    ctx = Ctx(state=state, session=state.data.get("session") or {}, clip_dir=clip_dir, remote_dir="", adapters=cast(Any, None))
    doubts, _ = sp.current_doubts(ctx)
    return has_incomplete_asr_for_holds(clip_dir, wide, doubt_policy.audio_holds(doubts))


def _collect_asr_2d(ctx: Ctx, path: Path, windows: Sequence[step3_evidence.ListeningWindow]) -> AsrResult:
    """2D (win, provider) convergence: preserve terminal slots with reused=True, re-query only non-terminal slots."""
    prior_records: list[step3_evidence.WindowAsrRecord] = []
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, Mapping) and isinstance(loaded.get("records"), list):
                prior_records = cast(list[step3_evidence.WindowAsrRecord], loaded["records"])
                if not prior_records:
                    return {"records": [], "stats": dict(loaded.get("stats") or {})}
        except (OSError, ValueError):
            prior_records = []
    wanted_names = {w["win"] for w in windows}
    terminal_slots: dict[tuple[str, str], step3_evidence.WindowAsrRecord] = {}
    untouched: list[step3_evidence.WindowAsrRecord] = []
    for rec in prior_records:
        key = (str(rec.get("win") or ""), str(rec.get("provider") or ""))
        if key[0] not in wanted_names:
            untouched.append(cast(step3_evidence.WindowAsrRecord, {**rec, "reused": True}))
        elif key[1] in ("mai", "moss") and is_terminal_window_asr_record(rec):
            terminal_slots[key] = cast(step3_evidence.WindowAsrRecord, {**rec, "reused": True})

    groups: dict[tuple[str, ...], list[step3_evidence.ListeningWindow]] = {}
    for w in windows:
        missing = tuple(p for p in ("mai", "moss") if (w["win"], p) not in terminal_slots)
        if missing:
            groups.setdefault(missing, []).append(w)

    fresh_slots: dict[tuple[str, str], step3_evidence.WindowAsrRecord] = {}
    stats: dict[str, int] = {"requested": 0}
    for idx, (provs, grp_wins) in enumerate(sorted(groups.items())):
        grp_stats: dict[str, int] = {}
        label = "wide-held-1" if (not terminal_slots and len(groups) == 1) else f"wide-held-1-{'-'.join(provs)}-{idx}"
        fetched = step3_evidence._asr_window_pass(ctx, label, grp_wins, provs, stats_out=grp_stats)
        stats["requested"] += int(grp_stats.get("requested", len(grp_wins) * len(provs)))
        for rec in fetched:
            fresh_slots[(str(rec.get("win") or ""), str(rec.get("provider") or ""))] = rec

    merged: list[step3_evidence.WindowAsrRecord] = list(untouched)
    for w in windows:
        for prov in ("mai", "moss"):
            slot = (w["win"], prov)
            if slot in fresh_slots:
                merged.append(fresh_slots[slot])
            elif slot in terminal_slots:
                merged.append(terminal_slots[slot])
    result: AsrResult = {"records": merged, "stats": stats}
    if groups or not path.exists():
        _save(path, result)
    return result


def collect(ctx: Ctx, wide: WideProgress, held_ids: list[str], number: int) -> tuple[str, dict[str, int], set[str]]:
    """Collect only the remaining ids; persist complete provider results for interruption recovery."""
    targets = [t for t in wide["targets"] if t["id"] in held_ids]
    if {t["id"] for t in targets} != set(held_ids):
        raise ValueError("held IDs changed outside the original wide review scope")
    wanted = {t["win"] for t in targets}
    windows = [w for w in wide["windows"] if w["win"] in wanted]
    root = ctx.clip_dir / ROOT
    root.mkdir(parents=True, exist_ok=True)

    def listen(slug: str, label: str) -> ListenResult:
        stats: dict[str, int] = {}
        models = [m for m in step3_evidence.listening_models() if m["slug"] == slug]
        records = step3_evidence._listen_pass(ctx, label, windows, models, prompt="listen_wide.md", stats=stats)
        if records is None:
            raise WideListeningError("LISTEN_TOOL_FAILED", "wide held listening")
        return {"records": records, "stats": stats}

    first_asr = _collect_asr_2d(ctx, root / "asr-1.json", windows)
    first_listen = _load_or_run(root / "listen-1.json", lambda: listen("38m", "wide-held-1"))
    by_win = {w["win"]: w for w in windows}
    blocks: list[dict[str, object]] = []
    audio_ids: set[str] = set()
    for target in targets:
        win = by_win[target["win"]]
        lo = float(win["audio"][0])
        readings = []
        for rec in first_asr["records"]:
            if rec.get("win") != target["win"]:
                continue
            segments = [{"start_s": round(lo + float(s["start_ms"]) / 1000, 3),
                         "end_s": round(lo + float(s["end_ms"]) / 1000, 3),
                         "text": s.get("text", ""), "speaker": s.get("speaker")}
                        for s in rec.get("segments", [])]
            if rec.get("status") == "OK" and any(str(s.get("text") or "").strip() for s in segments):
                audio_ids.add(target["id"])
            readings.append({"channel": rec.get("provider"), "status": rec.get("status"),
                             "segments": segments, "error": rec.get("message", "")})
        for listen_rec in first_listen["records"]:
            if listen_rec.get("win") != target["win"]:
                continue
            lines = []
            for line in listen_rec.get("lines", []):
                if isinstance(line, dict):
                    start = line.get("start_s", line.get("start"))
                    lines.append({"start_s": round(lo + float(start), 3) if start is not None else None,
                                  "text": line.get("text", "")})
                else:
                    lines.append({"start_s": None, "text": str(line)})
            if listen_rec.get("status") == "OK" and any(str(line_row.get("text") or "").strip() for line_row in lines):
                audio_ids.add(target["id"])
            readings.append({"channel": listen_rec.get("slug"), "status": listen_rec.get("status"),
                             "lines": lines, "error": str(listen_rec.get("error", ""))})
        blocks.append({"id": target["id"], "window_s": win["audio"], "target_s": target["target_s"],
                       "readings": readings})
        if "self_reference" in target:
            blocks[-1]["自称核对"] = target["self_reference"]
    counts = {p: sum(1 for r in first_asr["records"] if r.get("provider") == p
                     and not r.get("reused") and r.get("status") != "MISSING") for p in ("mai", "moss")}
    counts["38m"] = int(first_listen["stats"].get("new", 0))
    counts["windows"] = len(windows)
    if number > 1:
        counts.update({"mai": 0, "moss": 0, "38m": 0})
    addition = ("\n\n## 加长窗口的新听写\n每条覆盖标注的整段成片时间，包含目标句及前后句；时间均为成片秒数。"
                "各路为整窗听写，不能直接当成本句；说话人编号仅为各路本次标记。本次复审未直接听音。"
                "多遍专名分歧须结合目标音频见证裁决两种候选；听写不足以判断时按语境定并写明依据，语境也分不出才保持未定。"
                "各路听写是证据不是票：按上面「唯一不放行的规则」里的定字与改判规则裁决，多路写法一致不改变原字的语境依据。\n"
                + json.dumps(blocks, ensure_ascii=False, indent=1) + "\n")
    return addition, counts, audio_ids
