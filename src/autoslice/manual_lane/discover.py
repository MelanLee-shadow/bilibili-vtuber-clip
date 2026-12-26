"""`discover`: the recordings of a day become candidate clips the steps can run (`init` of every chosen candidate).

For each day: (a) inventory of the recorder's archive (discover_media.inventory); (b) every recording made ready - audio,
whole-recording BCUT subtitles, danmaku XML (discover_media.prepare); (c) the selection function called on each recording
and the day's candidates seated by the production selection's order, admission and quota (discover_select); (d) a clip
state for every seated candidate, exactly what `init` makes (clip_init), so `run` starts at step 1.

Everything is recorded in the ledger `<task>/discover/ledger.json` (one entry per day) and can be repeated: a recording
or its subtitles whose fingerprint did not change are not prepared or selected again, a candidate already made into a clip
is never made again, and a clip that exists (running, published) is never touched.  A recording that fails (subtitles,
model call) is recorded with its reason and left for the next run; the others go on.  `status` without --cid prints the ledger.

Without --date production looks at the newest `auto_recent_dates` date directories of the archive (none earlier than
`auto_not_before`: the sessions before it were made by hand) whose recordings are not the ones a completed record was
made from, where nothing was written for `settle_minutes` and no danmaku file still waits for its recording
(`lone_danmaku_hours`; lane_rules `discover`): a day that may still be recording or uploading is not touched, and a
recording that arrives after the day was finished reopens it. Days with outstanding recording gaps are also revisited.
--date names days explicitly (no such wait).

A channel whose draws asset names stories (core_draws.has_stories) has three more things done for the day once every
recording is selected: a talk candidate labelled not followable is given the lines before it, from the previous
recording too (discover_lead_in); its talk candidates on the same matter are found (discover_topics); and a seated
candidate with a lead-in, or a seated group, is made into one clip, its pieces joined in broadcast order by the
same-session compilation (`_build_joined`).

Session: `recording_date` is the day; `participants` and `speaker_mode` are the channel profile's single-host defaults
(the host, `uniform_host`) unless the day's directory holds `participants.json` (keys of a session config other than
`recording_date`), which then decides.  Whether a session is a collaboration is not judged here: the ledger says so.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath
from subprocess import TimeoutExpired
from typing import Any, cast

from ops.recording.recording_continuity import Continuity
from src.autoslice.danmaku_evidence import SessionDensity

from . import (
    compilation, core_draws, discover_beats, discover_coverage, discover_guests,
    discover_lead_in, discover_title_pitch, discover_topics, discover_voices,
    replay_rescue_state, short_queue, terminal,
)
from .adapters import Adapters, Remote
from .clip_init import clip_from_entry, create_clip_state, entry_source_name, selection_entry
from .config import SessionBlock, SessionConfig, load_session_config
from .discover_media import (
    NO_SPEECH,
    DayInventory,
    DiscoverError,
    Prepared,
    Segment,
    archive_room,
    direct_room,
    inventory,
    is_date,
    copy_direct,
    list_dates,
    load_prepared,
    prepare,
    remote_dir_of,
    write_json,
)
from .discover_select import (
    BEAT_COUNTS,
    BEAT_REASK_FAILED,
    BEATS_UNACCOUNTED,
    BURST_GATED,
    BURST_IN_CANDIDATE,
    BURST_MADE,
    BURST_PAST_GATE,
    BURST_REASK_FAILED,
    BURST_SEATED,
    BURST_UNANSWERED,
    BURST_NOT_SELECTED,
    BURSTS_UNACCOUNTED,
    CLUE_KINDS,
    OWNER_MARK_NOT_COVERED,
    RecallCallError,
    Selector,
    _cues,
    fits_slug,
    lane_cid,
    load_recall,
    recall_segment,
    clue_funnel,
    burst_swaps,
    seat_day,
    session_danmaku_density,
    session_shadow_density,
    shadow_bursts,
)
from .lane_rules import rules
from .layout import REPO_ROOT, LayoutError, layout
from .multi_run import say
from .replay_rescue_config import load_host_config
from .replay_rescue_config import load_rules as load_rescue_rules
from .runner import Ctx
from .state import SCHEMA as STATE_SCHEMA
from .state import ClipData, ClipState, StateError, utc_now
from .step_io import _ask_cpa, _cpa_ok

LEDGER_SCHEMA = "manual-lane.discover-ledger.v1"
RECALL_PURPOSE = "discover-recall"
_CLUE_NAMES = {"bursts": "弹幕突发区", "beats": "看点线索"}
_CLUE_FAILURES = {"bursts": (BURST_REASK_FAILED, BURSTS_UNACCOUNTED), "beats": (BEAT_REASK_FAILED, BEATS_UNACCOUNTED)}
TOPICS_CALL_FAILED, LEAD_IN_CALL_FAILED = "TOPICS_CALL_FAILED", "LEAD_IN_CALL_FAILED"
TITLE_PITCH_CALL_FAILED = discover_title_pitch.TITLE_PITCH_CALL_FAILED
PHASE_FAILED = "FAILED"                          # a discover phase record's status when its model call or tool raised
JOINED_SUFFIX = "_m"                             # the clip id of candidates joined on one matter: the leading one's, plus this
COMPLETE, PARTIAL, NO_CONTENT, NO_ARCHIVE_DIR = "COMPLETE", "PARTIAL", "NO_CONTENT", "NO_ARCHIVE_DIR"
FINISHED = (COMPLETE, NO_CONTENT)                # a day with one of these is done while its recordings stay the same
SINGLE_HOST_NOTE = "本场按单人场处理（是否联动场未判断；会话目录放 participants.json 时以它为准）"
_SESSION_KEYS = {"participants", "speaker_mode", "own_uploader_mids", "enablement_evidence", "released", "speaker_rule"}


def root_of(task: Path) -> Path:
    return task / "discover"


def ledger_path(task: Path) -> Path:
    return root_of(task) / "ledger.json"


def load_ledger(task: Path) -> dict[str, Any]:
    path = ledger_path(task)
    if not path.exists():
        return {"schema": LEDGER_SCHEMA, "days": {}}
    ledger: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if ledger.get("schema") != LEDGER_SCHEMA:
        raise StateError(f"unexpected schema in {path}: {ledger.get('schema')!r}")
    return ledger


@contextmanager
def _one_discover_at_a_time(task: Path) -> Iterator[None]:
    root_of(task).mkdir(parents=True, exist_ok=True)
    with (root_of(task) / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise StateError(f"another discover is running on {task}") from exc
        yield


def mark_recordings_reclaimed(task: Path, date: str) -> None:
    """Before the lane deletes a finished day's recordings (auto_run.reclaim_recordings): the day stays finished, so
    their going is not taken for a changed day (11-15 and 11-16 were rediscovered as NO_CONTENT)."""
    with _one_discover_at_a_time(task):
        ledger = load_ledger(task)
        day = ledger["days"].get(date, {})
        if day.get("status") not in FINISHED:
            raise StateError(f"{date} is not a finished day")
        if not day.get("recordings_reclaimed"):
            day["recordings_reclaimed"] = utc_now()
            write_json(ledger_path(task), ledger)


def resolve_session(task: Path, date: str) -> tuple[SessionConfig, dict[str, str]]:
    """The day's session config (written as `<day dir>/session.json`) and where its people came from."""
    from src.autoslice.channel_profile import load_channel_profile

    day_dir = root_of(task) / date
    profile = load_channel_profile(REPO_ROOT)
    # the host's group leads with her display name: it is how the lane names her to every judge and how it checks
    # that she is there (HOST_MISSING); her own words for herself follow as aliases
    host = [profile.display_name, *(a for a in profile.self_reference_aliases if a != profile.display_name)]
    doc: dict[str, Any] = {"recording_date": date, "participants": [host],
                           "speaker_mode": "uniform_host", "own_uploader_mids": []}
    given = day_dir / "participants.json"
    source, note = "channel_default", SINGLE_HOST_NOTE
    if given.exists():
        extra = json.loads(given.read_text(encoding="utf-8"))
        unknown = sorted(set(extra) - _SESSION_KEYS)
        if unknown:
            raise DiscoverError("PARTICIPANTS_FILE_INVALID", f"{given}: keys {unknown} are not session fields (recording_date is the day's)")
        doc.update(extra)
        source, note = "participants_file", f"参与者取自 {given.name}"
    elif synced := discover_guests.apply_day_record(task, date, doc):
        source, note = synced
    write_json(day_dir / "session.json", doc)
    return load_session_config(day_dir / "session.json"), {"file": str(day_dir / "session.json"), "source": source, "note": note}


