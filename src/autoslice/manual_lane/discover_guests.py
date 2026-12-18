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
from typing import TYPE_CHECKING, TypedDict, cast

from . import collab_guests
from .adapters import Adapters
from .config import SessionConfig, unknown_participant
from .lane_rules import rules
from .layout import layout
from .runner import Ctx
from .speaker_v8 import HOST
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


def scan_day_xmls(seg_dirs: Sequence[Path]) -> DayChatScan:
    """Extract distinct live-room titles (in broadcast order) and plain danmaku lines across prepared segments."""
    titles: list[str] = []
    chat_lines: list[str] = []
    for seg_dir in seg_dirs:
        for xml_name in ("danmaku.xml", "recording.xml", "chat.xml"):
            xml_path = seg_dir / xml_name
            if not xml_path.is_file():
                continue
            try:
                raw_bytes = xml_path.read_bytes()
            except OSError:
                continue
            head = raw_bytes[:_HEADER_BYTES].decode("utf-8", errors="replace")
            if match := _ROOM_TITLE_RE.search(head):
                title = html.unescape(match.group(1)).strip()
                if title and title not in titles:
                    titles.append(title)
            body = raw_bytes.decode("utf-8", errors="replace")
            for cm in _XML_COMMENT_RE.finditer(body):
                txt = html.unescape(cm.group(1)).strip()
                if txt:
                    chat_lines.append(txt)
            break
    return {"titles": titles, "chat_lines": chat_lines}


