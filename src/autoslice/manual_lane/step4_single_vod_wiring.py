"""Step 4 single-VOD (N=1) wiring, remote S3-Wide transport, and v8 chunk digest/run helpers.

Split out of step4_speaker.py so that module does not grow.
"""

from __future__ import annotations

import contextlib
import json
import logging
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from . import channel, speaker_v8
from .layout import layout
from .step_io import REMOTE_TOOLS, _local, _run_remote

if TYPE_CHECKING:
    from typing import Protocol

    from src.autoslice.cpa_gemini_client import JsonValue

    from . import responses_audio
    from .adapters import RemoteResult
    from .runner import Ctx
    from .single_vod_types import (
        AstraRemoteCueResult,
        AstraRemoteJobItem,
        AstraRemoteOutDoc,
        AstraReply,
        SingleVodClipResult,
        SingleVodReviewRules,
    )
    from .srt_text import TimedText
    from .state import CpaEvent

    class RunRemoteFn(Protocol):
        def __call__(self, ctx: Ctx, name: str, body: str, timeout: int = 1800) -> RemoteResult: ...

LOGGER = logging.getLogger(__name__)
SINGLE_VOD_ASTRA_SCRIPT = REMOTE_TOOLS / "single_vod_astra_run.py"


def _env_var_value(env: str, key: str) -> str:
    prefix = f"{key}="
    try:
        tokens = shlex.split(env)
    except ValueError:
        tokens = env.split()
    for tok in tokens:
        if tok.startswith(prefix):
            return tok[len(prefix):]
    return ""


def _classifier_sha256(ctx: Ctx, env: str) -> str:
    """Return the media-host SHA-256 of ``classifier.json`` referenced by ``env``, or '' if unavailable."""
    code_dir = _env_var_value(env, "SPEAKER_V8_CODE_DIR")
    if not code_dir:
        return ""
    remote = getattr(getattr(ctx, "adapters", None), "remote", None)
    sha_fn = getattr(remote, "sha256", None)
    if not callable(sha_fn):
        return ""
    try:
        digest = sha_fn(f"{code_dir}/out/final/classifier.json")
    except Exception:  # noqa: BLE001 - fake or offline remote without sha256 falls back to env string
        return ""
    return digest.strip() if isinstance(digest, str) and digest.strip() else ""


def _chunks_feat_stale(feat_path: Path, env_key: str) -> bool:
    """True if local chunks-raw_features.npz embeds a classifier_sha256 that disagrees with env_key."""
    expected = _env_var_value(env_key, "SPEAKER_V8_CLF_SHA256")
    if not expected or not feat_path.is_file():
        return False
    import numpy as np

    try:
        with np.load(feat_path, allow_pickle=True) as z:
            if "classifier_sha256" not in z:
                return False
            actual = str(z["classifier_sha256"].item()).strip()
    except Exception:  # noqa: BLE001
        return True
    return bool(actual) and actual != expected


def _chunks_env_key(
    ctx: Ctx,
    env: str,
    *,
    sha_fn: Callable[[Ctx, str], str] | None = None,
) -> str:
    """Cache key written to CHUNKS_ENV: the SPEAKER_V8_* settings plus classifier.json digest when readable."""
    digest = (sha_fn or _classifier_sha256)(ctx, env)
    return f"{env}SPEAKER_V8_CLF_SHA256={digest} " if digest else env


def fetch_raw_features(ctx: Ctx, remote_path: str, local_path: Path) -> None:
    """Best-effort fetch of speaker v8 ``raw_features.npz`` from the media host."""
    with contextlib.suppress(Exception):
        ctx.adapters.remote.get(remote_path, local_path)


def clear_result(ctx: Ctx) -> None:
    """Remove any stale single-VOD result JSON before a fresh Step 4 / cluster pass."""
    from . import step4_single_vod

    _local(ctx, f"speaker/{step4_single_vod.RESULT_FILENAME}").unlink(missing_ok=True)


