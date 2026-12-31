"""Day-level collaboration guest pre-estimation and single-source-of-truth session sync for `discover`.

Unifies `<task>/knowledge/collab-guests-{date}.json` and `<task>/discover/<date>/session.json` so that:
1. When a day's confirmed guests are already known (or confirmed later at step 4), `resolve_session` and un-uploaded
   non-handwritten clip states of that broadcast day share the exact same `participants` and `guest_evidence`.
2. During `discover`, after the day's recordings are prepared (full-day danmaku XMLs, all segment live-room titles,
   and `discover_voices` segment voiceprints) and before candidate clip states are built, we pre-estimate confirmed
   guests using the same confirmation invariant as `collab_guests.decide` (requiring either a dynamics/room-title
   lexical tie or multi-chunk voiceprint backing, preventing solo chat-gossip or BGM false positives).
"""

from __future__ import annotations

import html
import json
import os
import re
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from . import collab_guests
from .adapters import Adapters
from .collab_regime_core import (
    VALID_AUDIO_SUPPORT_STATES,
    AudioSupportState,
    SessionRegime,
    classify_audio_support,
    classify_session_regime,
    is_multi_state,
    normalize_regime_key,
    open_nonhost_min_chunks,
    voice_min_chunks_for_window,
)
from .config import SessionConfig, unknown_participant
from .lane_rules import rules
from .layout import layout
from .runner import Ctx
from .speaker_v8 import GUEST_MAX_HOST_PROB, HOST
from .state import SCHEMA as STATE_SCHEMA, ClipData, ClipState, utc_now

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonValue

_XML_COMMENT_RE = re.compile(r"<d\b[^>]*>([^<]+)</d>")
_ROOM_TITLE_RE = re.compile(r'<BililiveRecorderRecordInfo\b[^>]*?\stitle="([^"]*)"')
_HEADER_BYTES = 8192
COLD_START_CHAT_MIN = 15


class DayChatScan(TypedDict):
    titles: list[str]
    chat_lines: list[str]


def _seg_xml_candidates(seg_dir: Path) -> list[Path]:
    canonical = [seg_dir / name for name in ("source.xml", "danmaku.xml", "recording.xml", "chat.xml")]
    present = [p for p in canonical if p.is_file()]
    if present:
        return present
    return [p for p in sorted(seg_dir.glob("*.xml")) if p.is_file()]


def scan_day_xmls(seg_dirs: Sequence[Path]) -> DayChatScan:
    """Extract distinct live-room titles (in broadcast order) and plain danmaku lines across prepared segments."""
    titles: list[str] = []
    chat_lines: list[str] = []
    for seg_dir in seg_dirs:
        for xml_path in _seg_xml_candidates(seg_dir):
            try:
                raw_bytes = xml_path.read_bytes()
            except OSError:
                continue
            found_in_file = False
            head = raw_bytes[:_HEADER_BYTES].decode("utf-8", errors="replace")
            if match := _ROOM_TITLE_RE.search(head):
                title = html.unescape(match.group(1)).strip()
                if title:
                    found_in_file = True
                    if title not in titles:
                        titles.append(title)
            body = raw_bytes.decode("utf-8", errors="replace")
            for cm in _XML_COMMENT_RE.finditer(body):
                txt = html.unescape(cm.group(1)).strip()
                if txt:
                    found_in_file = True
                    chat_lines.append(txt)
            if found_in_file:
                break
    return {"titles": titles, "chat_lines": chat_lines}


def confirmed_peer_guests(task: Path, date: str, session: SessionConfig) -> tuple[str, ...]:
    """Return confirmed colleague/peer guest names for `date` (empty tuple on solo or viewer-callin days)."""
    _ = (task, date)
    return tuple(collab_guests._session_guests(session.as_session_block()))


def is_multi_collab_session(task: Path, date: str, session: SessionConfig) -> bool:
    """Contract Surface A helper: True for both named and open-set colleague collab days."""
    return bool(session.collab_multi_state) or bool(confirmed_peer_guests(task, date, session))


