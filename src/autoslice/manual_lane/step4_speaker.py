"""Step 4 speaker labels and screen subtitle review, re-exported by stage_impl."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from .. import provider_failure_class as pfc
from . import (
    adapters, arrival, channel, channel_facts, collab_guests, curse_rule, gates, lane_rules, normalize, presence,
    session_voices, speaker_inclip, speaker_v8, step4_other_voices as ov, step4_presence,
    step4_single_vod_wiring as sv_wiring, step_io, voice_kind, writing_canon,
)
from .input_guard import optional_json
from .lane_rules import rules
from .watch_speaker_display import adopt_video as _adopt_video, apply_watch_display, confirmed_solo
from .screen_subtitle_display import (
    _already_on_screen,
    _unshown,
    _voice_tie,
    plain_text_of as plain_text_of,
)
from .config import participant_description, participant_names
from .layout import layout
from .runner import Ctx, StepOutcome
from .srt_text import SrtCue, _as_int, _json_from_text, parse_srt
from .step3_adjudicate import PROPER_NOUNS, lone_char_line, record_lone
from .step_import import ImportRecord, imported
from .step_io import (
    REMOTE_TOOLS,
    _ask_cpa,
    _cpa_ok,
    _fail,
    _local,
    _log,
    _render,
    _run_remote,
    json_asker,
    linked_session,
)

if TYPE_CHECKING:
    from .state import CpaEvent
    from .subtitle_track import TrackCue

from .step4_single_vod_wiring import _chunks_feat_stale, _classifier_sha256 as _classifier_sha256, _sv_feature_paths as _sv_feature_paths, _sv_process_lines


def _chunks_env_key(ctx: Ctx, env: str) -> str:
    return sv_wiring._chunks_env_key(ctx, env, sha_fn=_classifier_sha256)


def _try_single_vod_infer(ctx: Ctx, decided: Sequence[speaker_v8.SpeakerDecision], final_cues: Sequence[SrtCue], cl: object) -> tuple[list[speaker_v8.SpeakerDecision] | None, list[CpaEvent]]:
    return sv_wiring._try_single_vod_infer(ctx, decided, final_cues, cl, run_remote=_run_remote, feat_paths_fn=_sv_feature_paths)

# ----- step 4: speaker (uniform host; colour only with a recorded enablement) --------------------


def _label_host_lines(final_srt: Path) -> str:
    """Apply the canonical host label to every cue in uniform-host mode."""
    return _label_speakers(final_srt, [step_io.HOST_LABEL] * len(re.split(r"\n[ \t]*\n", final_srt.read_text(encoding="utf-8").strip())))


def _reviewer_speaker_rows(ctx: Ctx) -> list[speaker_v8.MaintainerSpeakerLabel]:
    """维护者's imported labels for this clip, with their speaker (the export file the labels were imported from)."""
    维护者 = ctx.state.data.get("reviewer_labels") or {}
    export = 维护者.get("export_file")
    if not export or not Path(export).exists():
        return []
    labels = json.loads(Path(export).read_text(encoding="utf-8")).get("labels", {})
    cid = ctx.state.data["clip"]["cid"]
    return [cast(speaker_v8.MaintainerSpeakerLabel, dict(v))
            for k, v in labels.items() if str(k).startswith(cid + ":") and "speaker" in v]


# the frozen v8 workspace (code, classifier, CAM++ venv and model, scorer), handed to the shell tools by name; a linked
# clip's voiceprint runs take session_voices.v8_env instead (the frozen v8, or its session's classifier)
CHUNKS_ENV = "speaker/chunks-env.txt"        # the SPEAKER_V8_* settings the chunk run was made with
SPEAKER_V8_SCRIPT = REMOTE_TOOLS / "speaker_v8_run.sh"


if TYPE_CHECKING:
    SPEAKER_V8_ENV: str
    OTHER_VOICES_RULE: str


def _other_voices_rule() -> str:
    return (
        f"v8: host iff top={channel.HOST} and p>=two_person_host_min (host and everyone else = two people, lane_rules speaker); "
        "picture: frames inside each cue are read by CPA vision for the watched video's own subtitle, the system only "
        "computes how much of the cue's text it contains; one CPA review (effort.purposes.speaker-video) decides every "
        "cue from the voiceprint and the picture; it may overturn v8 only on a voiceprint tie, with a screen subtitle "
        "it quotes from this cue's frames (guest only), or with explicit content evidence (speaker_v8.content_evidence); "
        "there is no within-cue switch; the solo-watch burn uses guest colour only for attributed video speech "
        "with verified absent captions, host colour for verified speech or excerpts, and default for retained "
        "uncertainty. Already displayed dialogue is left out of the burn."
    )


_DYN_SLOTS: dict[str, pfc.DynamicAttrSlot] = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {
            "SPEAKER_V8_ENV": lambda: session_voices.env_line(layout().speaker_v8),
            "OTHER_VOICES_RULE": _other_voices_rule,
        }
    )
)


def current_speaker_v8_env() -> str:
    return str(_DYN_SLOTS["SPEAKER_V8_ENV"].get())


def current_other_voices_rule() -> str:
    return str(_DYN_SLOTS["OTHER_VOICES_RULE"].get())


def _label_speakers(final_srt: Path, labels: Sequence[str]) -> str:
    """speaker.srt: each final cue's first text line gets `[名字] `; timing and text are untouched (as _label_host_lines)."""
    blocks = re.split(r"\n[ \t]*\n", final_srt.read_text(encoding="utf-8").strip())
    if len(blocks) != len(labels):
        raise ValueError(f"speaker labels {len(labels)} do not match final cues {len(blocks)}")
    out_blocks = []
    for block, label in zip(blocks, labels, strict=True):
        lines = block.splitlines()
        timing = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing is not None and timing + 1 < len(lines):
            lines[timing + 1] = f"[{label}] {lines[timing + 1]}"
        out_blocks.append("\n".join(lines))
    return "\n\n".join(out_blocks) + "\n"


def _speaker_chunks(ctx: Ctx, bcut: Sequence[SrtCue]) -> tuple[dict[int, list[speaker_v8.ChunkPrediction]], str]:
    """Optional pre-subtitle v8 chunks for a linked clip (U129), reused while the chunk list is unchanged."""
    if not linked_session(ctx.session):
        return {}, "单人场次，不分说话人"
    return voice_chunks(ctx, bcut)


def voice_chunks(ctx: Ctx, bcut: Sequence[SrtCue], *, _env: str | None = None, _env_key: str | None = None,
                 ) -> tuple[dict[int, list[speaker_v8.ChunkPrediction]], str]:
    """The voiceprint's reading of ~1.2 s chunks of the given cues, whoever the clip belongs to: ({cue id: [{s, e,"""
    if not _v8_configured():
        return {}, speaker_v8.NO_WORKSPACE
    cid = ctx.state.data["clip"]["cid"]
    units = [u for c in bcut for u in speaker_v8.cue_chunks(int(c["id"]), round(c["start_s"] * 1000),
                                                             round(c["end_s"] * 1000), cid)]
    units_doc = {"units": [dict(u, seg=cid) for u in units]}
    try:
        env = session_voices.v8_env(ctx) if _env is None else _env
    except session_voices.SessionVoicesError as exc:
        return {}, f"本场分类器训练失败（不影响本步）：{exc}"
    env_key = _chunks_env_key(ctx, env) if _env_key is None else _env_key
    units_local, pred_local = _local(ctx, "speaker/chunks-units.json"), _local(ctx, "speaker/chunks-pred.json")
    feat_local = _local(ctx, "speaker/chunks-raw_features.npz")
    same = units_local.exists() and json.loads(units_local.read_text(encoding="utf-8")) == units_doc
    if not (same and pred_local.exists() and chunks_env(ctx) == env_key and not _chunks_feat_stale(feat_local, env_key)):
        pred_local.unlink(missing_ok=True)      # never paired with other chunks: a failed run below leaves no reading
        feat_local.unlink(missing_ok=True)
        err = sv_wiring.run_v8_chunks(ctx, cid, env, SPEAKER_V8_SCRIPT, json.dumps(units_doc, ensure_ascii=False),
                                      units_local, pred_local, feat_local, run_remote=_run_remote)
        if err:
            return {}, err
        _local(ctx, CHUNKS_ENV).write_text(env_key, encoding="utf-8")
    preds = sv_wiring.read_preds(pred_local, required=False)
    out: dict[int, list[speaker_v8.ChunkPrediction]] = {}
    for u in units:
        p = preds.get(u["id"])
        if p and p.get("ok"):
            out.setdefault(int(u["cue"]), []).append(
                {"s": u["s"], "e": u["e"], "host_prob": float(dict(p.get("probs") or {}).get(speaker_v8.HOST, 0.0))})
    return out, ""


def chunks_env(ctx: Ctx) -> str:
    """The SPEAKER_V8_* settings the clip's chunk run was made with; a run from before they were recorded was the"""
    path = _local(ctx, CHUNKS_ENV)
    return path.read_text(encoding="utf-8") if path.is_file() else current_speaker_v8_env()


def _mixed_by_cue(chunks: Mapping[int, Sequence[speaker_v8.ChunkPrediction]]) -> dict[int, speaker_v8.MixedSpeakers]:
    return {cid: m for cid, ch in chunks.items() if (m := speaker_v8.mixed_speakers(ch)) is not None}


def _v8_configured() -> bool:
    paths = layout().speaker_v8
    return bool(paths) and all(paths.values())


def _speaker_v8(ctx: Ctx) -> StepOutcome:
    """Separate a linked clip's host and guests using the available evidence (U110)."""
    got = _v8_predictions(ctx) if _v8_configured() else ([], {}, speaker_v8.NO_WORKSPACE)
    if isinstance(got, StepOutcome):
        return got
    units, preds, unit_kind = got
    return _speaker_from_preds(ctx, units, preds, unit_kind=unit_kind)


