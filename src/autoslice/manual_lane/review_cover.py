"""Adopt review cover words, including an audited alternate composition when needed."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import sys

from . import cover_import, cover_layout_feedback, judge_reuse, title_acceptance, writing_canon
from .adapters import remote_python
from .config import participant_names
from . import cover_blocks, review_cover_layout
from .cover_thumb import write_cover
from .runner import StepOutcome
from .step6_cover import cover_line
from .written_cover_review import cover_record
from .step_io import (REMOTE_TOOLS, _ask_cpa, _cpa_ok, _fail, _json_from_text, _local, _log,
                      _run_remote, _write_atomic, failure_line)

NOT_APPLIED = "REVIEW_COVER_NOT_APPLIED"


def _pending_path(ctx):
    return ctx.clip_dir / "cover/review-cover-pending.json"


def _version():
    from .auto_run import deployed_version

    return deployed_version()


def _pending(ctx):
    path = _pending_path(ctx)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    # A new, successfully produced cover or an owner-imported one supersedes a failed proposal.
    image = ctx.clip_dir / "cover/cover.png"
    if cover_import.imported_cover(ctx) is not None or (
        data["status"] == "failed" and image.is_file()
        and ctx.state.step("title_cover").get("status") == "DONE"
        and (ctx.state.step("title_cover").get("at") != data["title_cover_at"]
             or "title_cover" in (ctx.state.data.get("rewind") or {}).get("steps", []))
        and hashlib.sha256(image.read_bytes()).hexdigest() != data["image_sha256"]
    ):
        path.unlink()
        return None
    version = _version() if data["status"] == "failed" else ""
    if version and version != data["version"]:
        data.update(status="active", version=version)
        _write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))
        retry = ctx.state.data.get("cover_retry") or {}
        if not retry.get("active") and retry.get("review_text_used"):
            with ctx.state.lock:
                retry["review_reuse_only"] = True
                ctx.state.save()
    return data


def pending_guard(ctx, *, active=False):
    """Refuse to finish an unresolved review, including after a restart or a package rebuild."""
    if (ctx.state.data.get("cover_retry") or {}).get("pending_by") == "review":
        from .cover_rewind import resume
        return resume(ctx)
    pending = _pending(ctx)
    if pending and (active or pending["status"] == "failed"):
        retry = ctx.state.data.get("cover_retry") or {}
        if (active and retry.get("active") and pending["status"] == "failed"
                and "title_cover" in (ctx.state.data.get("rewind") or {}).get("steps", [])
                and ctx.state.step("title_cover").get("status") == "DONE"
                and str(pending.get("detail") or "").startswith(("RECENT_REPEAT_FORCED", "COVER_FACE_EVIDENCE_MISSING"))):
            from .cover_rewind import request
            return request(ctx, str(pending["detail"]) + "；重做后封面未变化", by="package", pending=pending)
        reason = NOT_APPLIED if pending["status"] == "failed" else "REVIEW_COVER_INCOMPLETE"
        return _fail(reason, pending.get("detail") or "复审封面修改尚未完成，不封存", cpa=pending.get("cpa", []))
    return None


def resumed_review(ctx):
    pending = _pending(ctx)
    if pending and pending["status"] == "active" and pending.get("review_call"):
        return {**pending["review_call"], "cached": True}
    retry = ctx.state.data.get("cover_retry") or {}
    if retry.get("active") and retry.get("review_call"):
        return {**retry["review_call"], "cached": True}
    return None


def _stop(ctx, changed, detail, process=(), *, retryable=False):
    pending = _pending(ctx)
    pending.update(status="active" if retryable else "failed", detail=detail, cpa=changed["cpa"])
    _write_atomic(_pending_path(ctx), json.dumps(pending, ensure_ascii=False, indent=2))
    if detail.startswith(("RECENT_REPEAT_FORCED", "COVER_FACE_EVIDENCE_MISSING")):
        from .cover_rewind import request
        return request(ctx, detail, by="review", cpa=changed["cpa"], process=process, pending=pending)
    return _fail(NOT_APPLIED, detail, cpa=changed["cpa"], process=process)


def with_prior_calls(outcome, calls):
    outcome.cpa = [*calls, *outcome.cpa]
    return outcome


def _ask_mend(ctx, call_id, prompt, problem, cpa_calls, *, cache_only=False, rejected_out=None):
    """One bounded answer using the step-6 format gate; rejected answers count as this attempt."""
    if cache_only:
        from .step_io import _cpa_cache_path, _cpa_settings_of
        model, effort, tokens, _ = _cpa_settings_of("cover-text-fix")
        cache = _cpa_cache_path(ctx, prompt, effort=effort, model=model, max_output_tokens=tokens)
        try:
            record = json.loads(cache.read_text(encoding="utf-8"))
            value = _json_from_text(record["response_text"])
            if not _cpa_ok(record) or problem(value):
                raise ValueError("cached rewrite is not valid")
        except (OSError, ValueError, TypeError, KeyError):
            return None, ["先前改写没有可复用的缓存；原有预算已用完"], False
        cpa_calls.append(_log({**record, "call_id": call_id, "cached": True, "cache_path": str(cache)}))
        return value, [], False
    record = _ask_cpa(ctx, call_id, prompt, purpose="cover-text-fix", max_attempts=1, transport_tries=1,
                      accepts=lambda value: f"COVER_TEXT_SHAPE ({found})" if (found := problem(value)) else "")
    logged = _log(record)
    rejected = logged.get("rejected_answers") or []
    if rejected:
        logged["tolerated"] = True
    cpa_calls.append(logged)
    if rejected:
        if rejected_out is not None:
            path = ctx.clip_dir / "cpa" / f"{call_id}.rejected-{rejected[-1]['attempt']}.completion.txt"
            try:
                rejected_out.append(_json_from_text(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass  # the format refusal remains authoritative even when its completion cannot be recovered
        return None, [f"改写格式未通过：{item['reason']}" for item in rejected], False
    if not _cpa_ok(record):
        return None, [failure_line(record)], True
    return _json_from_text(record["response_text"]), [], False


def _transaction_dir(ctx):
    return ctx.clip_dir / "cover/review-transaction"


def finish(ctx):
    """Discard this step's recovery copy after the rewind request has been saved."""
    root = _transaction_dir(ctx)
    if root.exists():
        shutil.rmtree(root)
    _pending_path(ctx).unlink(missing_ok=True)


