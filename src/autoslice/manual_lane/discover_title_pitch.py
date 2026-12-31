"""Title-First selection packaging (`先起标题再做切片`, U442 / U445): pitch title+cover cards and tighten windows before seating.

7-Line Mathematical Spec Card:
1. 观测 (Observation): Broadcast day's candidate pool P = {e_1..e_N} after recall, `lead_ins` and `topics`, with each
   segment's timed `bcut.srt` cues C_s = {(k, start_s, end_s, text)} and optional host voiceprint probabilities v_{s,k}.
2. 未知量 (Unknowns): Per basically-admissible talk candidate e_i, pitched package pi_i = (g_i, T_i, C_i, [a_i, b_i], p_i)
   with g_i in {STRONG, MIDDLE, SKIP}, plus isolated zero-transcript blind feed verdict beta_i = (v_i, r_i).
3. 目标 (Objective): Reject un-titleable MIDDLE/SKIP stretches (`TITLE_NOT_COMPELLING`) before Step 1-5 media cutting,
   rescue uncategorized (`draws == []`) high-clickability hooks when both witnesses endorse (STRONG + CLICK), rank
   compelling candidates by session-wide blind-feed clickability rank ahead of static draw tags, and tighten rambling
   pre/post-amble around the pitched title hook while seeding Step 1 and Step 6.
4. 约束 (Constraints, integer zero-tolerance): Tightened [a_i, b_i] must satisfy s_i <= a_i <= b_i <= e_i,
   new_end_ms - new_start_ms >= round(min_seconds * 1000) (60,000 ms), 1 <= |C_i| <= 3, and preserve >= 1 in-window peak.
5. 可辨识性 (Identifiability): Blind feed ranking operates strictly on SHA-256-shuffled anonymous IDs C01..CM with zero
   transcript, zero `core_draws` scores, and zero editor grade leakage, decoupling clickability from recall score bias.
6. 求解方法 (Method): Batched editor pitch (`discover-title-pitch`, <= 15 candidates/call) + single session-wide blind
   feed tournament (`discover-title-blind`) + bounded sub-interval projection onto `bcut.srt` cue boundaries.
7. 验收判据 (Acceptance & Failure Boundary): `owner_mark` and `must_cut` seats remain invariant; unpitched legacy pools
   preserve `content + burst` rank order identically; if tightening would drop duration below 60 s or candidate is
   multi-piece (`topic_members` / `lead_in`), original window is preserved verbatim.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
import functools
import hashlib
import inspect
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, TypeVar, cast

from src.autoslice.base.cpa_gemini_client import JsonMap, JsonObject, JsonValue
from src.autoslice.selection_scorecard import selection_scorecard_production_admission

from . import channel, channel_facts, core_draws, discover_aids, discover_voices, gates
from .compilation_coherence_gate import verify_tightened_conservation
from .discover_media import write_json
from .lane_rules import rules
from .srt_text import SrtCue, _json_object_from_text, parse_srt
from .state import TitlePitchInfo

if TYPE_CHECKING:
    _F = TypeVar("_F", bound=Callable[..., Any])

    def require(cond: Callable[..., object]) -> Callable[[_F], _F]: ...

    def ensure(cond: Callable[..., object]) -> Callable[[_F], _F]: ...

else:
    _F = TypeVar("_F", bound=Callable[..., Any])

    def _fallback_contract(cond: Callable[..., object], *, post: bool) -> Callable[[_F], _F]:
        sig = inspect.signature(cond)
        params = tuple(sig.parameters)

        def deco(fn: _F) -> _F:
            fn_sig = inspect.signature(fn)

            @functools.wraps(fn)
            def wrapped(*args: object, **kwargs: object) -> object:
                bound = fn_sig.bind(*args, **kwargs)
                bound.apply_defaults()
                if not post:
                    check_args = {k: bound.arguments[k] for k in params if k in bound.arguments}
                    if not cond(**check_args):
                        raise AssertionError(f"Precondition failed on {fn.__name__}")
                res = fn(*args, **kwargs)
                if post:
                    env = {**bound.arguments, "result": res}
                    check_args = {k: env[k] for k in params if k in env}
                    if not cond(**check_args):
                        raise AssertionError(f"Postcondition failed on {fn.__name__}")
                return res

            return cast(_F, wrapped)

        return deco

    try:
        from icontract import ensure, require
    except ImportError:

        def require(cond: Callable[..., object]) -> Callable[[_F], _F]:
            return _fallback_contract(cond, post=False)

        def ensure(cond: Callable[..., object]) -> Callable[[_F], _F]:
            return _fallback_contract(cond, post=True)


SCHEMA = "manual-lane.discover-title-pitches.v1"
FILE = "title_pitches.json"
PITCH_PURPOSE = "discover-title-pitch"
BLIND_PURPOSE = "discover-title-blind"
TITLE_PITCH_CALL_FAILED = "TITLE_PITCH_CALL_FAILED"
PITCH_BATCH_MAX = 15
GRADES = ("STRONG", "MIDDLE", "SKIP")
BLIND_VERDICTS = ("CLICK", "MIDDLE", "SKIP")
CLICK_BONUS = 2.0
TOP3_EXTRA_BONUS = 1.0


class PitchPromptItem(TypedDict, total=False):
    anon_id: str
    sort_hash: str
    cid: str
    cues_by_id: Mapping[str, SrtCue]
    start_cue: int
    end_cue: int
    dur_s: float
    transcript: str
    raw_blob: str
    hook: str
    primary_peak_cue: int | None
    primary_peak_quote: str
    tier_evidence_cues: list[int]
    beat_lines: list[str]


class TitlePitchFileRecord(TypedDict):
    schema: str
    prompt_sha256: str
    candidates: list[str]
    pitches: dict[str, TitlePitchInfo]


class DayPitchSummary(TypedDict, total=False):
    status: str
    evaluated: int
    strong: int
    click: int
    detail: str


class TitlePitchError(ValueError):
    """The title-pitch or blind-feed answer is not usable (logged in ledger without crashing discovery)."""


def _int_of(val: object, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        try:
            return int(val)
        except ValueError:
            return default
    return default


def _float_of(val: object, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val)
        except ValueError:
            return default
    return default


def _cue_int_list(raw: object) -> list[int]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [_int_of(c) for c in raw]


@require(lambda min_confidence: isinstance(min_confidence, (int, float)) and 0.0 <= float(min_confidence) <= 1.0)
@ensure(lambda entry, result: isinstance(result, bool) and (not result or (entry.get("kind") == "talk" and not entry.get("owner_mark"))))
def eligible_for_pitch(entry: JsonMap, *, min_confidence: float = 0.8) -> bool:
    """Whether `entry` passes the basic readability gates and should be pitched a title+cover before seating."""
    if entry.get("kind") != "talk" or entry.get("owner_mark"):
        return False
    conf = entry.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or float(conf) < float(min_confidence):
        return False
    if selection_scorecard_production_admission(cast(Any, entry.get("selection_scorecard"))).get("status") != "ADMIT":
        return False
    return core_draws.gate(entry) is None


@ensure(lambda pitch, result: isinstance(result, bool) and (result if pitch is None else (result == (pitch.get("grade") == "STRONG" and pitch.get("blind_verdict") != "SKIP"))))
def is_compelling_pitch(pitch: TitlePitchInfo | JsonMap | None) -> bool:
    """True when unpitched (legacy) or pitched as STRONG without a blind-read SKIP."""
    if pitch is None:
        return True
    return pitch.get("grade") == "STRONG" and pitch.get("blind_verdict") != "SKIP"


@ensure(lambda entry, result: isinstance(result, bool) and (not result or isinstance(entry.get("title_pitch"), Mapping)))
def rescues_content_floor(entry: JsonMap) -> bool:
    """Dual-witness rescue: editor graded STRONG and zero-context blind feed graded CLICK."""
    pitch = entry.get("title_pitch")
    if not isinstance(pitch, Mapping):
        return False
    return pitch.get("grade") == "STRONG" and pitch.get("blind_verdict") == "CLICK"


@ensure(lambda entry, result: isinstance(result, float) and result in {0.0, CLICK_BONUS, CLICK_BONUS + TOP3_EXTRA_BONUS} and ((result > 0.0) == rescues_content_floor(entry)))
def pitch_points(entry: JsonMap) -> float:
    """Bounded ordering bonus for cards endorsed by both editor (`STRONG`) and blind feed (`CLICK`)."""
    if not rescues_content_floor(entry):
        return 0.0
    pitch = cast(TitlePitchInfo, entry["title_pitch"])
    rank = pitch.get("blind_rank")
    if isinstance(rank, int) and not isinstance(rank, bool) and 1 <= rank <= 3:
        return CLICK_BONUS + TOP3_EXTRA_BONUS
    return CLICK_BONUS


@ensure(
    lambda entry, result: isinstance(result, tuple)
    and len(result) == 2
    and result[0] in {0, 1, 2}
    and isinstance(result[1], int)
    and result[1] >= 0
    and ((result[0] == 0) == rescues_content_floor(entry))
)
def seat_rank_tuple(entry: JsonMap) -> tuple[int, int]:
    """Lexicographic Title-First seat priority `(pitch_tier, blind_order)`:
    - Unpitched pool (`title_pitch` absent): `(1, 0)` so legacy `content + burst` ordering is preserved unchanged.
    - Dual-witness (`STRONG + CLICK`): `(0, blind_rank or 999)` so session-wide blind-feed clickability rank leads seating.
    - Single-witness (`STRONG` without `CLICK`): `(1, 999)`.
    - Uncompelling (`MIDDLE`/`SKIP`): `(2, 999)`."""
    pitch = entry.get("title_pitch")
    if not isinstance(pitch, Mapping):
        return 1, 0
    if rescues_content_floor(entry):
        rank = pitch.get("blind_rank")
        ord_rank = rank if isinstance(rank, int) and not isinstance(rank, bool) and rank >= 1 else 999
        return 0, ord_rank
    if is_compelling_pitch(cast(TitlePitchInfo, pitch)):
        return 1, 999
    return 2, 999


@ensure(lambda result: result is None or (isinstance(result, tuple) and len(result) == 2 and result[0] == "TITLE_NOT_COMPELLING" and bool(result[1])))
def gate(entry: JsonMap, pool: Sequence[JsonMap] = ()) -> tuple[str, str] | None:
    """Admission gate for ordinary seats: filters MIDDLE/SKIP candidates that cannot sustain an attractive title."""
    pitch = entry.get("title_pitch")
    if not isinstance(pitch, Mapping) or is_compelling_pitch(cast(TitlePitchInfo, pitch)):
        return None
    topic = entry.get("topic")
    if topic:
        for peer in pool:
            pp = peer.get("title_pitch")
            if peer.get("topic") == topic and isinstance(pp, Mapping) and is_compelling_pitch(cast(TitlePitchInfo, pp)):
                return None
    grade = str(pitch.get("grade") or "MIDDLE")
    bverdict = str(pitch.get("blind_verdict") or "")
    tbody = str(pitch.get("title_body") or "")[:48]
    why = str(pitch.get("why") or pitch.get("blind_why") or "")[:100]
    return "TITLE_NOT_COMPELLING", f"预起标题定级 {grade}/{bverdict}（「{tbody}」）：{why}"[:200]


def _valid_tightened(entry: JsonMap, min_seconds: float, result: JsonObject) -> bool:
    s0, e0 = _int_of(entry.get("start_ms")), _int_of(entry.get("end_ms"))
    s1, e1 = _int_of(result.get("start_ms")), _int_of(result.get("end_ms"))
    if (s1, e1) == (s0, e0):
        return _cue_int_list(result.get("cue_ids")) == _cue_int_list(entry.get("cue_ids"))
    orig_ids = _cue_int_list(entry.get("cue_ids"))
    new_ids = _cue_int_list(result.get("cue_ids"))
    return (
        bool(new_ids)
        and orig_ids[0] <= new_ids[0] <= new_ids[-1] <= orig_ids[-1]
        and s0 <= s1 < e1 <= e0
        and (e1 - s1) >= round(min_seconds * 1000)
    )


@require(lambda tight_start, tight_end, min_seconds: isinstance(tight_start, int) and not isinstance(tight_start, bool) and isinstance(tight_end, int) and not isinstance(tight_end, bool) and float(min_seconds) > 0.0)
@ensure(lambda entry, min_seconds, result: _valid_tightened(entry, float(min_seconds), result))
@ensure(lambda entry, cues_by_id, min_seconds, result: verify_tightened_conservation(entry, result, cues_by_id, min_seconds=float(min_seconds)).ok)
def tighten_candidate_window(
    entry: JsonMap,
    cues_by_id: Mapping[str, SrtCue],
    *,
    tight_start: int,
    tight_end: int,
    peak_cue: int | None = None,
    peak_why: str = "",
    min_seconds: float = gates.CLIP_MIN_SECONDS,
) -> JsonObject:
    """Project `entry` onto `[tight_start, tight_end]` when valid, >= `min_seconds`, and P3.1-conserved."""
    del peak_cue, peak_why
    out: JsonObject = dict(entry)
    raw_ids = entry.get("cue_ids")
    if (
        entry.get("topic")
        or entry.get("topic_members")
        or entry.get("lead_in")
        or entry.get("owner_mark")
        or not isinstance(raw_ids, Sequence)
        or isinstance(raw_ids, (str, bytes))
        or not raw_ids
    ):
        return out
    orig_ids = _cue_int_list(raw_ids)
    s0, e0 = orig_ids[0], orig_ids[-1]
    if not (s0 <= tight_start <= tight_end <= e0) or (tight_start, tight_end) == (s0, e0):
        return out
    if str(tight_start) not in cues_by_id or str(tight_end) not in cues_by_id:
        return out
    new_ids = [str(c) for c in orig_ids if tight_start <= c <= tight_end]
    if not new_ids:
        return out
    start_ms = max(_int_of(entry.get("start_ms")), round(_float_of(cues_by_id[new_ids[0]]["start_s"]) * 1000))
    end_ms = min(_int_of(entry.get("end_ms")), round(_float_of(cues_by_id[new_ids[-1]]["end_s"]) * 1000))
    orig_start_ms, orig_end_ms = _int_of(entry.get("start_ms")), _int_of(entry.get("end_ms"))
    if (end_ms - start_ms) < round(float(min_seconds) * 1000) or (start_ms, end_ms) == (orig_start_ms, orig_end_ms):
        return out

    new_id_ints = {int(c) for c in new_ids}
    raw_peaks = entry.get("peaks")
    orig_peaks: list[JsonValue] = list(raw_peaks) if isinstance(raw_peaks, list) else []
    candidate_out: JsonObject = dict(entry)
    if orig_peaks:
        kept_peaks: list[JsonValue] = [
            p for p in orig_peaks
            if isinstance(p, Mapping)
            and start_ms <= _int_of(p.get("at_ms"), -1) < end_ms
            and (p.get("cue") is None or _int_of(p.get("cue"), -1) in new_id_ints)
        ]
        candidate_out["peaks"] = kept_peaks

    prior_orig = entry.get("original_window")
    sc = entry.get("selection_scorecard")
    if isinstance(prior_orig, Mapping):
        candidate_out["original_window"] = dict(prior_orig)
    else:
        orig_rec: dict[str, Any] = {
            "start_cue": s0,
            "end_cue": e0,
            "cue_ids": [str(x) for x in orig_ids],
            "start_ms": orig_start_ms,
            "end_ms": orig_end_ms,
            "peaks": orig_peaks,
        }
        if isinstance(sc, Mapping):
            orig_rec["selection_scorecard"] = dict(sc)
        candidate_out["original_window"] = orig_rec
    candidate_out["cue_ids"] = list(new_ids)
    candidate_out["start_ms"] = start_ms
    candidate_out["end_ms"] = end_ms
    if isinstance(sc, Mapping):
        new_sc: dict[str, Any] = {**sc, "start_cue": int(new_ids[0]), "end_cue": int(new_ids[-1])}
        cq = sc.get("candidate_quality")
        if isinstance(cq, Mapping):
            cq_ev = _cue_int_list(cq.get("evidence_cues"))
            kept_cq = [c for c in cq_ev if c in new_id_ints]
            if kept_cq:
                new_sc["candidate_quality"] = {**cq, "evidence_cues": kept_cq}
        candidate_out["selection_scorecard"] = new_sc
    if not verify_tightened_conservation(entry, candidate_out, cues_by_id, min_seconds=float(min_seconds)).ok:
        return out
    return candidate_out


@require(lambda expected_ids: len(expected_ids) == len(set(expected_ids)))
@ensure(lambda expected_ids, result: set(result) == set(expected_ids) and all(r.get("grade") in GRADES and 1 <= len(r.get("cover_lines") or []) <= 3 and bool(r.get("title_body")) for r in result.values()))
def parse_pitch_batch(raw: str, expected_ids: Sequence[str]) -> dict[str, TitlePitchInfo]:
    """Parse and validate `discover_title_pitch.md` JSON output for `expected_ids`."""
    try:
        doc = _json_object_from_text(raw)
    except ValueError as exc:
        raise TitlePitchError(f"not JSON: {exc}") from exc
    rows = doc.get("pitches") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        raise TitlePitchError("missing `pitches` list")
    wanted = set(expected_ids)
    out: dict[str, TitlePitchInfo] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise TitlePitchError("pitch item is not an object")
        aid = str(row.get("id") or "").strip()
        grade = str(row.get("grade") or "").strip().upper()
        tbody = " ".join(str(row.get("title_body") or "").split()).strip()
        raw_cov = row.get("cover_lines")
        cov = (
            [" ".join(x.split()).strip() for x in raw_cov if isinstance(x, str) and x.strip()][:3]
            if isinstance(raw_cov, list)
            else []
        )
        t_start, t_end = row.get("tight_start_cue"), row.get("tight_end_cue")
        p_cue = row.get("peak_cue")
        if (
            aid not in wanted
            or aid in out
            or grade not in GRADES
            or not tbody
            or not cov
            or not isinstance(t_start, int)
            or isinstance(t_start, bool)
            or not isinstance(t_end, int)
            or isinstance(t_end, bool)
            or (p_cue is not None and (not isinstance(p_cue, int) or isinstance(p_cue, bool)))
        ):
            raise TitlePitchError(f"bad pitch row {str(row)[:200]}")
        out[aid] = {
            "grade": grade,
            "title_body": tbody[:80],
            "cover_lines": cov,
            "tight_start_cue": t_start,
            "tight_end_cue": t_end,
            "peak_cue": p_cue,
            "why": " ".join(str(row.get("why") or "").split())[:240],
        }
    if set(out) != wanted:
        raise TitlePitchError(f"missing pitches for {sorted(wanted - set(out))}")
    return out


@require(lambda expected_ids: len(expected_ids) == len(set(expected_ids)))
@ensure(lambda expected_ids, result: set(result) == set(expected_ids) and all(r.get("blind_verdict") in BLIND_VERDICTS for r in result.values()))
def parse_blind_ranking(raw: str, expected_ids: Sequence[str]) -> dict[str, TitlePitchInfo]:
    """Parse and validate `discover_title_blind.md` JSON output for `expected_ids`."""
    try:
        doc = _json_object_from_text(raw)
    except ValueError as exc:
        raise TitlePitchError(f"not JSON: {exc}") from exc
    rows = doc.get("cards") if isinstance(doc, dict) else None
    top_ids = doc.get("top_ids") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not isinstance(top_ids, list):
        raise TitlePitchError("missing `cards` or `top_ids` list")
    wanted = set(expected_ids)
    rank_of: dict[str, int] = {}
    for item in top_ids:
        aid = str(item or "").strip()
        if aid in wanted and aid not in rank_of:
            rank_of[aid] = len(rank_of) + 1
    out: dict[str, TitlePitchInfo] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise TitlePitchError("blind card item is not an object")
        aid = str(row.get("id") or "").strip()
        verdict = str(row.get("verdict") or "").strip().upper()
        if aid not in wanted or aid in out or verdict not in BLIND_VERDICTS:
            raise TitlePitchError(f"bad blind row {str(row)[:200]}")
        out[aid] = {
            "blind_verdict": verdict,
            "blind_rank": rank_of.get(aid) if verdict == "CLICK" else None,
            "blind_why": " ".join(str(row.get("why") or "").split())[:200],
        }
    if set(out) != wanted:
        raise TitlePitchError(f"missing blind verdicts for {sorted(wanted - set(out))}")
    return out


def _restore_original_window(entry: MutableMapping[str, Any]) -> None:
    orig = entry.pop("original_window", None)
    if not isinstance(orig, Mapping):
        return
    if isinstance(orig.get("cue_ids"), list):
        entry["cue_ids"] = list(orig["cue_ids"])
    if isinstance(orig.get("start_ms"), int):
        entry["start_ms"] = int(orig["start_ms"])
    if isinstance(orig.get("end_ms"), int):
        entry["end_ms"] = int(orig["end_ms"])
    if isinstance(orig.get("peaks"), list):
        entry["peaks"] = list(orig["peaks"])
    if isinstance(orig.get("selection_scorecard"), Mapping):
        entry["selection_scorecard"] = dict(orig["selection_scorecard"])
    elif isinstance(sc := entry.get("selection_scorecard"), Mapping) and entry.get("cue_ids"):
        cids = _cue_int_list(entry["cue_ids"])
        if cids:
            entry["selection_scorecard"] = {**sc, "start_cue": cids[0], "end_cue": cids[-1]}


def _segment_materials(
    day_dir: Path,
    entry: JsonMap,
    cache: dict[str, tuple[dict[str, SrtCue], dict[str, float]]],
) -> tuple[dict[str, SrtCue], dict[str, float]]:
    src = entry.get("source")
    seg = str(src.get("name") or "") if isinstance(src, Mapping) else ""
    if seg in cache:
        return cache[seg]
    raw_dir = src.get("directory") if isinstance(src, Mapping) else None
    seg_dir = Path(str(raw_dir)) if raw_dir and Path(str(raw_dir)).is_dir() else (day_dir / seg)
    srt_path = seg_dir / "bcut.srt"
    cues_by_id: dict[str, SrtCue] = {}
    if srt_path.is_file():
        cues_by_id = {str(c["id"]): c for c in parse_srt(srt_path.read_text(encoding="utf-8"))}
    vp_map: dict[str, float] = {}
    vp_dir = seg_dir / "voiceprint"
    if vp_dir.is_dir():
        vp_file = next(vp_dir.glob("*.json"), None)
        if vp_file is not None:
            try:
                raw_vp = json.loads(vp_file.read_text(encoding="utf-8")).get("host_prob")
                if isinstance(raw_vp, Mapping):
                    vp_map = {str(k): _float_of(v) for k, v in raw_vp.items()}
            except (OSError, ValueError, TypeError):
                vp_map = {}
    cache[seg] = (cues_by_id, vp_map)
    return cues_by_id, vp_map


def _transcript_block(entry: JsonMap, cues_by_id: Mapping[str, SrtCue], vp_map: Mapping[str, float]) -> tuple[str, str]:
    raw_cids = entry.get("cue_ids")
    cids = (
        [str(x) for x in raw_cids if str(x) in cues_by_id]
        if isinstance(raw_cids, Sequence) and not isinstance(raw_cids, (str, bytes))
        else []
    )
    if not cids:
        txt = " ".join(str(entry.get("text") or entry.get("hook") or "").split())
        return f"#1 [00:00] {txt}", txt
    lines: list[str] = []
    raw_texts: list[str] = []
    for cid_num in cids:
        c = cues_by_id[cid_num]
        mark = discover_voices.mark(vp_map.get(cid_num)) if vp_map else ""
        tag = f"〔{mark}〕" if mark else ""
        start_s = float(c["start_s"])
        mm, ss = int(start_s // 60), int(start_s % 60)
        txt = " ".join(str(c["text"]).split())
        raw_texts.append(txt)
        lines.append(f"#{cid_num} [{mm:02d}:{ss:02d}] {tag}{txt}")
    return "\n".join(lines), "\n".join(raw_texts)


def _persona_text() -> str:
    try:
        return channel_facts.basics(channel.asset("persona.md").read_text(encoding="utf-8"))
    except OSError:
        return channel.HOST


def _draws_summary() -> str:
    asset = core_draws.load()
    if not asset:
        return ""
    return "\n".join(f"- {d['name']}：{d['definition']}" for d in asset.get("draws") or [])


def _primary_peak_anchor(entry: JsonMap, cues_by_id: Mapping[str, SrtCue], cids: Sequence[int]) -> tuple[int | None, str]:
    peaks = [p for p in (entry.get("peaks") or []) if isinstance(p, Mapping)]
    if not peaks:
        return None, ""
    p0 = peaks[0]
    quote = " ".join(str(p0.get("quote") or "").split())[:120]
    at_ms = _int_of(p0.get("at_ms"), -1)
    if at_ms < 0 or not cids:
        return None, quote
    best_cid: int | None = None
    best_dist: int | None = None
    for cid in cids:
        cue = cues_by_id.get(str(cid))
        if cue is None:
            continue
        dist = abs(round(_float_of(cue["start_s"]) * 1000) - at_ms)
        if best_dist is None or dist < best_dist:
            best_cid, best_dist = cid, dist
    return best_cid, quote


def _beat_lines(entry: JsonMap) -> list[str]:
    out: list[str] = []
    for beat in entry.get("beats") or []:
        if not isinstance(beat, Mapping):
            continue
        sm, em = _int_of(beat.get("start_ms"), -1), _int_of(beat.get("end_ms"), -1)
        summary = " ".join(str(beat.get("summary") or beat.get("text") or beat.get("why") or "").split())[:100]
        if summary:
            span = f"[{sm // 1000}s-{em // 1000}s] " if sm >= 0 and em > sm else ""
            out.append(f"{span}{summary}")
    return out[:6]


@require(lambda items: len(items) >= 1)
@ensure(lambda items, result: "json" in result.lower() and all(str(it.get("anon_id") or "") in result for it in items))
def pitch_prompt(items: Sequence[PitchPromptItem], *, reading_aids: str) -> str:
    blocks = []
    for it in items:
        header = [f"=== 候选 {it['anon_id']}（原窗口 #{it['start_cue']}..#{it['end_cue']}，时长 {it['dur_s']:.1f}s）==="]
        hook = str(it.get("hook") or "").strip()
        if hook:
            header.append(f"选片看点承诺：{hook}")
        p_cue, p_quote = it.get("primary_peak_cue"), str(it.get("primary_peak_quote") or "").strip()
        ev_cues = it.get("tier_evidence_cues") or []
        anchor_parts: list[str] = []
        if p_cue is not None or p_quote:
            anchor_parts.append(f"主落点 #{p_cue}「{p_quote}」" if p_cue is not None else f"主落点「{p_quote}」")
        if ev_cues:
            anchor_parts.append(f"准入证据句 {list(ev_cues)}")
        if anchor_parts:
            header.append("必保核心锚点：" + "；".join(anchor_parts))
        beats = it.get("beat_lines") or []
        if beats:
            header.append("高光节拍线索：" + "；".join(beats))
        header.append(str(it["transcript"]))
        blocks.append("\n".join(header))
    tmpl = channel.fill(channel.prompt("discover_title_pitch.md"))
    aids = reading_aids or "（无额外同音提示）"
    return (
        tmpl.replace("{persona}", _persona_text())
        .replace("{draws}", _draws_summary())
        .replace("{reading_aids}", aids)
        .replace("{candidates}", "\n\n".join(blocks))
    )


@require(lambda items, pitches: len(items) >= 1 and all(str(it.get("anon_id") or "") in pitches for it in items))
@ensure(lambda items, result: "json" in result.lower() and all(str(it.get("anon_id") or "") in result for it in items))
def blind_prompt(items: Sequence[PitchPromptItem], pitches: Mapping[str, TitlePitchInfo]) -> str:
    host = channel.HOST
    cards = []
    for it in items:
        aid = str(it["anon_id"])
        p = pitches[aid]
        cov = " / ".join(p.get("cover_lines") or [])
        cards.append(f"- {aid}｜标题：【{host}】{p.get('title_body', '')} ‖ 封面字：{cov}")
    tmpl = channel.fill(channel.prompt("discover_title_blind.md"))
    return tmpl.replace("{persona}", _persona_text()).replace("{cards}", "\n".join(cards))


@require(lambda min_confidence: isinstance(min_confidence, (int, float)) and 0.0 <= float(min_confidence) <= 1.0)
@ensure(lambda result: isinstance(result, dict) and result.get("schema") == SCHEMA and isinstance(result.get("pitches"), dict))
def assign(
    pool: Sequence[MutableMapping[str, Any]],
    day_dir: Path,
    *,
    ask_pitch: core_draws.Ask,
    ask_blind: core_draws.Ask,
    min_confidence: float = 0.8,
) -> TitlePitchFileRecord:
    """Pitch title+cover cards and blind-rank all eligible talk candidates in `pool`, tightening windows in place."""
    for entry in pool:
        entry.pop("title_pitch", None)
        _restore_original_window(entry)
    eligible = [e for e in pool if eligible_for_pitch(cast(JsonMap, e), min_confidence=min_confidence)]
    if not eligible:
        return {"schema": SCHEMA, "prompt_sha256": "", "candidates": [], "pitches": {}}

    seg_cache: dict[str, tuple[dict[str, SrtCue], dict[str, float]]] = {}
    prepared_items: list[PitchPromptItem] = []
    for entry in eligible:
        cid = str(entry["cid"])
        cues_by_id, vp_map = _segment_materials(day_dir, cast(JsonMap, entry), seg_cache)
        transcript, raw_blob = _transcript_block(cast(JsonMap, entry), cues_by_id, vp_map)
        cids = _cue_int_list(entry.get("cue_ids")) or [1]
        dur_s = max(0.0, (_int_of(entry.get("end_ms")) - _int_of(entry.get("start_ms"))) / 1000.0)
        sort_hash = hashlib.sha256(cid.encode("utf-8")).hexdigest()[:12]
        p_cue, p_quote = _primary_peak_anchor(cast(JsonMap, entry), cues_by_id, cids)
        sc = entry.get("selection_scorecard")
        ev_cues = [c for c in _cue_int_list(sc.get("tier_evidence_cues")) if c in set(cids)] if isinstance(sc, Mapping) else []
        prepared_items.append({
            "sort_hash": sort_hash,
            "cid": cid,
            "cues_by_id": cues_by_id,
            "start_cue": cids[0],
            "end_cue": cids[-1],
            "dur_s": dur_s,
            "transcript": transcript,
            "raw_blob": raw_blob,
            "hook": str(entry.get("hook") or "").strip(),
            "primary_peak_cue": p_cue,
            "primary_peak_quote": p_quote,
            "tier_evidence_cues": ev_cues,
            "beat_lines": _beat_lines(cast(JsonMap, entry)),
        })

    prepared_items.sort(key=lambda x: (str(x.get("sort_hash") or ""), str(x.get("cid") or "")))
    for idx, it in enumerate(prepared_items, 1):
        it["anon_id"] = f"C{idx:02d}"

    aids = discover_aids.reading_aids("\n".join(str(x.get("raw_blob") or "") for x in prepared_items), []) or ""
    batches = [prepared_items[i : i + PITCH_BATCH_MAX] for i in range(0, len(prepared_items), PITCH_BATCH_MAX)]
    batch_prompts = [pitch_prompt(batch, reading_aids=aids) for batch in batches]
    fp = hashlib.sha256(("\n===BATCH===\n".join(batch_prompts) + "\n" + channel.prompt("discover_title_blind.md")).encode("utf-8")).hexdigest()

    path = day_dir / FILE
    kept = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    if (
        isinstance(kept, dict)
        and kept.get("schema") == SCHEMA
        and kept.get("prompt_sha256") == fp
        and isinstance(kept.get("pitches"), dict)
    ):
        record = cast(TitlePitchFileRecord, kept)
    else:
        all_pitches: dict[str, TitlePitchInfo] = {}
        for batch, b_prompt in zip(batches, batch_prompts, strict=True):
            ids = [str(it["anon_id"]) for it in batch]

            def pitch_ok(val: Any, _ids: list[str] = ids) -> str:
                try:
                    parse_pitch_batch(json.dumps(val, ensure_ascii=False), _ids)
                except TitlePitchError as exc:
                    return f"TITLE_PITCH_UNUSABLE ({exc})"
                return ""

            ans = ask_pitch(b_prompt, accepts=pitch_ok)
            all_pitches.update(parse_pitch_batch(ans, ids))

        all_ids = [str(it["anon_id"]) for it in prepared_items]
        b_prompt = blind_prompt(prepared_items, all_pitches)

        def blind_ok(val: Any) -> str:
            try:
                parse_blind_ranking(json.dumps(val, ensure_ascii=False), all_ids)
            except TitlePitchError as exc:
                return f"TITLE_BLIND_UNUSABLE ({exc})"
            return ""

        b_ans = ask_blind(b_prompt, accepts=blind_ok)
        blind_by_id = parse_blind_ranking(b_ans, all_ids)

        by_cid: dict[str, TitlePitchInfo] = {}
        for it in prepared_items:
            aid, cid = str(it["anon_id"]), str(it["cid"])
            by_cid[cid] = cast(TitlePitchInfo, {**all_pitches[aid], **blind_by_id[aid]})
        record = {
            "schema": SCHEMA,
            "prompt_sha256": fp,
            "candidates": [str(it["cid"]) for it in prepared_items],
            "pitches": by_cid,
        }
        write_json(path, record)

    pitches_by_cid = record["pitches"]
    by_pool_cid = {str(e["cid"]): e for e in pool}
    cues_lookup = {str(it["cid"]): it.get("cues_by_id") or {} for it in prepared_items}
    for cid, pitch in pitches_by_cid.items():
        target = by_pool_cid.get(cid)
        if target is None or not isinstance(pitch, Mapping):
            continue
        target["title_pitch"] = dict(pitch)
        cues_map = cues_lookup.get(cid) or {}
        if cues_map and pitch.get("grade") == "STRONG":
            tightened = tighten_candidate_window(
                cast(JsonMap, target),
                cues_map,
                tight_start=_int_of(pitch.get("tight_start_cue")),
                tight_end=_int_of(pitch.get("tight_end_cue")),
                peak_cue=pitch.get("peak_cue"),
                peak_why=str(pitch.get("why") or ""),
            )
            target.clear()
            target.update(tightened)
    return record


@ensure(lambda result: isinstance(result, dict) and result.get("status") in {"OK", "UNUSABLE_ANSWER", TITLE_PITCH_CALL_FAILED})
def run_day_pitches(
    date: str,
    pool: Sequence[MutableMapping[str, Any]],
    day_dir: Path,
    *,
    ask_pitch: core_draws.Ask,
    ask_blind: core_draws.Ask,
    say: Callable[[str], None] | None = None,
) -> DayPitchSummary:
    """Day-level wrapper used by `discover._process_day` (mirrors `_topics` / `_lead_ins` error boundaries)."""
    try:
        min_conf = _float_of(rules("discover").get("min_confidence"), 0.8)
        rec = assign(pool, day_dir, ask_pitch=ask_pitch, ask_blind=ask_blind, min_confidence=min_conf)
        pitches = rec["pitches"]
        strong = sum(1 for p in pitches.values() if p.get("grade") == "STRONG")
        click = sum(1 for p in pitches.values() if p.get("grade") == "STRONG" and p.get("blind_verdict") == "CLICK")
        return {"status": "OK", "evaluated": len(pitches), "strong": strong, "click": click}
    except TitlePitchError as exc:
        if say is not None:
            say(f"[{date}] 选片预起题封的回答不能用，当天按原评分排座：{str(exc)[:120]}")
        return {"status": "UNUSABLE_ANSWER", "detail": str(exc)[:300]}
    except RuntimeError as exc:
        if type(exc).__name__ == "RecallCallError":
            return {"status": TITLE_PITCH_CALL_FAILED, "detail": str(exc)[:400]}
        raise