def _v8_predictions(ctx: Ctx) -> tuple[Sequence[speaker_v8.SpeakerChunk], Mapping[str, speaker_v8.RawPrediction], str] | StepOutcome:
    """Read v8 predictions, reusing step 3's chunk run when available."""
    if not _v8_configured():
        return [], {}, speaker_v8.NO_WORKSPACE
    cid = ctx.state.data["clip"]["cid"]
    bcut = parse_srt(lane_rules.primary_asr_srt_path(ctx.clip_dir).read_text(encoding="utf-8"))
    try:
        env = session_voices.v8_env(ctx)     # the frozen v8, or the session's classifier (switch rule)
    except session_voices.SessionVoicesError as exc:
        return _fail("SESSION_VOICES_FAILED", str(exc))
    env_key = _chunks_env_key(ctx, env)
    chunk_units, chunk_preds = _local(ctx, "speaker/chunks-units.json"), _local(ctx, "speaker/chunks-pred.json")
    chunks_feat = _local(ctx, "speaker/chunks-raw_features.npz")
    if chunk_units.exists() and chunk_preds.exists() and (chunks_env(ctx) != env_key or _chunks_feat_stale(chunks_feat, env_key)):
        _chunks, err = voice_chunks(ctx, bcut, _env=env, _env_key=env_key)    # made with another classifier: again with this one
        if err:
            return _fail("SPEAKER_V8_FAILED", err)
    if chunk_units.exists() and chunk_preds.exists():
        # Reuse the overlapping ~1.2 s chunks so a separated interjection gets its own speaker (U129).
        if not chunks_feat.is_file():
            sv_wiring.fetch_raw_features(ctx, f"{layout().speaker_v8_root}/{cid}-chunks/out/raw_features.npz", chunks_feat)
        units = cast("list[speaker_v8.SpeakerChunk]", json.loads(chunk_units.read_text(encoding="utf-8"))["units"])
        return units, sv_wiring.read_preds(chunk_preds), "约 1.2 秒分段（第 3 步已算）"
    units = [
        {"id": f"{cid}-{round(c['start_s'] * 1000)}", "seg": cid, "s": round(c["start_s"] * 1000),
         "e": round(c["end_s"] * 1000), "lw": round(c["end_s"] * 1000)} for c in bcut]
    pred_path = _local(ctx, "speaker/pred.json")
    err = sv_wiring.run_v8_cues(ctx, cid, env, SPEAKER_V8_SCRIPT, json.dumps({"units": units}, ensure_ascii=False), pred_path, run_remote=_run_remote)
    if err:
        return _fail("SPEAKER_V8_FAILED", err)
    return units, sv_wiring.read_preds(pred_path), "每句一个单元"


INCLIP_LABEL_FROM = "inclip"     # `label_from` of a row the in-clip layer changed (its old values: `inclip_previous`)


def _inclip_audio_sha(ctx: Ctx) -> str | None:
    """Hash the same MP3 extraction as the whole-clip witness, from the current cut on the media host."""
    cut = shlex.quote(f"{ctx.remote_dir}/cut/cut.mp4")
    witness_dir = shlex.quote(f"{ctx.remote_dir}/witness")
    pattern = shlex.quote(f"{ctx.remote_dir}/witness/inclip-check-XXXXXX")
    remote = getattr(getattr(ctx, "adapters", None), "remote", None)
    is_local = isinstance(remote, adapters.LocalRemote) and not remote.uses_sudo()
    local_hint: bool | None = (
        True if is_local else (False if isinstance(remote, adapters.SshRemote) else None)
    )
    py = shlex.quote(adapters.host_system_python(local=local_hint))
    py_hash = (
        f"{py} -c 'import hashlib,sys; from pathlib import Path; "
        "print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest(), sys.argv[1])' \"$audio\""
    )
    if is_local:
        hash_cmd = py_hash
    else:
        hash_cmd = (
            "if command -v sha256sum >/dev/null 2>&1; then sha256sum \"$audio\"; "
            "elif command -v shasum >/dev/null 2>&1; then shasum -a 256 \"$audio\"; "
            f"else {py_hash}; fi"
        )
    body = (f"mkdir -p {witness_dir} || exit 1\n"
            f"audio_tmp=$(mktemp {pattern}) || exit 1\n"
            "audio=\"${audio_tmp}.mp3\"\n"
            "trap 'rm -f \"$audio_tmp\" \"$audio\"' EXIT\n"
            f"ffmpeg -hide_banner -loglevel error -y -i {cut} -vn -ac 1 -ar 16000 -b:a 64k \"$audio\" || exit $?\n"
            f"{hash_cmd}\n")
    try:
        res = _run_remote(ctx, "s4-inclip-audio-check", body, timeout=180)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return None
    match = re.match(r"^([0-9a-f]{64})\s", res.stdout.strip()) if res.rc == 0 else None
    return match.group(1) if match else None


def _inclip_witness(ctx: Ctx) -> tuple[speaker_inclip.AnonymousTrack | None, str | None]:
    """Read only the whole-clip MOSS witness and bind it to this cut's audio and clock."""
    doc = optional_json(ctx.clip_dir / "witness/moss.json", "整片 MOSS 分人证据 witness/moss.json")
    if not isinstance(doc, dict) or doc.get("status") != "OK":
        return None, None
    expected = doc.get("input_sha256")
    if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        return None, "MOSS witness has no valid input audio hash"
    actual = _inclip_audio_sha(ctx)
    if actual is None:
        return None, "current cut audio could not be checked"
    if actual != expected:
        return None, "MOSS witness audio does not match current cut"
    try:
        raw_segments = doc["segments"]
        if not isinstance(raw_segments, list) or any(not isinstance(s, dict) for s in raw_segments):
            return None, "invalid MOSS witness intervals"
        spans: list[tuple[int, int, str]] = []
        for s in raw_segments:
            if s.get("speaker") is None or str(s["speaker"]) == "":
                continue
            start_ms = int(s["start_ms"]) if "start_ms" in s else round(float(s["start_s"]) * 1000)
            end_ms = int(s["end_ms"]) if "end_ms" in s else round(float(s["end_s"]) * 1000)
            spans.append((start_ms, end_ms, str(s["speaker"])))
        clip = ctx.state.data["clip"]
        if "start_ms" in clip and "end_ms" in clip:
            duration = int(clip["end_ms"]) - int(clip["start_ms"])
        else:
            duration = max((e for _, e, _ in spans), default=0)
    except (KeyError, TypeError, ValueError):
        return None, "invalid MOSS witness intervals or clip clock"
    return {"duration_ms": duration, "spans": spans}, None


def _inclip_after_fused(ctx: Ctx, final_cues: Sequence[SrtCue], cues: Sequence[speaker_v8.MillisecondSpan],
                        fused: list[speaker_v8.SpeakerDecision], host_min: float,
                        config: lane_rules.SpeakerInclipRules,
                        ) -> tuple[list[speaker_v8.SpeakerDecision], dict[str, object], str]:
    """Apply same-clip binary labels after the old decisions, keeping their higher-priority evidence."""
    from . import guest_identity

    anonymous, clock_issue = _inclip_witness(ctx)
    if anonymous is None:
        prediction = speaker_inclip.predict([], [], None, config=config, protected={}, clock_issue=clock_issue)
        record: dict[str, object] = {"enabled": True, "fallback": prediction["fallback"],
                                     "clock_issue": prediction["clock_issue"], "anchor_count": 0, "anchors": [],
                                     "votes": {}, "names": {}, "clusters": {}, "insufficient_anchors": [], "changes": [],
                                     "word_timing_note": ""}
        return fused, record, f"片内 MOSS：回退 {prediction['fallback']}（{clock_issue or '无可用轨道'}）"
    lines: list[arrival.TextSpan] = [{**cue, "text": plain_text_of(final["text"])}
                                     for cue, final in zip(cues, final_cues, strict=True)]
    words: list[list[tuple[int, int] | None]] = [[] for _ in lines]
    word_note = ""
    if anonymous is not None and clock_issue is None:
        try:
            letters, why = arrival.clip_letters(ctx)
            words = arrival.letter_times(lines, letters)
            word_note = "；".join(why)
        except Exception as exc:  # noqa: BLE001 - word timing is optional here: without it lines go by duration majority
            words = [[] for _ in lines]
            word_note = f"逐字时间不可用，按时长多数：{type(exc).__name__}: {str(exc)[:120]}"

    owner_rows = guest_identity.state_owner_rows(ctx.state)
    owner = guest_identity.names_by_overlap(final_cues, owner_rows)
    protected: dict[int, str] = {}
    rows: list[speaker_inclip.EvidenceRow] = []
    baseline: list[speaker_inclip.BaselineSpan] = []
    for i, (cue, final, decision, timing, named) in enumerate(zip(cues, final_cues, fused, words, owner, strict=True), 1):
        if decision.get("source") == "维护者" or decision.get("reviewer_truth_key") or named is not None:
            protected[i] = "owner"
        elif decision.get("split"):
            protected[i] = "existing_split"
        elif decision.get("video_subtitled"):
            protected[i] = "screen_subtitles"
        elif decision.get("s3_wide_verdict") == "ADOPT_SPEAKER":
            protected[i] = "s3_wide_audio"
        rows.append({"i": i, "a": cue["start_ms"], "b": cue["end_ms"], "text": plain_text_of(final["text"]),
                     "p": decision.get("host_prob"), "threshold": host_min, "words": timing})
        if decision.get("split"):
            baseline.extend((part["start_ms"], part["end_ms"], part["speaker"] == speaker_v8.HOST)
                            for part in decision["split"])
        else:
            baseline.append((decision["start_ms"], decision["end_ms"], decision["speaker"] == speaker_v8.HOST))
    prediction = speaker_inclip.predict(rows, [baseline], anonymous, config=config,
                                        protected=protected, clock_issue=clock_issue)
    changes: list[dict[str, object]] = []
    for result in prediction["rows"]:
        side = result["override"]
        if side is None:
            continue
        row = fused[result["i"] - 1]
        label = speaker_v8.HOST if side else speaker_v8.GUEST_LABEL
        if row["speaker"] == label:
            continue
        # The line's own span (what the track is built on, after the arrival moved some boundaries), not the cue's.
        change: dict[str, object] = {"line": result["i"], "start_ms": row["start_ms"], "end_ms": row["end_ms"],
                                     "old": row["speaker"], "new": label,
                                     "basis": {"method": result["method"], "cross": result["cross"],
                                               "cluster_ms": result["cluster_ms"]}}
        row["inclip_previous"] = {"speaker": row["speaker"], "label_from": row.get("label_from"),
                                  "speaker_confidence": row.get("speaker_confidence")}
        row["speaker"], row["label_from"] = label, INCLIP_LABEL_FROM
        # The interjection reading of this line (whose sentence it was said into, by whom) was made for the old label;
        # a dropped phrase would leave the new label's line without words.  The records go and the words stay, as in
        # _adopt_interjections, which never drops from inside a line whose label is no longer the main speaker's.
        if row.pop("interjections", None):
            change["interjections_dropped"] = True
        changes.append(change)
    record = {"enabled": True, "fallback": prediction["fallback"],
              "clock_issue": prediction["clock_issue"], "anchor_count": len(prediction["anchors"]),
              "anchors": prediction["anchors"], "votes": prediction["votes"],
              "names": prediction["names"],
              "clusters": {key: {"name": ("host" if prediction["names"].get(key) is True else
                                            "other" if prediction["names"].get(key) is False else "unknown"), **votes}
                           for key, votes in prediction["votes"].items()},
              "insufficient_anchors": prediction["insufficient_anchors"],
              "changes": changes, "word_timing_note": word_note}
    summary = (f"片内 MOSS：回退 {prediction['fallback']}（{prediction['clock_issue'] or '证据不足或无轨道'}）"
               if prediction["fallback"] else
               f"片内 MOSS：锚点 {len(prediction['anchors'])} 个，定名 {len(prediction['names'])} 簇，改动 {len(changes)} 句")
    return fused, record, summary