def recover(ctx):
    """An interrupted application is replayed from the exact files seen by the review."""
    root = _transaction_dir(ctx)
    marker = root / "pending.json"
    if not marker.exists():
        return
    entries = json.loads(marker.read_text(encoding="utf-8"))
    for index, entry in enumerate(entries):
        target = ctx.clip_dir / entry["path"]
        if entry["exists"]:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / str(index), target)
        else:
            target.unlink(missing_ok=True)
    shutil.rmtree(root)


def _begin(ctx, chosen, added=None):
    ids = list(dict.fromkeys([chosen, *([added] if added else [])]))
    if any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in ids):
        raise ValueError("invalid selected cover id")
    root = _transaction_dir(ctx)
    root.mkdir(parents=True, exist_ok=True)
    paths = ["cover/cover.png", "cover/spec.json", "cover/cand/choose.json", "title/candidates.json",
             "title/title.txt", "title/accepted.json",
             *(f"cover/cand/{value}.{suffix}" for value in ids for suffix in ("png", "jpg", "pre-overlay.png", "title-mask.png"))]
    entries = []
    for index, rel in enumerate(paths):
        path = ctx.clip_dir / rel
        exists = path.is_file()
        if exists:
            shutil.copyfile(path, root / str(index))
        entries.append({"path": rel, "exists": exists})
    _write_atomic(root / "pending.json", json.dumps(entries, ensure_ascii=False))