def run_v8_units(
    ctx: Ctx,
    *,
    tag: str,
    cid: str,
    env: str,
    script: Path,
    units_text: str,
    units_local: Path,
    units_remote: str,
    workdir: str,
    pred_local: Path,
    feat_local: Path,
    chunk_mode: bool = False,
    run_remote: RunRemoteFn = _run_remote,
) -> str:
    """Upload units + speaker_v8_run.sh, run remotely, fetch pred.json and best-effort raw_features.npz."""
    rd = ctx.remote_dir
    units_local.parent.mkdir(parents=True, exist_ok=True)
    units_local.write_text(units_text, encoding="utf-8")
    ctx.adapters.remote.put(units_local, units_remote)
    ctx.adapters.remote.put(script, f"{rd}/speaker/speaker_v8_run.sh")
    body = f"{env}bash {rd}/speaker/speaker_v8_run.sh {cid} {rd}/cut/cut.mp4 {workdir} {units_remote}\n"
    res = run_remote(ctx, tag, body, timeout=3600)
    if "SPEAKER_V8_DONE" not in res.stdout:
        if chunk_mode:
            return f"声纹分段失败（不影响本步）：rc={res.rc} {res.stdout[-120:]} {res.stderr[-120:]}"
        return f"rc={res.rc} stdout={res.stdout[-200:]} stderr={res.stderr[-300:]}"
    if chunk_mode:
        try:
            ctx.adapters.remote.get(f"{workdir}/out/pred.json", pred_local)
        except RuntimeError as exc:
            return f"声纹分段结果取回失败（不影响本步）：{exc}"
    else:
        ctx.adapters.remote.get(f"{workdir}/out/pred.json", pred_local)
    fetch_raw_features(ctx, f"{workdir}/out/raw_features.npz", feat_local)
    return ""


def read_preds(pred_local: Path, *, required: bool = True) -> dict[str, speaker_v8.PredictionWithId]:
    """Load ``predictions`` from a v8 ``pred.json`` file keyed by unit id."""
    doc = json.loads(pred_local.read_text(encoding="utf-8"))
    rows = cast("list[speaker_v8.PredictionWithId]", doc["predictions"] if required else doc.get("predictions", []))
    return {str(r["id"]): r for r in rows}


def run_v8_chunks(
    ctx: Ctx, cid: str, env: str, script: Path, units_text: str,
    units_local: Path, pred_local: Path, feat_local: Path,
    *, run_remote: RunRemoteFn = _run_remote,
) -> str:
    """Run v8 remotely on ~1.2 s chunks and fetch pred.json + best-effort raw_features.npz."""
    return run_v8_units(
        ctx, tag="s3-speaker-chunks", cid=cid, env=env, script=script,
        units_text=units_text, units_local=units_local,
        units_remote=f"{ctx.remote_dir}/speaker/chunks-units.json",
        workdir=f"{layout().speaker_v8_root}/{cid}-chunks",
        pred_local=pred_local, feat_local=feat_local, chunk_mode=True,
        run_remote=run_remote,
    )


def run_v8_cues(
    ctx: Ctx, cid: str, env: str, script: Path, units_text: str, pred_local: Path,
    *, run_remote: RunRemoteFn = _run_remote,
) -> str:
    """Run v8 remotely on per-cue units and fetch pred.json + best-effort raw_features.npz."""
    return run_v8_units(
        ctx, tag="s4-speaker-v8", cid=cid, env=env, script=script,
        units_text=units_text, units_local=_local(ctx, "speaker/units.json"),
        units_remote=f"{ctx.remote_dir}/speaker/units.json",
        workdir=f"{layout().speaker_v8_root}/{cid}",
        pred_local=pred_local, feat_local=_local(ctx, "speaker/raw_features.npz"),
        run_remote=run_remote,
    )