def _speaker_from_preds(ctx: Ctx, units: Sequence[speaker_v8.SpeakerChunk],
                        preds: Mapping[str, speaker_v8.RawPrediction], *,
                        unit_kind: str, video: ov.VideoEvidence | None = None,
                        heard: Mapping[str, object] | None = None) -> StepOutcome:
    """Label the clip using acoustic predictions and any available screen evidence."""
    screen_only = unit_kind == "no_v8_screen_subtitles"
    no_v8 = screen_only or unit_kind == speaker_v8.NO_WORKSPACE
    final_path = ctx.clip_dir / "subs/final.srt"
    final_cues = parse_srt(final_path.read_text(encoding="utf-8"))
    cues: list[speaker_v8.MillisecondSpan] = [
        {"start_ms": round(c["start_s"] * 1000), "end_ms": round(c["end_s"] * 1000)} for c in final_cues]
    spans: list[speaker_v8.SpeakerUnit] = [{"id": u["id"], "start_ms": u["s"], "end_ms": u["e"]} for u in units]
    cfg = rules("speaker")
    n_people = speaker_v8.people(ctx.session) if video is None and heard is None else OTHER_VOICES_PEOPLE
    classes = {c for r in preds.values() for c in (r.get("probs") or {})}
    known = video is None and heard is None and speaker_v8.known_participants(ctx.session, classes)
    host_min = speaker_v8.host_threshold(n_people, cfg, known=known)
    decided = [cast(speaker_v8.SpeakerDecision,
                    dict(d, v8_mid=speaker_v8.mid_band(d, n_people, cfg, host_min=host_min),
                         **({"voiceprint_missing": True} if no_v8 else {})))
               for d in speaker_v8.cue_speakers(cues, spans, preds, host_min=host_min)]
    clip_start = int(ctx.state.data["clip"]["start_ms"])
    decided = speaker_v8.apply_reviewer_labels(
        decided, [(clip_start + c["start_ms"], clip_start + c["end_ms"]) for c in cues], _reviewer_speaker_rows(ctx))
    if video is None:
        fused, cluster_cpa, cluster_process = _speaker_clusters(ctx, final_cues, cues, decided)
    else:
        fused, cluster_cpa, cluster_process = _speaker_video_review(ctx, final_cues, decided, video)
    if fused is None:   # CPA did not answer the review of the undecided cues: a tool failure stops the step
        return _fail("CPA_CALL_FAILED", "speaker-review: " + str(cluster_cpa[-1].get("stderr_tail", ""))[:200],
                     cpa=[_log(c) for c in cluster_cpa], process=cluster_process)
    inclip: dict[str, object] | None = None
    inclip_config = lane_rules.speaker_inclip_rules()
    if inclip_config is not None and video is not None:  # watched video/media lines follow screen/content, not MOSS
        inclip = {"enabled": True, "fallback": "not_applicable_video"}
        cluster_process.append("片内 MOSS：不适用（看视频的片，由画面字幕与内容证据定）")
    elif inclip_config is not None:
        try:
            # Work on copies so even a failed optional layer cannot leave a partially changed old decision.
            candidate = [cast(speaker_v8.SpeakerDecision, dict(row)) for row in fused]
            fused, inclip, inclip_line = _inclip_after_fused(ctx, final_cues, cues, candidate, host_min, inclip_config)
        except Exception as exc:  # noqa: BLE001 - this optional layer must never stop the existing step
            inclip = {"enabled": True, "fallback": "layer_error", "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                      "anchor_count": 0, "anchors": [], "votes": {}, "names": {}, "clusters": {}, "changes": []}
            inclip_line = f"片内 MOSS：回退 layer_error（{type(exc).__name__}: {str(exc)[:120]}）"
        cluster_process.append(inclip_line)
    screen_video = video is not None and (not hasattr(video, "screen") or ov.video_playing(video.screen.frames))
    fused, presence_line = step4_presence.settle_rows(ctx, final_cues, fused, video=screen_video)
    cluster_process.append(presence_line)
    decided = fused
    labels = [d["speaker"] for d in decided]
    speaker = _local(ctx, "speaker/speaker.srt")
    speaker.write_text(_label_speakers(final_path, labels), encoding="utf-8")
    # Rebuild the track when arrival moves a boundary, the review splits a cue or drops an interjection,
    # or speaker labels now let step 3's lone-character rule join a line.
    from . import subtitle_track as st

    track = st.read_track(ctx.clip_dir)
    cuts = {i: d["split"] for i, d in enumerate(decided) if d.get("split")}
    moved = {i for i, (d, c) in enumerate(zip(decided, cues, strict=True)) if (d["start_ms"], d["end_ms"]) != (c["start_ms"], c["end_ms"])}
    drops = {i: [r for r in d.get("interjections") or [] if r["action"] == "dropped"] for i, d in enumerate(decided)}
    drops = {i: rows for i, rows in drops.items() if rows}
    if drops and len(track) != len(decided):
        raise ValueError(f"speaker rows {len(decided)} do not match the subtitle track {len(track)}")
    left_out: list[dict[str, object]] = []
    if (cuts or moved or drops) and len(track) == len(decided):   # a cue split between two speakers: by CPA at the engine's switch (U150), by the arrival at their words
        cut_track: list[TrackCue] = []
        for i, cue in enumerate(track):
            if i in drops:
                kept = _without(plain_text_of(final_cues[i]["text"]), drops[i])
                left_out += [{"start_s": cues[i]["start_ms"] / 1000, "end_s": cues[i]["end_ms"] / 1000, "text": str(r["phrase"]),
                              "reason": f"{r['by'] or '另一人'}插在{r['main']}的话里的{r['kind']}"} for r in drops[i] if r["whole"]]
                if kept:
                    line: TrackCue = {**cue, "text": kept}
                    if i in moved:
                        line["start_s"], line["end_s"] = decided[i]["start_ms"] / 1000, decided[i]["end_ms"] / 1000
                    cut_track.append(line)
            elif i in cuts:
                cut_track.extend({"start_s": p["start_ms"] / 1000, "end_s": p["end_ms"] / 1000, "text": p["text"],
                                  "speaker": p["speaker"]} for p in cuts[i])
            elif i in moved:
                cut_track.append({**cue, "start_s": decided[i]["start_ms"] / 1000, "end_s": decided[i]["end_ms"] / 1000})
            else:
                cut_track.append(cue)
        track = normalize.shape_cues(cut_track)
    joined, lone = writing_canon.labelled_shape(ctx.clip_dir, track)    # a name in pieces is written once (name_unsplit), then the release shape
    if joined != track or lone or cuts or moved or drops:
        st.write_track(ctx.clip_dir, joined, speakers=True)
    record_lone(ctx.clip_dir, lone, fresh=False)
    _record_interjections(ctx, decided, cues, left_out)
    host_n = sum(1 for d in decided if d["speaker"] == speaker_v8.HOST)
    no_unit = sum(1 for d in decided if d["units"] == 0)
    decision = _local(ctx, "speaker/decision.json")
    # mode: MOSS/MAI clusters gave the labels (8c1), or v8 alone with its mid band read by CPA, or v8 alone
    mid_review = any(d.get("review_route") == speaker_v8.MID_REVIEW for d in decided)
    mode = ("linked_v8_mid_review" if mid_review else
            "linked_v8_clusters" if any(d.get("clusters") for d in decided) else "linked_v8")
    mode = OTHER_VOICES_MODE if video is not None else GUESTS_HEARD_MODE if heard is not None else mode
    ov_kind = voice_kind.decide_step4_kind(ctx, mode, final_cues, decided)
    decision.write_text(json.dumps({"mode": mode, **({voice_kind.FIELD: ov_kind} if ov_kind else {}), **({"heard": dict(heard)} if heard is not None else {}),
                                    "rule": "Screen subtitles and content review, with host as the default without v8."
                                            if screen_only else "Available speaker evidence and CPA review of unresolved cues."
                                            if no_v8 else current_other_voices_rule() if video is not None else f"v8: host iff top={channel.HOST} and p>={host_min} ({n_people} people, lane_rules speaker); uncertain or no unit = guest; mid band -> CPA review; "
                                            "8c1: MOSS clusters named by the host voiceprint give the label (v8 without them, or when v8 outside its mid band and MAI both oppose it); flagged cues read by CPA, which changes a label only on an acoustic tie or with explicit content evidence (speaker_v8.adopt_review); a cut only at the label engine switch, parts labelled by it",
                                    "cues": decided, "lone_chars": lone,
                                    **({"inclip": inclip} if inclip is not None else {}),
                                    "video_subtitled": any(d.get("video_subtitled") for d in decided)},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    kind = "other_voices" if video is not None else GUESTS_HEARD_MODE if heard is not None else "linked_v8"
    lead = ("画面自带字幕，按画面字幕和内容复核" if screen_only else "按可用证据和语境区分主播与嘉宾" if no_v8 else
            "有他人声音（看视频）v8 二分" if video is not None else
            f"场次没登记嘉宾，但声纹听到别人（{(heard or {}).get('basis')}）：按主播与其他人 v8 二分" if heard is not None else
            "联动 v8 二分")
    return StepOutcome(True, products={"speaker_srt": str(speaker), "decision": str(decision)},
                       note=f"{kind} host={host_n} guest={len(decided) - host_n} no_unit={no_unit}", cpa=cluster_cpa,
                       process=[f"{lead}：{channel.HOST} {host_n} 句，嘉宾 {len(decided) - host_n} 句" + (
                                   "（未配置 v8 声纹）" if no_v8 else f"（其中无可用证人 {no_unit} 句，按嘉宾色）；{session_voices.note(ctx)}，"
                                   f"{channel.HOST}阈值 {host_min}（{n_people} 人，lane_rules speaker，e05 §10）")
                                + f"；声纹单元：{unit_kind}", *cluster_process, lone_char_line(lone)])


def _without(text: str, rows: Sequence[Mapping[str, object]]) -> str:
    """The line's text without the phrases the review let go (their `span`s, text positions of the plain text)."""
    out = text
    for r in sorted(rows, key=lambda r: -cast("list[int]", r["span"])[0]):
        s0, s1 = cast("list[int]", r["span"])
        out = out[:s0] + out[s1:]
    return out.strip(" ，,、")


INTERJECTIONS = "speaker/interjections.json"


def _record_interjections(ctx: Ctx, decided: Sequence[speaker_v8.SpeakerDecision], cues: Sequence[speaker_v8.MillisecondSpan],
                          left_out: list[dict[str, object]]) -> None:
    """speaker/interjections.json: every candidate the review read, with the line, the phrase, whose sentence it was said"""
    from . import package_guards

    rows = [{"line": i + 1, "start_s": cues[i]["start_ms"] / 1000, "end_s": cues[i]["end_ms"] / 1000, **r}
            for i, d in enumerate(decided) for r in d.get("interjections") or []]
    path = _local(ctx, INTERJECTIONS)
    if rows:
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    if left_out:
        package_guards.record_left_out(ctx.clip_dir, left_out, '第 4 步：主要说话人以外的插话不出字幕（频道主）')


PERSONA = channel.asset("persona.md")


def speaker_context_lines(ctx: Ctx) -> tuple[str, str]:
    """(names, fans) for the speaker review: the on-stage people with their aliases from 维护者's proper-noun table"""
    on_stage = set(participant_names(ctx.session))
    nouns = json.loads(PROPER_NOUNS.read_text(encoding="utf-8"))
    names = "、".join(f"{n['name']}（{n.get('role', '')}；也叫 {'、'.join(n.get('aliases') or [])}）"
                      for n in nouns if n["name"] in on_stage) or "、".join(sorted(on_stage))
    fans = channel_facts.fans(PERSONA.read_text(encoding="utf-8"))
    if len(participant_names(ctx.session, visual=True)) > len(participant_names(ctx.session)):
        names += "；" + participant_description(ctx.session)
    return names, fans


SPEAKER_CLUSTER_SCRIPT = REMOTE_TOOLS / "speaker_cluster_cos.sh"


def _moss_voiceprint_names(ctx: Ctx, segs: Sequence[speaker_v8.EngineSegment]) -> dict[str, speaker_v8.ClusterName] | None:
    """Name MOSS clusters with the host's CAM++ enrollment on OCI3 (8c1), reusing matching segments.

    With more than two people a cluster can hold both host and guest (e.g. 583860, 897000 and 625460),
    so keep the per-cue route. One cluster or a failed embedding also yields no MOSS names.
    """
    rd, cid = ctx.remote_dir, ctx.state.data["clip"]["cid"]
    units = [{"id": f"m{i}", "seg": cid, "s": int(sg["start_ms"]), "e": int(sg["end_ms"]), "lw": int(sg["end_ms"])}
             for i, sg in enumerate(segs)]
    index = [{"id": f"m{i}", "cluster": str(sg["speaker"])} for i, sg in enumerate(segs)]
    if len({r["cluster"] for r in index}) < 2 or speaker_v8.people(ctx.session) > 2:
        return None     # one cluster, or more than two people: v8 labels (moss_short_of_people)
    units_local, index_local = _local(ctx, "speaker/moss-units.json"), _local(ctx, "speaker/moss-index.json")
    cent_local = _local(ctx, "speaker/moss-centroids.json")
    doc = {"units": units}
    if not (cent_local.exists() and units_local.exists()
            and json.loads(units_local.read_text(encoding="utf-8")) == doc):
        units_local.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        index_local.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        for local, name in ((units_local, "moss-units.json"), (index_local, "moss-index.json"),
                            (SPEAKER_CLUSTER_SCRIPT, "speaker_cluster_cos.sh")):
            ctx.adapters.remote.put(local, f"{rd}/speaker/{name}")
        workdir = f"{layout().speaker_v8_root}/{cid}-moss"
        res = _run_remote(ctx, "s4-moss-voiceprint",
                          f"{current_speaker_v8_env()}bash {rd}/speaker/speaker_cluster_cos.sh {cid} {rd}/cut/cut.mp4 "
                          f"{workdir} {rd}/speaker/moss-units.json {rd}/speaker/moss-index.json\n", timeout=3600)
        if "CLUSTER_COS_DONE" not in res.stdout:
            return None
        ctx.adapters.remote.get(f"{workdir}/out/centroids.json", cent_local)
    return speaker_v8.name_by_voiceprint(cast("dict[str, speaker_v8.Centroid]", json.loads(cent_local.read_text(encoding="utf-8"))),
                                         0.0 if linked_session(ctx.session) else presence.THRESHOLDS.cluster_cos_gap)


@dataclass
class _Clusters:
    """The witnesses' whole-clip clusters: per engine, the cluster of each cue, the cluster names and the segments."""
    engines: dict[str, list[speaker_v8.ClusterCue | None]] = field(default_factory=dict)
    named: dict[str, dict[str, speaker_v8.ClusterName]] = field(default_factory=dict)
    segments: dict[str, list[speaker_v8.EngineSegment]] = field(default_factory=dict)
    short_of_people: tuple[int, int] | None = None     # (MOSS clusters, people of the session) when more than two people
    many_people: int = 0                                # the session's people when more than two: no engine clusters
    mai_one_cluster: bool = False                      # MAI heard one cluster: it cannot tell anyone apart
    arrival_line: str = ""                             # what the arrival evidence found (arrival.for_clip), for PROCESS
    interjections: list[arrival.Interjection] = field(default_factory=list)    # arrival.interjections, for the review
    labels: dict[str, str] = field(default_factory=dict)                        # {an arrival person: host or guest label}


class WitnessDocument(TypedDict, total=False):
    status: str
    segments: list[speaker_v8.EngineSegment]


def _witness_clusters(ctx: Ctx, final_cues: Sequence[SrtCue], cues: Sequence[speaker_v8.MillisecondSpan],
                      decided: Sequence[speaker_v8.SpeakerDecision]) -> _Clusters:
    """Collect arrival, MOSS and MAI. With v8, MOSS names use enrollment and MAI names use overlap."""
    cl = _Clusters()
    evidence, cl.arrival_line = arrival.for_clip(ctx, decided)
    if evidence is not None:    # the arrival groups given to the host or to a guests' sound path: the label engine, whatever the people count
        cl.named[arrival.ENGINE] = evidence["named"]
        cl.segments[arrival.ENGINE] = evidence["segments"]
        lines: list[arrival.TextSpan] = [{**c, "text": plain_text_of(f["text"])} for c, f in zip(cues, final_cues, strict=True)]
        cl.engines[arrival.ENGINE] = arrival.cue_clusters(lines, evidence["segments"], evidence["named"], evidence["persons"],
                                                          evidence.get("letters") or {})
        cl.interjections = arrival.interjections(lines, evidence["segments"], evidence["persons"], evidence.get("letters") or {})
        cl.labels = {p: evidence["named"][g]["speaker"] for g, p in evidence["persons"].items()}
    configured = _v8_configured()
    if configured and speaker_v8.people(ctx.session) > 2:     # the count the thresholds use: an unnamed guest (连线) is a person too
        cl.many_people = speaker_v8.people(ctx.session)
    for name in ("moss", "mai"):
        doc = cast(WitnessDocument, optional_json(_local(ctx, f"witness/{name}.json"), f"分人证据 witness/{name}.json") or {})
        segs = [s for s in doc.get("segments") or [] if s.get("speaker")] if doc.get("status") == "OK" else []
        if not segs:
            continue
        cl.segments[name] = segs
        if not configured:
            continue  # keep anonymous groups for the prompt without casting speaker votes
        cl.named[name] = (_moss_voiceprint_names(ctx, segs) if name == "moss" else None) or \
            speaker_v8.name_clusters(segs, decided)
        cl.engines[name] = speaker_v8.cue_clusters(cues, segs, cl.named[name])
    if "moss" in cl.named and not any("cos" in v for v in cl.named["moss"].values()):
        cl.engines.pop("moss")   # MOSS without a voiceprint naming (one cluster, embedding failed): v8 labels, MAI flags
        found, people = len({str(sg["speaker"]) for sg in cl.segments["moss"]}), speaker_v8.people(ctx.session)
        if found >= 2 and people > 2:
            cl.short_of_people = (found, people)
    one = "mai" in cl.engines and len({str(sg["speaker"]) for sg in cl.segments["mai"]}) < 2
    if "mai" in cl.engines and (cl.many_people or (one and "moss" not in cl.engines)):
        cl.engines.pop("mai")
        cl.mai_one_cluster = not cl.many_people
    elif one:   # beside MOSS: the single cluster stays the third route only on the lines MOSS labels
        cl.engines["mai"] = [m if lead is not None else None for m, lead in zip(cl.engines["mai"], cl.engines["moss"], strict=True)]
        cl.mai_one_cluster = True
    return cl


def _no_cluster_line(cl: _Clusters) -> str:
    """Why no engine's clusters take part (_witness_clusters), for PROCESS; empty when nothing was set aside."""
    if cl.many_people:
        moss = f"MOSS 分出 {cl.short_of_people[0]} 组；" if cl.short_of_people else ""
        return (f"本场 {cl.many_people} 人（{moss}按组定名只在两人联动上验证过，三人以上一组可能混两个人），"
                "标签用 v8（主播声纹逐句判）；MOSS、MAI 的分簇都不参与：MAI 按 v8 重叠给每组定名，"
                f"{channel.HOST}在混着人的组里都占少数，每组都成了嘉宾，v8 判为{channel.HOST}的句会被它打成平局")
    if cl.mai_one_cluster:
        return "MAI 只分出一组（分不出人），标签按 v8 的句它不参与"
    return ""


def _cluster_line(cl: _Clusters, fused: Sequence[speaker_v8.SpeakerDecision], low: Sequence[int]) -> str:
    return ("说话人分簇：" + "；".join(
        f"{e.upper()} " + "，".join(f"{c}→{v['speaker']}" + (f"（与主播登记声纹余弦 {v['cos']}）" if "cos" in v else "")
                                    for c, v in cl.named[e].items()) for e in cl.engines)
            + (f"；标签用 MOSS 簇（8c1：余弦最高的一簇是{channel.HOST}，其余是嘉宾）" if "moss" in cl.engines else
               "；MOSS 无可用簇，标签用 v8")
            + ("" if "mai" not in cl.engines else
               "，MAI 只分出一组，只在 MOSS 给标签的句上作辅助信号" if cl.mai_one_cluster else
               "，MAI 簇独立切分、名按与 v8 的重叠起")
            + f"；与 v8、MAI 都一致 {len(fused) - len(low)} 句（其中 {sum('outvoted' in r for r in fused)} 句 MOSS 簇被 v8 与 MAI 同时反对、按两路定），不一致或句内两人、待 CPA 复核 {len(low)} 句")


def _by_words(fused: list[speaker_v8.SpeakerDecision], rows: Sequence[speaker_v8.ClusterCue | None],
              decided: Sequence[speaker_v8.SpeakerDecision]) -> None:
    """What the arrival reads from the words (arrival.cue_clusters) beyond a label: a line whose words are two people's,"""
    维护者 = [d.get("source") == "维护者" for d in decided]
    for i, row in enumerate(rows):
        if row is None or 维护者[i]:
            continue
        if row.get("parts"):
            fused[i]["split"] = row["parts"]
        times = row.get("times")
        if times and times[1] != fused[i]["end_ms"] and i + 1 < len(fused) and not 维护者[i + 1]:
            fused[i]["end_ms"] = fused[i + 1]["start_ms"] = times[1]


def _arrival_line(fused: Sequence[speaker_v8.SpeakerDecision], low: Sequence[int]) -> str:
    by = [r for r in fused if r.get("label_from") == arrival.ENGINE]
    against = sum(1 for i in low if fused[i].get("label_from") == arrival.ENGINE and len(speaker_v8.acoustic_votes(fused[i])) > 1)
    cut = sum(1 for r in by if r.get("split"))
    return (f"说话人按到达时间：{len(by)} 句由它定（{channel.HOST} {sum(1 for r in by if r['speaker'] == speaker_v8.HOST)} 句；"
            f"字分成先后两人的按字拆成两句 {cut} 句），它没听到或没定下是谁的 {len(fused) - len(by)} 句按 v8；"
            f"待 CPA 复核 {len(low)} 句：字和时间都定不下的（写明这句里先后是谁、各几秒，字落在谁那里）、它没定的，和它判嘉宾"
            f"而主播声纹判{channel.HOST}的 {against} 句（{channel.HOST}的短句会被嘉宾那边同时的声音盖过，这种句两路打平按语境）；"
            "其余声纹和分簇不与它争")


ENGINE_NAMES = {arrival.ENGINE: "到达时间"}


def _switch_note(row: speaker_v8.SpeakerDecision, cue: speaker_v8.MillisecondSpan, cl: _Clusters) -> str:
    """The label engine's change points inside the cue: where a cut may fall and who is on each side."""
    name, notes = row.get("switch_engine"), []
    c0, c1 = int(cue["start_ms"]), int(cue["end_ms"])
    for t in row.get("switches_ms") or []:
        sides = speaker_v8.switch_sides(cue, t, cl.segments[cast(str, name)], cl.named[cast(str, name)])
        if sides and sides[0] != sides[1]:
            notes.append(f"第 {(t - c0) / 1000:.1f} 秒处由{sides[0]}换成{sides[1]}")
    return (f"。给出标签的 {ENGINE_NAMES.get(str(name), str(name).upper())} 在本句（共 {(c1 - c0) / 1000:.1f} 秒）里换人：" + "、".join(notes)
            + "；语境也表明前后是两个人时可以在这里切分") if notes else ""


def _review_prompt(ctx: Ctx, fused: list[speaker_v8.SpeakerDecision], low: Sequence[int], final_cues: Sequence[SrtCue],
                   cues: Sequence[speaker_v8.MillisecondSpan], cl: _Clusters,
                   asked: Sequence[arrival.Interjection] = ()) -> str:
    """Show pending cues in context and mark switches from the label engine for possible splits."""
    for i in low:
        name = fused[i]["label_from"]
        if name in cl.segments:
            switches = speaker_v8.switch_times(cues[i], cl.segments[name], cl.named[name])
            if switches:
                fused[i]["switches_ms"], fused[i]["switch_engine"] = switches, name
    anonymous = speaker_v8.anonymous_cues(cues, {k: v for k, v in cl.segments.items() if k not in cl.named})
    lines = "\n".join(f"{i + 1} " + (" ".join(f"[{p['speaker']}] {p['text']}" for p in r["split"]) if r.get("split") else
                                     f"[{'?' if speaker_v8.mid_tie(r) or speaker_v8.unresolved_without_voiceprint(r) else r['speaker']}] "
                                     f"{final_cues[i]['text']}") + anonymous[i] for i, r in enumerate(fused))
    pending = "\n".join(f"{i + 1}「{final_cues[i]['text']}」：{fused[i]['speaker_why']}。{speaker_v8.vote_note(fused[i])}"
                        + _switch_note(fused[i], cues[i], cl) for i in low)
    names, fans = speaker_context_lines(ctx)
    who, evidence = _review_setting(ctx, fused)
    return _render("speaker_review.md", host=speaker_v8.HOST, guest=speaker_v8.GUEST_LABEL, lines=lines,
                   pending=pending or "（没有）", names=names, fans=fans, who=who, evidence=evidence,
                   interjections="\n".join(_interjection_row(k, c, final_cues) for k, c in enumerate(asked, 1)) or "（没有）")


# ----- what someone says into another person's sentence (owner) ------------------------------------------
INTERJECTION_DROP = ("附和", "感叹", "无实义", "半句")       # the kinds the owner lets go unsubtitled
INTERJECTION_OWN_LINE = "另一人的话"                        # the other person's own line: cut off when it is at an edge
INTERJECTION_KEEP = ("主说话人的话", "异口同声", "拿不准")


def _interjection_row(k: int, c: arrival.Interjection, final_cues: Sequence[SrtCue]) -> str:
    """One candidate as the review reads it: where it is, who says the sentence around it, who is heard in it, and"""
    i = c["line"]
    by = f"同时听到{c['by']}"
    where = "整句" if c["whole"] else f"第 {i + 1} 句「{plain_text_of(final_cues[i]['text'])}」里的「{c['text']}」"
    when = (f"{c['main']}说这几个字的时候也在说话（同时说）" if c["together"] else
            f"这几个字是{c['main']}停下以后说的，不是同时说（一个说完另一个接）：不会去掉，只看它是不是另一个人自己的一句话")
    return (f"插{k}：{where}（第 {i + 1} 句，{c['at'][0] / 1000:.1f}–{c['at'][1] / 1000:.1f} 秒）。前后是{c['main']}的话，"
            f"这几个字不落在{c['main']}说话的时间里，{by}；{when}。这段时间里：{c['heard']}"
            + ("。如果是另一个人自己的一句话，会在这里拆成两句" if c["cut"] is not None else ""))


def _question(c: arrival.Interjection, final_cues: Sequence[SrtCue]) -> bool:
    """The candidate is a question (its words end on a question mark in its line): kept, never left out -- the main"""
    taken = plain_text_of(final_cues[c["line"]]["text"])[slice(*c["span"])]
    return any(m in taken for m in "？?")


def _interjection_answers(record: CpaEvent) -> dict[int, Mapping[str, object]]:
    """The review's rows on the candidates, by candidate number (「插」: 2, or 「插2」 as the prompt labels it — every one
    of the three replayed answers on 897000 「挖矿挖的」 wrote "插1"); an unreadable answer is no answer: kept."""
    out: dict[int, Mapping[str, object]] = {}
    try:
        for row in _json_from_text(record["response_text"]):
            k = _as_int(str(row.get("插")).strip().removeprefix("插")) if isinstance(row, dict) else None
            if k is not None:
                out[k - 1] = row
    except ValueError:
        return {}
    return out


def _adopt_interjections(fused: list[speaker_v8.SpeakerDecision], asked: Sequence[arrival.Interjection],
                         answers: Mapping[int, Mapping[str, object]], final_cues: Sequence[SrtCue], cl: _Clusters) -> str:
    """The review's reading of each candidate (owner): 附和、感叹、无实义 or 半句 said into another person's"""
    done: dict[str, int] = {}
    for k, c in enumerate(asked):
        i, answer = c["line"], answers.get(k) or {}
        kind, reason = str(answer.get("kind") or "").strip(), str(answer.get("reason") or "")[:120]
        main = cl.labels.get(c["main"])
        row = {"phrase": c["text"], "span": list(c["span"]), "whole": c["whole"], "main": c["main"], "by": c["by"],
               "at_ms": list(c["at"]), "kind": kind or "没答", "reason": reason}
        if kind in INTERJECTION_DROP and c["together"] and not _question(c, final_cues) \
                and (c["whole"] or fused[i]["speaker"] == main) and not fused[i].get("split"):
            row["action"] = action = "dropped"
        elif kind == INTERJECTION_OWN_LINE and c["cut"] is not None and main and not fused[i].get("split") \
                and fused[i]["speaker"] == main and c["by"] in cl.labels:
            text, (s0, s1) = plain_text_of(final_cues[i]["text"]), c["span"]
            first, second = (text[:s0].strip(), text[s0:].strip()) if s0 else (text[:s1].strip(), text[s1:].strip())
            labels = (main, cl.labels[c["by"]]) if s0 else (cl.labels[c["by"]], main)
            fused[i]["split"] = [{"start_ms": fused[i]["start_ms"], "end_ms": c["cut"], "text": first, "speaker": labels[0]},
                                 {"start_ms": c["cut"], "end_ms": fused[i]["end_ms"], "text": second, "speaker": labels[1]}]
            row["action"] = action = "split"
            row["persons"] = [c["main"], c["by"]] if s0 else [c["by"], c["main"]]
        else:
            row["action"] = action = "kept"
        done[action] = done.get(action, 0) + 1
        fused[i].setdefault("interjections", []).append(row)
    together = sum(1 for c in asked if c["together"])
    return (f"插话（频道主：主要说话人说话期间别人插的附和、感叹、无实义的话和说了半句的话可以不出字幕）：候选 {len(asked)} 处"
 f"（和主要说话人同时说的 {together} 处，其余是一个说完另一个接、只可能拆句），"
 f"CPA 判为附和、感叹、无实义或半句而不出字幕 {done.get('dropped', 0)} 处，"
 f"判为另一个人自己的话、在句首或句尾拆开 {done.get('split', 0)} 处，保留 {done.get('kept', 0)} 处（有实义、问句、异口同声、拿不准或没答都保留）")


def _review_setting(ctx: Ctx, fused: Sequence[speaker_v8.SpeakerDecision]) -> tuple[str, str]:
    """Describe the actual participant count and label evidence to the reviewer."""
    host, guest = speaker_v8.HOST, speaker_v8.GUEST_LABEL
    n = speaker_v8.people(ctx.session)
    who = (f"说话的有 {n} 位：主播「{host}」和 {n - 1} 位连线嘉宾；这一步的标签只分两种，主播标「{host}」，"
           f"其他每一位都标「{guest}」（是哪一位嘉宾另有一步定）。" if n >= 3 else f"说话的有两位：主播「{host}」和连线嘉宾（标签写「{guest}」）。")
    if any(r.get("voiceprint_missing") for r in fused):
        evidence = (f"{speaker_v8.NO_WORKSPACE}。已有的到达时间、分簇或频道主标注可以给出标签。"
                    "标为 [?] 的句子没有已定的声音归属，按待定证据和对话轮次判断。"
                    "匿名簇只提供同组与换人线索，结合上下文判断归属。")
    elif any(r.get("label_from") == arrival.ENGINE for r in fused):
        evidence = (f"每一句按到达时间定：同一句话在说话人自己的直播里先出现，对照嘉宾的公开录播，时间差分成几组，"
                    f"每组是一路声音，主播声纹认出的组是{host}，认出是别人的组是{guest}。一句话归它的字落在谁说话的时间里的那个人"
                    f"（字的时间来自识别稿，句子起止常偏早偏晚，字比句子的起止准）；字分成先后两段、各属一人的句子已经在字的分界处"
                    f"拆成两句（上面全片的句子里显示成两段，各带自己的标签）；它没听到、或落在声纹认不出的组里的句子按 v8（按主播声纹逐段判断）。待定的句子写了这一句的时间里先后"
                    f"是谁、各几秒，以及哪几个字落在谁说话的时间里（“识别稿里没对上”是识别稿里找不到这几个字的时间，"
                    f"“没听到人声”是那一刻到达时间没听出是谁；写着“前后句对上的字占掉了…”的，是这句自己的字没对上时间，"
                    f"去掉前后句的字占掉的那一头后按剩下的时间定的标签，整段时间里还有别人，所以待定）。"
                    f"到达时间是物理证据，一般比声纹可靠；已知的例外：{host}的短句和嘉宾那边的声音同时出现时，它会把这句算给{guest}，这种句主播声纹判为{host}的列在待定里，两路打平。")
    elif all(r.get("label_from", "v8") == "v8" for r in fused):
        evidence = f"每一句按主播声纹（v8，按主播声纹逐段判断）定是不是{host}，把握不够的算{guest}。"
    else:
        evidence = (f"MOSS 把整片分成几个说话人，与主播登记声纹最像的那一个算{host}，其余算{guest}；"
                    "MOSS 没覆盖的句子、和 MOSS 的簇被 v8 与 MAI 同时反对的句子，按 v8 与 MAI 定。")
    return who, evidence


def _review_answers(record: CpaEvent) -> dict[int, speaker_v8.SpeakerReview]:
    """Index CPA answers by cue, returning no answers for unreadable JSON."""
    answers: dict[int, speaker_v8.SpeakerReview] = {}
    try:
        for row in _json_from_text(record["response_text"]):
            if isinstance(row, dict) and _as_int(row.get("n")) is not None:
                answers[int(row["n"]) - 1] = cast(speaker_v8.SpeakerReview, row)
    except ValueError:
        answers = {}
    return answers


def _adopt_answers(fused: list[speaker_v8.SpeakerDecision], low: Sequence[int],
                   answers: Mapping[int, speaker_v8.SpeakerReview], final_cues: Sequence[SrtCue],
                   cues: Sequence[speaker_v8.MillisecondSpan], cl: _Clusters) -> str:
    """Adopt review answers and split cues at valid engine switches. Return the PROCESS line."""
    changed = unsure = refused = 0
    for i in low:
        answer = answers.get(i) or cast(speaker_v8.SpeakerReview, {})
        text = plain_text_of(final_cues[i]["text"])
        said = str(answer.get("speaker") or "").strip()
        took = speaker_v8.adopt_review(fused[i], answer, text)
        unsure += int(took["how"] in ("打平，拿不准按嘉宾色", "无声纹，拿不准按嘉宾色"))
        changed += int(took["speaker"] != fused[i]["speaker"])
        refused += int("refused" in took)
        fused[i]["speaker_acoustic"] = fused[i]["speaker"]
        fused[i]["speaker"] = took["speaker"]
        fused[i]["speaker_how"] = took["how"]
        fused[i]["speaker_cpa"] = said or None
        fused[i]["speaker_cpa_evidence"] = str(answer.get("evidence") or "")[:20]
        fused[i]["speaker_cpa_reason"] = str(answer.get("reason") or "")[:120]
        if "refused" in took:
            fused[i]["speaker_cpa_refused"] = took["refused"]
        name = fused[i].get("switch_engine")
        pieces = speaker_v8.split_at_switch(cues[i], text, answer.get("split"), fused[i].get("switches_ms") or [],
                                            cl.segments.get(name, []), cl.named.get(name)) if name else None
        if pieces:
            fused[i]["split"] = pieces
        elif answer.get("split"):
            fused[i]["split_refused"] = ("两段拼不回原文，或标签规则听到的两段说话人与语境不一致" if name
                                         else "标签引擎在本句里没有换人时刻")
    cut = sum(1 for i in low if fused[i].get("split"))
    asked = sum(1 for i in low if (answers.get(i) or {}).get("split"))
    no_v8 = any(fused[i].get("voiceprint_missing") for i in low)
    tie = "声音证据打平或无声纹且归属未定" if no_v8 else "声音证据打平"
    return (f"CPA 复核待定 {len(low)} 句：改动 {changed} 句（{tie}时按语境，否则只认明确的内容证据；"
            f"没有内容证据、未采纳 {refused} 句），{'归属未定' if no_v8 else '打平'}且拿不准按嘉宾色 {unsure} 句；CPA 给出切分 {asked} 句，"
            f"在标签引擎换人时刻切开、两段说话人按声音证据 {cut} 句（speaker_v8.split_at_switch）")


def _speaker_clusters(ctx: Ctx, final_cues: Sequence[SrtCue], cues: Sequence[speaker_v8.MillisecondSpan],
                      decided: Sequence[speaker_v8.SpeakerDecision]
                      ) -> tuple[list[speaker_v8.SpeakerDecision] | None, list[CpaEvent], list[str]]:
    """Fuse arrival or MOSS/MAI with v8 (8c1), then review pending cues once with the whole clip's lines.

    维护者's labels win. CPA resolves ties and can override an acoustic majority with explicit content
    evidence (TASK-18). Cuts use the label engine's switch. A failed CPA call returns no rows.
    """
    sv_wiring.clear_result(ctx)
    cl = _witness_clusters(ctx, final_cues, cues, decided)
    if arrival.ENGINE not in cl.engines:
        sv_fused, sv_calls = _try_single_vod_infer(ctx, decided, final_cues, cl)
        if sv_fused is not None:
            return sv_fused, sv_calls, _sv_process_lines(ctx, cl.arrival_line)
    if not cl.engines:
        fused = _v8_mid_rows(decided)
        low = [i for i, r in enumerate(fused) if r["speaker_confidence"] == "低"]
        aside = [line for line in (cl.arrival_line, _no_cluster_line(cl)) if line]
        if not low:
            return [cast(speaker_v8.SpeakerDecision, dict(d)) for d in decided], [], aside
        process = [*aside, (f"{speaker_v8.NO_WORKSPACE}，{len(low)} 句交 CPA 按语境与轮次复核"
                           if fused[low[0]].get("voiceprint_missing") else
                           f"v8 中间带（e05 §10 第3款，lane_rules speaker）：{len(low)} 句交 CPA 复核"
                           f"（两人场按语境与轮次，拿不准按嘉宾色；三人以上只认明确的内容证据）")]
    else:
        by_arrival = arrival.ENGINE in cl.engines
        fused = speaker_v8.fuse(decided, cl.engines, primary=arrival.ENGINE if by_arrival else "moss")
        for row, before in zip(fused, decided, strict=True):
            if before.get("source") == "维护者":
                row["speaker"] = before["speaker"]
                row["speaker_confidence"] = "高"
                row["speaker_why"] = "维护者 标注"
        if by_arrival:
            _by_words(fused, cl.engines[arrival.ENGINE], decided)
        low = [i for i, r in enumerate(fused) if r["speaker_confidence"] == "低"]
        process = ([cl.arrival_line, _arrival_line(fused, low)] if by_arrival else
                   [line for line in (cl.arrival_line, _cluster_line(cl, fused, low)) if line])
    # skip interjection cuts when owner labels lock the clip or arrival already split the line
    from . import guest_identity

    owner = (any(d.get("source") == "维护者" for d in decided) or bool(_reviewer_speaker_rows(ctx))
             or bool(guest_identity.state_owner_rows(ctx.state)))
    asked = [] if owner else [c for c in cl.interjections if not fused[c["line"]].get("split")]
    if owner and cl.interjections:
        process.append(f"插话：这条片有频道主的标注，整条片不按插话规则删字、拆句（到达时间找到的 {len(cl.interjections)} 处候选不交复核）")
    calls: list[CpaEvent] = []
    if not low and not asked:
        return fused, calls, process
    record = _ask_cpa(ctx, "speaker-review", _review_prompt(ctx, fused, low, final_cues, cues, cl, asked),
                  purpose="speaker-review")
    calls.append(record)
    if not _cpa_ok(record):
        return None, calls, process
    if low:
        process.append(_adopt_answers(fused, low, _review_answers(record), final_cues, cues, cl))
    if asked:
        process.append(_adopt_interjections(fused, asked, _interjection_answers(record), final_cues, cl))
    return fused, calls, process


def _v8_mid_rows(decided: Sequence[speaker_v8.SpeakerDecision]) -> list[speaker_v8.SpeakerDecision]:
    """Flag v8 mid-band cues and cues without a workspace for review, preserving 维护者's labels."""
    out: list[speaker_v8.SpeakerDecision] = []
    for d in decided:
        维护者 = d.get("source") == "维护者"
        mid = "" if 维护者 else str(d.get("v8_mid") or "")
        why = (speaker_v8.NO_WORKSPACE if d.get("voiceprint_missing") and not 维护者 else
               f"v8 {channel.HOST}概率 {d.get('host_prob')}，在两人场中间带" if mid == "tie" else
               f"v8 {channel.HOST}概率 {d.get('host_prob')}，三人以上场未到{channel.HOST}阈值" if mid else "")
        out.append(cast(speaker_v8.SpeakerDecision,
                        dict(d, v8_speaker=d["speaker"], clusters={}, label_from="v8", review_route=speaker_v8.MID_REVIEW,
                             speaker_confidence="低" if why else "高", speaker_why=why)))
    return out


# ----- a single-participant clip with other voices (the streamer watching a video or an animation) ----------------
OTHER_VOICES_PEOPLE = 2          # the host and "everyone else": the two-person thresholds and mid band of lane_rules speaker
OTHER_VOICES_MODE = "other_voices_video"
OTHER_VOICES_ROUTE = "other_voices"
# OTHER_VOICES_RULE is installed dynamically above (`_other_voices_rule`) so profile switches live-rebind it.


def _flat(text: str) -> str:
    return " ".join(plain_text_of(text).split())


def _video_rows(decided: Sequence[speaker_v8.SpeakerDecision]) -> list[speaker_v8.SpeakerDecision]:
    from . import watch_voiceprint as wv
    return wv.video_rows(decided, OTHER_VOICES_ROUTE)

def _video_moss_evidence(ctx: Ctx, final_cues: Sequence[SrtCue], fused: list[speaker_v8.SpeakerDecision]) -> tuple[dict[int, str], str]:
    from . import watch_voiceprint as wv
    return wv.video_moss_evidence(ctx, final_cues, fused, v8_configured_fn=_v8_configured, local_fn=_local, optional_json_fn=optional_json, moss_names_fn=_moss_voiceprint_names)

def _video_prompt(ctx: Ctx, fused: Sequence[speaker_v8.SpeakerDecision], asked: Sequence[int], final_cues: Sequence[SrtCue], frames: Mapping[int, Sequence[ov.FrameReading]], moss_notes: Mapping[int, str] | None = None) -> str:
    from . import watch_voiceprint as wv
    return wv.render_video_prompt(ctx, fused, asked, final_cues, frames, moss_notes=moss_notes, voice_tie_fn=_voice_tie, flat_fn=_flat, context_lines_fn=speaker_context_lines, render_fn=_render)


def _speaker_video_review(ctx: Ctx, final_cues: Sequence[SrtCue], decided: Sequence[speaker_v8.SpeakerDecision],
                          video: ov.VideoEvidence
                          ) -> tuple[list[speaker_v8.SpeakerDecision] | None, list[CpaEvent], list[str]]:
    """One CPA review of the whole clip (a clip with other voices): every cue not labelled by 维护者 is read with the"""
    fused = _video_rows(decided)
    frames = ov.by_cue(video.cue.frames)
    asked = [i for i, r in enumerate(fused) if r.get("source") != "维护者"]
    calls: list[CpaEvent] = [*video.screen.calls, *video.cue.calls]
    process = [video.screen.line, video.cue.line]
    for i, row in enumerate(fused):
        subs = [str(f.get("video_subtitle") or "") for f in frames.get(i, []) if f["ok"] and f.get("video_playing")]
        row["screen_subtitles"] = [x for x in subs if x]
        row["screen_match"] = round(ov.best_match(_flat(final_cues[i]["text"]), frames.get(i, []))[0], 2)
    if not asked:
        return fused, calls, process
    _unshown(fused, final_cues, video.cue.frames)
    if (session := getattr(ctx, "session", None)) is None or confirmed_solo(session):
        from . import bgm_lyrics
        if fast := bgm_lyrics.try_fast_omit_synced_lyrics(
            ctx, fused, asked, final_cues, video, calls, process,  # type: ignore[arg-type]
            plain_fn=plain_text_of, already_on_screen_fn=_already_on_screen, apply_watch_display_fn=apply_watch_display,
        ):
            return fast  # type: ignore[return-value]
    moss_notes: dict[int, str] = {}
    if not video.screen_only:
        moss_notes, moss_line = _video_moss_evidence(ctx, final_cues, fused)
        if moss_line:
            process.append(moss_line)
    record = _ask_cpa(ctx, "speaker-video", _video_prompt(ctx, fused, asked, final_cues, frames, moss_notes),
                      purpose="speaker-video")
    calls.append(record)
    if not _cpa_ok(record):
        return None, calls, process
    answers = _review_answers(record)
    changed = unsure = refused = by_screen = 0
    for i in asked:
        answer = answers.get(i)
        local_frames = frames.get(i, [])
        took = _adopt_video(fused[i], answer, plain_text_of(final_cues[i]["text"]), local_frames)
        said = str((answer or {}).get("speaker") or "").strip()
        if video.screen_only and (said not in (speaker_v8.HOST, speaker_v8.GUEST_LABEL) or
                (said == speaker_v8.GUEST_LABEL and (answer or {}).get("evidence") == "画面字幕"
                 and not ov.quote_in_readings(str((answer or {}).get("quote") or ""), local_frames))):
            took = {"speaker": speaker_v8.HOST, "how": "没有声纹，归属未定时默认主播"}
        changed += int(took["speaker"] != fused[i]["speaker"])
        unsure += int(took["how"].startswith("拿不准"))
        refused += int("refused" in took)
        by_screen += int(took["how"] == "画面字幕")
        if not video.screen_only:
            fused[i]["speaker_acoustic"] = fused[i]["speaker"]
        fused[i]["speaker"] = took["speaker"]
        fused[i]["speaker_how"] = took["how"]
        fused[i]["speaker_cpa"] = said or None
        fused[i]["speaker_cpa_evidence"] = str((answer or {}).get("evidence") or "")[:20]
        fused[i]["speaker_cpa_reason"] = str((answer or {}).get("reason") or "")[:120]
        if "refused" in took:
            fused[i]["speaker_cpa_refused"] = took["refused"]
        if "unshown" in took or (fused[i].get("unshown") and took["speaker"] == speaker_v8.HOST):   # which of the unshown words are hers; on a tie, the ones the review's quote does not reach
            base_unshown = str(took.get("unshown") or fused[i].get("unshown") or "")
            if base_unshown:
                fused[i]["unshown"] = ov.host_part(base_unshown, (answer or {}).get("host_part") or "")
        if (answer or {}).get("split"):   # no engine hears a change inside a cue here: the existing rule cuts nowhere
            fused[i]["split_refused"] = "标签引擎在本句里没有换人时刻"
    process.append(f"CPA 逐句复核 {len(asked)} 句（声纹 + 被看视频画面字幕）：改动 {changed} 句，其中凭画面字幕 {by_screen} 句；"
                   f"证据不成立、未采纳 {refused} 句；归属拿不准 {unsure} 句；"
                   f"画面字幕吻合度 ≥ 50% 的句子 {sum(1 for r in fused if r.get('screen_match', 0) >= 0.5)} 句")
    process.extend(_already_on_screen(fused, final_cues, video.cue.frames, answers, ctx.clip_dir / "asr" if ctx else None))
    if (session := getattr(ctx, "session", None)) is None or confirmed_solo(session):
        apply_watch_display(fused, final_cues, video.cue.frames, answers)
        if video.screen_only:
            for row in fused:
                if row["speaker"] == speaker_v8.HOST and row.get("watch_display") == "default":
                    row.update(watch_display="host", watch_speech_source="host")
    return fused, calls, process


def _speaker_other_voices(ctx: Ctx, screen: ov.Readings) -> StepOutcome:
    """Review playback using cue frames and optional voiceprint evidence."""
    configured = _v8_configured()
    screen_only = not configured and ov.own_subtitles(screen.frames)
    got = (_v8_predictions(ctx) if configured else
           ([], {}, "no_v8_screen_subtitles" if screen_only else speaker_v8.NO_WORKSPACE))
    if isinstance(got, StepOutcome):
        return got
    units, preds, unit_kind = got
    final_cues = parse_srt((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    cue = ov.read_frames(ctx, "cue", ov.cue_requests(final_cues), screen_frames=screen.frames)
    if cue.error:
        return _fail("SPEAKER_SCREEN_FAILED", cue.error, cpa=[*screen.calls, *cue.calls], process=[screen.line, cue.line])
    return _speaker_from_preds(ctx, units, preds, unit_kind=unit_kind, video=ov.VideoEvidence(screen, cue, screen_only))


def _speaker_import(ctx: Ctx, rec: ImportRecord) -> StepOutcome | None:
    """Use the push's step-3 speaker sidecar when present."""
    sidecar = ctx.clip_dir / "subs/import_speakers.json"
    if not sidecar.exists():
        return None
    labels = json.loads(sidecar.read_text(encoding="utf-8"))
    final_path = ctx.clip_dir / "subs/final.srt"
    if not all(labels):
        return _fail("IMPORT_SPEAKER_MISSING", "the imported push leaves some cues without a speaker")
    speaker = _local(ctx, "speaker/speaker.srt")
    try:
        speaker.write_text(_label_speakers(final_path, labels), encoding="utf-8")
    except ValueError as exc:
        return _fail("IMPORT_SPEAKER_MISMATCH", str(exc))
    decision = _local(ctx, "speaker/decision.json")
    decision.write_text(json.dumps({"mode": "import", "source": rec.get("source"), **voice_kind.inherited_import_fields(ctx, rec), "labels": labels},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    host_n = sum(1 for x in labels if x == speaker_v8.HOST)
    return StepOutcome(True, products={"speaker_srt": str(speaker), "decision": str(decision)},
                       note=f"import {rec.get('source')} host={host_n} guest={len(labels) - host_n}",
                       process=[f"说话人导入自 {rec.get('source')}：{channel.HOST} {host_n} 句，{speaker_v8.GUEST_LABEL} "
                                f"{len(labels) - host_n} 句（未跑 v8）"])


GUESTS_HEARD_MODE = "guests_heard_v8"


def guests_heard(ctx: Ctx) -> dict[str, object] | None:
    """Step 3's voiceprint measure (subs/voices.json) when it passes lane_rules other_voices guests_min_share or guests_min_run"""
    heard = optional_json(ctx.clip_dir / "subs/voices.json", "第 3 步的声纹结论 subs/voices.json")
    if not isinstance(heard, dict) or not heard.get("others"):
        return None
    share, run, cfg = heard.get("share"), heard.get("longest_run"), rules("other_voices")
    return heard if share is not None and run is not None and (
        float(share) >= float(cfg["guests_min_share"]) or int(run) >= int(cfg["guests_min_run"])) else None


def _name_guests(ctx: Ctx) -> tuple[list[str], list[CpaEvent]] | StepOutcome:
    """collab_guests for a clip of a session that names no guest and in which others are heard: (the day's guests now
    in the session, the judge's call when this clip was the day's first to ask), or the stopped outcome when the judge
    did not answer (the next round asks again, rather than labelling a collab as the host and "the others")."""
    calls: list[CpaEvent] = []
    try:
        return collab_guests.name_guests(ctx, json_asker(ctx, calls), heard=True), calls
    except collab_guests.GuestsUnknown as exc:
        return _fail("CPA_CALL_FAILED", str(exc), cpa=calls)


PERSONS = "speaker/persons.json"     # who says each line, by name: the burn's colours and the title's names read it


def _name_persons(ctx: Ctx) -> tuple[list[CpaEvent], str] | StepOutcome:
    """speaker/persons.json, [{start_s, end_s, text, speaker, person}] per line of the labelled track: the host's lines"""
    from . import guest_identity
    from . import subtitle_track as st

    path = _local(ctx, PERSONS)
    path.unlink(missing_ok=True)
    track = st.read_track(ctx.clip_dir)
    names = participant_names(ctx.session)
    guests = [n for n in names if n != speaker_v8.HOST]
    calls: list[CpaEvent] = []
    if guest_identity.needed(ctx, track):
        named = guest_identity.identify(ctx, track, json_asker(ctx, calls))
        record = json.loads((ctx.clip_dir / guest_identity.PATH).read_text(encoding="utf-8"))
        if record.get("failed"):
            return _fail("CPA_CALL_FAILED", "guest-identity: 嘉宾是谁这一问没有答复", cpa=calls)
        how = "嘉宾各句是谁按 guest_identity（频道主标注、到达时间、声纹、识别器分组与对话证据）"
    elif len(guests) == 1 and speaker_v8.people(ctx.session) == len(names) and any(
            c.get("speaker") == speaker_v8.GUEST_LABEL for c in track):
        named = {i: guests[0] for i, c in enumerate(track, 1) if c.get("speaker") == speaker_v8.GUEST_LABEL}
        how = f"本场只登记了一位嘉宾、没有未具名的人：嘉宾句都是{guests[0]}"
    else:
        return calls, ""
    rows = [{"start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"], "speaker": c.get("speaker"),
             "person": speaker_v8.HOST if c.get("speaker") == speaker_v8.HOST else named.get(i)}
            for i, c in enumerate(track, 1)]
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    guest_rows = [r for r in rows if r["speaker"] == speaker_v8.GUEST_LABEL]
    counts = "、".join(f"{p} {sum(1 for r in guest_rows if r['person'] == p)} 句" for p in guests
                      if any(r["person"] == p for r in guest_rows))
    return calls, (f"谁说的（{PERSONS}，烧录颜色与标题封面同用）：{how}；嘉宾 {len(guest_rows)} 句里定到人的 "
                   f"{sum(1 for r in guest_rows if r['person'])} 句（{counts or '无'}），其余按通用嘉宾样式")


def step4_speaker(ctx: Ctx) -> StepOutcome:
    _local(ctx, presence.PATH).unlink(missing_ok=True)
    _local(ctx, "speaker/speaker.srt").unlink(missing_ok=True)
    _local(ctx, "speaker/decision.json").unlink(missing_ok=True)
    sv_wiring.clear_result(ctx)
    out = _step4_labels(ctx)
    if not out.ok:
        _local(ctx, PERSONS).unlink(missing_ok=True)
        return out
    process = list(out.process)
    if not imported(ctx):    # an owner's push is its own authority; every other route is checked once it has its speakers
        process += [step4_presence.ensure_presence(ctx), step4_presence.drop_contentless(ctx)]
    named = _name_persons(ctx)
    if isinstance(named, StepOutcome):
        return StepOutcome(False, reason=named.reason, note=named.note, cpa=[*out.cpa, *named.cpa], process=out.process)
    calls, line = named
    return StepOutcome(True, products=out.products, note=out.note, cpa=[*out.cpa, *calls], rewind=out.rewind,
                       process=[*(p for p in process if p), *([line] if line else []), *curse_rule.process_lines(curse_rule.settle_ctx(ctx, rewrite=True))])


def _step4_labels(ctx: Ctx) -> StepOutcome:
    rec = imported(ctx)
    if rec:
        outcome = _speaker_import(ctx, rec)
        if outcome is not None:
            return outcome
    prior_guest_calls: list[CpaEvent] = []
    prior_guest_process: list[str] = []
    named_synced = False
    if linked_session(ctx.session):   # U110: a linked clip always separates the speakers
        if collab_guests.needed(ctx, heard=True):
            named = _name_guests(ctx)
            if isinstance(named, StepOutcome):
                return named
            guests, prior_guest_calls = named
            named_synced = True
            if guests:
                prior_guest_process.append(collab_guests.process_line(ctx, guests))
        if linked_session(ctx.session):
            out = _speaker_v8(ctx)
            return StepOutcome(
                out.ok,
                reason=out.reason,
                products=out.products,
                note=out.note,
                cpa=[*prior_guest_calls, *out.cpa],
                rewind=out.rewind,
                process=[*prior_guest_process, *out.process],
            )
    verdict = gates.speaker_mode_gate(cast(gates.SpeakerSession, ctx.session))
    decision = _local(ctx, "speaker/decision.json")
    decision.write_text(json.dumps({"speaker_mode": ctx.session.get("speaker_mode"),
                                    "enablement_evidence": ctx.session.get("enablement_evidence"),
                                    "rule": ctx.session.get("speaker_rule")}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    if not verdict.ok:
        return _fail(verdict.reason_code, verdict.detail, cpa=prior_guest_calls, process=prior_guest_process)
    screen_frames = ov.screen_requests(parse_srt((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")))
    screen = ov.read_frames(ctx, "screen", screen_frames) if screen_frames else ov.Readings()
    if screen.error:
        return _fail("SPEAKER_SCREEN_FAILED", screen.error, cpa=[*prior_guest_calls, *screen.calls],
                     process=[*prior_guest_process, screen.line])
    if ov.video_playing(screen.frames):
        return _speaker_other_voices(ctx, screen)
    if (heard := guests_heard(ctx)) is None and (audio_vid := voice_kind.audio_only_video_evidence(ctx, screen)) is not None:
        got = _v8_predictions(ctx) if _v8_configured() else ([], {}, speaker_v8.NO_WORKSPACE)
        return got if isinstance(got, StepOutcome) else _speaker_from_preds(ctx, got[0], got[1], unit_kind=got[2], video=audio_vid)
    if heard is not None:   # nobody named a guest, but the voiceprint hears others talk
        named = ([], []) if (named_synced or voice_kind.precheck_solo_played_media(ctx)) else _name_guests(ctx)
        if isinstance(named, StepOutcome):
            return named
        guests, guest_calls = named
        all_guest_calls = [*prior_guest_calls, *guest_calls]
        if guests or linked_session(ctx.session):   # a linked clip from here on: the people count, the thresholds and the arrival evidence are its own
            out = _speaker_v8(ctx)
            return StepOutcome(out.ok, reason=out.reason, products=out.products, note=out.note,
                               cpa=[*screen.calls, *all_guest_calls, *out.cpa],
                               process=[*prior_guest_process, *([screen.line] if screen.frames else []), collab_guests.process_line(ctx, guests), *out.process])
        # host and the others, two people
        got = _v8_predictions(ctx)
        if isinstance(got, StepOutcome):
            return got
        units, preds, unit_kind = got
        out = _speaker_from_preds(ctx, units, preds, unit_kind=unit_kind, heard=heard)
        return StepOutcome(out.ok, reason=out.reason, products=out.products, note=out.note,
                           cpa=[*screen.calls, *all_guest_calls, *out.cpa],
                           process=[*prior_guest_process, *([screen.line] if screen.frames else []), *out.process])
    speaker = _local(ctx, "speaker/speaker.srt")
    speaker.write_text(_label_host_lines(ctx.clip_dir / "subs/final.srt"), encoding="utf-8")
    return StepOutcome(True, products={"speaker_srt": str(speaker), "decision": str(decision)},
                       note=f"speaker_mode={verdict.evidence['speaker_mode']}", cpa=screen.calls,
                       process=[*([f"{speaker_v8.NO_WORKSPACE}（speaker_v8），跳过声纹打分，其余流程照常运行"] if not _v8_configured() else []),
                                "uniform host：每句都是主播，不加说话人标签（无分色开启记录）",
                                *([screen.line, "画面上没有在播放的被看视频，声纹也没听到够多的别人声音，保持 uniform host"] if screen.frames else [])])
