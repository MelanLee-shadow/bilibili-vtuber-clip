"""Build a fresh screenshot/official-guest composition for review without adopting it."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from subprocess import TimeoutExpired
from uuid import uuid4

from PIL import Image

from .. import cover_layout_rotation
from ..title_cover_scoring import AXES, TEXT_ON_FACE_MAX_SHARE
from . import cover_blocks, cover_column, cover_guests, parallel, step6_cover
from .adapters import remote_python, root_script
from .config import participant_names
from .cover_pick import valid_box
from .cover_run import TEXT_TOO_LONG_RC
from .step_io import REMOTE_TOOLS, _render, _run_remote, _write_atomic, vision_fatal_detail


class LayoutRefused(ValueError):
    """Only a text/geometry refusal allows trying another eligible template."""

    def __init__(self, message, *, font_px=None, floor_px=None):
        super().__init__(message)
        self.font_px = font_px
        self.floor_px = floor_px


class RecompositionError(ValueError):
    """The source, tool or resulting pixels could not be verified."""


@dataclass(frozen=True)
class Recomposition:
    candidate_id: str
    rendered: dict
    artifacts: dict[str, Path]
    row: dict
    guest_receipt: dict
    evidence: dict


_ROUTE = "screenshot"
_FAMILIES = {"bodies", "portraits", "stacked", "split"}
_FILES = {"cover.png": "png", "cover.jpg": "jpg", "pre-overlay.png": "pre-overlay.png",
          "title-mask.png": "title-mask.png"}
_GUEST_KEYS = ("name", "asset_id", "sha256", "source_url")
_MODULES = ("cover_candidates.py", "pick_frame.py", "cover_vision.py", "agy_cli.py", "cover_face_crop.py",
            "cover_text_fit.py", "cover_layout.py", "cover_clock.py", "cover_fast_text.py", "veto.py",
            "cover_confirm.py", "cover_emote_layer.py", "cover_dead_panel.py", "cover_side.py",
            "cover_pack_guests.py", "cover_split.py", "cover_collab_layouts.py", "cover_pixel_audit.py", "cover_capacity.py",
            "cover_compose.py")
_GEOMETRY_REFUSALS = {
    "COLLAB_CLEAN_CROP_TOO_SMALL", "COLLAB_LAYOUT_REQUIRES_TWO_GUESTS", "PANEL_FRAME_TOO_SMALL_FOR_PANEL",
    "PANEL_HOST_FACE_OUTSIDE_FRAME_REACH", "BODY_REQUIRED", "BODY_SLOTS", "LINE_TOO_WIDE",
    "PUNCHLINE_TOO_WIDE", "WINDOW_CUTS_HEAD_OR_CHIN", "GUEST_FACE_OUTSIDE_SIDE",
}

# Keep the ordinary renderer, judge and their accounting. The launcher freezes only the selected
# inputs, prevents a second execution after a controller interruption, and saves calls on tool errors.
_LAUNCHER = """\
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
try:
    (root / "started").mkdir()
except FileExistsError:
    sys.exit(24)
calls = []
rc = 1
detail = ""
request_bytes = (root / "request.json").read_bytes()
try:
    request = json.loads(request_bytes)
    for relative, digest in request["tools"].items():
        if hashlib.sha256((root / relative).read_bytes()).hexdigest() != digest:
            raise ValueError("tool digest changed: " + relative)
    for relative, source, expected in request["copies"]:
        dest = root / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        if hashlib.sha256(dest.read_bytes()).hexdigest() != expected:
            raise ValueError("input digest changed: " + relative)
    job = request["job"]
    source_bytes = (root / "source-spec.json").read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != request["source_spec_sha256"]:
        raise ValueError("screenshot spec digest changed")
    source = json.loads(source_bytes)
    if source["frame"] != request["source_frame"]:
        raise ValueError("screenshot spec refers to a different source frame")
    source["frame"] = job["frame"]
    (root / "frame-spec.json").write_text(json.dumps(source), encoding="utf-8")
    (root / "job.json").write_text(json.dumps(job), encoding="utf-8")
    import cover_candidates

    def no_generation(*args, **kwargs):
        raise ValueError("unexpected image generation in review recomposition")

    cover_candidates.generate = no_generation
    calls = cover_candidates.CALLS
    rc = cover_candidates.main(["cover_candidates.py", str(root / "job.json")])