def released_seats(task: Path, built: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """cid -> why, of the built clips that gave their seat back (`terminal.seat_end`: it will never be published).  A clip whose
    own state is gone cannot be judged and keeps its seat."""
    def state_of(cid: str) -> ClipState | None:
        path = task / "state" / f"{cid}.json"
        return ClipState.load(path) if cid and path.is_file() else None

    gone = {}
    for record in built:
        cid = str(record["cid"])
        if (state := state_of(cid)) is not None and (why := terminal.seat_end(state, task / "clips" / cid, state_of=state_of)):
            gone[cid] = why
    return gone


def reseat_days(days: Mapping[str, Any]) -> list[str]:
    """The days a given-back seat is refilled on by itself: the newest `auto_recent_dates` of the ledger, none before
    `auto_not_before` - discover looks at no older day on its own (a first run does not take up the whole history); an older one
    is named with --date."""
    cfg = rules("discover")
    return sorted(d for d in days if d >= str(cfg["auto_not_before"]))[-int(cfg["auto_recent_dates"]):]


def seats_to_refill(task: Path, day: Mapping[str, Any]) -> bool:
    """A day whose clips gave seats back that its last seating did not know of (`selection.policy.released`): it is seated again,
    a finished day too, from its queued candidates.  A day whose recordings were reclaimed has nothing to read them from."""
    policy = (day.get("selection") or {}).get("policy") or {}
    return not day.get("recordings_reclaimed") and released_seats(task, day.get("built", [])) != policy.get("released", {})


def _ask_in(directory: Path, name: str, remote_dir: str, adapters: Adapters, *, call: str, purpose: str,
            answer_parser: Callable[[str], Any] | None = None) -> core_draws.Ask:
    """A model call of the selection whose record is kept under `directory`: the lane's CPA call (cached by prompt, effort
    by purpose), each request under the process's shared `cpa` gate (step_io); a failed call raises.  `accepts` is the caller's contract on the
    answer (step_io._ask_cpa): an answer outside it is not cached and is asked again.  Every selection answer is one JSON
    object; without a parser of the caller's own, one that step_io's reader cannot read (a quote left unescaped inside a
    string) is asked again the same way instead of being cached and read as an unusable answer.  The request itself asks
    for the provider's JSON mode (`json_object`), so the model is held to JSON before the reading is."""
    state = ClipState(directory / f"{call}.state.json", cast(ClipData, {"schema": STATE_SCHEMA, "clip": {"cid": name}, "steps": {}}))
    ctx = Ctx(state=state, session=cast(SessionBlock, {}), clip_dir=directory, remote_dir=remote_dir, adapters=adapters)

    def ask(prompt: str, accepts: Callable[[Any], str] | None = None) -> str:
        record = _ask_cpa(ctx, f"{call}-{hashlib.sha256(prompt.encode('utf-8')).hexdigest()[:16]}", prompt, purpose=purpose,
                          accepts=accepts, answer_parser=answer_parser, json_object=True)
        if not _cpa_ok(record):
            raise RecallCallError(str(record.get("stderr_tail") or record.get("reason") or "CPA call failed"))
        return record["response_text"]

    return ask


def _ask_for(task: Path, segment: Segment, adapters: Adapters) -> core_draws.Ask:
    """The model call of one recording's selection."""
    return _ask_in(root_of(task) / segment.date / segment.name, segment.name, remote_dir_of(segment), adapters,
                   call="recall", purpose=RECALL_PURPOSE)


def _failure(exc: Exception) -> dict[str, str]:
    return {"code": exc.code if isinstance(exc, DiscoverError) else type(exc).__name__, "detail": str(exc)[:400]}


def _prepare_segment(task: Path, adapters: Adapters, segment: Segment) -> tuple[dict[str, Any], Prepared | None]:
    """One recording prepared (subtitles, danmaku).  Returns its ledger record and what was prepared, None when it failed or
    has no speech; a failure is the record's `reason`, never an exception."""
    directory = root_of(task) / segment.date / segment.name
    rec: dict[str, Any] = {"name": segment.name, "path": segment.path, "size": segment.size, "mtime": segment.mtime,
                           "xml_exists": segment.xml_fp is not None, "stub": False, "source_fp": segment.source_fp,
                           **({"rescued": segment.rescued} if segment.rescued else {})}
    try:
        prepared = prepare(adapters.remote, segment, directory, load_prepared(directory))
    except Exception as exc:  # noqa: BLE001 - the per-recording boundary: one recording's failure must not stop the others
        if isinstance(exc, DiscoverError) and exc.code == NO_SPEECH:
            rec["prepare"], rec["status"] = {"status": NO_SPEECH}, NO_SPEECH
        else:
            rec["prepare"], rec["status"] = {"status": PHASE_FAILED, **_failure(exc)}, "PREPARE_FAILED"
        return rec, None
    rec["prepare"], rec["source_fp"] = {"status": "OK", "srt_sha256": prepared["srt_sha256"], "xml_sha256": prepared["xml"]["sha256"]}, prepared["source_fp"]
    return rec, prepared


def _work_segment(task: Path, adapters: Adapters, segment: Segment, selector: Selector | None, rec: dict[str, Any],
                  prepared: Prepared, density: SessionDensity | None,
                  following: Prepared | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Recall a prepared recording with its clues, returning its ledger record and candidate entries with clip ids."""
    directory = root_of(task) / segment.date / segment.name
    phase = "select"
    try:
        scan = discover_beats.scan_for(prepared, following)
        reused = load_recall(directory, prepared) is not None
        ask_beats = (_ask_in(directory, segment.name, remote_dir_of(segment), adapters, call="beats",
                             purpose=RECALL_PURPOSE, answer_parser=discover_beats.parse_json) if scan is not None else None)
        recall = recall_segment(prepared, directory, ask=_ask_for(task, segment, adapters), density=density,
                                selector=selector, hear=discover_voices.hearer(adapters.remote), following=following, ask_beats=ask_beats)
        entries = [dict(e, cid=lane_cid(e["candidate_id"], segment.name)) for e in recall["input_pool"]]
        rec["select"] = {"status": "OK", "reused": reused, "candidates": len(entries),
                         "inputs": recall["inputs"], "danmaku": "OK" if prepared["xml"]["exists"] else "MISSING"}
        if tied := recall.get("owner_marks", {}).get("tied"):
            rec["owner_marks"] = tied
        if bursts := recall.get("bursts"):           # every danmaku burst: in a candidate, or why not
            rec["bursts"] = bursts
        if "beats" in recall:
            rec.update(beats=recall["beats"], beats_found=recall["beats_found"], beats_held=recall["beats_held"],
                       beats_beyond_limit=recall["beats_beyond_limit"])
        rec["status"] = "SELECTED"
        return rec, entries
    except Exception as exc:  # noqa: BLE001 - the per-recording boundary: one recording's failure must not stop the others
        rec[phase] = {"status": PHASE_FAILED, **_failure(exc)}
        rec["status"] = discover_beats.FAILED if rec[phase]["code"] == discover_beats.FAILED else "SELECT_FAILED"
        return rec, []


def _built_record(entry: dict[str, Any], state: Path) -> dict[str, Any]:
    return {"cid": entry["cid"], "candidate_id": entry["candidate_id"], "segment": entry["source"]["name"],
            "start_ms": entry["start_ms"], "end_ms": entry["end_ms"], "state": str(state)}


def _build(task: Path, session: SessionConfig, entry: dict[str, Any]) -> dict[str, Any]:
    """The clip of a seated candidate: what `init` makes from its entry and the recording's subtitles."""
    cid, source = entry["cid"], entry["source"]
    selection = root_of(task) / "entries" / f"{cid}.json"
    write_json(selection, {"input_pool": [entry]})
    clip = clip_from_entry(cast(Any, entry), cid=cid, recording_date=session.recording_date,
                           bcut_srt=Path(source["directory"]) / "bcut.srt", bcut_source_zero_ms=0, remote_root=None,
                           source_dir=str(PurePosixPath(source["path"]).parent), selection_file=selection)
    return _built_record(entry, create_clip_state(task, clip, session).path)


def _build_joined(task: Path, session: SessionConfig, adapters: Adapters, entry: dict[str, Any]) -> dict[str, Any]:
    """The clip of a seated candidate that stands for several on one matter (`topic_members`, in broadcast order): the
    members are cut and joined by the same-session compilation with the pieces already decided, and the result is
    initialised like `compile` does.  The compilation's own rules hold (docs/pipeline/20-selection.md 同场主题合集: no limit
    on the number or the total length of the pieces; step 1 does not run on it).  The built record names every member
    (`covers`) so none of them is seated again."""
    members = entry["topic_members"]
    cid = fits_slug(f"{entry['cid']}{JOINED_SUFFIX}")
    source_dirs = {str(PurePosixPath(m["source"]["path"]).parent) for m in members}
    if len(source_dirs) != 1:
        raise DiscoverError("TOPIC_RECORDINGS_APART", f"{cid}: the members' recordings are in {sorted(source_dirs)}; one directory is joined")
    member_names = [entry_source_name(member) for member in members]
    names = list(dict.fromkeys(member_names))
    recordings = [compilation.RecordingInput(name=name, bcut_srt=Path(members[member_names.index(name)]["source"]["directory"]) / "bcut.srt")
                  for name in names]
    decided = {"compilation": True, "reason": str(entry.get("topic_why", "")), "hook": str(entry["topic_theme"]),
               "segments": [{"segment": names.index(name) + 1, "start_cue": int(m["cue_ids"][0]), "end_cue": int(m["cue_ids"][-1]),
                             "why": str(m.get("hook", ""))} for name, m in zip(member_names, members, strict=True)]}
    remote_root = layout().session_root(session.recording_date)
    result = compilation.compile_session(task=task, cid=cid, theme=str(entry["topic_theme"]), session=session,
                                         recordings=recordings, source_dir=source_dirs.pop(), remote_root=remote_root,
                                         adapters=adapters, decided=decided)
    manifest, selection, bcut = result.manifest, result.selection_file, result.bcut_srt
    if manifest is None or selection is None or bcut is None:
        raise DiscoverError("TOPIC_JOIN_INCOMPLETE", f"{cid}: the compilation returned no manifest, entry or BCUT")
    # the joined clip's own entry carries what the members were chosen for: the key moments on the joined clock
    doc = json.loads(selection.read_text(encoding="utf-8"))
    moments: dict[tuple[int, str], dict[str, Any]] = {}
    for name, member in zip(member_names, members, strict=True):        # overlapping members can share a piece
        first = int(member["cue_ids"][0])
        piece = next(p for p in manifest["pieces"] if p["recording"] == name and p["start_cue"] <= first <= p["end_cue"])
        for peak in member.get("peaks") or []:      # a moment two members both named is one moment, said once
            at = max(0, piece["compiled_start_ms"] + int(peak["at_ms"]) - piece["source_start_ms"])
            seen = moments.setdefault((at, str(peak.get("quote") or "")), dict(peak, at_ms=at))
            if peak.get("why") and peak["why"] not in str(seen.get("why") or "").split("；"):
                seen["why"] = "；".join(w for w in (seen.get("why"), peak["why"]) if w)
    doc["input_pool"][0].update(peaks=list(moments.values()), topic_theme=entry["topic_theme"],
                                joined_from=[m["cid"] for m in members],
                                **({"title_pitch": entry["title_pitch"]} if entry.get("title_pitch") else {}),
                                **({"owner_mark": entry["owner_mark"]} if entry.get("owner_mark") else {}))
    write_json(selection, doc)
    clip = clip_from_entry(selection_entry(selection, cid), cid=cid, recording_date=session.recording_date, bcut_srt=bcut,
                           bcut_source_zero_ms=0, remote_root=remote_root, source_dir=f"{remote_root}/sources",
                           selection_file=selection)
    state = task / "state" / f"{cid}.json"
    if not state.exists():
        state = create_clip_state(task, clip, session).path
    return {**_built_record(entry, state), "cid": cid, "duration_ms": manifest["duration_ms"],
            "covers": [{"cid": m["cid"], "segment": m["source"]["name"], "start_ms": m["start_ms"], "end_ms": m["end_ms"]}
                       for m in members]}


def _topics(date: str, pool: list[dict[str, Any]], day_dir: Path, ask: Callable[[str], str]) -> dict[str, Any]:
    """The day's ledger record of the same-matter grouping (the candidates of `pool` are marked in place).  An answer
    that cannot be read leaves the day without groups and says so; a call the model did not answer is `TOPICS_CALL_FAILED`."""
    try:
        return {"status": "OK", "groups": discover_topics.assign(pool, day_dir, ask)["groups"]}
    except discover_topics.TopicsError as exc:
        say(f"[{date}] 同话题归并的回答不能用，当天不归并：{str(exc)[:120]}")
        return {"status": "UNUSABLE_ANSWER", "detail": str(exc)[:300], "groups": []}
    except RecallCallError as exc:
        return {"status": TOPICS_CALL_FAILED, "detail": str(exc)[:400], "groups": []}


def _lead_ins(date: str, pool: list[dict[str, Any]], day_dir: Path, ask: Callable[[str], str], usable: set[str]) -> dict[str, Any]:
    """The day's ledger record of the lead-ins (the candidates of `pool` are given theirs in place), read from the `usable`
    recordings only.  An answer that cannot be read leaves the day without lead-ins and says so; a call the model did not
    answer is `LEAD_IN_CALL_FAILED`."""
    try:
        return {"status": "OK", "leads": discover_lead_in.assign(pool, day_dir, ask, _cues, usable)["leads"]}
    except discover_lead_in.LeadInError as exc:
        say(f"[{date}] 往前接前因的回答不能用，当天不接：{str(exc)[:120]}")
        return {"status": "UNUSABLE_ANSWER", "detail": str(exc)[:300], "leads": []}
    except RecallCallError as exc:
        return {"status": LEAD_IN_CALL_FAILED, "detail": str(exc)[:400], "leads": []}


def _process_day(task: Path, adapters: Adapters, inv: DayInventory, day: dict[str, Any], selector: Selector | None,
                 closed: Mapping[str, Continuity] | None = None) -> list[dict[str, str]]:
    """One day's four phases; updates `day` (its ledger entry) and returns the failures.  A recording the recorder stitched
    from fragments (`closed`: its verdict, docs/pipeline/10-source-recording.md) is no source: its media offsets are not
    wall-clock offsets, so it is recorded and left out of the preparation, the recall, the seats and the clips."""
    date = inv.date
    session, session_note = resolve_session(task, date)
    day["session"] = session_note
    verdicts = closed or {}
    fragments = [s for s in inv.segments if not s.stub and (v := verdicts.get(s.name)) is not None and v.fragmented]
    content = [s for s in inv.segments if not s.stub and s not in fragments]
    skipped = [{"name": s.name, "path": s.path, "size": s.size, "mtime": s.mtime, "xml_exists": s.xml_fp is not None,
                "stub": True, "status": "STUB_SKIPPED", **({"rescued": s.rescued} if s.rescued else {})} for s in inv.segments if s.stub]
    skipped += [{"name": s.name, "path": s.path, "size": s.size, "mtime": s.mtime, "xml_exists": s.xml_fp is not None,
               "stub": False, "status": discover_coverage.FRAGMENTED_SKIPPED, "continuity": verdicts[s.name].record(),
                **({"rescued": s.rescued} if s.rescued else {})}
              for s in fragments]
    with ThreadPoolExecutor(max_workers=max(1, len(content)), thread_name_prefix="lane-discover") as pool:
        prepared = list(pool.map(lambda s: _prepare_segment(task, adapters, s), content))
        # the day's own danmaku density, over every recording of it that is prepared (20-selection.md 链路 2)
        directories = [root_of(task) / date / s.name for s, (_, p) in zip(content, prepared) if p]
        density = session_danmaku_density(directories)
        shadow_density = session_shadow_density(directories)
        available = [p for _, p in prepared if p is not None]
        following = {left["segment"]: right for left, right in zip(available, available[1:])}
        done = list(pool.map(
            lambda job: _work_segment(task, adapters, job[0], selector, job[1][0], job[1][1], density, following.get(job[0].name))
            if job[1][1] is not None else (job[1][0], []), zip(content, prepared)))
    failures = [{"date": date, "segment": rec["name"], **rec[phase]} for rec, _ in done
                for phase in ("prepare", "select") if rec.get(phase, {}).get("status") == PHASE_FAILED]
    failures += [{"date": date, "segment": rec["name"], "code": OWNER_MARK_NOT_COVERED,
                  "detail": f"owner mark at {m['at_ms'] / 1000:.0f}s ({m['text']}): no candidate holds it, not even a recall around it"}
                 for rec, _ in done for m in rec.get("owner_marks", []) if m.get("candidate_id") is None]
    # Failed questions are retried next round. A completed second question (or no nearby lines) settles the day's status.
    settled = []
    for kind, (retry_code, settled_code) in _CLUE_FAILURES.items():
        for rec, _ in done:
            retry, unanswered = [], []
            for clue in rec.get(kind, []):
                if clue["disposition"] != BURST_UNANSWERED:
                    continue
                detail = f"{clue['id']} {clue['start_ms'] // 1000}-{clue['end_ms'] // 1000}s"
                if clue["reask"] == "FAILED":
                    retry.append(detail)
                else:
                    if kind == "bursts":
                        detail += f" ({clue['count']})"
                    unanswered.append(detail + (" no lines around it" if clue["reask"] == "NO_LINES" else ""))
            if retry:
                failures.append({"date": date, "segment": rec["name"], "code": retry_code, "detail": "; ".join(retry)})
            if unanswered:
                settled.append({"date": date, "segment": rec["name"], "code": settled_code,
                                "detail": "; ".join(unanswered) + ": neither in a candidate nor explained, also when asked again"})
    for rec, entries in done:
        if rec.get("status") == "SELECTED":       # written down only, to be weighed on later broadcasts
            rec["shadow_bursts"] = shadow_bursts(root_of(task) / date / rec["name"], shadow_density, rec.get("bursts", []), entries)
        bursts = rec.get("bursts", [])
        silent_n = sum(1 for b in bursts if b["disposition"] == BURST_UNANSWERED)
        say(f"[{date} {rec['name']}] {rec['status']}" + (f" 候选 {len(entries)}" if entries else "")
            + (f"；弹幕突发区 {len(bursts)} 个，" + (f"{silent_n} 个没交代，记失败" if silent_n else "都有交代")
               if bursts else ""))
    day["segments"] = sorted([rec for rec, _ in done] + skipped, key=lambda r: r["name"])
    pool_entries = [e for _, entries in done for e in entries]
    beat_funnel = {}
    if any("beats_found" in rec for rec, _ in done):
        beat_funnel = {key: sum(rec.get(key, 0) for rec, _ in done) for key in BEAT_COUNTS}
        beat_funnel["beats"] = clue_funnel(day["segments"], pool_entries, None, set(), "beats")

    built = {b["cid"]: b for b in day.get("built", [])}
    for entry in pool_entries:        # a clip that exists is built, whoever made it: it keeps its seat and is not made again
        state = task / "state" / f"{entry['cid']}.json"
        if state.exists() and entry["cid"] not in built:
            built[entry["cid"]] = _built_record(entry, state)
    if core_draws.has_stories():
        # a candidate that cannot be followed is given the lines before it; the evening's candidates on the same matter
        # take one seat; either becomes one clip.  A call the model did not answer: nothing is seated this round.
        for key, call, purpose, run, failed in (
                ("lead_ins", "lead-ins", discover_lead_in.PURPOSE, partial(_lead_ins, usable={s.name for s in content}), LEAD_IN_CALL_FAILED),
                ("topics", "topics", discover_topics.PURPOSE, _topics, TOPICS_CALL_FAILED)):
            ask = _ask_in(root_of(task) / date, date, f"{layout().session_root(date)}/discover", adapters, call=call, purpose=purpose)
            day[key] = run(date, pool_entries, root_of(task) / date, ask)
            if day[key]["status"] == failed:
                failures.append({"date": date, "segment": "", "code": failed, "detail": day[key]["detail"]})
                day["selection"] = {"policy": {"held": failed}, "pool": len(pool_entries), "seated": [], "rejected": [], **beat_funnel}
                day["built"] = list(built.values())
                day["status"] = PARTIAL
                return failures + settled
        disc_remote = f"{layout().session_root(date)}/discover"
        ask_pitch = _ask_in(root_of(task) / date, date, disc_remote, adapters, call="title-pitch", purpose=discover_title_pitch.PITCH_PURPOSE)
        ask_blind = _ask_in(root_of(task) / date, date, disc_remote, adapters, call="title-blind", purpose=discover_title_pitch.BLIND_PURPOSE)
        day["title_pitches"] = discover_title_pitch.run_day_pitches(date, pool_entries, root_of(task) / date, ask_pitch=ask_pitch, ask_blind=ask_blind, say=say)
        if day["title_pitches"]["status"] == TITLE_PITCH_CALL_FAILED:
            failures.append({"date": date, "segment": "", "code": TITLE_PITCH_CALL_FAILED, "detail": str(day["title_pitches"].get("detail") or "")})
            day["selection"] = {"policy": {"held": TITLE_PITCH_CALL_FAILED}, "pool": len(pool_entries), "seated": [], "rejected": [], **beat_funnel}
            day["built"], day["status"] = list(built.values()), PARTIAL
            return failures + settled
    released = released_seats(task, list(built.values()))
    already = [dict(b, released=released[b["cid"]]) if b["cid"] in released else b for b in built.values()]
    if directories and not (root_of(task) / date / "participants.json").exists():
        session, session_note = discover_guests.estimate_day_session(task, date, directories, adapters)
        day["session"] = session_note
    seating = seat_day(date, pool_entries, already)
    for entry in seating.seated:
        try:
            if entry.get("topic_members"):
                made = _build_joined(task, session, adapters, entry)
                built[made["cid"]] = made
            else:
                built[entry["cid"]] = _build(task, session, entry)
        except Exception as exc:  # noqa: BLE001 - one clip's failure must not stop the others
            failures.append({"date": date, "segment": entry["source"]["name"], **_failure(exc)})
    made_from = {c["cid"]: b["cid"] for b in built.values() for c in b.get("covers", [])}
    day["selection"] = {"policy": seating.policy, "pool": len(pool_entries),
                        "seated": [made_from.get(e["cid"], e["cid"]) for e in seating.seated
                                   if made_from.get(e["cid"], e["cid"]) in built],
                        "rejected": seating.rejected,
                        # every burst of the day, how far it got, and whom its points seated in whose place (20-selection.md)
                        "bursts": clue_funnel(day["segments"], pool_entries, seating, set(built) | set(made_from)),
                        "burst_swaps": burst_swaps(date, pool_entries, already, seating), **beat_funnel}
    day["built"] = list(built.values())
    spoken = [rec for rec, _ in done if rec["status"] != NO_SPEECH]
    day["status"] = NO_CONTENT if not spoken else PARTIAL if failures else COMPLETE
    return failures + settled


@dataclass
class Report:
    days: list[dict[str, Any]] = field(default_factory=list)
    deferred: list[dict[str, Any]] = field(default_factory=list)
    failures: list[dict[str, str]] = field(default_factory=list)
    attempted: int = 0                           # recordings looked at
    succeeded: int = 0

    @property
    def exit_code(self) -> int:
        """Non-zero when something was attempted and nothing came of it (a day with no archive directory counts)."""
        return 1 if self.failures and self.succeeded == 0 else 0


def discover(*, task: Path, adapters: Adapters, dates: Sequence[str] | None = None, selector: Selector | None = None,
             rescue_now: bool = False) -> Report:
    """Run discovery over `dates`, or over the days that are recorded and not yet done (see the module docstring).  `rescue_now` with `dates`:
    the recording-gap rescue of those days is started now, by hand - the one manual trigger of what a round does by itself;
    a day a round would not process again is not processed again (no new preparing, selecting or seating), only its gaps are looked at."""
    report, rescue_now = Report(), rescue_now and bool(dates)         # it names the days it rescues; alone it is an ordinary round
    remote = adapters.remote
    with _one_discover_at_a_time(task):
        ledger = load_ledger(task)
        cfg = rules("discover")
        watched = {d for d, day in ledger["days"].items()
                   if any(gap.get("status") != "FILLED"
                          for gap in day.get("recording_coverage", {}).get("gaps", []))}
        # a finished day whose clips gave seats back is seated again, from its queued candidates (seats_to_refill)
        reseating = {d for d in reseat_days(ledger["days"])
                     if ledger["days"][d].get("status") in FINISHED and seats_to_refill(task, ledger["days"][d])}
        completed = [d for d, day in ledger["days"].items()
                     if day.get("status") == COMPLETE and d not in watched and (not dates or d not in dates)]
        if (copied := copy_direct(remote, completed)) is not None and copied["status"] != "OK":
            report.failures.append({"date": "", "segment": "", "code": "DIRECT_COPY_FAILED", "detail": copied["detail"]})
        known, now, recorded = list_dates(remote)
        try:
            events = discover_coverage.recorder_events(remote)
            windows, closed = discover_coverage.stream_windows(events), discover_coverage.file_continuity(events)
        except (DiscoverError, OSError, TimeoutExpired):
            windows, closed = [], None  # the windows are only used by the gap report; no verdicts: every recording as it was
        recent_count = int(cfg["auto_recent_dates"])
        earliest = str(cfg["auto_not_before"])
        settle_minutes, lone_hours = float(cfg["settle_minutes"]), float(cfg["lone_danmaku_hours"])
        if dates:
            wanted = list(dict.fromkeys(dates))
        else:
            if not recorded:
                report.deferred.append({"date": "", "reason": "NO_RECORDINGS_YET", "detail": f"{archive_room()} does not exist yet: nothing has been recorded for this room"})
            recent = [d for d in known if d >= earliest][-recent_count:]
            # a stream with no recording at all: a day the ledger has is not one (its recordings were found before;
            # a listing without it says nothing about it:, 11-15 and 11-18 were reopened from the 115 copies)
            event_only = sorted({w.date for w in windows if w.end is not None and now - w.end > settle_minutes * 60
                                 and w.date not in known and w.date not in ledger["days"]
                                 and w.date >= earliest})[-recent_count:]
            wanted = sorted(set(recent + event_only) | watched | reseating)
        for date in wanted:
            if not is_date(date):
                raise DiscoverError("BAD_DATE", f"{date!r} is not YYYY-MM-DD")
            inv = inventory(remote, date)
            before = ledger["days"].get(date, {})
            old = {s["name"]: s for s in before.get("reclaimed_segments", []) + before.get("segments", [])}
            reclaimed = bool(before.get("recordings_reclaimed"))
            has_new = any(s.name not in old or not s.same_as(old[s.name]) for s in inv.segments)
            reseat = before.get("status") in FINISHED and not rescue_now and (date in reseating or (bool(dates) and seats_to_refill(task, before)))
            unchanged = ((reclaimed and not has_new) or (before.get("status") in FINISHED and not has_new
                                                         and inv.same_recordings(before.get("segments", [])))
                         ) and not (reseat and inv.segments)
            day_dir = root_of(task) / date
            notes: list[str] = []
            day_windows = [w for w in windows if w.date == date]
            try:
                day_windows = discover_coverage.reviewed_windows(day_dir) or day_windows
            except DiscoverError as exc:
                notes.append(str(exc))

            settled = inv.settled(settle_minutes, lone_hours)
            event_only_day = (not inv.segments and not before and
                              any(w.end is not None and inv.now - w.end > settle_minutes * 60
                                  for w in day_windows))
            if (unchanged and (not dates or rescue_now or not inv.segments)) or (not inv.exists and date in watched and not has_new):
                if _save_gaps(remote, day_dir, cast(discover_coverage.GapLedgerDay, before), inv, day_windows, notes, closed):
                    write_json(ledger_path(task), ledger)
                continue  # check evidence and waivers without reopening production
            if event_only_day:
                day = {"date": date, "status": NO_CONTENT, "settled": True, "explicit": bool(dates),
                       "session": {"note": SINGLE_HOST_NOTE}, "segments": [], "built": [],
                       "selection": {"pool": 0, "seated": [], "rejected": []}}
            else:
                if not inv.exists:
                    report.failures.append({"date": date, "segment": "", "code": NO_ARCHIVE_DIR, "detail": "no recording of this broadcast day and no such date directory in the archive"})
                    continue
                if not dates and not settled:
                    if has_new and before.get("status") in FINISHED:
                        before.update(status=PARTIAL, settled=False)
                        write_json(ledger_path(task), ledger)
                    report.deferred.append({"date": date, "reason": "RECORDING_MAY_BE_IN_PROGRESS" if inv.segments else "NO_RECORDINGS_YET"})
                    continue
                if not settled:                      # a named day: finished recordings now, the growing one later
                    inv, held = inv.finished(settle_minutes)
                    report.deferred += [{"date": date, "segment": s.name, "reason": "RECORDING_MAY_BE_IN_PROGRESS"} for s in held]
                    if not inv.segments:
                        continue
                day = dict(before, date=date, explicit=bool(dates), settled=settled)
                try:
                    failures = _process_day(task, adapters, inv, day, selector, closed)
                except DiscoverError as exc:        # the day's own configuration: the other days go on
                    report.failures.append({"date": date, "segment": "", **_failure(exc)})
                    continue
                report.failures += failures
                if reclaimed and has_new:
                    day.pop("recordings_reclaimed")
                current = {s["name"] for s in day["segments"]}
                if reclaimed or "reclaimed_segments" in day:
                    previous_reclaimed = old.values() if reclaimed else day["reclaimed_segments"]
                    day["reclaimed_segments"] = [s for s in previous_reclaimed if s["name"] not in current]
                for row in day["segments"]:
                    prior = old.get(row["name"])
                    if prior and "audio_duration_seconds" in prior and prior["source_fp"] == row.get("source_fp"):
                        row["audio_duration_seconds"] = prior["audio_duration_seconds"]
            if settled or event_only_day:
                _save_gaps(remote, day_dir, cast(discover_coverage.GapLedgerDay, day), inv, day_windows, notes, closed)
            day["updated_at"] = utc_now()
            ledger["days"][date] = day
            write_json(ledger_path(task), ledger)
            report.days.append(_summary(day))
            report.attempted += sum(1 for s in day["segments"] if not s["stub"])
            report.succeeded += sum(1 for s in day["segments"] if s["status"] == "SELECTED")
        report.failures += _rescue_open_gaps(task, remote, ledger, windows, now, force=set(dates or ()) if rescue_now else set())
        # must-cut clips the boundary step left under the minimum, of any day: grouped into compilations once the day's cuts
        # are known (short_queue; a finished day is not processed again above, so its queue is looked at here)
        for date, day in ledger["days"].items():
            before = json.dumps(day.get(short_queue.QUEUE_KEY), sort_keys=True)
            record = short_queue.day_queue(task, date, day, final=day.get("status") == COMPLETE and day.get("settled") is True,
                                           build=_build_short, adapters=adapters)
            if record is not None and json.dumps(record, sort_keys=True) != before:
                report.failures += [{"date": date, "segment": "", "code": f["code"], "detail": f["detail"]} for f in record["failures"]]
                write_json(ledger_path(task), ledger)
    return report


def _rescue_open_gaps(task: Path, remote: Remote, ledger: dict[str, Any], windows: Sequence[discover_coverage.StreamWindow],
                      now: float, force: Collection[str] = ()) -> list[dict[str, str]]:
    """Hand every day's OPEN gaps to the automatic rescue (replay_rescue_state.advance_days: merge from other recording copies, else the
    official replay; nothing while the room is live; a day whose rescue raises is one failure and the other days and the round go on).
    What it learns goes into the ledger (`day["replay_rescue"]`) for the gap event."""
    try:
        protected = {"the direct recordings root": layout().recordings_direct_root,
                     "the recordings archive root": str(PurePosixPath(layout().archive_room_dir).parent)}
        config, rules_ = load_host_config(protected={k: v for k, v in protected.items() if v}), load_rescue_rules()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, LayoutError) as exc:      # whatever shape the block has: one failure, the round goes on
        return [{"date": "", "segment": "", "code": "REPLAY_RESCUE_CONFIG_INVALID", "detail": str(exc)[:300]}]
    landing = direct_room()
    changed, failures = replay_rescue_state.advance_days(
        ledger["days"], day_dir=lambda date: root_of(task) / date, windows=windows, remote=remote, config=config, rules=rules_,
        room=str(layout().room_id), landing_dir=lambda date: f"{landing}/{date}" if landing else "",
        work_dir=lambda date: f"{layout().work_root}/replay-rescue/{date}", now=now, force=force, task=task)
    if changed:
        write_json(ledger_path(task), ledger)
    return failures


def _save_gaps(remote: Remote, day_dir: Path, day: discover_coverage.GapLedgerDay, inv: DayInventory,
               windows: Sequence[discover_coverage.StreamWindow], notes: list[str],
               closed: Mapping[str, Continuity] | None = None) -> bool:
    previous = day.get("recording_coverage")
    rows = day.get("reclaimed_segments", []) + day["segments"]
    if closed is None:
        notes.append(discover_coverage.CONTINUITY_UNCHECKED)
    else:
        discover_coverage.annotate(rows, closed)
    if note := discover_coverage.measure_audio(remote, inv.date, [r for r in rows if not discover_coverage.is_fragmented(r)]):
        notes.append(note)
    writes = {segment.name: max(float(segment.mtime), float(segment.xml_mtime or 0)) for segment in inv.segments}
    try:
        prefixes = discover_coverage.reviewed_prefixes(day_dir)
    except DiscoverError as exc:
        prefixes = {}
        notes.append(str(exc))
    if stray := sorted(set(prefixes) - {r["name"] for r in rows if discover_coverage.is_fragmented(r)}):
        notes.append(f"{discover_coverage.CONTINUITY_FILE} 登记了不是片段化的录像，不起作用：" + "、".join(stray))
    evidence = discover_coverage.audio_evidence(rows, writes, prefixes)
    coverage = discover_coverage.assess(day_dir, evidence, windows, previous["gaps"] if previous else [], notes)
    if fragmented := discover_coverage.fragmented_sources(cast(Mapping[str, Any], day)):
        coverage["fragmented"] = fragmented
    day["recording_coverage"] = coverage
    return coverage != previous


def _build_short(task: Path, date: str, adapters: Adapters, lead: dict[str, Any]) -> dict[str, Any]:
    return _build_joined(task, resolve_session(task, date)[0], adapters, lead)


def _summary(day: dict[str, Any]) -> dict[str, Any]:
    segments = day["segments"]
    selection = day["selection"]
    return {"date": day["date"], "status": day["status"], "recordings": len(segments),
            "stubs": sum(1 for s in segments if s["stub"]), "silent": sum(1 for s in segments if s["status"] == NO_SPEECH),
            "selected": sum(1 for s in segments if s["status"] == "SELECTED"),
            "failed": sum(1 for s in segments if s["status"].endswith("_FAILED")), "candidates": selection["pool"],
            "seated": len(selection["seated"]), "rejected": len(selection["rejected"]), "built": len(day["built"])}


def ledger_lines(task: Path) -> list[str]:
    """The ledger in a few lines per day (what `status` without --cid prints)."""
    days = load_ledger(task)["days"]
    if not days:
        return ["发现账本：还没有记录"]
    lines = []
    for date in sorted(days):
        s = _summary(days[date])
        lines.append(f"{date} {s['status']} 录像 {s['recordings']}（空壳 {s['stubs']}、无人声 {s['silent']}、已选片 {s['selected']}、失败 {s['failed']}） "
                     f"候选 {s['candidates']} 入选 {s['seated']} 落选 {s['rejected']} 已建片 {s['built']}  {days[date]['session']['note']}")
        coverage = days[date].get("recording_coverage", {})
        for gap in coverage.get("gaps", []):
            if gap.get("status") not in ("WAIVED", "FILLED") and not gap.get("waived_reason"):
                lines.append(f"    {discover_coverage.gap_line(gap)}")
                if "replay_rescue" in days[date]:
                    lines.append(f"      官方回放：{replay_rescue_state.replay_text(days[date], gap)}")
        lines += [f"    {discover_coverage.fragment_line(source)}" for source in coverage.get("fragmented", [])]
        lines += [f"    {note}" for note in coverage.get("notes", [])]
        lines += [f"    {r['name']} {r['status']} {r['prepare' if r['status'].startswith('PREPARE') else 'select']['code']}"
                  for r in days[date]["segments"] if r["status"].endswith("_FAILED")]
        lines += [f"    {r['name']} {_CLUE_NAMES[kind]}没交代 " + "、".join(c["id"] for c in silent)
                  for kind in CLUE_KINDS for r in days[date]["segments"]
                  if (silent := [c for c in r.get(kind, []) if c["disposition"] == BURST_UNANSWERED])]
        lines += [f"    落选 {r.get('cid')} {r.get('reason')}" + (f"：{str(r['detail'])[:80]}" if r.get("detail") else "")
                  for r in days[date]["selection"]["rejected"]]         # why, without opening the ledger (goldfish 4)
        lines += short_queue.lines(days[date])
        policy = days[date]["selection"].get("policy") or {}
        lines += [f"    让出席位 {cid}：{why}（不会发布，席位回到当天排队的候选）" for cid, why in policy.get("released", {}).items()]
        if policy.get("must_cut") is not None:
            # a must-cut draw that takes no seat (the channel's collab) has no daily cap: its number is said (T5,)
            lines.append(f"    必切：不占席 {policy['must_cut']} 条，占席 {policy.get('must_cut_seated', 0)} 条；主人标记 {policy.get('owner_marked', 0)} 条")
        for kind in CLUE_KINDS:
            lines += _clue_lines(days[date], kind)
    return lines


_STAGES = {BURST_NOT_SELECTED: "模型不选", BURST_UNANSWERED: "没交代", BURST_IN_CANDIDATE: "提名了但候选不在池里",
           BURST_GATED: "没过门", BURST_PAST_GATE: "过门没入座", BURST_SEATED: "入座", BURST_MADE: "成片"}


def _clue_lines(day: dict[str, Any], kind: str) -> list[str]:
    """Report the clue funnel, extending the burst summary through production and the seating comparison."""
    rows = day["selection"].get(kind)
    if rows is None:
        return []
    reached = Counter(r["stage"] for r in rows)
    declined, unanswered = reached[BURST_NOT_SELECTED], reached[BURST_UNANSWERED]
    nominated = len(rows) - declined - unanswered
    if kind == "beats":
        found = day["selection"]
        return [f"    看点线索 找到 {found['beats_found']}、原候选已盖住 {found['beats_held']}、另问 {len(rows)}、进候选 {nominated}、"
                f"模型不选 {declined}、没交代 {unanswered}、超出上限没问 {found['beats_beyond_limit']}"]
    past = sum(reached[s] for s in (BURST_PAST_GATE, BURST_SEATED, BURST_MADE))
    lines = [f"    弹幕突发区 {len(rows)}：模型不选 {declined}、没交代 {unanswered}；"
             f"提名 {nominated} → 过门 {past} → "
             f"入座 {reached[BURST_SEATED] + reached[BURST_MADE]} → 成片 {reached[BURST_MADE]}"]
    lines += [f"      {r['segment']} {r['id']} {r['start_ms'] // 60000:02d}:{r['start_ms'] // 1000 % 60:02d} {r['count']} 条 "
              f"{_STAGES[r['stage']]}" + (f" {r['cid']}" if r["cid"] else "") + (f"：{str(r['why'])[:60]}" if r["why"] else "")
              for r in rows]
    swaps = day["selection"].get("burst_swaps") or {}
    lines.append("    突发区加分换座：" + ("、".join(swaps["in"]) + " 换下 " + "、".join(swaps["out"]) if swaps.get("in") or swaps.get("out")
                                     else "没有（不加也是这几席）"))
    extra = Counter(kind for r in day.get("segments", []) for kind, found in (r.get("shadow_bursts") or {}).items()
                    for b in found if not b["main"])
    if any(r.get("shadow_bursts") for r in day.get("segments", [])):
        lines.append(f"    影子（只记下）：数人多出 {extra['users']} 个，数笑多出 {extra['laughs']} 个")
    return lines