def _sv_entity_aliases(participants: Sequence[str]) -> dict[str, list[str]]:
    """Collect display names and surface aliases for session participants from the repository graph."""
    from . import graph_context

    aliases: dict[str, list[str]] = {str(p): [str(p)] for p in participants if str(p)}
    gc = graph_context.load_repo()
    if gc.graph is None:
        return aliases
    for node in gc.graph.nodes.values():
        if node.status != "accepted" or node.kind not in ("person", "character"):
            continue
        disp = str(node.names.get("display") or "")
        surfs = [str(s) for s in node.surfaces() if str(s)]
        for p in list(aliases):
            if p == disp or p in surfs:
                seen = set(aliases[p])
                for s in [disp, *surfs]:
                    if s and s not in seen:
                        aliases[p].append(s)
                        seen.add(s)
    return aliases


def _has_media_remote(ctx: Ctx) -> bool:
    """True when ctx carries a configured media-host remote adapter and remote_dir."""
    from .adapters import _Forbidden

    rd = str(getattr(ctx, "remote_dir", "") or "").strip()
    adapters = getattr(ctx, "adapters", None)
    remote = getattr(adapters, "remote", None) if adapters is not None else None
    return bool(rd and remote is not None and not isinstance(remote, _Forbidden))


def _is_local_unit_fixture(ctx: Ctx) -> bool:
    """True ONLY for isolated local unit-test stubs that carry neither remote_dir nor adapters."""
    rd = str(getattr(ctx, "remote_dir", "") or "").strip()
    return (not rd) and getattr(ctx, "adapters", None) is None


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sv_failed_event(
    call_id: str,
    review_cfg: SingleVodReviewRules,
    elapsed_s: float,
    reason: str,
    *,
    transport: str = "cpa_responses",
) -> CpaEvent:
    return cast(
        "CpaEvent",
        {
            "call_id": call_id,
            "model": str(review_cfg.get("model") or "gpt-6.3-astra"),
            "effort": str(review_cfg.get("effort") or "medium"),
            "kind": "single_vod_s3_wide",
            "transport": transport,
            "recorded_at": _utc_stamp(),
            "rc": 1,
            "elapsed_s": round(elapsed_s, 3),
            "complete": False,
            "tolerated": True,
            "reason": reason[:200],
            "stderr_tail": reason[:400],
        },
    )