except Exception as exc:
    detail = f"{type(exc).__name__}: {exc}"[:400]
finally:
    result = root / "output/result.json"
    artifacts = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in result.parent.glob("screenshot.*")
                 if path.suffix in (".jpg", ".png")}
    receipt = {"rc": rc, "detail": detail, "calls": calls,
               "request_sha256": hashlib.sha256(request_bytes).hexdigest(),
               "artifacts": artifacts,
               "result_sha256": hashlib.sha256(result.read_bytes()).hexdigest() if result.is_file() else None}
    spare = root / "execution.json.part"
    spare.write_text(json.dumps(receipt), encoding="utf-8")
    os.replace(spare, root / "execution.json")
sys.exit(rc)
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _object(path: Path) -> dict:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise RecompositionError(f"REVIEW_RECOMPOSE_INVALID_JSON: {path.name}")
    return value


def _digest(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise RecompositionError("REVIEW_RECOMPOSE_MISSING_SHA256")
    return value


def _source_result(ctx, choice, row):
    """Tie the current cover to a successful, per-run screenshot result and its exact job."""
    previous = row.get("recomposition") or {}
    source_sha = _digest(previous.get("source_image_sha256") or row.get("source_image_sha256") or row.get("image_sha256"))
    shown = (ctx.clip_dir / "cover/cover.png").read_bytes()
    if _sha(shown) != row["image_sha256"] and not cover_blocks.is_written_cover(choice, shown):       # a step-6 blocks cover is the picture of record
        raise RecompositionError("REVIEW_RECOMPOSE_SELECTED_IMAGE_MISMATCH")
    root = ctx.clip_dir / "cover"
    matches = [
        (result, doc, candidate)
        for result in sorted((root / "cand").glob("result-screenshot*.json"))
        if re.fullmatch(r"result-screenshot(?:-r[1-9][0-9]*)?\.json", result.name)
        for doc in [_object(result)]
        for candidate in doc["rows"]
        if candidate.get("image_sha256") == source_sha and candidate["route"] == _ROUTE
    ]
    if len(matches) != 1:
        raise RecompositionError("REVIEW_RECOMPOSE_SCREENSHOT_LINEAGE_UNKNOWN")
    path, doc, origin = matches[0]
    base = _object(root / "job.json")
    job = _object(root / path.name.replace("result-", "job-", 1))
    group = path.stem.removeprefix("result-")
    frame_suffix = group.removeprefix("screenshot")
    if job["frame"] == base["frame"] or not frame_suffix:
        frame_suffix = ""
    rd = ctx.remote_dir
    if (job["frame"] != f"{rd}/cover/frame{frame_suffix}.png"
            or job["screenshot_spec"] != f"{rd}/cover/spec{frame_suffix}.json"
            or job["font"] != f"{rd}/cover/fonts/{Path(step6_cover.COVER_FONT_REMOTE).name}"
            or any(job[key] != base[key] for key in (
                "content_sha256", "guest_assets", "needed_on_cover", "font", "host_name", "judge_model",
                "fallback_model", "fallback_effort"))
            or doc["routes"] != [_ROUTE] or job["routes"] != [_ROUTE]
            or origin["status"] != "RENDERED" or origin["pixel_audit"]["status"] != "PASS"
            or origin.get("generation") or "游戏截图与官方头像" in origin.get("note", "")):
        raise RecompositionError("REVIEW_RECOMPOSE_SOURCE_JOB_MISMATCH")
    if (choice.get("source") == "imported" or choice.get("material_flag")
            or job["guest_boxes"] or job["source_guest_boxes_unknown"] is not False):
        raise RecompositionError("REVIEW_RECOMPOSE_UNVERIFIED_PACK_SCREENSHOT")
    return job, doc, origin, source_sha


def _assets(ctx, job, origin, lines, title, template, names):
    roster = cover_guests.roster(ctx, names, {"guest": job["source_guest_boxes"]}, lines, title=title)
    actual = origin["guests_on_cover"]
    required = job["needed_on_cover"]
    if (roster["source"] != "pack" or job["host_name"] != names[0]
            or not required or set(required) != set(roster["required"])
            or len(required) != len(actual) or {guest["name"] for guest in actual} != set(required)
            or origin.get("guest_assets_dropped")):
        raise RecompositionError("REVIEW_RECOMPOSE_GUEST_ROSTER_MISMATCH")
    # The original job may have carried both a body and avatar option; only the actual winner's bytes can be reused.
    manifest = cover_guests.load_manifest()
    people = {person["name"]: person for person in manifest["people"]}
    media_root = cover_guests.media_root(manifest)
    selected = []
    for guest in actual:
        identity = {key: guest[key] for key in _GUEST_KEYS}
        options = ([asset, *(asset.get("portrait_options") or [])] for asset in job["guest_assets"])
        matches = [asset for group in options for asset in group
                   if all(asset[key] == value for key, value in identity.items())]
        official = [asset for asset in people[guest["name"]]["assets"]
                    if asset["id"] == guest["asset_id"] and asset["sha256"] == guest["sha256"]
                    and asset["source_url"] == guest["source_url"]]
        if not matches or len(official) != 1:
            raise RecompositionError(f"REVIEW_RECOMPOSE_ASSET_LINEAGE_UNKNOWN: {guest['name']}")
        official, = official
        asset = matches[0]
        if (any(match["src"] != asset["src"] for match in matches)
                or asset["src"] != f"{media_root}/{official['file']}" or asset["kind"] != official["kind"]
                or not PurePosixPath(asset["src"]).is_absolute() or ".." in PurePosixPath(asset["src"]).parts):
            raise RecompositionError(f"REVIEW_RECOMPOSE_ASSET_PATH_MISMATCH: {guest['name']}")
        if template["pack_layout"] == "bodies" and (asset.get("portrait_only") or asset["kind"] in ("avatar", "face")):
            raise LayoutRefused(f"{template['template_id']} 的立绘位置不能复用 {guest['name']} 的头像")
        selected.append({k: v for k, v in asset.items() if k not in {"portrait_options", "recent_asset_ids"}})
    return roster, selected


def _tools() -> dict[str, Path]:
    if outdated := step6_cover.renderer_outdated(step6_cover.COVER_RENDERER):
        raise RecompositionError(f"COVER_RENDERER_OUTDATED: {outdated}")
    return {
        **{name: REMOTE_TOOLS / name for name in _MODULES}, **cover_blocks.skill_modules(step6_cover.COVER_RENDERER),
        "render_cover.py": step6_cover.COVER_RENDERER, "redraw_background.py": step6_cover.COVER_REDRAW,
        "styles.json": step6_cover.COVER_STYLES, "cover_style_rotation.py": step6_cover.COVER_ROTATION,
        "layouts.json": step6_cover.cover_layout_table(), "cover_layout_rotation.py": step6_cover.COVER_LAYOUT_ROTATION,
        f"fonts/{step6_cover.COVER_LATIN_FONT.name}": step6_cover.COVER_LATIN_FONT,
    }


def _fetch(transport, remote, path):
    """Publish a complete local download so interruption cannot leave a bogus reusable file."""
    temp = path.with_suffix(path.suffix + ".part")
    try:
        transport.get(remote, temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _build_request(ctx, job, doc, origin, source_sha, current_row, template, table, lines, title, column_rows,
                   history, session_history, allow_soft, names, roster, assets):
    tools = _tools()
    checks = {name: _sha(path.read_bytes()) for name, path in tools.items()}
    if table["table_sha256"] != checks["layouts.json"]:
        raise RecompositionError("REVIEW_RECOMPOSE_LAYOUT_TABLE_CHANGED")
    target = template["template_id"]
    if template not in table["templates"]:
        raise RecompositionError("REVIEW_RECOMPOSE_TEMPLATE_UNKNOWN")
    old_composition = current_row["spec"]["composition"]
    family = template["pack_layout"]
    old_family = "split" if old_composition == "split_panels" else old_composition.removeprefix("collab_")
    if (old_composition != "split_panels" and old_composition not in {f"collab_{kind}" for kind in _FAMILIES}
            or old_family not in _FAMILIES or family not in _FAMILIES or old_family == family):
        raise RecompositionError("REVIEW_RECOMPOSE_PACK_LAYOUT_UNCHANGED_OR_UNKNOWN")
    content_sha = _sha((ctx.clip_dir / "subs/final.srt").read_bytes())
    facts = {**origin["cover_layout"]["facts"], "lines": [], "before_cover_text": True}
    fresh, _, _ = cover_layout_rotation.order(table, facts, history, session_history, content_sha)
    if template not in fresh:
        raise LayoutRefused(f"{target} 对当前场次不新鲜或不适用")

    frame_sha = _digest(doc["frame_sha256"])
    font_sha = _digest(origin["pixel_audit"]["font_sha256"])
    old_audit = current_row["pixel_audit"]
    if old_audit["status"] != "PASS" or old_audit["font_sha256"] != font_sha:
        raise RecompositionError("REVIEW_RECOMPOSE_PREVIOUS_PIXEL_AUDIT_MISMATCH")
    # The on-host source spec belongs to the recorded screenshot job. Freeze its exact bytes before staging.
    source_spec = ctx.clip_dir / "cover/review-recompose" / "source" / f"{source_sha}.json"
    source_spec.parent.mkdir(parents=True, exist_ok=True)
    if not source_spec.exists():
        _fetch(ctx.adapters.remote, job["screenshot_spec"], source_spec)
    spec = _object(source_spec)
    if spec["frame"] != job["frame"]:
        raise RecompositionError("REVIEW_RECOMPOSE_SOURCE_SPEC_MISMATCH")
    spec_sha = _sha(source_spec.read_bytes())
    identity = {
        "source_image_sha256": source_sha, "prior_image_sha256": current_row["image_sha256"],
        "prior_background_rgb_sha256": _digest(old_audit["background_rgb_sha256"]),
        "source_frame": job["frame"], "frame_sha256": frame_sha, "source_spec_sha256": spec_sha,
        "font_sha256": font_sha, "tools": {**checks, "launcher.py": _sha(_LAUNCHER.encode())},
        "original_pack_layout": old_family, "pack_layout": family, "template_id": target,
        "title": title, "lines": list(lines), "column_rows": column_rows, "content_sha256": content_sha,
        "history": list(history), "session_history": list(session_history), "allow_soft": bool(allow_soft),
        "guests": assets, "original_job_sha256": _sha(_json(job)), "line_speakers": roster["line_speakers"],
    }
    # Tool or source drift must not turn a resumed operation of this same proposal into another call.
    attempt = _sha(_json({key: identity[key] for key in (
        "prior_image_sha256", "template_id", "title", "lines", "column_rows", "allow_soft")}))
    remote = f"{ctx.remote_dir}/cover/review-recompose/{attempt}"
    local = ctx.clip_dir / "cover/review-recompose" / attempt
    copies = [["frame.png", job["frame"], frame_sha], [f"fonts/{Path(job['font']).name}", job["font"], font_sha]]
    guests = []
    for idx, asset in enumerate(assets):
        file = f"guests/{idx}.png"
        copies.append([file, asset["src"], _digest(asset["sha256"])])
        guests.append({**asset, "src": f"{remote}/{file}"})
    review_job = dict(job, routes=[_ROUTE], out=f"{remote}/output", work=f"{remote}/work", result="result.json",
                      frame=f"{remote}/frame.png", screenshot_spec=f"{remote}/frame-spec.json",
                      font=f"{remote}/{copies[1][0]}", renderer=f"{remote}/render_cover.py",
                      redraw=f"{remote}/redraw_background.py", layouts=f"{remote}/layouts.json",
                      styles=f"{remote}/styles.json", guest_assets=guests, host_asset=None, emote=None, fans_emote=False,
                      layout_reuse_only=True, layout_target=target, layout_accept_soft=bool(allow_soft),
                      template_history=list(history), template_session_history=list(session_history),
                      lines=list(lines), column_rows=cover_column.rows_of(lines, column_rows, job["rules"]) or [],
                      line_speakers=roster["line_speakers"], content_sha256=content_sha,
                      judge_question=_render("cover_judge.md", title=title, lines=" / ".join(lines),
                                             participants=json.dumps(names, ensure_ascii=False), identity=job["identity"])
                      + "\n一个人只应出现一次；发现重复的脸、人物残件或多余的人，拒绝 clean_layers 和 identity。")
    # the Latin font is shipped beside the cover font (fonts/ of the tools), where the renderer looks for it
    request = {**identity, "job": review_job, "copies": copies, "source_frame": job["frame"]}
    return attempt, local, remote, request, tools, source_spec


def _execute(ctx, attempt, local, remote, request, tools, source_spec, cpa_calls):
    transport = ctx.adapters.remote
    local.mkdir(parents=True, exist_ok=True)
    sent = local / "request.json"
    request_bytes = _json(request)
    if sent.is_file():
        if sent.read_bytes() != request_bytes:
            raise RecompositionError("REVIEW_RECOMPOSE_STAGED_REQUEST_CHANGED")
    else:
        launcher = local / "launcher.py"
        launcher.write_text(_LAUNCHER, encoding="utf-8")
        staging = local / "staging.json"
        staging.write_bytes(request_bytes)
        for name, path in {**tools, "launcher.py": launcher, "source-spec.json": source_spec,
                           "request.json": staging}.items():
            transport.put(path, f"{remote}/{name}")
        _write_atomic(sent, request_bytes.decode("utf-8"))

    execution = local / "execution.json"
    result = None
    if not execution.is_file():
        # A revoked/lost controller can reattach, but the media-host launcher creates its own start marker once.
        cmd = remote_python(f"{remote}/launcher.py {remote}")
        try:
            with parallel.slot(provider="cpa"):
                result = _run_remote(ctx, f"s9-cover-recompose-{attempt[:12]}-{uuid4().hex[:8]}",
                                     root_script(cmd, env=["cpa"], owned=remote, recursive=True), timeout=3600)
        except (OSError, RuntimeError, TimeoutExpired) as exc:
            raise RecompositionError(f"REVIEW_RECOMPOSE_EXECUTION_UNCONFIRMED: {type(exc).__name__}") from exc
        try:
            _fetch(transport, f"{remote}/execution.json", execution)
        except (OSError, RuntimeError) as exc:
            raise RecompositionError(f"REVIEW_RECOMPOSE_RECEIPT_MISSING: rc={result.rc} ({attempt})") from exc
    receipt = _object(execution)
    if receipt["request_sha256"] != _sha(request_bytes):
        raise RecompositionError("REVIEW_RECOMPOSE_EXECUTION_MISMATCH")
    calls = step6_cover.cover_candidate_calls({"calls": receipt["calls"]})
    existing = {event["call_id"] for event in cpa_calls}
    for call in calls:
        call["call_id"] = f"review-recompose-{attempt[:16]}-{call['call_id']}"
        if call["call_id"] not in existing:
            cpa_calls.append(call)
    if any(c["kind"] != "vision" for c in receipt["calls"]):
        raise RecompositionError("REVIEW_RECOMPOSE_UNEXPECTED_MODEL_CALL")
    rc = receipt["rc"]
    if result and result.rc not in (rc, 24):
        raise RecompositionError("REVIEW_RECOMPOSE_EXECUTION_EXIT_MISMATCH")
    if rc not in (0, TEXT_TOO_LONG_RC):
        raise RecompositionError(f"REVIEW_RECOMPOSE_TOOL_FAILED_RC{rc}: {receipt['detail']}")
    if result and (fatal := vision_fatal_detail(result.stdout + "\n" + result.stderr)):
        raise RecompositionError(fatal)
    path = local / "result.json"
    if not path.is_file():
        _fetch(transport, f"{remote}/output/result.json", path)
    if _sha(path.read_bytes()) != receipt["result_sha256"]:
        raise RecompositionError("REVIEW_RECOMPOSE_RESULT_DIGEST_MISMATCH")
    doc = _object(path)
    if doc["calls"] != receipt["calls"] or doc["frame_sha256"] != request["frame_sha256"] or doc["routes"] != [_ROUTE]:
        raise RecompositionError("REVIEW_RECOMPOSE_RESULT_SOURCE_MISMATCH")
    return doc, receipt


def _match_row(doc, request):
    row, = doc["rows"]
    target = request["template_id"]
    if row["id"] != _ROUTE or row["route"] != _ROUTE or row.get("generation") or row.get("guest_assets_dropped"):
        raise RecompositionError("REVIEW_RECOMPOSE_RESULT_MATERIAL_MISMATCH")
    if row.get("status") != "RENDERED":
        failure = row["failure"].split("；", 1)[0]
        prefix, _, detail = failure.partition(f": {target}: ")
        detail = detail.removeprefix("GUESTS_DO_NOT_FIT:")
        below_preferred = re.fullmatch(r"punch_below_floor: (\d+)px < (\d+)px", detail)
        text_fit = below_preferred or "PIXEL_AUDIT_TEXT_ON_FACE" in detail or (
            detail.startswith("RENDER_REFUSED:") and
            (re.fullmatch(r"RENDER_REFUSED: \d+px < \d+px", detail)
             or any(message in detail for message in ("最多只能放到", "脸周围放不下文字", "压到脸或要保留的画面", "超过 9 字"))))
        if prefix == "LAYOUT_INAPPLICABLE" and "COVER_LAYOUT_MISMATCH: " in detail:
            raise LayoutRefused(row["failure"])  # the renderer's ink-position verdict: this template does not apply
        if ((prefix == "LAYOUT_TEXT_REFUSED" and (detail.startswith(("字数：", "封面字没有拆成竖列")) or text_fit))
                or (prefix == "LAYOUT_INAPPLICABLE" and (detail in _GEOMETRY_REFUSALS
                    or detail.startswith(("人物：", "做法：", "底图未确认为主播小窗或缺席的游戏画面",
                                         "嘉宾头像离文字区太远"))))):
            measured = ([int(value) for value in below_preferred.groups()] if below_preferred else (None, None))
            raise LayoutRefused(row["failure"], font_px=measured[0], floor_px=measured[1])
        raise RecompositionError(f"REVIEW_RECOMPOSE_RENDER_FAILED: {row['failure']}")
    spec, render, layout = row["spec"], row["render"], row["cover_layout"]
    job, family = request["job"], request["pack_layout"]
    if family == "bodies":
        if (spec["frame"] not in (job["frame"], f"{job['work']}/clean-frame.png")
                or {layer["src"] for layer in spec["stickers"]} != {asset["src"] for asset in job["guest_assets"]}):
            raise RecompositionError("REVIEW_RECOMPOSE_LAYER_INPUT_MISMATCH")
    elif spec["frame"] != f"{job['work']}/screenshot.{'panels' if family == 'split' else family}.png":
        raise RecompositionError("REVIEW_RECOMPOSE_LAYOUT_BACKGROUND_MISMATCH")
    tried = layout["tried"]
    recrops = layout.get("recrop_attempts") or []
    valid_tries = (tried == [target] and not layout.get("recropped")) or (
        len(tried) > 1 and all(tid == target for tid in tried) and layout.get("recropped")
        and len(recrops) == len(tried) and recrops[-1].get("result") == "通过"
        and recrops[-1].get("framing") == layout.get("framing"))
    if (doc["layouts"][_ROUTE] != layout or not valid_tries
            or layout["template_id"] != target or render["template_id"] != target
            or layout["table_sha256"] != request["tools"]["layouts.json"]
            or spec["composition"] != ("split_panels" if family == "split" else f"collab_{family}")
            or render["composition"] != spec["composition"]
            or row["crop_plan"]["layout"] != family
            or render["layout"] != layout["text"]
            or "游戏截图与官方头像" in row["note"]):
        raise RecompositionError("REVIEW_RECOMPOSE_LAYOUT_RECEIPT_MISMATCH")
    punch = row["punch_font_size"]
    if (type(punch) is not int or punch != max(render["sizes"]) or punch != layout["punch_px"]
            or punch < 120 or (punch < layout["punch_floor_px"] and not request["allow_soft"])
            or layout.get("fallback") not in (None, "punch_below_floor")):
        raise RecompositionError("REVIEW_RECOMPOSE_FONT_SIZE_RECEIPT_MISMATCH")
    expected_lines = request["job"]["column_rows"] if layout["rows"] == "column" else [
        {"text": line} for line in request["lines"]]
    if [line["text"] for line in spec["lines"]] != [line["text"] for line in expected_lines]:
        raise RecompositionError("REVIEW_RECOMPOSE_TEXT_MISMATCH")
    return row


def _check_people(row, request, names, roster, choice):
    verdict = row.get("verdict")
    if row.get("judge_error") or not isinstance(verdict, dict) or any(not isinstance(verdict.get(axis), dict) for axis in AXES):
        raise RecompositionError("REVIEW_RECOMPOSE_PICTURE_JUDGE_UNAVAILABLE")
    guests = row["guests_on_cover"]
    if ([{k: guest[k] for k in _GUEST_KEYS} for guest in guests]
            != [{k: guest[k] for k in _GUEST_KEYS} for guest in request["guests"]]):
        raise RecompositionError("REVIEW_RECOMPOSE_GUEST_ASSET_MISMATCH")
    protected = [row.get("face_measured"), *[guest["face"] for guest in guests]]
    measured_guests = row.get("guest_faces_measured") or [row.get("guest_face_measured")]
    checked_face = verdict.get("face_judge")
    if (measured_guests != protected[1:] or not all(valid_box(box) for box in (*protected, checked_face))
            or not all(valid_box(box) for box in verdict["keep"])
            or not _intersection(protected[0], checked_face)
            or any(_intersection(a, b) for i, a in enumerate(protected) for b in protected[i+1:])):
        raise RecompositionError("REVIEW_RECOMPOSE_UNMEASURED_OR_OVERLAPPING_FACES")
    if set(verdict["people"].get("present") or []) != {names[0], *roster["required"]}:
        raise RecompositionError("REVIEW_RECOMPOSE_PICTURE_PEOPLE_VETO")
    plan = {"participants": names, "roster": roster, "recent": choice["recent"],
            "peers": {"peers": request["job"]["peers"], "names": request["job"]["peer_names"]}}
    scored_rows, eligible = step6_cover._scored_rows([row], plan)
    scored, = scored_rows
    if eligible != [_ROUTE]:
        raise RecompositionError(f"REVIEW_RECOMPOSE_PICTURE_VETO: {scored['score']['vetoes']}")
    return scored, [*protected, checked_face, *verdict["keep"]]


def _intersection(a, b):
    return max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))