def _chosen_input(ctx):
    """Match the chosen image to its original candidate result, including a superseded retry's image."""
    cand = ctx.clip_dir / "cover/cand"
    choice = json.loads((cand / "choose.json").read_text(encoding="utf-8"))
    chosen = choice["chosen"]
    if not isinstance(chosen, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", chosen):
        raise ValueError("invalid selected cover id")
    candidate = (cand / f"{chosen}.png").read_bytes()
    shown = (ctx.clip_dir / "cover/cover.png").read_bytes()
    if not cover_blocks.is_written_cover(choice, shown, candidate):     # what step 6 (or the review) recorded it wrote, not a guess by file name
        raise ValueError("selected candidate and cover.png differ")
    digest = hashlib.sha256(candidate).hexdigest()
    previous = choice.get("review_render") or {}
    if previous.get("image_sha256") == hashlib.sha256(shown).hexdigest() and previous.get("spec") and previous.get("pixel_audit"):
        return choice, previous
    matches = []
    for path in sorted(cand.glob("result-*.json")):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        matches.extend(row for row in result.get("rows", [])
                       if row.get("image_sha256") == digest and row.get("spec") and row.get("pixel_audit"))
    if len(matches) != 1:
        raise ValueError(f"cannot identify one selected render spec for {chosen} ({len(matches)} matches)")
    return choice, matches[0]


def _kept_published_cover(ctx):
    if not ctx.state.data.get("revised_from"):
        return False
    path = ctx.clip_dir / "cover/cand/choose.json"
    if not path.is_file():
        return False
    choice = json.loads(path.read_text(encoding="utf-8"))
    return choice.get("source") == "imported" and choice.get("decided_by") == "修订沿用已发布的封面"


def review_asked(pending):
    """Why the review asked for the new cover text, in its own words: the sentences of its review_md about the cover.
    Every rewrite of the review's lines gets them with the rendering reasons, so shortening the lines keeps what the
    review changed them for.  (926880, the channel's request;
    a rewrite told only 「字太多」 and 「不能和旧字相同」 may give the same ending away in other words."""
    call = (pending or {}).get("review_call") or {}
    try:
        review_md = str(_json_from_text(call.get("response_text") or "").get("review_md") or "")
    except (ValueError, AttributeError):
        return ""
    return "".join(s for s in re.split(r"(?<=[。！？\n])", review_md) if "封面" in s).strip()[:400]


class CoverTitleTooSmall(ValueError):
    """The selected picture is unchanged but its text cannot meet the font-size floor."""


class CoverFaceEvidenceMissing(ValueError):
    """An old precomposed cover does not retain enough face evidence for a safe review render."""


class CoverLayoutInapplicable(ValueError):
    """The renderer's own ink-position layout (render_cover.actual_layout) is not the requested template's side: the
    template does not apply to this picture. Step 6 reads the same verdict as LAYOUT_INAPPLICABLE and moves to the
    next template with the same words; the review does the same instead of rewriting the text or stopping."""


class CoverCapacityUnusable(CoverLayoutInapplicable):
    """The composition's text area on this picture holds no punch line (cover_layout_feedback.unusable): the same
    verdict, the same next step as an inapplicable layout, and never COVER_TITLE_TOO_SMALL."""


LAYOUT_MISMATCH = re.compile(r"COVER_LAYOUT_MISMATCH: requested=\w+ actual=\w+")


def _render_applicable(ctx, lines, options, process, **kwargs):
    """Render on the current target; while the renderer finds the ink on another side, try the next fresh template."""
    tried = getattr(ctx, "_review_layout_inapplicable", set())
    ctx._review_layout_inapplicable = tried
    while True:
        try:
            return _choose_and_check(ctx, lines, **kwargs)
        except CoverLayoutInapplicable as exc:
            tried.add(ctx._review_layout_target)
            how = "按文字区容量判定" if isinstance(exc, CoverCapacityUnusable) else "渲染器按墨迹落点判定"
            process.append(f"构图 {ctx._review_layout_target} 不适用（{how}）：{exc}")
            rest = [o["template_id"] for o in options if o["template_id"] not in tried]
            if not rest:
                raise
            ctx._review_layout_target = rest[0]
            process.append(f"改试未近期使用的构图 {ctx._review_layout_target}（同一封面字）")


def _review_spec(row):
    """Keep the selected background but use individually measured faces for its text zones."""
    from .cover_pick import valid_box

    spec = dict(row["spec"])
    host = row.get("face_measured")
    if not valid_box(host):
        return spec
    guests = row.get("guest_faces_measured") or [row.get("guest_face_measured")]
    verdict = row.get("verdict") or {}
    faces = [face for face in [*guests, *(verdict.get("keep") or [])] if valid_box(face)]
    host, protected, free = cover_layout_feedback._capacity_tool().face_text_zones(host, faces, spec.get("keep") or [])
    spec.update(face=host, keep=protected, free_text_zones=free)
    return spec


def _protected_faces(row, spec):
    from .cover_pick import valid_box

    verdict = row.get("verdict") or {}
    faces = [spec.get("face"), *(spec.get("keep") or []), *(row.get("protected_faces") or []),
             row.get("face_measured"), row.get("guest_face_measured"), *(row.get("guest_faces_measured") or []),
             verdict.get("face"), verdict.get("face_judge"), *(verdict.get("keep") or [])]
    unique = []
    for face in faces:
        if face is None:
            continue
        if not valid_box(face):
            raise ValueError("selected cover has an invalid protected face")
        if face not in unique:
            unique.append(face)
    if not unique:
        raise ValueError("selected cover has no protected face")
    return unique


def _choose_and_check(ctx, lines, *, allow_soft=False, title=None, cpa_calls=None):
    """The layout choice again for the changed words, then the one post-render check (review_cover_layout)."""
    return review_cover_layout.choose_and_check(sys.modules[__name__], ctx, lines, allow_soft=allow_soft, title=title, cpa_calls=cpa_calls)


def _render(ctx, lines, *, allow_soft=False, title=None, cpa_calls=None):
    """Render to separate files; do not replace the current image until all checks pass."""
    choice, row = _chosen_input(ctx)
    table, template, spec = cover_layout_feedback.review_template(ctx)
    column_rows = getattr(ctx, "_review_column_rows", None) or spec.get("lines")
    cap = cover_layout_feedback.capacity(template, table, spec)
    if why := cover_layout_feedback.unusable(cap):
        raise CoverCapacityUnusable(why)
    if why := cover_layout_feedback.text_problem(cap, lines, column_rows):
        raise CoverTitleTooSmall(f"{why}；{cover_layout_feedback.describe(template, table, spec)}")
    composition = spec.get("composition")
    family = template.get("pack_layout")
    target_composition = "split_panels" if family == "split" else f"collab_{family}"
    if family and composition != target_composition:
        from . import review_cover_recompose

        if title is None or cpa_calls is None:
            raise ValueError("review recomposition requires the judged title and call ledger")
        try:
            result = review_cover_recompose.render(
                ctx, choice=choice, row=row, template=template, table=table, lines=lines, title=title,
                column_rows=column_rows, history=ctx._review_history, session_history=ctx._review_session_history,
                cpa_calls=cpa_calls, allow_soft=allow_soft)
        except review_cover_recompose.LayoutRefused as exc:
            if LAYOUT_MISMATCH.search(str(exc)):
                raise CoverLayoutInapplicable(LAYOUT_MISMATCH.search(str(exc)).group(0)) from exc
            size = f"font_px={exc.font_px} floor_px={exc.floor_px}: " if exc.font_px is not None else ""
            raise CoverTitleTooSmall(size + str(exc)) from exc
        for name, source in result.artifacts.items():
            shutil.copyfile(source, _local(ctx, f"cover/review-render/{name}"))
        rendered = dict(result.rendered, source_image_sha256=result.evidence["source_image_sha256"],
                        recomposition=result.evidence, _recompose=result)
        rendered["protected_faces"] = _protected_faces(result.row, rendered["spec"])
        rendered["face_measured"] = result.row.get("face_measured")
        rendered["guest_faces_measured"] = result.row.get("guest_faces_measured") or [result.row.get("guest_face_measured")]
        return choice, rendered, result.artifacts["cover.png"].read_bytes()
    base_job = json.loads((ctx.clip_dir / "cover/job.json").read_text(encoding="utf-8"))
    rd = ctx.remote_dir
    out = f"{rd}/cover/review-render"
    if not (row.get("render") or {}).get("style_id"):
        raise ValueError("selected cover has no recorded text style")
    from src.autoslice.title_cover_scoring import TEXT_ON_FACE_MAX_SHARE

    job = {"spec": spec, "lines": lines, "style_id": (row.get("render") or {}).get("style_id"),
           "selected_layout": (row.get("render") or {}).get("layout"),
           "protected_faces": _protected_faces(row, spec), "max_face_cover_share": TEXT_ON_FACE_MAX_SHARE,
           "background_rgb_sha256": row["pixel_audit"]["background_rgb_sha256"],
           "font_sha256": row["pixel_audit"].get("font_sha256"),
           "punch_floor_px": row.get("punch_floor_px") or base_job["rules"]["punch_floor_px"],
           "renderer": base_job["renderer"], "styles": base_job["styles"], "font": base_job["font"],
           "content_sha256": base_job["content_sha256"], "out": out}
    if base_job.get("frame") and base_job.get("screenshot_spec"):
        job["source_frame_job"] = {key: base_job.get(key) for key in ("frame", "screenshot_spec", "source_person_boxes", "source_guest_boxes")}
        if (row.get("route") or choice.get("chosen")) in ("screenshot", "emote") and not spec.get("composition"):
            from .cover_pick import valid_box
            job["source_guest_faces"] = [face for face in (row.get("guest_faces_measured") or [row.get("guest_face_measured")])
                                         if valid_box(face)]
    original_id = (row.get("render") or {}).get("template_id") or (row.get("cover_layout") or {}).get("template_id")
    if (original_id and original_id != template["template_id"]) or spec.get("layout") not in (template["text"], "auto"):
        job["target_layout"] = template["text"]
        job["punch_floor_px"] = table["punch_floor_px"]
    preferred_floor = job["punch_floor_px"]
    if switched := getattr(ctx, "_review_glyph_fonts", None):
        job["spec"] = {**spec, "glyph_fonts": list(switched)}
    if allow_soft:
        job["punch_floor_px"] = cap["font_min_px"]
    if template["rows"] == "column":
        job["column_rows"] = column_rows
    local_job = _local(ctx, "cover/review-render/job.json")
    local_job.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx.adapters.remote.put(local_job, f"{out}/job.json")
    for name in ("review_cover_render.py", "cover_pixel_audit.py", "cover_side.py", "cover_compose.py"):
        ctx.adapters.remote.put(REMOTE_TOOLS / name, f"{rd}/cover/{name}")
    script = remote_python(f"{shlex.quote(rd + '/cover/review_cover_render.py')} {shlex.quote(out + '/job.json')}")
    result = _run_remote(ctx, "s9-cover-render", script, timeout=600)
    if result.rc:
        output = (result.stdout + result.stderr).strip()
        diagnostic = result.stderr.strip() or result.stdout.strip()
        last_line = diagnostic.splitlines()[-1] if diagnostic else ""
        if re.fullmatch(r"(?:ValueError: )?COVER_FACE_EVIDENCE_MISSING(?::[^\n]*)?", last_line):
            raise CoverFaceEvidenceMissing(last_line)
        if re.fullmatch(r"(?:ValueError: )?COVER_TITLE_TOO_SMALL(?::[^\n]*)?", last_line):
            raise CoverTitleTooSmall(last_line)
        if LAYOUT_MISMATCH.fullmatch(last_line.removeprefix("SystemExit: ")):
            raise CoverLayoutInapplicable(last_line.removeprefix("SystemExit: "))
        raise ValueError(f"selected cover rerender failed: {output[-400:]}")
    for name in ("result.json", "cover.png", "cover.jpg", "pre-overlay.png", "title-mask.png"):
        ctx.adapters.remote.get(f"{out}/{name}", _local(ctx, f"cover/review-render/{name}"))
    rendered = json.loads((ctx.clip_dir / "cover/review-render/result.json").read_text(encoding="utf-8"))
    image = (ctx.clip_dir / "cover/review-render/cover.png").read_bytes()
    if rendered.get("lines") != lines or rendered.get("image_sha256") != hashlib.sha256(image).hexdigest():
        raise ValueError("rerender output does not match the requested words and image")
    audit = rendered.get("pixel_audit") or {}
    if audit.get("status") != "PASS" or audit.get("background_rgb_sha256") != job["background_rgb_sha256"]:
        raise ValueError("rerender pixel audit or selected background does not match")
    if not rendered.get("rendered"):
        raise ValueError("review rerender has no measured text")
    if job.get("target_layout") and any(line.get("layout") != job["target_layout"] for line in rendered.get("rendered") or []):
        raise ValueError("review rerender did not use the requested layout")
    rendered["punch_floor_px"] = preferred_floor
    rendered["template_id"] = template["template_id"]
    rendered["protected_faces"] = job["protected_faces"]
    rendered["face_measured"] = spec.get("face")
    rendered["guest_faces_measured"] = spec.get("keep") or []
    selected = next((item for item in choice.get("rows") or [] if item.get("id") == choice["chosen"]), {})
    rendered["route"] = row.get("route") or selected.get("route") or choice["chosen"]
    rendered["source_image_sha256"] = (row.get("source_image_sha256") or (row.get("recomposition") or {}).get("source_image_sha256")
                                        or row["image_sha256"])
    return choice, rendered, image


def _write_receipt(ctx, prepared, prior, lines):
    title_acceptance.write(ctx.clip_dir, prepared["title"], prepared["by"], prepared["judge"],
                           cover_lines=lines, objections=prior.get("objections") or (),
                           involved=prior.get("involved"), retitle_evidence=prior.get("retitle_evidence"),
                           reviewer=prior.get("reviewer"), review_reason=prior.get("review_reason"), atomic=True)


def _judge_kept_title(ctx, lines, numbered, cpa_calls, process, attempt):
    """Keep a current accepted title's verdict; judge only the changed cover text."""
    from . import title_authority
    from .step6_title import merge_judge_fallbacks, title_current, title_judge

    current = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip()
    if problem := title_acceptance.problem(ctx.clip_dir, title=current):
        return _fail(title_acceptance.NOT_ACCEPTED, problem, cpa=cpa_calls, process=process)
    if title_acceptance.stale(ctx.clip_dir, title_authority.judge_authorities()):
        refreshed = title_current(ctx, cpa_calls)
        if isinstance(refreshed, StepOutcome):
            return refreshed
        if refreshed:
            process.append(refreshed)
    prior = title_acceptance.load_receipt(ctx.clip_dir).receipt
    if prior is None:
        return _fail(title_acceptance.NOT_ACCEPTED, "标题过判记录不可用", cpa=cpa_calls, process=process)
    note = "标题输入未变，不重判；沿用过判记录"
    if note not in process:
        process.append(note)
    judged = title_judge(ctx, f"review-title-judge-cover-{attempt}", numbered, current, lines, cpa_calls, writing=False,
                         exaggeration_support=title_acceptance.support_of_receipt(prior, current))
    if isinstance(judged, StepOutcome):
        return judged
    old = prior.get("judge")
    if isinstance(old, dict):
        merged = {**old, "cover": judged["cover"]}
        if fallback := merge_judge_fallbacks(old, judged):
            merged["fallback_models"] = fallback
    else:
        merged = {"cover": judged["cover"]}
    return {"title": current, "by": prior["by"], "judge": merged}, judge_reuse.cover_failures(judged)


def prompt_capacity(ctx):
    """Tell the review writer the same fresh template that its subsequent rerender will use."""
    if cover_import.imported_cover(ctx) is not None:
        return ""
    ctx._review_layout_target = None
    try:
        table, options = cover_layout_feedback.review_order(ctx, participant_names(ctx.session))
    except (OSError, ValueError, KeyError) as exc:
        return f"\n封面构图容量无法读取（{type(exc).__name__}）；不要假定改字后可放下。"
    if not options:
        if untried := getattr(ctx, "_review_layout_untried", []):
            return f"\n新鲜构图 {'、'.join(untried)} 需要重新合成人物；当前复审不能尝试，封面改字会停下。"
        if unfit := getattr(ctx, "_review_layout_unfit", None):
            return f"\n这一帧上构图 {'、'.join(unfit)} 的文字区都放不下笑点；封面改字会回第 6 步换裁切或构图。"
        return "\n没有未近期使用的可用构图；封面改字会停下。"
    ctx._review_layout_target = options[0]["template_id"]
    _, _, spec = cover_layout_feedback.review_template(ctx)
    return "\n复审封面预定构图：" + cover_layout_feedback.describe(options[0], table, spec)


@judge_reuse.scoped(review=True)
def apply(ctx, fixes, changed, title_fix, *, review_call=None):
    from .step6_title import cover_batch_lock

    with cover_batch_lock(ctx):
        return _apply(ctx, fixes, changed, title_fix, review_call=review_call)


def _apply(ctx, fixes, changed, title_fix, *, review_call=None):
    """Judge the new pair, rerender its selected picture, then update the review's inputs."""
    from .step6_title import (COVER_TEXT_FIXES, _cover_lines_ok, _cover_words, _mend_problem,
                              cover_lines_on_cover, cover_text_problems, title_inputs)

    recover(ctx)
    pending = _pending(ctx)
    if pending and pending["status"] == "failed":
        return pending_guard(ctx)
    title = pending["title"] if pending else str(fixes.get("title") or "").strip()
    proposal = pending["proposal"] if pending else fixes.get("cover")
    if proposal is None:
        changed["title"] = title_fix(ctx, title, changed["skipped"], changed["cpa"])
        return
    valid_type = isinstance(proposal, list) and all(isinstance(s, str) for s in proposal)
    lines = [cover_line(s) for s in proposal] if valid_type else []
    prior_lines = cover_lines_on_cover(ctx) or []
    if valid_type and lines == prior_lines and not pending:
        changed["title"] = title_fix(ctx, title, changed["skipped"], changed["cpa"])
        return
    if not pending and _kept_published_cover(ctx):
        changed["skipped"].append("cover fix not applied: 修订沿用已发布的封面，不替换")
        changed["title"] = title_fix(ctx, title, changed["skipped"], changed["cpa"])
        return
    if pending:
        for key in ("subtitles", "speakers"):
            changed[key] = max(changed[key], pending["prior_changes"][key])
    else:
        pending = {"status": "active", "proposal": proposal, "title": title,
                   "version": _version(),
                   "title_cover_at": ctx.state.step("title_cover").get("at"),
                   "prior_changes": {key: changed[key] for key in ("subtitles", "speakers")},
                   "review_call": ({**_log(review_call), "response_text": review_call["response_text"]}
                                   if review_call else None),
                   "image_sha256": hashlib.sha256((ctx.clip_dir / "cover/cover.png").read_bytes()).hexdigest()}
        _write_atomic(_pending_path(ctx), json.dumps(pending, ensure_ascii=False, indent=2))
    base = list(lines) if valid_type else [json.dumps(proposal, ensure_ascii=False)]
    names = participant_names(ctx.session)
    ctx._review_layout_target = None
    ctx._review_column_rows = None
    ctx._review_layout_inapplicable = set()
    try:
        _, options = cover_layout_feedback.review_order(ctx, names)
    except (OSError, ValueError, KeyError) as exc:
        return _stop(ctx, changed, f"不能确定复审封面的新鲜构图：{exc}；不封存")
    if not options:
        if untried := getattr(ctx, "_review_layout_untried", []):
            return _stop(ctx, changed, f"REVIEW_LAYOUT_RECOMPOSE_REQUIRED：新鲜构图 {'、'.join(untried)} 需要重新合成人物，当前复审未尝试；不封存")
        if unfit := getattr(ctx, "_review_layout_unfit", None):
            return _stop(ctx, changed, f"RECENT_REPEAT_FORCED：这一帧上构图 {'、'.join(unfit)} 的文字区都放不下笑点；不封存")
        return _stop(ctx, changed, "RECENT_REPEAT_FORCED：没有可用的未近期使用构图；不封存")
    ctx._review_layout_target = options[0]["template_id"]
    track, numbered, subtitles = title_inputs(ctx, names)
    prior = title_acceptance.load_receipt(ctx.clip_dir).receipt or {}
    found, process, soft, last_render_refusal = [], [], [], None
    if unfit := getattr(ctx, "_review_layout_unfit", None):
        process.append(f"这一帧上文字区放不下笑点的构图不试、不花改写：{'、'.join(unfit)}")
    last_before = list(lines)
    why = [] if valid_type else ["封面字必须是字符串行组成的列表"]
    for attempt in range(COVER_TEXT_FIXES + 1):
        if not why:
            try:
                lines, canon_note = writing_canon.settle_cover(
                    ctx, lines, changed["cpa"], call_id=f"review-writing-canon-cover-{attempt}")
            except writing_canon.WritingCanonFailed as exc:
                changed["cpa"].extend(exc.cpa)
                return _stop(ctx, changed, f"规范写法未完成：{exc.detail}；不封存", process, retryable=True)
            if attempt:
                lines = _cover_words(ctx, track, names, lines)
                table, template, spec = cover_layout_feedback.review_template(ctx)
                if problem := cover_layout_feedback.rewrite_problem(
                        cover_layout_feedback.capacity(template, table, spec), lines, last_before, ctx._review_column_rows):
                    why.append(problem)
            if not _cover_lines_ok(lines):
                why.append(_mend_problem()({"cover_lines": lines}) or "封面字行形状或字数超限")
            if lines:
                why.extend(cover_text_problems(ctx, lines, subtitles))
            if lines == prior_lines:
                why.append("改写后与复审要求更换的旧封面字相同，不能保留原字")
        if not why:
            prepared, judgments, skipped = {}, [], []
            title_changed = title_fix(ctx, title, skipped, changed["cpa"], prepared=prepared,
                                      cover_override=lines, judgments=judgments)
            if any(s.startswith("review title not judged") for s in skipped):
                return _stop(ctx, changed, "标题和封面判官没有给出结论：" + "；".join(skipped), process, retryable=True)
            title_why = judge_reuse.title_failures(judgments[-1]) if judgments else []
            if title_why:
                changed["skipped"].append("review title fails the skill judge: " + "；".join(title_why))
                skipped = []
                title = ""  # The proposed title failed; keep step 6's title for all subsequent cover attempts.
            elif judgments:
                why = judge_reuse.cover_failures(judgments[-1])
            if title_changed:
                prepared["by"] = "review"
            elif not why:
                kept = _judge_kept_title(ctx, lines, numbered, changed["cpa"], process, attempt)
                if isinstance(kept, StepOutcome):
                    if kept.reason == title_acceptance.NOT_ACCEPTED:
                        return kept
                    return _stop(ctx, changed, f"封面判官没有给出结论：{kept.note}", process, retryable=True)
                prepared, why = kept
            if not why:
                changed["skipped"].extend(skipped)
                try:
                    choice, rendered, image = _render_applicable(ctx, lines, options, process, title=prepared["title"],
                                                                 cpa_calls=changed["cpa"])
                    break
                except CoverFaceEvidenceMissing as exc:
                    return _stop(ctx, changed, f"COVER_FACE_EVIDENCE_MISSING：{exc}", process)
                except CoverLayoutInapplicable:
                    if untried := getattr(ctx, "_review_layout_untried", []):
                        return _stop(ctx, changed, f"REVIEW_LAYOUT_RECOMPOSE_REQUIRED：新鲜构图 {'、'.join(untried)} 需要重新合成人物，当前复审未尝试；不封存", process)
                    return _stop(ctx, changed, "RECENT_REPEAT_FORCED：新鲜构图按渲染器的墨迹落点均不适用；不封存", process)
                except CoverTitleTooSmall as exc:
                    why = [f"COVER_TITLE_TOO_SMALL：字太多或行太长，需改短；{exc}；各行字数 {[len(x) for x in lines]}"]
                    last_render_refusal = (list(lines), ctx._review_column_rows, prepared, title_changed, canon_note)
                    if match := re.search(r"font_px=(\d+)\s+floor_px=", str(exc)):
                        soft.append((int(match.group(1)), ctx._review_layout_target, list(lines), ctx._review_column_rows,
                                     prepared, title_changed, canon_note))
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    return _stop(ctx, changed, f"封面重渲或像素审核失败：{exc}；不封存", process)
        found.extend(x for x in why if x not in found)
        process.append(f"复审封面未通过（{' / '.join(lines)}）：{'；'.join(why)}")
        retry_state = ctx.state.data.get("cover_retry") or {}
        cache_only = bool(retry_state.get("review_reuse_only") and not retry_state.get("active")
                          and retry_state.get("review_text_used", 0) >= COVER_TEXT_FIXES)
        if attempt == COVER_TEXT_FIXES or (retry_state.get("review_text_used", 0) >= COVER_TEXT_FIXES and not cache_only):
            if last_render_refusal:
                lines, ctx._review_column_rows, prepared, title_changed, canon_note = last_render_refusal
                for option in options[1:]:
                    if option["template_id"] in getattr(ctx, "_review_layout_inapplicable", ()):
                        continue
                    ctx._review_layout_target = option["template_id"]
                    process.append(f"改试未近期使用的构图 {ctx._review_layout_target}：{options[0]['template_id']} 上改短字仍放不下"
                                   f"（实际各行字数 {[len(x) for x in lines]}，容量见上一条），才换构图")
                    try:
                        choice, rendered, image = _choose_and_check(ctx, lines, title=prepared["title"], cpa_calls=changed["cpa"])
                        break
                    except CoverFaceEvidenceMissing as exc:
                        return _stop(ctx, changed, f"COVER_FACE_EVIDENCE_MISSING：{exc}", process)
                    except (CoverTitleTooSmall, CoverLayoutInapplicable) as exc:
                        process.append(f"构图 {ctx._review_layout_target} 未通过：{exc}")
                        if match := re.search(r"font_px=(\d+)\s+floor_px=", str(exc)):
                            soft.append((int(match.group(1)), ctx._review_layout_target, list(lines), ctx._review_column_rows,
                                         prepared, title_changed, canon_note))
                    except (OSError, ValueError, KeyError, RuntimeError) as exc:
                        return _stop(ctx, changed, f"封面重渲或像素审核失败：{exc}；不封存", process)
                else:
                    if untried := getattr(ctx, "_review_layout_untried", []):
                        return _stop(ctx, changed, f"REVIEW_LAYOUT_RECOMPOSE_REQUIRED：新鲜构图 {'、'.join(untried)} 需要重新合成人物，当前复审未尝试；不封存", process)
                    if soft and max(soft, key=lambda item: item[0])[0] >= cover_layout_feedback._renderer().MIN_PUNCH:
                        size, ctx._review_layout_target, lines, ctx._review_column_rows, prepared, title_changed, canon_note = max(soft, key=lambda item: item[0])
                        process.append(f"新鲜构图未达优选字号；采用 {ctx._review_layout_target} 的 {size}px（达到硬下限）")
                        try:
                            choice, rendered, image = _choose_and_check(ctx, lines, allow_soft=True, title=prepared["title"], cpa_calls=changed["cpa"])
                            break
                        except CoverFaceEvidenceMissing as exc:
                            return _stop(ctx, changed, f"COVER_FACE_EVIDENCE_MISSING：{exc}", process)
                        except (OSError, ValueError, KeyError, RuntimeError) as exc:
                            return _stop(ctx, changed, f"封面重渲或像素审核失败：{exc}；不封存", process)
                    return _stop(ctx, changed, f"RECENT_REPEAT_FORCED：新鲜构图均未通过：{'；'.join(found)}；不封存", process)
                break
            return _stop(ctx, changed, f"复审封面改写 {COVER_TEXT_FIXES} 次仍未通过：{'；'.join(found)}；不封存", process)
        reasons = [*found, *([f"复审要求改封面字的原因（改写后仍要做到）：{asked}"] if (asked := review_asked(pending)) else []),
                   f"第 {attempt + 1} 次改写；刚被拒的字：{' / '.join(lines) or '（无有效行）'}",
                   "若原因涉及多行或排版，可同时调整两行、增减行数，避免单行改写死锁。"]
        try:
            table, template, spec = cover_layout_feedback.review_template(ctx)
            last_before = list(lines)
            if not cache_only:
                with ctx.state.lock:
                    budget = ctx.state.data.setdefault("cover_retry", {})
                    budget["review_text_used"] = budget.get("review_text_used", 0) + 1
                    ctx.state.save()
            answer, invalid, unavailable = cover_layout_feedback.mend(
                ctx, f"review-cover-text-fix-{attempt + 1}", title=title or (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip(),
                base=base, previous=last_before, context=numbered, reasons=reasons, template=template, table=table, spec=spec,
                cpa_calls=changed["cpa"], cache_only=cache_only)
        except (OSError, ValueError, KeyError) as exc:
            return _stop(ctx, changed, f"封面构图容量不可用：{exc}；不封存", process)
        if unavailable:
            return _stop(ctx, changed, f"封面字改写没有完成：{'；'.join(invalid)}；不封存", process, retryable=True)
        if invalid:
            why = invalid
            continue
        lines, why = [cover_line(x) for x in answer["cover_lines"]], []
        ctx._review_column_rows = answer.get("column_rows")
        process.append(f"复审封面第 {attempt + 1} 次改写：{cover_layout_feedback.rewrite_diff(last_before, lines)}")
    recomposition = rendered.pop("_recompose", None)
    previous_chosen = choice["chosen"]
    _begin(ctx, previous_chosen, recomposition.candidate_id if recomposition else None)
    candidates_path = ctx.clip_dir / "title/candidates.json"
    candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
    candidates["cover_lines"] = lines
    choice["cover_lines"] = lines
    if recomposition:
        from .cover_pick import candidate_record

        choice["chosen"] = recomposition.candidate_id
        choice.setdefault("rows", []).append(candidate_record(recomposition.row))
        choice["selected"] = {"id": recomposition.candidate_id, "reason": "复审后重新合成并核验", "thumb": None,
                              "thumb_all_failed": False}
        choice["fallback_choice"] = None
        choice.setdefault("model_calls", []).extend(
            {"call": call.get("call_id"), "kind": call.get("kind"), "model": call.get("model"),
             "elapsed_s": call.get("elapsed_s")} for call in recomposition.evidence.get("model_calls", []))
    choice["review_render"] = {"image_sha256": rendered["image_sha256"], "pixel_audit": rendered["pixel_audit"],
                               "selected_before_review": previous_chosen, "spec": rendered["spec"],
                               "route": rendered.get("route") or (recomposition.row["route"] if recomposition else previous_chosen),
                               "protected_faces": rendered["protected_faces"],
                               "face_measured": rendered.get("face_measured"),
                               "guest_faces_measured": rendered.get("guest_faces_measured") or [],
                               "source_image_sha256": rendered["source_image_sha256"],
                               "render": {"style_id": (rendered.get("selection") or {}).get("style_id"),
                                          "layout": (rendered.get("rendered") or [{}])[-1].get("layout"),
                                          "template_id": rendered["template_id"]},
                               "punch_floor_px": rendered["punch_floor_px"]}
    if recomposition:
        choice["review_render"]["recomposition"] = recomposition.evidence
    measured = rendered.get("rendered") or []
    punch = max(measured, key=lambda line: line["size"]) if measured else None
    fallback = "punch_below_floor" if punch and punch["size"] < rendered["punch_floor_px"] else None
    previous_row = next((item for item in choice.get("rows") or [] if item.get("id") == previous_chosen), {})
    previous_facts = (previous_row.get("cover_layout") or {}).get("facts")
    layout_receipt = dict((recomposition.row.get("cover_layout") if recomposition else None)
                          or {"template_id": rendered["template_id"], "skipped": []}, fallback=fallback)
    if previous_facts and not recomposition:
        layout_receipt["facts"] = previous_facts
    for row in choice.get("rows", []):
        if row.get("id") == choice["chosen"]:
            row["pixel_audit"] = rendered["pixel_audit"]
            row["cover_layout"] = layout_receipt
            if punch:
                row["punch_px"] = punch["size"]
            break
    layout_changed = False
    if punch and (route := candidates.get("cover_route")) and route.get("chosen"):
        layout_changed = route["chosen"].get("template_id") != rendered["template_id"]
        route["chosen"]["punch_font_size"] = punch["size"]
        route["chosen"].update(template_id=rendered["template_id"], layout=punch.get("layout"),
                               cover_layout=layout_receipt)
        if recomposition:
            from .step6_cover import cover_composition_key

            image_row = recomposition.row
            picture = image_row.get("render") or {}
            route["chosen"].update(id=recomposition.candidate_id, route=image_row["route"], score=image_row["score"],
                                   style_id=picture.get("style_id"), host_side=picture.get("host_side"),
                                   colors=picture.get("colors"), main_emote=None,
                                   composition_key=cover_composition_key(image_row["route"], picture, None, route.get("brief")))
            route["guests"] = recomposition.guest_receipt
            route.setdefault("candidates", []).append({"id": recomposition.candidate_id, "route": image_row["route"],
                                                      "status": image_row["status"], "score": image_row["score"],
                                                      "note": "复审重新合成并核验"})
        if layout_changed:
            process.append("复审改换构图，已从原实片帧与核验的嘉宾素材重新合成并审核" if recomposition
                           else "复审改换文字构图时沿用原底图和裁切；人物未重新合成")
            from .step6_cover import utc_now_iso
            route["at"] = utc_now_iso()
    checked = rendered.pop("_checked", None)
    write_cover(ctx.clip_dir / "cover/cover.png", image, checked)
    choice["cover"] = cover_record(image, "review", f"{choice['chosen']}.png", checked, (rendered.get("selection") or {}).get("glyph"))
    cover_blocks.record_review_layout(choice, rendered)       # the blocks of step 6 are no longer this cover's words
    (ctx.clip_dir / "cover/cand" / f"{choice['chosen']}.png").write_bytes(image)
    for name in ("cover.jpg", "pre-overlay.png", "title-mask.png"):
        suffix = "jpg" if name == "cover.jpg" else name
        (ctx.clip_dir / "cover/cand" / f"{choice['chosen']}.{suffix}").write_bytes(
            (ctx.clip_dir / "cover/review-render" / name).read_bytes())
    (ctx.clip_dir / "cover/spec.json").write_text(json.dumps(rendered["spec"], ensure_ascii=False, indent=2), encoding="utf-8")
    (ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    candidates_path.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_receipt(ctx, prepared, (title_acceptance.load_receipt(ctx.clip_dir).receipt or prior) if not title_changed else prepared, lines)
    if layout_changed:
        from . import cover_scope
        cover_scope.note(ctx, route)
    if title_changed:
        (ctx.clip_dir / "title/title.txt").write_text(prepared["title"] + "\n", encoding="utf-8")
    changed["title"], changed["cover"] = title_changed, True
    changed.setdefault("cover_notes", []).extend([*process, *getattr(ctx, "_review_blocks_notes", []), canon_note])