def scan_discover_voiceprints(seg_dirs: Sequence[Path], min_prob: float) -> tuple[bool, dict[str, dict[str, int]]]:
    """Read `voiceprint/pred.json` from prepared discover segments without running any new model inference."""
    has_vp = False
    per_seg: dict[str, dict[str, int]] = {}
    for seg_dir in seg_dirs:
        pred_path = seg_dir / "voiceprint" / "pred.json"
        if not pred_path.is_file():
            continue
        try:
            raw = cast("dict[str, JsonValue]", json.loads(pred_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        preds = raw.get("predictions")
        if not isinstance(preds, list):
            continue
        has_vp = True
        counts: dict[str, int] = {}
        classes: set[str] = set()
        for item in preds:
            if not isinstance(item, Mapping) or not item.get("ok"):
                continue
            probs_raw = item.get("probs")
            if not isinstance(probs_raw, Mapping) or not probs_raw:
                continue
            probs = {str(k): float(v) for k, v in probs_raw.items() if isinstance(v, (int, float))}
            if not probs:
                continue
            classes.update(k for k in probs if k != HOST)
            top = max(probs, key=lambda k: probs[k])
            if top != HOST and probs[top] >= min_prob:
                counts[top] = counts.get(top, 0) + 1
        per_seg[seg_dir.name] = {c: counts.get(c, 0) for c in sorted(classes)}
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
    return {
        "source": "collab_guests",
        "record": record_name,
        "guests": cast("list[JsonValue]", list(guests)),
        "by": by,
    }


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
    doc["participants"] = new_parts
    doc["guest_evidence"] = _evidence_payload(record, cache.name)
    raw_shared = record.get("shared_path")
    if isinstance(raw_shared, list) and raw_shared:
        doc["shared_path"] = raw_shared
    if guests:
        return "collab_guests", f"联动场（参与者取自 {cache.name}：{'、'.join(guests)}）"
    return "collab_guests_solo", f"本场按单人场处理（已核 {cache.name}：无确认连线嘉宾）"


def sync_day_session_file(task: Path, date: str, *, include_unstarted_clips: bool = False) -> None:
    """Keep `<task>/discover/<date>/session.json` (and, during `discover`, unstarted clip states) aligned with day truth."""
    if not date:
        return
    day_dir = task / "discover" / date
    if (day_dir / "participants.json").is_file():
        return
    cache = task / collab_guests.CACHE.format(date=date)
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
    from .step_io import _render, _write_atomic

    day_dir = task / "discover" / date
    if (day_dir / "participants.json").is_file() or not seg_dirs:
        return discover.resolve_session(task, date)
    cache = task / collab_guests.CACHE.format(date=date)
    if cache.is_file():
        sync_day_session_file(task, date, include_unstarted_clips=True)
        return discover.resolve_session(task, date)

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
        known = collab_guests.streamers(stub_ctx)
    except Exception:  # noqa: BLE001 - synthetic/offline environments without graph/registry stay on default
        return discover.resolve_session(task, date)

    scan = scan_day_xmls(seg_dirs)
    room_title = " / ".join(scan["titles"])
    said = collab_guests.mentions(scan["chat_lines"], known)
    named: dict[str, list[str]] = {
        name: lines for name, lines in said.items() if len(lines) >= collab_guests.MIN_LINES
    }

    cfg = cast("Mapping[str, JsonValue]", cast(object, rules("collab_guests")))
    min_prob = float(cast("float | int | str", cfg["voice_min_prob"]))
    min_chunks = int(cast("int | float | str", cfg["voice_min_chunks"]))
    has_vp, seg_voices = scan_discover_voiceprints(seg_dirs, min_prob)
    strong_vp = any(cnt >= min_chunks for sv in seg_voices.values() for cnt in sv.values())

    dynamics: collab_guests.Dynamics = {}
    unread: list[str] = []
    if dynamics_reader is not None:
        uids = dict(sorted(collab_guests.accounts().items(), key=lambda kv: -len(said.get(kv[0], [])))[:collab_guests.PEERS_READ])
        dynamics, unread = dynamics_reader(uids)
    elif _network_lookup_allowed(adapters):
        uids = dict(sorted(collab_guests.accounts().items(), key=lambda kv: -len(said.get(kv[0], [])))[:collab_guests.PEERS_READ])
        dynamics, unread = collab_guests.read_dynamics(uids)
    elif os.environ.get("AUTOSLICE_BASE"):
        from . import dynamics_feed

        snap = dynamics_feed.snapshot_recent(layout().room_id)
        if snap:
            dynamics[HOST] = snap

    links = collab_guests.linked(dynamics, date, room_title) if (dynamics or room_title) else {}
    for name, items in dynamics.items():
        if name != HOST and collab_guests._around(items, date)[0]:
            named.setdefault(name, said.get(name, []))

    # Confusion-matrix precision/recall gate:
    # - Never call CPA when there are no candidates at all.
    # - When discover voiceprint ran (`has_vp`), chat gossip without `links` and without `strong_vp` (e.g. 11-25)
    #   cannot confirm anyone under `collab_guests.decide`, so skip CPA (0 false positives, 0 wasted calls).
    # - Without voiceprint (`not has_vp`), require `links` or heavy session chat mentions (`>= COLD_START_CHAT_MIN`).
    should_ask = bool(named) and (
        bool(links)
        or (has_vp and strong_vp)
        or (not has_vp and any(len(v) >= COLD_START_CHAT_MIN for v in named.values()))
    )
    if not should_ask:
        return discover.resolve_session(task, date)

    posted = {name: collab_guests._around(dynamics.get(name, []), date)[0] for name in named}
    host_posted = collab_guests._around(dynamics.get(HOST, []), date)[0]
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
    pre_clips = {
        f"discover:{seg_name}": {"voice": sv, "subtitles": {}, "peers": {}, "paths": []}
        for seg_name, sv in seg_voices.items()
    }
    routes, confirmed_list, _ = collab_guests.decide(pre_clips, chat_guests, [], links=links)
    now = utc_now()
    confirmed_map: dict[str, JsonValue] = {
        g: {
            "by": cast("list[JsonValue]", [*([collab_guests.CHAT] if routes[g].get(collab_guests.CHAT) else []), *routes[g]["routes"]]),
            "at": now,
            "clip": "discover",
        }
        for g in confirmed_list
    }
    seen_dyn: dict[str, JsonValue] = {
        "room_title": room_title,
        "host": cast("list[JsonValue]", host_posted),
        "accounts": {n: cast("list[JsonValue]", v) for n, v in posted.items() if v},
        "linked": {n: cast("list[JsonValue]", v) for n, v in links.items()},
        "unread": cast("list[JsonValue]", unread),
    }
    record: dict[str, JsonValue] = {
        "date": date,
        "candidates": {n: len(v) for n, v in named.items()},
        "dynamics": seen_dyn,
        "answer": cast("JsonValue", raw_answer),
        "chat_guests": cast("list[JsonValue]", chat_guests),
        "discover_voices": {seg: {k: cnt for k, cnt in sv.items()} for seg, sv in seg_voices.items()},
        "clips": {},
        "confirmed": confirmed_map,
        "routes": cast("JsonValue", routes),
        "guests": cast("list[JsonValue]", confirmed_list),
        "shared_path": [],
    }
    with collab_guests._day_lock(cache):
        if not cache.is_file():
            _write_atomic(cache, json.dumps(record, ensure_ascii=False, indent=1))
    sync_day_session_file(task, date, include_unstarted_clips=True)
    return discover.resolve_session(task, date)