def _read_artifacts(ctx, local, remote, request, row, protected, receipt):
    paths = {name: local / name for name in _FILES}
    for name, path in paths.items():
        output_name = f"screenshot.{_FILES[name]}"
        if not path.is_file():
            _fetch(ctx.adapters.remote, f"{remote}/output/{output_name}", path)
        if _sha(path.read_bytes()) != receipt["artifacts"][output_name]:
            raise RecompositionError(f"REVIEW_RECOMPOSE_ARTIFACT_DIGEST_MISMATCH: {name}")
    audit = row["pixel_audit"]
    if (audit["status"] != "PASS" or audit["font_sha256"] != request["font_sha256"]
            or _sha(paths["cover.png"].read_bytes()) != row["image_sha256"]
            or audit["background_rgb_sha256"] == request["prior_background_rgb_sha256"]):
        raise RecompositionError("REVIEW_RECOMPOSE_PIXEL_AUDIT_MISMATCH_OR_UNCHANGED_BACKGROUND")
    for name, mode, key in (("cover.png", "RGB", "final_rgb_sha256"),
                            ("pre-overlay.png", "RGB", "background_rgb_sha256"),
                            ("title-mask.png", "L", "mask_pixel_sha256")):
        with Image.open(paths[name]) as source:
            image = source.convert(mode)
            if image.size != (1920, 1080) or _sha(image.tobytes()) != audit[key]:
                raise RecompositionError(f"REVIEW_RECOMPOSE_ARTIFACT_MISMATCH: {name}")
            if mode == "L":
                for x1, y1, x2, y2 in protected:
                    area = (x2-x1) * (y2-y1)
                    if area - image.crop((x1, y1, x2, y2)).histogram()[0] > area * TEXT_ON_FACE_MAX_SHARE:
                        raise LayoutRefused("RENDER_REFUSED: 文字压到脸上，需缩短或换构图")
    with Image.open(paths["cover.jpg"]) as jpg:
        if jpg.format != "JPEG" or jpg.size != (1920, 1080):
            raise RecompositionError("REVIEW_RECOMPOSE_JPEG_MISMATCH")
    return paths