def _iter_segment_pred_probs(seg_dir: Path) -> list[dict[str, float]] | None:
    """Load valid `ok=True` probability dicts from `seg_dir/voiceprint/pred.json`, or None when absent/unreadable."""
    pred_path = seg_dir / "voiceprint" / "pred.json"
    if not pred_path.is_file():
        return None
    try:
        raw = cast("dict[str, JsonValue]", json.loads(pred_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    preds = raw.get("predictions")
    if not isinstance(preds, list):
        return None
    rows: list[dict[str, float]] = []
    for item in preds:
        if not isinstance(item, Mapping) or not item.get("ok"):
            continue
        probs_raw = item.get("probs")
        if not isinstance(probs_raw, Mapping) or not probs_raw:
            continue
        probs = {str(k): float(v) for k, v in probs_raw.items() if isinstance(v, (int, float))}
        if probs:
            rows.append(probs)
    return rows


def scan_discover_voiceprints_with_totals(
    seg_dirs: Sequence[Path],
    min_prob: float,
) -> tuple[bool, dict[str, dict[str, int]], dict[str, int]]:
    """Read `voiceprint/pred.json` from prepared discover segments, returning (has_vp, per_seg_counts, seg_totals)."""
    has_vp = False
    per_seg: dict[str, dict[str, int]] = {}
    seg_totals: dict[str, int] = {}
    for seg_dir in seg_dirs:
        rows = _iter_segment_pred_probs(seg_dir)
        if rows is None:
            continue
        has_vp = True
        counts: dict[str, int] = {}
        classes: set[str] = set()
        for probs in rows:
            classes.update(k for k in probs if k != HOST)
            top = max(probs, key=lambda k: probs[k])
            if top != HOST and probs[top] >= min_prob:
                counts[top] = counts.get(top, 0) + 1
        per_seg[seg_dir.name] = {c: counts.get(c, 0) for c in sorted(classes)}
        seg_totals[seg_dir.name] = len(rows)
    return has_vp, per_seg, seg_totals


def scan_discover_open_nonhost_counts(
    seg_dirs: Sequence[Path],
    max_host_prob: float = GUEST_MAX_HOST_PROB,
) -> dict[str, int]:
    """Count open-set non-host audio chunks (`probs[HOST] <= GUEST_MAX_HOST_PROB`) per prepared discover segment.

    Independent of closed-set female-guest argmax confidence (`voice_min_prob`), capturing OOD colleagues
    whose probabilities split across closed classes while staying confidently non-host.
    """
    counts: dict[str, int] = {}
    for seg_dir in seg_dirs:
        rows = _iter_segment_pred_probs(seg_dir)
        if rows is None:
            continue
        counts[seg_dir.name] = sum(1 for probs in rows if probs.get(HOST, 0.0) <= max_host_prob)
    return counts


def scan_discover_voiceprints(seg_dirs: Sequence[Path], min_prob: float) -> tuple[bool, dict[str, dict[str, int]]]:
    """Read `voiceprint/pred.json` from prepared discover segments without running any new model inference."""
    has_vp, per_seg, _totals = scan_discover_voiceprints_with_totals(seg_dirs, min_prob)
    return has_vp, per_seg


def _network_lookup_allowed(adapters: Adapters) -> bool:
    lkp = getattr(adapters, "lookup", None)
    return lkp is not None and not type(lkp).__name__.startswith("_Forbidden")


def _evidence_payload(record: Mapping[str, JsonValue], record_name: str) -> dict[str, JsonValue]:
    raw_guests = record.get("guests")
    guests = [str(g) for g in raw_guests] if isinstance(raw_guests, list) else []
    routes = record.get("routes")
    confirmed = record.get("confirmed")
    routes_map = routes if isinstance(routes, Mapping) else None
    conf_map = confirmed if isinstance(confirmed, Mapping) else {}
    by: dict[str, JsonValue] = {
        g: cast("list[JsonValue]", collab_guests._evidence_by(g, routes_map, conf_map))
        for g in guests
    }
    regime_str = normalize_regime_key(str(record.get("interaction_regime") or (
        SessionRegime.COLLEAGUE_COLLAB_NAMED.value if guests else SessionRegime.SOLO.value
    )))
    multi = bool(record.get("is_multi_state")) if "is_multi_state" in record else is_multi_state(SessionRegime(regime_str))
    if guests:
        multi = True
        regime_str = SessionRegime.COLLEAGUE_COLLAB_NAMED.value
    payload: dict[str, JsonValue] = {
        "source": "collab_guests",
        "record": record_name,
        "guests": cast("list[JsonValue]", list(guests)),
        "by": by,
        "interaction_regime": regime_str,
        "is_multi_state": multi,
    }
    raw_sig = record.get("regime_signals")
    if isinstance(raw_sig, Mapping):
        aud_str = str(raw_sig.get("audio_support") or "")
        if aud_str in VALID_AUDIO_SUPPORT_STATES:
            payload["audio_support"] = aud_str
    return payload


def apply_day_record(task: Path, date: str, doc: MutableMapping[str, JsonValue]) -> tuple[str, str] | None:
    """Apply `<task>/knowledge/collab-guests-{date}.json` to a `session.json` dict when no `participants.json` exists."""
    cache = task / collab_guests.CACHE.format(date=date)
    if not cache.is_file():
        return None
    record = cast("dict[str, JsonValue]", collab_guests._read_record(task, cache, persist_migration=True))
    raw_guests = record.get("guests")
    guests = [str(g) for g in raw_guests] if isinstance(raw_guests, list) else []
    raw_parts = doc.get("participants")
    prev_groups = [list(g) for g in raw_parts if isinstance(g, list) and g] if isinstance(raw_parts, list) else []
    has_host = any(collab_guests._is_host_group(g) for g in prev_groups)
    keep_base = [
        g for i, g in enumerate(prev_groups)
        if collab_guests._is_host_group(g) or (not has_host and i == 0) or unknown_participant(str(g[0]))
    ]
    by_name = {str(g[0]).strip(): g for g in prev_groups if g not in keep_base}

    def _single_name(s: str) -> list[JsonValue]:
        return [s]

    new_parts: list[JsonValue] = [
        *keep_base,
        *(by_name.get(name) or _single_name(name) for name in guests),
    ]
    payload = _evidence_payload(record, cache.name)
    multi = bool(payload.get("is_multi_state"))
    doc["participants"] = new_parts
    doc["guest_evidence"] = payload
    doc["collab_multi_state"] = multi
    raw_shared = record.get("shared_path")
    if isinstance(raw_shared, list) and raw_shared:
        doc["shared_path"] = raw_shared
    if guests:
        return "collab_guests", f"联动场（参与者取自 {cache.name}：{'、'.join(guests)}）"
    if multi:
        return "collab_guests_open", f"多人联动场（开放集，已核 {cache.name}：无闭集登记嘉宾）"
    if record.get("cpa_asked") is False:
        return "channel_default", f"本场按默认单人场处理（已扫描 {cache.name}，未触发 CPA 询问）"
    return "collab_guests_solo", f"本场按单人场处理（已核 {cache.name}：无确认连线嘉宾）"


def sync_day_session_file(task: Path, date: str, *, include_unstarted_clips: bool = False) -> None:
    """Keep `<task>/discover/<date>/session.json` (and, during `discover`, unstarted clip states) aligned with day truth."""
    if not date:
        return
    day_dir = task / "discover" / date
    if (day_dir / "participants.json").is_file():
        return
    cache = task / collab_guests.CACHE.format(date=date)
    with collab_guests._day_lock(cache):
        if not cache.is_file():
            return
        if day_dir.is_dir():
            from . import discover

            discover.resolve_session(task, date)
        if not include_unstarted_clips:
            return
        state_dir = task / "state"
        if not state_dir.is_dir():
            return
        for st_path in sorted(state_dir.glob("*.json")):
            try:
                st = ClipState.load(st_path)
            except Exception:  # noqa: BLE001
                continue
            if st.data["clip"].get("status") == "SUPERSEDED" or st.step("upload").get("status") == "DONE":
                continue
            sess = cast("dict[str, JsonValue]", st.data.get("session") or {})
            if sess.get("recording_date") != date:
                continue
            current_guests = collab_guests._session_guests(sess)
            if current_guests and sess.get("guest_evidence") is None:
                continue
            steps_done = {
                k for k, v in (st.data.get("steps") or {}).items()
                if isinstance(v, Mapping) and v.get("status") == "DONE"
            }
            if not (steps_done & {"subtitles", "speaker", "burn", "title_cover", "package"}):
                before = json.dumps(sess, sort_keys=True, ensure_ascii=False)
                apply_day_record(task, date, sess)
                if json.dumps(sess, sort_keys=True, ensure_ascii=False) != before:
                    with st.lock:
                        st.save()


def sync_clip_session_before_step3(ctx: Ctx) -> None:
    """Pull confirmed day guests into this clip's session right before Step 3 starts (under its own clip lock)."""
    task = ctx.clip_dir.parent.parent
    date = str(ctx.session.get("recording_date") or "")
    if not date or (task / "discover" / date / "participants.json").is_file():
        return
    if collab_guests._session_guests(ctx.session) and ctx.session.get("guest_evidence") is None:
        return
    if any((ctx.clip_dir / "subs").glob("agent-trace*.json")):
        return
    sess = cast("MutableMapping[str, JsonValue]", ctx.session)
    before = json.dumps(dict(sess), sort_keys=True, ensure_ascii=False)
    if apply_day_record(task, date, sess) is not None and json.dumps(dict(sess), sort_keys=True, ensure_ascii=False) != before:
        ctx.state.save()


def _load_day_dynamics(
    adapters: Adapters,
    said: Mapping[str, Sequence[str]],
    dynamics_reader: Callable[[Mapping[str, int]], tuple[collab_guests.Dynamics, list[str]]] | None,
) -> tuple[collab_guests.Dynamics, list[str]]:
    if dynamics_reader is not None:
        uids = dict(sorted(collab_guests.accounts().items(), key=lambda kv: -len(said.get(kv[0], [])))[:collab_guests.PEERS_READ])
        return dynamics_reader(uids)
    if _network_lookup_allowed(adapters):
        uids = dict(sorted(collab_guests.accounts().items(), key=lambda kv: -len(said.get(kv[0], [])))[:collab_guests.PEERS_READ])
        return collab_guests.read_dynamics(uids)
    if os.environ.get("AUTOSLICE_BASE"):
        from . import dynamics_feed

        snap = dynamics_feed.snapshot_recent(layout().room_id)
        if snap:
            return {HOST: snap}, []
    return {}, []


def _write_day_record(cache: Path, record: Mapping[str, JsonValue], *, degraded: bool) -> None:
    from .step_io import _write_atomic

    with collab_guests._day_lock(cache):
        if not cache.is_file() or degraded:
            _write_atomic(cache, json.dumps(record, ensure_ascii=False, indent=1))


def _load_day_entities(
    day_dir: Path, date: str, adapters: Adapters,
) -> tuple[dict[str, list[str]], list[str]] | None:
    try:
        stub_state = ClipState(
            day_dir / "guests.state.json",
            cast(ClipData, {"schema": STATE_SCHEMA, "clip": {"cid": date}, "steps": {}}),
        )
        stub_ctx = Ctx(
            state=stub_state,
            session={"recording_date": date, "participants": [[HOST]], "speaker_mode": "uniform_host",
                     "enablement_evidence": None, "speaker_rule": "", "own_uploader_mids": []},
            clip_dir=day_dir,
            remote_dir=f"{layout().session_root(date)}/discover",
            adapters=adapters,
        )
        return collab_guests.streamers(stub_ctx), collab_guests.all_person_surfaces(stub_ctx)
    except Exception:  # noqa: BLE001 - synthetic/offline environments without graph/registry stay on default
        return None


def estimate_day_session(
    task: Path,
    date: str,
    seg_dirs: Sequence[Path],
    adapters: Adapters,
    *,
    dynamics_reader: Callable[[Mapping[str, int]], tuple[collab_guests.Dynamics, list[str]]] | None = None,
    judge_asker: Callable[[str], str] | None = None,
) -> tuple[SessionConfig, dict[str, str]]:
    """Pre-estimate confirmed collab guests before `discover` seats and builds clip states for `date`."""
    from . import discover
    from .step_io import _render

    day_dir = task / "discover" / date
    if (day_dir / "participants.json").is_file() or not seg_dirs:
        return discover.resolve_session(task, date)
    cache = task / collab_guests.CACHE.format(date=date)
    with collab_guests._day_lock(cache):
        scan = scan_day_xmls(seg_dirs)
        local_xml_nonempty = bool(scan["titles"] or scan["chat_lines"])
        degraded = False
        existing_clips: dict[str, JsonValue] = {}
        if cache.is_file():
            try:
                loaded_existing = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded_existing = {}
            existing: dict[str, JsonValue] = (
                cast("dict[str, JsonValue]", loaded_existing)
                if isinstance(loaded_existing, dict)
                else {}
            )
            degraded = collab_guests._record_is_degraded(existing, local_xml_nonempty)
            if not degraded:
                sync_day_session_file(task, date, include_unstarted_clips=True)
                return discover.resolve_session(task, date)
            if isinstance(existing.get("clips"), dict):
                existing_clips = cast(
                    "dict[str, JsonValue]",
                    collab_guests._sanitize_degraded_clips(existing["clips"]),
                )

        loaded = _load_day_entities(day_dir, date, adapters)
        if loaded is None:
            return discover.resolve_session(task, date)
        known, maskers = loaded

        room_title = " / ".join(scan["titles"])
        said = collab_guests.mentions(scan["chat_lines"], known, masker_surfaces=maskers)
        named: dict[str, list[str]] = {
            name: lines for name, lines in said.items() if len(lines) >= collab_guests.MIN_LINES
        }

        cfg = cast("Mapping[str, JsonValue]", cast(object, rules("collab_guests")))
        min_prob = float(cast("float | int | str", cfg["voice_min_prob"]))
        min_chunks = int(cast("int | float | str", cfg["voice_min_chunks"]))
        has_vp, seg_voices, seg_totals = scan_discover_voiceprints_with_totals(seg_dirs, min_prob)
        raw_open_nonhost = scan_discover_open_nonhost_counts(seg_dirs) if has_vp else {}
        seg_names = sorted(set(seg_totals) | set(seg_voices) | set(raw_open_nonhost))
        seg_nonhost_counts: dict[str, int] = {
            seg_name: max(
                int(raw_open_nonhost.get(seg_name, 0)),
                sum(int(v) for v in seg_voices.get(seg_name, {}).values()),
            )
            for seg_name in seg_names
        }
        strong_vp = any(
            cnt >= voice_min_chunks_for_window(seg_totals.get(seg_name, 0), True, min_chunks)
            for seg_name, sv in seg_voices.items()
            for cnt in sv.values()
        )

        dynamics, unread = _load_day_dynamics(adapters, said, dynamics_reader)
        links = collab_guests.linked(dynamics, date, room_title) if (dynamics or room_title) else {}
        for name, items in dynamics.items():
            if name != HOST and collab_guests._around(items, date)[0]:
                named.setdefault(name, said.get(name, []))

        posted = {name: collab_guests._around(dynamics.get(name, []), date)[0] for name in named}
        host_posted = collab_guests._around(dynamics.get(HOST, []), date)[0]
        base_sig = collab_guests._extract_regime_signals(
            room_title, scan["chat_lines"], host_posted, known, masker_surfaces=maskers,
        )
        title_collab_cue = bool(base_sig["title_collab_cue"])
        title_callin_cue = bool(base_sig["title_callin_cue"])
        chat_callin_hits = int(base_sig["chat_callin_hits"])
        chat_group_peer_hits = int(base_sig["chat_group_peer_hits"])
        for name, cues in collab_guests._room_title_links(
            room_title, known, title_collab_cue=title_collab_cue, title_callin_cue=title_callin_cue, masker_surfaces=maskers,
        ).items():
            links.setdefault(name, []).extend(c for c in cues if c not in links.get(name, []))
        callin_prelim = bool(title_callin_cue or (not title_collab_cue and chat_callin_hits >= 5))
        seg_total_chunks = sum(seg_totals.values())
        seg_open_nonhost_chunks = sum(seg_nonhost_counts.values())
        day_open_ok = (
            seg_total_chunks >= 20
            and seg_open_nonhost_chunks >= open_nonhost_min_chunks(seg_total_chunks, min_chunks)
        )
        seg_open_multi_segs = (
            0
            if (callin_prelim or not day_open_ok)
            else sum(
                1
                for seg_name, tot in seg_totals.items()
                if tot >= 20 and seg_nonhost_counts.get(seg_name, 0) >= open_nonhost_min_chunks(tot, min_chunks)
            )
        )
        live_multi_segs = (
            seg_open_multi_segs
            if (
                not collab_guests._title_blocks_open_live_audio(room_title)
                and (title_collab_cue or chat_group_peer_hits >= 5)
            )
            else 0
        )
        from .step_io import superseded

        live_existing: dict[str, Mapping[str, Any]] = {
            cid: ev
            for cid, ev in existing_clips.items()
            if isinstance(ev, Mapping) and not superseded(task, cid)
        }
        clip_live_multi_count = sum(
            1
            for ev in live_existing.values()
            if ev.get("live_multi_speech") and not ev.get("is_callin") and not ev.get("is_played_media")
        )
        clip_callin_count = sum(1 for ev in live_existing.values() if ev.get("is_callin"))
        observed_clip_count = sum(1 for ev in live_existing.values() if collab_guests._clip_audio_observed(ev))
        nonmedia_live_multi = max(live_multi_segs, clip_live_multi_count)
        audio_support: AudioSupportState = classify_audio_support(
            has_seg_vp=has_vp,
            seg_total_chunks=seg_total_chunks,
            seg_open_nonhost_chunks=seg_open_nonhost_chunks,
            seg_open_multi_segs=seg_open_multi_segs,
            observed_clips=observed_clip_count,
            nonmedia_live_multi_clips=nonmedia_live_multi,
            base_min_chunks=min_chunks,
        )
        regime_signals: dict[str, JsonValue] = {
            "title_collab_cue": title_collab_cue,
            "title_callin_cue": title_callin_cue,
            "chat_callin_hits": chat_callin_hits,
            "chat_group_peer_hits": chat_group_peer_hits,
            "nonmedia_live_multi_clips": nonmedia_live_multi,
            "callin_clips": clip_callin_count,
            "audio_support": audio_support.value,
        }
        seen_dyn: dict[str, JsonValue] = {
            "room_title": room_title,
            "host": cast("list[JsonValue]", host_posted),
            "accounts": {n: cast("list[JsonValue]", v) for n, v in posted.items() if v},
            "linked": {n: cast("list[JsonValue]", v) for n, v in links.items()},
            "unread": cast("list[JsonValue]", unread),
        }

        # Confusion-matrix precision/recall gate:
        # - Never call CPA when there are no candidates at all.
        # - Allow links, collab-cued titles, strong single-class voiceprints, or heavy chat mentions of
        #   unprofiled/voiceless peers (never drop voiceless peers on has_vp=True days when dynamics are empty).
        enrolled_classes = {c for sv in seg_voices.values() for c in sv}
        has_voiceless_heavy_chat = any(
            len(v) >= COLD_START_CHAT_MIN and (not has_vp or n not in enrolled_classes)
            for n, v in named.items()
        )
        should_ask = bool(named) and (
            bool(links)
            or (not callin_prelim and (title_collab_cue or (has_vp and strong_vp) or has_voiceless_heavy_chat))
        )
        pre_clips = {
            f"discover:{seg_name}": {
                "voice": sv,
                "subtitles": {},
                "peers": {},
                "paths": [],
                "is_segment": True,
                "voice_total_chunks": seg_totals.get(seg_name, 0),
            }
            for seg_name, sv in seg_voices.items()
        }
        callin_dominant = bool(
            title_callin_cue
            or (not title_collab_cue and (chat_callin_hits >= 5 or (clip_callin_count >= 1 and nonmedia_live_multi == 0)))
        )
        if not should_ask:
            routes, confirmed_list, shared_path = (
                collab_guests.decide(
                    {**live_existing, **pre_clips}, [], [], links=links, callin_regime_veto=callin_dominant,
                )
                if live_existing
                else ({}, [], [])
            )
            now = utc_now() if confirmed_list else ""
            confirmed_map: dict[str, JsonValue] = {
                g: {
                    "by": cast("list[JsonValue]", [*([collab_guests.CHAT] if routes[g].get(collab_guests.CHAT) else []), *routes[g]["routes"]]),
                    "at": now,
                    "clip": "discover",
                }
                for g in confirmed_list
            }
            regime = classify_session_regime(
                named_guest_count=len(confirmed_list),
                title_collab_cue=title_collab_cue,
                title_callin_cue=title_callin_cue,
                chat_callin_hits=chat_callin_hits,
                chat_group_peer_hits=chat_group_peer_hits,
                nonmedia_live_multi_clips=nonmedia_live_multi,
                callin_clips=clip_callin_count,
                audio_support=audio_support,
            )
            multi = is_multi_state(regime)
            record: dict[str, JsonValue] = {
                "date": date,
                "xml_ingested": True,
                "cpa_asked": False,
                "candidates": {n: len(v) for n, v in named.items()},
                "dynamics": seen_dyn,
                "chat_guests": [],
                "discover_voices": {seg: dict(sv) for seg, sv in seg_voices.items()},
                "discover_voice_totals": {seg: int(tot) for seg, tot in seg_totals.items()},
                "discover_nonhost_counts": {seg: int(cnt) for seg, cnt in seg_nonhost_counts.items()},
                "clips": existing_clips,
                "confirmed": confirmed_map,
                "routes": cast("JsonValue", routes),
                "guests": cast("list[JsonValue]", confirmed_list),
                "shared_path": cast("list[JsonValue]", shared_path),
                "regime_signals": regime_signals,
                "interaction_regime": regime.value,
                "is_multi_state": multi,
            }
            _write_day_record(cache, record, degraded=degraded)
            sync_day_session_file(task, date, include_unstarted_clips=True)
            return discover.resolve_session(task, date)

        prompt = _render(
            "collab_guests.md",
            room_title=room_title or "（没读到）",
            host_dynamics="\n".join(f"- {t}" for t in host_posted) or "（没有）",
            candidates="\n\n".join(
                collab_guests._candidate_block(name, lines, posted[name], links.get(name))
                for name, lines in named.items()
            ),
        )
        try:
            ask_fn = judge_asker or discover._ask_in(
                day_dir, date, f"{layout().session_root(date)}/discover", adapters,
                call="collab-guests", purpose="collab-guests",
            )
            raw_answer = json.loads(ask_fn(prompt))
        except Exception:  # noqa: BLE001 - transient CPA outage during discover falls back to step-4 retry
            return discover.resolve_session(task, date)

        chat_guests = collab_guests.kept(raw_answer, named, posted, links)
        routes, confirmed_list, shared_path = collab_guests.decide(
            {**live_existing, **pre_clips}, chat_guests, [], links=links, callin_regime_veto=callin_dominant,
        )
        regime = classify_session_regime(
            named_guest_count=len(confirmed_list),
            title_collab_cue=title_collab_cue,
            title_callin_cue=title_callin_cue,
            chat_callin_hits=chat_callin_hits,
            chat_group_peer_hits=chat_group_peer_hits,
            nonmedia_live_multi_clips=nonmedia_live_multi,
            callin_clips=clip_callin_count,
            audio_support=audio_support,
        )
        now = utc_now()
        confirmed_map = {
            g: {
                "by": cast("list[JsonValue]", [*([collab_guests.CHAT] if routes[g].get(collab_guests.CHAT) else []), *routes[g]["routes"]]),
                "at": now,
                "clip": "discover",
            }
            for g in confirmed_list
        }
        record = {
            "date": date,
            "xml_ingested": True,
            "cpa_asked": True,
            "candidates": {n: len(v) for n, v in named.items()},
            "dynamics": seen_dyn,
            "answer": cast("JsonValue", raw_answer),
            "chat_guests": cast("list[JsonValue]", chat_guests),
            "discover_voices": {seg: dict(sv) for seg, sv in seg_voices.items()},
            "discover_voice_totals": {seg: int(tot) for seg, tot in seg_totals.items()},
            "discover_nonhost_counts": {seg: int(cnt) for seg, cnt in seg_nonhost_counts.items()},
            "clips": existing_clips,
            "confirmed": confirmed_map,
            "routes": cast("JsonValue", routes),
            "guests": cast("list[JsonValue]", confirmed_list),
            "shared_path": cast("list[JsonValue]", shared_path),
            "regime_signals": regime_signals,
            "interaction_regime": regime.value,
            "is_multi_state": is_multi_state(regime),
        }
        _write_day_record(cache, record, degraded=degraded)
        sync_day_session_file(task, date, include_unstarted_clips=True)
        return discover.resolve_session(task, date)