def _sv_process_lines(ctx: Ctx, arrival_line: str) -> list[str]:
    from . import step4_single_vod

    lines = [line for line in (arrival_line, "单路 N=1 独立归属（single-vod.v2）") if line]
    res_path = _local(ctx, f"speaker/{step4_single_vod.RESULT_FILENAME}")
    if not res_path.is_file():
        return lines
    try:
        doc = json.loads(res_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return lines
    status = doc.get("s3_wide_status") if isinstance(doc, Mapping) else None
    if not isinstance(status, Mapping) or not status.get("enabled"):
        return lines
    st = str(status.get("status") or "")
    reviewed = int(status.get("reviewed") or 0)
    cand_n = int(status.get("candidate_count") or 0)
    err_msg = str(status.get("error") or "")[:240]
    if st == "degraded_unavailable":
        lines.append(f"单路 N=1 S3-Wide 音频复核不可用（已降级保留 S0）：{err_msg}")
    elif st == "degraded_partial":
        lines.append(f"单路 N=1 S3-Wide 音频复核部分降级（完成 {reviewed}/{cand_n} 句，其余保留 S0）：{err_msg}")
    elif st == "ok":
        lines.append(f"单路 N=1 S3-Wide 音频复核：完成 {reviewed}/{cand_n} 句")
    return lines


def _sv_remote_batch_runner(
    ctx: Ctx,
    sv_calls: list[CpaEvent],
    review_cfg: SingleVodReviewRules,
    *,
    run_remote: RunRemoteFn = _run_remote,
) -> Callable[[Sequence[AstraRemoteJobItem]], Mapping[int, AstraRemoteCueResult]]:
    """Run S3-Wide audio slicing + /v1/responses POST on the media host inside root_script(..., env=['cpa'])."""
    from . import responses_audio
    from .adapters import FAILURE_CLASS_SCRIPT, host_system_python, root_script

    def _run_batch(job_items: Sequence[AstraRemoteJobItem]) -> Mapping[int, AstraRemoteCueResult]:
        rd = ctx.remote_dir
        s3_dir = f"{rd}/speaker/s3_wide"
        tool_remote = f"{s3_dir}/single_vod_astra_run.py"
        job_remote = f"{s3_dir}/job.json"
        out_remote = f"{s3_dir}/out.json"
        cut_remote = f"{rd}/cut/cut.mp4"
        job_local = _local(ctx, "speaker/s3_wide_job.json")
        out_local = _local(ctx, "speaker/s3_wide_out.json")
        out_local.unlink(missing_ok=True)
        job_local.write_text(
            json.dumps({"schema": "single-vod-astra-job.v1", "items": list(job_items)}, ensure_ascii=False),
            encoding="utf-8",
        )
        ctx.adapters.remote.put(SINGLE_VOD_ASTRA_SCRIPT, tool_remote)
        ctx.adapters.remote.put(FAILURE_CLASS_SCRIPT, f"{s3_dir}/provider_failure_class.py")
        ctx.adapters.remote.put(Path(responses_audio.__file__), f"{s3_dir}/responses_audio.py")
        ctx.adapters.remote.put(job_local, job_remote)
        salt = PurePosixPath(rd).name
        sys_py = host_system_python()
        cmd = (
            f"{shlex.quote(sys_py)} -B {shlex.quote(tool_remote)} {shlex.quote(cut_remote)} "
            f"{shlex.quote(job_remote)} {shlex.quote(out_remote)} --route-salt {shlex.quote(salt)}"
        )
        body = (
            f"mkdir -p {shlex.quote(s3_dir)}\n"
            f"rm -f {shlex.quote(out_remote)}\n"
            + root_script(cmd.replace("'", "'\\''"), env=["cpa"], owned=shlex.quote(s3_dir), recursive=True, local_python=sys_py)
        )
        t0 = time.monotonic()
        res = run_remote(ctx, "s4-single-vod-astra", body, timeout=1800)
        elapsed_s = time.monotonic() - t0
        out_doc: AstraRemoteOutDoc | None = None
        try:
            ctx.adapters.remote.get(out_remote, out_local)
            if out_local.is_file():
                parsed = json.loads(out_local.read_text(encoding="utf-8"))
                if isinstance(parsed, Mapping):
                    out_doc = cast("AstraRemoteOutDoc", parsed)
        except Exception:  # noqa: BLE001 - missing out.json is disclosed via fatal error below
            out_doc = None

        raw_events = out_doc.get("cpa_events") if out_doc is not None else None
        if isinstance(raw_events, list):
            sv_calls.extend(cast("CpaEvent", dict(ev)) for ev in raw_events if isinstance(ev, Mapping))

        if res.rc != 0 or "SINGLE_VOD_ASTRA_DONE" not in res.stdout or out_doc is None or out_doc.get("ok") is not True:
            fatal = str((out_doc or {}).get("fatal_error") or "").strip()
            if not fatal:
                fatal = (
                    f"S3_WIDE_REMOTE_FAILED: rc={res.rc} "
                    f"stdout={res.stdout[-120:].strip()} stderr={res.stderr[-200:].strip()}"
                ).strip()
            if not any(ev.get("rc") != 0 for ev in sv_calls):
                sv_calls.append(_sv_failed_event("single-vod-astra-remote", review_cfg, elapsed_s, fatal))
            raise RuntimeError(fatal)

        raw_items = out_doc.get("items")
        if not isinstance(raw_items, Mapping):
            return {}
        return {int(k): v for k, v in raw_items.items() if isinstance(v, Mapping)}

    return _run_batch


def _sv_local_test_hooks(
    ctx: Ctx,
    sv_calls: list[CpaEvent],
    review_cfg: SingleVodReviewRules,
) -> tuple[
    Callable[[int, int], str] | None,
    Callable[[responses_audio.Body], AstraReply] | None,
    str,
]:
    """Isolated controller-local S3-Wide hooks used ONLY when ctx has no configured media-host remote."""
    from . import step4_single_vod

    local_cut = _local(ctx, "cut/cut.mp4")
    audio_slice_fn: Callable[[int, int], str] | None = (
        (lambda s_ms, e_ms, p=local_cut: step4_single_vod._extract_wav_b64(p, s_ms, e_ms))
        if local_cut.is_file()
        else None
    )
    from src.autoslice import provider_failure_class as pfc

    cpa_base, cpa_key, _cred_src = pfc.resolve_api_credentials()
    default_model = str(review_cfg.get("model") or "gpt-6.3-astra")
    default_ep = (
        pfc.resolve_slot_endpoint(default_model, "listening", base_url=cpa_base, api_key=cpa_key)
        if cpa_base and cpa_key
        else None
    )
    cpa_url = default_ep.url if default_ep is not None else ""

    def _proto_transport(proto: str) -> str:
        if proto == "gemini_native":
            return "cpa_gemini_native"
        if proto == "openai_chat":
            return "openai_chat"
        return "cpa_responses"

    def _sv_requester(wire_body: responses_audio.Body) -> AstraReply:
        idx = len(sv_calls) + 1
        t0 = time.monotonic()
        wire_model = str(wire_body.get("model") or default_model)
        cur_ep = pfc.resolve_slot_endpoint(wire_model, "listening", base_url=cpa_base, api_key=cpa_key)
        cur_transport = _proto_transport(cur_ep.protocol)
        recorded_at = _utc_stamp()
        try:
            reply = step4_single_vod._default_cpa_post(cur_ep.url, cpa_key, wire_body)
            ev: CpaEvent = {
                "call_id": f"single-vod-astra-{idx}",
                "model": wire_model,
                "effort": str((wire_body.get("reasoning") or {}).get("effort") or ""),
                "kind": "single_vod_s3_wide",
                "transport": str(reply.get("_transport") or cur_transport),
                "recorded_at": recorded_at,
                "rc": 0,
                "elapsed_s": round(time.monotonic() - t0, 3),
                "complete": True,
            }
            if isinstance(reply.get("usage"), Mapping):
                ev["usage"] = cast("JsonValue", dict(reply["usage"]))
            req_id = str(reply.get("_request_id") or reply.get("id") or "")
            if req_id:
                ev["request_id"] = req_id
            key_tier = str(reply.get("_key_tier") or "")
            if key_tier:
                ev["key_tier"] = key_tier
            resp_model = str(reply.get("_response_model") or reply.get("model") or "")
            if resp_model:
                ev["reported_model"] = resp_model
            sv_calls.append(ev)
            return reply
        except Exception as exc:
            sv_calls.append(
                _sv_failed_event(
                    f"single-vod-astra-{idx}",
                    review_cfg,
                    time.monotonic() - t0,
                    str(exc),
                    transport=cur_transport,
                )
            )
            raise

    if audio_slice_fn is not None and cpa_url and cpa_key:
        return audio_slice_fn, _sv_requester, ""
    missing: list[str] = []
    if audio_slice_fn is None:
        missing.append("cut/cut.mp4")
    if not cpa_url or not cpa_key:
        missing.append("CPA_BASE_URL/CPA_API_KEY (or GEMINI_API_KEY / OPENAI_API_KEY)")
    return None, None, f"S3_WIDE_UNAVAILABLE: no media remote configured and local prerequisites missing ({', '.join(missing)})"


def _sv_decision_rows(
    decided: Sequence[speaker_v8.SpeakerDecision],
    result: SingleVodClipResult,
) -> list[speaker_v8.SpeakerDecision]:
    out: list[speaker_v8.SpeakerDecision] = []
    tier = str(result.get("tier") or "")
    for d, row in zip(decided, result["rows"], strict=True):
        if d.get("source") == "维护者":
            out.append(cast(speaker_v8.SpeakerDecision, dict(d, speaker_confidence="高", speaker_why="维护者 标注")))
            continue
        spk = channel.HOST if row["speaker"] == channel.HOST else speaker_v8.GUEST_LABEL
        sv_host_prob = round(float((row.get("p_all") or {}).get(channel.HOST, 0.5)), 4)
        new_d = cast(
            speaker_v8.SpeakerDecision,
            dict(
                d,
                speaker=spk,
                host_prob=sv_host_prob,
                conf=round(sv_host_prob if spk == channel.HOST else 1.0 - sv_host_prob, 4),
                label_from="single_vod",
                speaker_confidence="高" if float(row.get("margin", 0.0)) >= 0.75 else "低",
                speaker_why=f"single-vod.v2 ({tier})",
            ),
        )
        if (row.get("review") or {}).get("verdict") == "ADOPT_SPEAKER":
            new_d["s3_wide_verdict"] = "ADOPT_SPEAKER"
        row_parts = row.get("parts")
        if row_parts:
            new_d["split"] = [
                {
                    "start_ms": int(p["start_ms"]),
                    "end_ms": int(p["end_ms"]),
                    "text": str(p["text"]),
                    "speaker": channel.HOST if p["speaker"] == channel.HOST else speaker_v8.GUEST_LABEL,
                }
                for p in row_parts
            ]
        out.append(new_d)
    return out


def _sv_feature_paths(ctx: Ctx) -> tuple[Path, Path | None] | None:
    from . import step4_single_vod

    chunks_feat = _local(ctx, step4_single_vod.CHUNKS_FEATURES)
    chunks_units_p = _local(ctx, "speaker/chunks-units.json")
    chunks_preds_p = _local(ctx, "speaker/chunks-pred.json")
    unit_feat = _local(ctx, step4_single_vod.UNIT_FEATURES)
    unit_units_p = _local(ctx, "speaker/units.json")
    if chunks_feat.is_file() and chunks_units_p.is_file():
        return chunks_feat, chunks_units_p
    if chunks_units_p.is_file() and chunks_preds_p.is_file():
        return None
    if unit_feat.is_file():
        return unit_feat, unit_units_p if unit_units_p.is_file() else None
    return None


def _sv_review_transport(
    ctx: Ctx,
    sv_calls: list[CpaEvent],
    review_cfg: SingleVodReviewRules,
    *,
    run_remote: RunRemoteFn = _run_remote,
) -> tuple[
    Callable[[Sequence[AstraRemoteJobItem]], Mapping[int, AstraRemoteCueResult]] | None,
    Callable[[int, int], str] | None,
    Callable[[responses_audio.Body], AstraReply] | None,
    str,
]:
    if _has_media_remote(ctx):
        return _sv_remote_batch_runner(ctx, sv_calls, review_cfg, run_remote=run_remote), None, None, ""
    if _is_local_unit_fixture(ctx):
        slice_fn, req_fn, unavail = _sv_local_test_hooks(ctx, sv_calls, review_cfg)
        return None, slice_fn, req_fn, unavail
    return None, None, None, "S3_WIDE_UNAVAILABLE: media-host remote adapter is not configured"


def _clip_chunks_open_nonhost_verified(clip_dir: Path) -> bool:
    """True when clip-level `speaker/chunks-pred.json` has scale-homogeneous open-set non-host chunks."""
    from . import collab_guests, lane_rules
    from .collab_regime_core import voice_min_chunks_for_window

    if collab_guests._watched_video(clip_dir):
        return False
    pred_path = clip_dir / collab_guests.VOICE_PREDS
    if not pred_path.is_file():
        return False
    try:
        raw = json.loads(pred_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    preds = raw.get("predictions") if isinstance(raw, Mapping) else None
    if not isinstance(preds, list):
        return False
    rows = [
        {str(k): float(v) for k, v in row["probs"].items() if isinstance(v, (int, float))}
        for row in preds
        if isinstance(row, Mapping) and row.get("ok") and isinstance(row.get("probs"), Mapping)
    ]
    rows = [probs for probs in rows if probs]
    if not rows:
        return False
    nonhost = sum(1 for probs in rows if probs.get(speaker_v8.HOST, 0.0) <= speaker_v8.GUEST_MAX_HOST_PROB)
    min_chunks = int(lane_rules.rules("collab_guests")["voice_min_chunks"])
    return nonhost >= voice_min_chunks_for_window(len(rows), False, min_chunks)


def _open_collab_audio_verified(ctx: Ctx) -> bool:
    """R2 / P8 acoustic corroboration guard for open-set (`guests == []`) Single-VOD inference.

    Named collabs (`len(guests) >= 1` or handwritten `len(participants) >= 2`) are already corroborated.
    Pure open-set sessions require independent acoustic non-host evidence (session `AUDIO_MULTI_OBSERVED`,
    clip `VOICE_CLUSTER`/`VOICE_CLUSTER_WEAK`/`OWNER_LABEL` in `presence.json`, or scale-homogeneous
    non-host voiceprint chunks in `speaker/chunks-pred.json`) so text-only guesses never leak paid audio AI.
    """
    from . import collab_guests, presence
    from .collab_regime_core import AudioSupportState
    from .config import participant_names

    if collab_guests._watched_video(ctx.clip_dir):
        return False
    if collab_guests._session_guests(ctx.session) or len(participant_names(ctx.session)) >= 2:
        return True
    ge = ctx.session.get("guest_evidence")
    if isinstance(ge, Mapping) and str(ge.get("audio_support") or "") == AudioSupportState.AUDIO_MULTI_OBSERVED.value:
        return True
    pdoc = presence._read(ctx.clip_dir, presence.PATH)
    acoustic_kinds = (presence.VOICE_CLUSTER, presence.VOICE_CLUSTER_WEAK, presence.OWNER_LABEL)
    if isinstance(pdoc, Mapping) and any(
        isinstance(ev, Mapping) and ev.get("kind") in acoustic_kinds for ev in (pdoc.get("evidence") or ())
    ):
        return True
    return _clip_chunks_open_nonhost_verified(ctx.clip_dir)


def _single_vod_skip_reason(ctx: Ctx) -> str | None:
    from . import presence
    from .step_io import linked_session

    if not linked_session(ctx.session) or presence.is_callin_clip(ctx.clip_dir):
        return "solo_or_callin_regime"
    if not _open_collab_audio_verified(ctx):
        return "open_collab_unverified_audio"
    return None


def _try_single_vod_infer(
    ctx: Ctx,
    decided: Sequence[speaker_v8.SpeakerDecision],
    final_cues: Sequence[TimedText],
    cl: object,
    *,
    run_remote: RunRemoteFn = _run_remote,
    feat_paths_fn: Callable[[Ctx], tuple[Path, Path | None] | None] | None = None,
) -> tuple[list[speaker_v8.SpeakerDecision] | None, list[CpaEvent]]:
    """Run standalone Single-VOD (N=1) inference when chunk or unit raw features are present."""
    from . import lane_rules, step4_single_vod

    skip_reason = _single_vod_skip_reason(ctx)
    if skip_reason is not None:
        spk_dir = ctx.clip_dir / "speaker"
        if spk_dir.is_dir():
            (spk_dir / "single_vod_result.json").write_text(
                json.dumps({"s3": False, "skipped_reason": skip_reason}, ensure_ascii=False),
                encoding="utf-8",
            )
        return None, []

    feat_paths = (feat_paths_fn or _sv_feature_paths)(ctx)
    if feat_paths is None:
        return None, []
    raw_path, units_path = feat_paths
    import numpy as np

    from .config import participant_names
    from .screen_subtitle_display import plain_text_of
    from .single_vod_speaker import SoloVoiceAnchor, pool_chunks_to_cues
    from .single_vod_types import CueInput, SingleVodHeadCfg, WitnessSegment

    try:
        with np.load(raw_path, allow_pickle=True) as z:
            emb_raw = np.asarray(z["emb"], dtype=np.float64)
            voice_raw = np.asarray(z["voice"], dtype=np.float64) if "voice" in z and z["voice"].size else None
            bre_raw = np.asarray(z["bre"], dtype=np.float64) if "bre" in z and z["bre"].size else None
            ok_raw = np.asarray(z["ok"], dtype=bool) if "ok" in z and z["ok"].size else None
            sv_raw = str(z["single_vod_json"].item()) if "single_vod_json" in z else ""
            head_cfg = json.loads(sv_raw) if sv_raw.strip() else None
            if isinstance(head_cfg, dict) and not head_cfg:
                head_cfg = None
            enr = np.asarray(z["host_enroll"], dtype=np.float64) if "host_enroll" in z and z["host_enroll"].size else None
        raw_units = json.loads(units_path.read_text(encoding="utf-8")).get("units", []) if units_path else None
    except Exception:  # noqa: BLE001
        return None, []
    if emb_raw.ndim != 2 or (head_cfg is None and enr is None):
        return None, []

    cues_in: list[CueInput] = [
        {
            "start_ms": int(round(float(c.get("start_s", 0.0)) * 1000)),
            "end_ms": int(round(float(c.get("end_s", 0.0)) * 1000)),
            "text": plain_text_of(str(c.get("text") or "")),
        }
        for c in final_cues
    ]
    subchunks_by_cue: list[tuple[list[tuple[int, int]], np.ndarray]] | None = None
    has_obs: np.ndarray | None = None
    if raw_units is not None and len(raw_units) == emb_raw.shape[0]:
        cue_spans_ms = [(int(c["start_ms"]), int(c["end_ms"])) for c in cues_in]
        chunk_spans_ms = [(int(u["s"]), int(u["e"])) for u in raw_units]
        ok_arr = ok_raw if ok_raw is not None else np.ones(emb_raw.shape[0], dtype=bool)
        emb, voice, bre, has_obs, subchunks_by_cue = pool_chunks_to_cues(
            cue_spans_ms, chunk_spans_ms, ok_arr, emb_raw, voice=voice_raw, bre=bre_raw
        )
    elif emb_raw.shape[0] == len(decided):
        emb, voice, bre = emb_raw, voice_raw, bre_raw
        if ok_raw is not None and len(ok_raw) == emb_raw.shape[0]:
            has_obs = ok_raw
    else:
        return None, []

    solo_anchor = SoloVoiceAnchor(host_emb=enr) if (head_cfg is None and enr is not None) else None
    typed_head_cfg = cast(SingleVodHeadCfg | None, head_cfg)
    parts = participant_names(ctx.session)
    clip_wit: dict[str, Sequence[WitnessSegment]] = {}
    segs_map = getattr(cl, "segments", None)
    if isinstance(segs_map, Mapping):
        for eng in ("moss", "mai"):
            segs = segs_map.get(eng)
            if segs:
                clip_wit[eng] = cast("Sequence[WitnessSegment]", segs)

    review_cfg = lane_rules.single_vod_review_rules()
    sv_calls: list[CpaEvent] = []
    remote_batch_fn, audio_slice_fn, requester, unavailable_err = _sv_review_transport(
        ctx, sv_calls, review_cfg, run_remote=run_remote
    )

    result = step4_single_vod.infer_clip(
        cues=cues_in,
        emb=emb,
        host=channel.HOST,
        participants=parts,
        voice=voice,
        bre=bre,
        has_obs=has_obs,
        head_cfg=typed_head_cfg,
        solo_anchor=solo_anchor,
        clip_witness_segments=clip_wit or None,
        subchunks_by_cue=subchunks_by_cue,
        entity_aliases=_sv_entity_aliases(parts),
        review_cfg=review_cfg,
        audio_slice_fn=audio_slice_fn,
        requester=requester,
        remote_batch_fn=remote_batch_fn,
        review_unavailable_error=unavailable_err,
        out_path=_local(ctx, f"speaker/{step4_single_vod.RESULT_FILENAME}"),
    )
    s3_status = result.get("s3_wide_status") or {}
    if s3_status.get("status") in ("degraded_unavailable", "degraded_partial"):
        err_msg = str(s3_status.get("error") or "S3_WIDE_UNAVAILABLE")
        LOGGER.warning("Single-VOD S3-Wide review %s: %s", s3_status.get("status"), err_msg)
        if not any(ev.get("rc") != 0 for ev in sv_calls):
            sv_calls.append(_sv_failed_event("single-vod-astra-unavailable", review_cfg, 0.0, err_msg))
    return _sv_decision_rows(decided, result), sv_calls