def render(ctx, *, choice, row, template, table, lines, title, column_rows, history, session_history,
           cpa_calls, allow_soft=False) -> Recomposition:
    """Build one eligible alternate. The caller owns locking, textual review and adoption."""
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", ctx.remote_dir) or ".." in PurePosixPath(ctx.remote_dir).parts:
        raise RecompositionError("REVIEW_RECOMPOSE_INVALID_REMOTE_DIRECTORY")
    try:
        job, doc, origin, source_sha = _source_result(ctx, choice, row)
        names = participant_names(ctx.session)
        if names != choice["participants"]:
            raise RecompositionError("REVIEW_RECOMPOSE_PARTICIPANTS_CHANGED")
        roster, assets = _assets(ctx, job, origin, lines, title, template, names)
        attempt, local, remote, request, tools, source_spec = _build_request(
            ctx, job, doc, origin, source_sha, row, template, table, lines, title, column_rows, history,
            session_history, allow_soft, names, roster, assets)
        doc, receipt = _execute(ctx, attempt, local, remote, request, tools, source_spec, cpa_calls)
        candidate = _match_row(doc, request)
        scored, protected = _check_people(candidate, request, names, roster, choice)
        paths = _read_artifacts(ctx, local, remote, request, candidate, protected, receipt)
        candidate_id = f"review-recompose-{attempt[:24]}"
        scored.update(id=candidate_id, final_path=f"{candidate_id}.jpg")
        guests = {"source": roster["source"], "present": roster["present"], "mentioned": roster["mentioned"],
                  "needed_on_cover": roster["needed_on_cover"], "actually_visible": cover_guests.visible(scored, names[0]),
                  "missing": roster["missing"], "not_visible": [],
                  "on_cover": [{k: guest[k] for k in _GUEST_KEYS} for guest in candidate["guests_on_cover"]]}
        render_record = candidate["render"]
        evidence = {k: request[k] for k in ("source_image_sha256", "prior_image_sha256", "source_frame",
                                            "frame_sha256", "source_spec_sha256", "original_job_sha256", "tools",
                                            "original_pack_layout", "pack_layout", "template_id")}
        evidence.update(attempt=attempt, image_sha256=candidate["image_sha256"], pixel_audit=candidate["pixel_audit"],
                        execution={key: receipt[key] for key in ("request_sha256", "result_sha256", "artifacts")},
                        judge=candidate["verdict"], model_calls=[c for c in cpa_calls
                                                               if c["call_id"].startswith(f"review-recompose-{attempt[:16]}-")])
        measured = [{**line, "size": size, "layout": render_record["layout"]}
                    for line, size in zip(render_record["measured_lines"], render_record["sizes"], strict=True)]
        return Recomposition(candidate_id, {"lines": list(lines), "image_sha256": candidate["image_sha256"],
                              "pixel_audit": candidate["pixel_audit"], "spec": candidate["spec"], "rendered": measured,
                              "selection": render_record["style_selection"], "template_id": request["template_id"],
                              "punch_floor_px": candidate["punch_floor_px"], "route": _ROUTE},
                             paths, scored, guests, evidence)
    except (LayoutRefused, RecompositionError):
        raise
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise RecompositionError(f"REVIEW_RECOMPOSE_EVIDENCE_UNAVAILABLE: {type(exc).__name__}: {exc}") from exc
