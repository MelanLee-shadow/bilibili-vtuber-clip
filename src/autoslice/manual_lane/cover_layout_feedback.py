"""Plan a cover composition and send a renderer refusal to the existing local mend."""

from __future__ import annotations

import hashlib
import importlib.util
import re
from functools import lru_cache

from .. import cover_layout_rotation
from . import title_authority
from .lane_rules import rules
from .step_io import REMOTE_TOOLS, _render


@lru_cache(maxsize=1)
def _capacity_tool():
    spec = importlib.util.spec_from_file_location("manual_lane_cover_capacity", REMOTE_TOOLS / "cover_capacity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _renderer(styled=False):
    """The renderer the step uses (step6_cover.COVER_RENDERER, read each call: tests point it elsewhere); `styled`:
    with the style table the media host installs, which only the diagonal capacity reads (tilts, strokes)."""
    from .step6_cover import COVER_RENDERER, COVER_STYLES

    return _load_renderer(str(COVER_RENDERER), str(COVER_STYLES) if styled else None)


@lru_cache(maxsize=4)
def _load_renderer(path, styles):
    spec = importlib.util.spec_from_file_location("manual_lane_cover_renderer_for_capacity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if styles:
        module.install_table(module.load_styles(styles))
    return module


def capacity(template, table, spec=None):
    renderer = _renderer(styled=template["text"] == "diagonal")
    return _capacity_tool().capacity(renderer, table, template, rules("cover"), spec)


def describe(template, table, spec=None):
    return _capacity_tool().describe(capacity(template, table, spec))


def prepare(ctx, names):
    """Freeze the history and initial text-independent template order under the cover lock."""
    from . import cover_guests
    from .step6_cover import _lane_covers, cover_layout_table

    table = cover_layout_rotation.load_table(cover_layout_table())
    covers = _lane_covers(ctx)
    history = [cover.get("template_id") for cover in covers]
    session = [cover.get("template_id") for cover in covers if cover.get("recording_date") == ctx.session.get("recording_date")]
    digest = hashlib.sha256((ctx.clip_dir / "subs/final.srt").read_bytes()).hexdigest()
    roster = cover_guests.roster(ctx, names, None, [])
    primary = "panels" if roster["source"] == "pack" else "together" if roster["needed_on_cover"] else "solo"
    ordered, second = [], []
    for people in dict.fromkeys((primary, "solo", "together", "panels")):
        facts = {"people": people, "lines": [], "column_rows": True, "fans_emote": False, "watching": False,
                 "small_game_host": True, "guest_line": False, "before_cover_text": True}
        fresh, recent, _ = cover_layout_rotation.order(table, facts, history, session, digest)
        ordered.extend(item for item in fresh if item["template_id"] not in {x["template_id"] for x in ordered})
        second.extend(recent)
    second = cross_stream_recent(table, covers, ctx.session.get("recording_date"), second, {x["template_id"] for x in ordered})
    tiers = {**{t["template_id"]: 1 for t in ordered}, **{t["template_id"]: 2 for t in second}}
    return {"table": table, "templates": ordered + second, "fresh_count": len(ordered), "tiers": tiers, "index": 0,
            "history": history, "session_history": session}


def cross_stream_recent(table, covers, date, recent, taken):
    """The second tier (U608 admin 12-03): compositions the last covers of OTHER streams used, tried with the free
    pictures before any generated one (§6 封面先用免费候选，不合格才出 1 张 AI 图; a repeat alone is no reason to pay).
    Still left out: a family this stream used among the recent covers or its last covers (§6 同场不雷同), and the family
    of the channel's cover just before this one (covers with the text above and the person below came one after another in the channel).  `covers`:
    the earlier covers, oldest first (template_id, recording_date)."""
    family = {t["template_id"]: t.get("family", t["template_id"]) for t in table["templates"]}
    n, m = int(table["recent_covers"]), int(table["session_recent_covers"])
    mine = [c.get("template_id") for c in covers if c.get("recording_date") == date]
    used = [*(mine[-m:] if m else []), *[c.get("template_id") for c in (covers[-n:] if n else [])
                                         if c.get("recording_date") == date]]
    if covers:
        used.append(covers[-1].get("template_id"))
    blocked = {family[h] for h in used if h in family}
    out = []
    for item in recent:
        if family[item["template_id"]] not in blocked and item["template_id"] not in taken | {x["template_id"] for x in out}:
            out.append(item)
    return out


TIER_NAMES = {1: "第一档：新鲜构图配免费画面", 2: "第二档：跨场近期用过的构图配免费画面", 3: "第三档：AI 图"}


def tier_record(ctx, template_id, generated):
    """Which tier the chosen cover came from, for choose.json, the route record and PROCESS (U608 admin 12-03)."""
    intent = getattr(ctx, "_cover_layout_intent", None)
    template_tier = ((intent or {}).get("tiers") or {}).get(template_id)
    tier = 3 if generated else template_tier
    if tier is None:
        return None
    return {"tier": tier, "name": TIER_NAMES[tier], "template_id": template_id, "template_tier": template_tier}


def current(intent):
    return intent["templates"][intent["index"]] if intent["index"] < len(intent["templates"]) else None


def writer_instruction(ctx):
    intent = getattr(ctx, "_cover_layout_intent", None)
    template = current(intent) if intent else None
    return ("\n\n## 本片先定的封面构图\n" + describe(template, intent["table"])
            + "按这个容量写封面字；字不够放时可缩短、换行，不改故事事实。" if template else "")


def free_failure(cover, rows):
    """A text/layout refusal goes back before starting any paid picture route."""
    from .step6_cover_types import CoverRenderResult

    if any(row.get("status") == "RENDERED" for row in rows):
        return None
    reasons = [str(row.get("failure") or "") for row in rows]
    text = [reason for reason in reasons if reason.startswith("LAYOUT_TEXT_REFUSED:")]
    geometry = [reason for reason in reasons if reason.startswith("LAYOUT_INAPPLICABLE:")]
    if not text and not geometry:
        text = [run.note for run in cover.runs if run.rc == 23]
    if not text and not geometry:
        return None
    code = "COVER_RENDER_FAILED_RC23" if text else "COVER_LAYOUT_INAPPLICABLE"
    note = "；".join(text or geometry)
    cover.process.append(f"所定构图未通过：{note}")
    measured = [row["capacity"] for row in rows if row.get("capacity")]
    best = max(measured, key=lambda item: item.get("zone_limits", {}).get("punch_chars", -1), default=None)
    return CoverRenderResult(False, reason=code, note=note, cpa=cover.calls, process=cover.process, capacity=best)


def peer_advice(current, plan):
    from .step6_cover import peer_face_vetoes

    peer = peer_face_vetoes(current, plan) if current["status"] == "RENDERED" else []
    current["score"]["advice"] = [*current["score"].get("advice", []), *(x for x in peer if x != "PEER_FACE_UNMEASURED")]
    if (current.get("crop_plan") or {}).get("dead_panel_frac"):
        current["score"]["advice"].append("SCREENSHOT_DEAD_PANEL")
    if (current.get("crop_plan") or {}).get("bottom_cut") == "INSIDE_CANVAS":
        current["score"]["advice"].append("FIGURE_CUT_ENDS_ABOVE_FRAME_BOTTOM")
    return [x for x in peer if x == "PEER_FACE_UNMEASURED"]


def limit_generated_picture(ctx, job):
    intent = getattr(ctx, "_cover_layout_intent", None)
    if intent is not None:
        job["layout_reuse_only"] = bool(intent.get("paid_attempted"))


def remember_generated_picture(ctx, calls):
    intent = getattr(ctx, "_cover_layout_intent", None)
    if intent is not None and any(call.get("kind") == "image_edit" for call in calls):
        intent["paid_attempted"] = True


def forced_guard(ctx):
    """Do not package an existing generated cover whose chosen layout was forced to repeat."""
    import json

    from .step_io import _fail

    path = ctx.clip_dir / "cover/cand/choose.json"
    if not path.is_file():
        return None
    choice = json.loads(path.read_text(encoding="utf-8"))
    if choice.get("source") == "imported":
        return None
    rows = [row for row in choice.get("rows") or [] if row.get("id") == choice.get("chosen")]
    for row in rows:
        fallback = str((row.get("cover_layout") or {}).get("fallback") or "")
        if "recent_repeat_forced" in fallback or "adjacent_repeat_forced" in fallback:
            note = f"RECENT_REPEAT_FORCED：选中构图 {row['cover_layout'].get('template_id')} 是强制重复；回第 6 步重做"
            return _fail("COVER_LAYOUTS_EXHAUSTED", note, process=[note])
    return None


def review_template(ctx):
    """The review rerenders the selected candidate, so read that candidate's actual template."""
    from .review_cover import _chosen_input, _review_spec
    from .step6_cover import cover_layout_table

    _choice, row = _chosen_input(ctx)
    spec = _review_spec(row)
    rendered = row.get("render") or {}
    tid = rendered.get("template_id") or (row.get("cover_layout") or {}).get("template_id")
    if not tid:
        position = rendered.get("layout") or spec.get("layout")
        tid = {"top": "top-two", "bottom": "bottom", "diagonal": "diagonal", "left": "side-left", "right": "side-right"}.get(position)
        if position in ("left", "right") and len(spec.get("lines") or []) > 2:
            tid = f"column-{position}"
    table = cover_layout_rotation.load_table(cover_layout_table())
    tid = getattr(ctx, "_review_layout_target", None) or tid
    template = next((item for item in table["templates"] if item["template_id"] == tid), None)
    if template is None:
        raise ValueError(f"COVER_SELECTED_TEMPLATE_UNKNOWN:{tid}")
    return table, template, spec


def review_order(ctx, names):
    """Fresh templates compatible with the selected picture; keep its current one first when still fresh."""
    import json

    from .review_cover import _chosen_input

    table, original, _ = review_template(ctx)
    choice, row = _chosen_input(ctx)
    intent = prepare(ctx, names)
    job = json.loads((ctx.clip_dir / "cover/job.json").read_text(encoding="utf-8"))
    selected = next((item for item in choice.get("rows") or [] if item.get("id") == choice["chosen"]), {})
    route = row.get("route") or selected.get("route") or choice["chosen"]
    measured = (row.get("cover_layout") or selected.get("cover_layout") or {}).get("facts") or {}
    people = measured.get("people") or ("panels" if job.get("guest_assets") else "together" if job.get("guest_boxes") else "solo")
    facts = {"people": people, "lines": [], "column_rows": True, "route": route,
             "fans_emote": bool(job.get("fans_emote")), "watching": False,
             "small_game_host": bool(measured.get("small_game_host")), "guest_line": bool(measured.get("guest_line")),
             "before_cover_text": True}
    digest = hashlib.sha256((ctx.clip_dir / "subs/final.srt").read_bytes()).hexdigest()
    fresh, _, _ = cover_layout_rotation.order(table, facts, intent["history"], intent["session_history"], digest)
    candidates = list(fresh)
    ctx._review_history = intent["history"]
    ctx._review_session_history = intent["session_history"]
    ctx._review_layout_untried = []
    candidates.sort(key=lambda item: item["template_id"] != original["template_id"])
    return table, candidates


def mend(ctx, call_id, *, title, base, context, reasons, template, table, cpa_calls, spec=None, cap=None):
    """One answer, with the same prompt and format gate for step 6 and review.  `cap`: the capacity the renderer
    measured on this frame (its real text area), which overrides the template's nominal limits."""
    from .review_cover import _ask_mend
    cap = cap or capacity(template, table, spec)
    messages = [*reasons, _capacity_tool().describe(cap),
                "排版放不下时可同时改短两行、增减语义行数或换行，仍须对得上字幕。"]
    if cap["rows"] == "column":
        messages.append('同时给 column_rows，例如 [{"text":"短行","punch":false},{"text":"笑点","punch":true}]；'
                        "短行连起来必须逐字等于各自的封面行。")
    prompt = _render("cover_text_fix.md", title=title, lines=" / ".join(base), context=context,
                     reasons="\n".join(f"- {reason}" for reason in messages),
                     first_max=str(cap["first_max"]), punch_max=str(cap["punch_max"]))
    if cap["rows"] == "column":
        prompt = prompt.replace('{"cover_lines": ["第一行", "第二行"]}',
                                '{"cover_lines": ["第一行", "第二行"], "column_rows": [{"text": "短行", "punch": true}]}')
    text_rules, _ = title_authority.cover_text_rules()

    def problem(value):
        from .step6_cover import cover_line
        from .step6_title import _mend_problem

        if why := _mend_problem(base)(value):
            return why
        lines = [cover_line(line) for line in value["cover_lines"]]
        return text_problem(cap, lines, value.get("column_rows"))

    return _ask_mend(ctx, call_id, prompt.replace("{cover_text_rules}", text_rules), problem, cpa_calls)


def text_problem(cap, lines, column_rows=None):
    if cap["semantic_lines"] != "1–2" and len(lines) != cap["semantic_lines"]:
        return f"构图要求 {cap['semantic_lines']} 行"
    if len(lines[-1]) > cap["punch_max"] or (len(lines) > 1 and len(lines[0]) > cap["first_max"]):
        return "封面文字超过所选构图的每行上限"
    if cap["rows"] == "column":
        from .cover_column import rows_of

        if not rows_of(lines, column_rows, rules("cover")):
            return "竖列短行必须逐字对应封面文字并符合短行容量"
    return ""


def settle(ctx, cover, lines, render, cpa_calls, process, budget, *, title):
    """Try fresh templates in order; only a renderer refusal spends the shared retry budget."""
    from . import title_acceptance, writing_canon
    from .config import participant_names
    from .runner import StepOutcome
    from .step6_cover import cover_line
    from .step6_cover_types import CoverRenderResult
    from .step6_title import _cover_words, cover_text_problems, title_inputs, title_judge

    intent = ctx._cover_layout_intent
    names = participant_names(ctx.session)
    track, numbered, subtitles = title_inputs(ctx, names)
    original = list(lines)
    accepted_judge = None
    failures = []
    soft = []

    def save_receipt():
        if lines == original:
            return None
        loaded = title_acceptance.load_receipt(ctx.clip_dir)
        if loaded.receipt is None:
            return CoverRenderResult(False, reason="COVER_REWRITE_RECEIPT_MISSING", note=loaded.error)
        receipt = loaded.receipt
        prior_judge = receipt.get("judge")
        judge = ({**prior_judge, "cover": accepted_judge} if isinstance(prior_judge, dict) else None)
        title_acceptance.write(ctx.clip_dir, title, receipt["by"], judge, cover_lines=lines,
                               objections=receipt.get("objections") or (), involved=receipt.get("involved"),
                               retitle_evidence=receipt.get("retitle_evidence"), reviewer=receipt.get("reviewer"),
                               review_reason=receipt.get("review_reason"), atomic=True)
        return None

    def remember_soft(reason):
        # a punchline under the preferred size outranks a face under the 25 % line (admin 12-02: 人物占主体 ranks last)
        for size in re.findall(r"punch_below_floor:\s*(\d+)px", reason):
            if int(size) >= _renderer().MIN_PUNCH:
                soft.append((int(size), intent["index"], list(lines), intent.get("column_rows"), accepted_judge))
        for face in re.findall(r"face_below_floor:\s*(\d+)px", reason):
            soft.append((int(face) - 10_000, intent["index"], list(lines), intent.get("column_rows"), accepted_judge))

    while template := current(intent):
        cpa_calls.extend(cover.cpa)
        process.extend(cover.process)
        if cover.ok:
            return save_receipt() or cover, lines
        if cover.reason not in ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE"):
            return cover, lines
        reason = cover.note or cover.reason
        remember_soft(reason)
        failures.append(f"{template['template_id']}：{reason}")
        process.append(f"构图 {template['template_id']} 未通过：{reason}")
        while cover.reason == "COVER_RENDER_FAILED_RC23" and budget.left() > 0:
            measured = cover.capacity or capacity(template, intent["table"])
            if not measured.get("fits", True):
                process.append(f"构图 {template['template_id']} 的实际文字区笑点行最多约 "
                               f"{measured['zone_limits']['punch_chars']} 字：不花改写，换下一个构图")
                break
            attempt = budget.spend()
            answer, invalid, unavailable = mend(ctx, f"cover-layout-mend-{attempt}", title=title, base=lines,
                                                 context=numbered, reasons=[reason], template=template,
                                                 table=intent["table"], cpa_calls=cpa_calls, cap=measured)
            if unavailable:
                return CoverRenderResult(False, reason="CPA_CALL_FAILED", note="；".join(invalid)), lines
            if invalid:
                reason += "；改写未通过：" + "；".join(invalid)
                process.append(f"构图 {template['template_id']} 第 {attempt} 次改写未通过：{'；'.join(invalid)}")
                continue
            new = _cover_words(ctx, track, names, [cover_line(value) for value in answer["cover_lines"]])
            new, canon_note = writing_canon.settle_cover(ctx, new, cpa_calls, call_id=f"writing-canon-cover-layout-{attempt}")
            new = _cover_words(ctx, track, names, new)
            shape = text_problem(measured, new, answer.get("column_rows"))
            why = ([shape] if shape else []) + cover_text_problems(ctx, new, subtitles)
            judged = None if why else title_judge(ctx, f"title-judge-cover-layout-{attempt}", numbered, title, new, cpa_calls, writing=False)
            if isinstance(judged, StepOutcome):
                return CoverRenderResult(False, reason=judged.reason, note=judged.note), lines
            if judged:
                why.extend(judged["cover"]["fail_reasons"])
                if judged["cover"]["overall"] != "PASS" and not why:
                    why.append("封面字未通过事实判官")
            if why:
                reason += "；改写未通过：" + "；".join(why)
                process.append(f"构图 {template['template_id']} 第 {attempt} 次改写未通过：{'；'.join(why)}")
                continue
            process.extend([canon_note, f"构图 {template['template_id']} 第 {attempt} 次改写：{' / '.join(lines)} → {' / '.join(new)}"])
            lines = new
            accepted_judge = judged["cover"]
            intent["column_rows"] = answer.get("column_rows")
            cover = render(lines)
            cpa_calls.extend(cover.cpa)
            process.extend(cover.process)
            if cover.ok:
                return save_receipt() or cover, lines
            if cover.reason not in ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE"):
                return cover, lines
            reason = cover.note or cover.reason
            remember_soft(reason)
            failures.append(f"{template['template_id']} 改写后：{reason}")
            process.append(f"构图 {template['template_id']} 改写后仍未通过：{reason}")
        intent["index"] += 1
        if next_template := current(intent):
            process.append(f"改试下一个未近期使用的构图 {next_template['template_id']}"
                           if intent["index"] != intent.get("fresh_count") else
                           f"新鲜构图配免费画面都不成：改试跨场近期用过的构图 {next_template['template_id']}（{TIER_NAMES[2]}；"
                           "同场最近几张和频道上一张的构图不用）")
            cover = render(lines)
        else:
            break
    if soft:
        size, intent["index"], lines, rows, accepted_judge = max(soft, key=lambda item: item[0])
        intent.update(accept_soft=True, column_rows=rows)
        process.append(f"新鲜构图都没达到优选字号；采用 {current(intent)['template_id']} 的 {size}px（不低于渲染器硬下限）"
                       if size > 0 else f"新鲜构图里脸都低于 25% 参考线；采用脸最大的 {current(intent)['template_id']}"
                       f"（脸 {size + 10_000}px）")
        cover = render(lines)
        cpa_calls.extend(cover.cpa)
        process.extend(cover.process)
        if cover.ok:
            return save_receipt() or cover, lines
        if cover.reason not in ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE"):
            return cover, lines                 # not the layout (an unreadable thumbnail, a failed call): as in the loop
        failures.append(f"优选字号以下的候选复渲失败：{cover.note}")
    rewritten, lines = lines, original          # the generated picture carries the words written for the planned layout
    if cover := paid_last(ctx, render, lines, cpa_calls, process, failures):
        return save_receipt() or cover, lines
    lines = rewritten
    note = "所有未近期使用的构图未能完成；RECENT_REPEAT_FORCED：" + "；".join(failures)
    process.append(note)
    return CoverRenderResult(False, reason="COVER_LAYOUTS_EXHAUSTED", note=note), lines


def paid_last(ctx, render, lines, cpa_calls, process, failures):
    """Only after every fresh composition failed with the free pictures (live frame, recrops, official emote): one
    generated picture, tried in the planned order of compositions (U138, U608 admin 12-02).  The image is generated
    once; later compositions reuse it (limit_generated_picture)."""
    intent = ctx._cover_layout_intent
    if not intent["templates"]:
        return None
    process.append("新鲜构图和跨场近期构图用免费画面（截图、换裁切、表情包）都不成：最后才出 1 张 AI 图（U138；"
                   f"{TIER_NAMES[3]}，先配新鲜构图）")
    intent.update(index=0, allow_paid_after_refusal=True, accept_soft=False, column_rows=None)
    stop = intent.get("fresh_count") or len(intent["templates"])    # the picture is for the fresh ones, if any
    try:
        while (template := current(intent)) and intent["index"] < stop:
            cover = render(lines)
            cpa_calls.extend(cover.cpa)
            process.extend(cover.process)
            if cover.ok:
                return cover
            failures.append(f"AI 图配 {template['template_id']}：{cover.note or cover.reason}")
            if cover.reason not in ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE"):
                return None
            intent["index"] += 1
    finally:
        intent["allow_paid_after_refusal"] = False
    return None
