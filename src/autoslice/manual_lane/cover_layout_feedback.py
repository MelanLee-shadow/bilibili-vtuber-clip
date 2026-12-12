"""Plan a cover composition and send a renderer refusal to the existing local mend."""

from __future__ import annotations

import hashlib
import importlib.util
import re
from functools import lru_cache

from .. import cover_layout_rotation
from . import judge_reuse, title_authority, title_understanding
from .lane_rules import rules
from .step_io import REMOTE_TOOLS, _render

GLYPH_AMBIGUOUS = "COVER_GLYPH_AMBIGUOUS"      # the skill renderer's status (glyph_twins.py): no font draws two characters of the text unlike each other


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


def unusable(cap):
    """Why this composition holds no punch line on the measured frame (its text area is empty, inverted or narrower
    than `layout_min_punch_chars` at the hard floor), else "".  The renderer's text area decides, so that is a verdict
    on the composition for this picture, never "the text is too long": step 6 and the review both change composition
    for it without a rewrite.  A capacity taken before the face is measured has no `fits`; it is not judged."""
    if cap.get("fits", True):
        return ""
    limits = cap["zone_limits"]
    return (f"构图 {cap['template_id']} 在这一帧上的文字区放不下笑点（笑点行最多约 {limits['punch_chars']} 字，"
            f"最多 {limits['rows']} 行；文字区 {cap['zones']}）")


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
    facts = {"people": primary, "lines": [], "column_rows": True, "fans_emote": False, "watching": False,
             "small_game_host": True, "guest_line": False, "before_cover_text": True}
    ordered, second, _ = cover_layout_rotation.order(table, facts, history, session, digest)
    retry = ctx.state.data.get("cover_retry") or {}
    rejected = set(retry.get("rejected") or ()) if retry.get("active") else set()
    review_excluded = {item["template_id"]: "复审否掉的构图" for item in second if item["template_id"] in rejected}
    ordered = [item for item in ordered if item["template_id"] not in rejected]
    second = [item for item in second if item["template_id"] not in rejected]
    penalties = cross_stream_penalties(table, covers, ctx.session.get("recording_date"))
    deprioritized = {item["template_id"]: penalties[item.get("family", item["template_id"])]
                     for item in second if item.get("family", item["template_id"]) in penalties}
    second = cross_stream_recent(table, covers, ctx.session.get("recording_date"), second, {x["template_id"] for x in ordered})
    tiers = {**{t["template_id"]: 1 for t in ordered}, **{t["template_id"]: 2 for t in second}}
    return {"table": table, "templates": ordered + second, "fresh_count": len(ordered), "tiers": tiers, "index": 0,
            "history": history, "session_history": session, "tier2_exclusions": review_excluded,
            "tier2_deprioritized": deprioritized,
            "paid_attempted": bool(retry.get("paid_attempted")), "guest_face_lookup_used": bool(retry.get("guest_face_lookup_used"))}


def rewind_title(ctx):
    """An automatic cover rewind keeps the exact previously accepted title and its accepted words."""
    if not (ctx.state.data.get("cover_retry") or {}).get("active"):
        return None
    import json

    from . import title_acceptance
    from .step_io import _fail

    receipt = title_acceptance.load_receipt(ctx.clip_dir)
    title_file = ctx.clip_dir / "title/title.txt"
    candidates = ctx.clip_dir / "title/candidates.json"
    if receipt.receipt is None or not title_file.is_file() or not candidates.is_file():
        return _fail("COVER_REWIND_TITLE_MISSING", "自动重做封面需要原有过判标题及候选记录")
    title = str(receipt.receipt["title"])
    if title_file.read_text(encoding="utf-8").strip() != title:
        return _fail("COVER_REWIND_TITLE_MISMATCH", "原有标题与过判回执不一致")
    saved = json.loads(candidates.read_text(encoding="utf-8"))
    lines = receipt.receipt.get("cover_lines") or saved.get("cover_lines")
    if not isinstance(lines, list) or not lines or not all(isinstance(line, str) for line in lines):
        return _fail("COVER_REWIND_TEXT_MISSING", "自动重做封面需要原有过判封面字")
    return title, list(lines), [f"复审回退：沿用原有过判标题 {title}"], [], candidates


def cross_stream_penalties(table, covers, date):
    """Explain why same-stream or adjacent layouts go after other recent layouts."""
    family = {t["template_id"]: t.get("family", t["template_id"]) for t in table["templates"]}
    n, m = int(table["recent_covers"]), int(table["session_recent_covers"])
    mine = [c.get("template_id") for c in covers if c.get("recording_date") == date]
    blocked = {}
    for tid in mine[-m:] if m else []:
        if tid in family:
            blocked[family[tid]] = "本场最近构图"
    for cover in covers[-n:] if n else []:
        tid = cover.get("template_id")
        if cover.get("recording_date") == date and tid in family:
            blocked[family[tid]] = "频道近期内的本场构图"
    history = [cover.get("template_id") for cover in covers]
    adjacent = cover_layout_rotation.adjacent_text_layouts(table, history, mine)
    labels = {"adjacent_channel_layout": "频道上一张的字位", "adjacent_session_layout": "本场上一张的字位"}
    for template in table["templates"]:
        if reason := adjacent.get(cover_layout_rotation.text_layout_key(template)):
            blocked[family[template["template_id"]]] = labels[reason]
    return blocked


def cross_stream_recent(table, covers, date, recent, taken):
    """Try recent layouts with free pictures, with same-stream and adjacent layouts ranked last.

    Rotation never removes an applicable composition. ``covers`` are oldest first; the upstream review rejection
    remains a separate exclusion and is applied before this function is called.
    """
    family = {t["template_id"]: t.get("family", t["template_id"]) for t in table["templates"]}
    penalties = cross_stream_penalties(table, covers, date)
    out = []
    for item in recent:
        if item["template_id"] not in taken | {x["template_id"] for x in out}:
            out.append(item)
    out.sort(key=lambda item: family[item["template_id"]] in penalties)
    return out


TIER_NAMES = {1: "第一档：新鲜构图配免费画面", 2: "第二档：近期构图配免费画面", 3: "第三档：AI 图"}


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
    if failed := next((reason for reason in reasons if reason.startswith("COVER_RENDERER_OUTDATED")), None):
        return CoverRenderResult(False, reason="COVER_RENDERER_OUTDATED", note=failed, cpa=cover.calls, process=cover.process)
    if failed := next((reason for reason in reasons if reason.startswith("GUEST_FACE_LOOKUP_FAILED")), None):
        cover.process.append(f"嘉宾脸定位未完成：{failed}")
        return CoverRenderResult(False, reason="CPA_CALL_FAILED", note=failed, cpa=cover.calls, process=cover.process)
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
        job["layout_reuse_only"] = bool(intent.get("paid_attempted") or intent.get("soft_paid"))


def remember_generated_picture(ctx, calls):
    intent = getattr(ctx, "_cover_layout_intent", None)
    if intent is not None and any(call.get("kind") == "image_edit" for call in calls):
        intent["paid_attempted"] = True
        if hasattr(ctx, "state"):
            with ctx.state.lock:
                ctx.state.data.setdefault("cover_retry", {})["paid_attempted"] = True
                ctx.state.save()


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
            note = f"RECENT_REPEAT_FORCED：选中构图 {row['cover_layout'].get('template_id')} 是强制重复"
            if choice.get("review_render") or (ctx.state.data.get("cover_retry") or {}).get("active"):
                from .cover_rewind import request
                return request(ctx, note, by="package")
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
    """The selected picture's own composition first, then the fresh templates compatible with it, then the recent ones.
    Only compositions whose text area on this picture holds a punch line are offered (`unusable`)."""
    import json

    from .review_cover import _chosen_input

    table, original, spec = review_template(ctx)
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
    fresh, recent, _ = cover_layout_rotation.order(table, facts, intent["history"], intent["session_history"], digest)
    state = getattr(getattr(ctx, "state", None), "data", {})
    rejected = set((state.get("cover_retry") or {}).get("rejected") or ())
    candidates = [item for item in fresh if item["template_id"] not in rejected]
    ctx._review_history = intent["history"]
    ctx._review_session_history = intent["session_history"]
    ctx._review_layout_untried = []
    recent = [item for item in recent if item["template_id"] not in rejected]
    recent.sort(key=lambda item: item["template_id"] in intent.get("tier2_deprioritized", {}))
    candidates.extend(recent)
    # Rotation and same-stream variety act when step 6 picks the composition, not when the review changes the words
    # (U608: pick the composition first, write to its capacity; too long goes back to the writer, not to another
    # composition).  The picture's own composition is first, unconditionally unless the review itself rejected it;
    # `unusable` below still drops it when its text area holds no punch line on this picture.
    candidates = [*([] if original["template_id"] in rejected else [original]),
                  *(item for item in candidates if item["template_id"] != original["template_id"])]
    unfit = {item["template_id"]: why for item in candidates if (why := unusable(capacity(item, table, spec)))}
    ctx._review_layout_unfit = unfit          # why each was skipped: the picture's own text area, not rotation
    return table, [item for item in candidates if item["template_id"] not in unfit]


def mend(ctx, call_id, *, title, base, context, reasons, template, table, cpa_calls, spec=None, cap=None, previous=None,
         cache_only=False, rejected_out=None):
    """One answer, with the same prompt and format gate for step 6 and review.  `cap`: the capacity the renderer
    measured on this frame (its real text area), which overrides the template's nominal limits."""
    from .review_cover import _ask_mend
    cap = cap or capacity(template, table, spec)
    if why := unusable(cap):
        raise ValueError(f"COVER_CAPACITY_UNUSABLE: {why}；换构图，不改写")
    messages = [*reasons, _capacity_tool().describe(cap),
                "排版放不下时可同时改短两行、增减语义行数或换行，仍须对得上字幕。"]
    if cap["rows"] == "column":
        messages.append('同时给 column_rows，例如 [{"text":"短行","punch":false},{"text":"笑点","punch":true}]；'
                        "短行连起来必须逐字等于各自的封面行。")
    prompt = _render("cover_text_fix.md", title=title, lines=" / ".join(base), context=context,
                     reasons="\n".join(f"- {reason}" for reason in messages),
                     first_max=str(cap["first_max"]), punch_max=str(cap["punch_max"]),
                     pairing_line=title_understanding.clip_pairing_line(ctx))
    if cap["rows"] == "column":
        prompt = prompt.replace('{"cover_lines": ["第一行", "第二行"]}',
                                '{"cover_lines": ["第一行", "第二行"], "column_rows": [{"text": "短行", "punch": true}]}')
    text_rules, _ = title_authority.cover_text_rules()

    def problem(value):
        from .step6_cover import cover_line
        from .step6_title import _mend_problem

        why = _mend_problem()(value)
        if not isinstance(value, dict) or not isinstance(value.get("cover_lines"), list):
            return why
        lines = [cover_line(line) for line in value["cover_lines"]]
        return "；".join(filter(None, (rewrite_problem(cap, lines, previous if previous is not None else base,
                                                      value.get("column_rows")), why)))

    rejected = rejected_out if rejected_out is not None else []
    answer, invalid, unavailable = _ask_mend(ctx, call_id, prompt.replace("{cover_text_rules}", text_rules), problem,
                                             cpa_calls, cache_only=cache_only, rejected_out=rejected)
    if invalid and rejected and isinstance(rejected[-1], dict) and isinstance(rejected[-1].get("cover_lines"), list):
        from .step6_cover import cover_line
        returned = [cover_line(line) for line in rejected[-1]["cover_lines"]]
        invalid = [f"{item}；改写：{rewrite_diff(previous if previous is not None else base, returned)}" for item in invalid]
    return answer, invalid, unavailable


def text_problem(cap, lines, column_rows=None):
    if not lines:
        return "封面字没有有效行"
    if cap["semantic_lines"] != "1–2" and len(lines) != cap["semantic_lines"]:
        return f"构图要求 {cap['semantic_lines']} 行"
    overflow = [f"第 {i + 1} 行 {len(line)} 字 > 上限 {limit}"
                for i, line in enumerate(lines)
                if len(line) > (limit := cap["punch_max"] if i == len(lines) - 1 else cap["first_max"])]
    if overflow:
        return "封面文字超过所选构图的每行上限；仍超：" + "；".join(overflow)
    if cap["rows"] == "column":
        from .cover_column import rows_of

        if not rows_of(lines, column_rows, rules("cover")):
            return "竖列短行必须逐字对应封面文字并符合短行容量"
    return ""


def rewrite_problem(cap, lines, base, column_rows=None):
    why = ["未改" if not judge_reuse.changed(list(base), list(lines)) else "", text_problem(cap, lines, column_rows)]
    return ("原文「" + " / ".join(base) + "」；" + "；".join(filter(None, why))) if any(why) else ""


def rewrite_lengths(before, after):
    from itertools import zip_longest

    lengths = "，".join(f"行{i + 1} {len(a)}→{len(b)} 字" for i, (a, b) in
                       enumerate(zip_longest(before, after, fillvalue="")))
    if len(before) != len(after):
        lengths += f"，行数 {len(before)}→{len(after)}"
    return lengths


def rewrite_diff(before, after):
    return f"{' / '.join(before)} → {' / '.join(after)}（{rewrite_lengths(before, after)}）"


def alternative_for_rewrite(intent, value, before):
    """A rejected answer can be judged for a later template, without another writer call."""
    from .step6_cover import cover_line
    from .step6_title import _mend_problem

    if _mend_problem(before)(value):
        return None
    lines = [cover_line(line) for line in value["cover_lines"]]
    for index in range(intent["index"] + 1, len(intent["templates"])):
        template = intent["templates"][index]
        if not text_problem(capacity(template, intent["table"]), lines, value.get("column_rows")):
            return index, template
    return None


@judge_reuse.scoped("process")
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
    support = title_acceptance.support_of_receipt(title_acceptance.load_receipt(ctx.clip_dir).receipt, title)
    accepted_judge = None
    failures = []
    punch_soft, face_soft = [], []
    retry_reasons = ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE")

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

    def remember_soft(reason, *, paid=False):
        here = (intent["index"], list(lines), intent.get("column_rows"), accepted_judge)
        if not paid and not intent.get("accept_soft"):
            for size in re.findall(r"punch_below_floor:\s*(\d+)px", reason):
                if int(size) >= _renderer().MIN_PUNCH:
                    punch_soft.append((int(size), *here))
        for face in re.findall(r"face_below_floor:\s*(\d+)px", reason):
            face_soft.append((int(face), *here, paid, bool(intent.get("accept_soft"))))

    def accept(attempt, measured, answer, call):
        """The writer's answer as the new cover text, checked and judged as every rewrite is: (new lines, canon note, the cover
        judge's verdict, the reasons it fails, the outcome that ends the step or None)."""
        new = _cover_words(ctx, track, names, [cover_line(value) for value in answer["cover_lines"]])
        new, canon_note = writing_canon.settle_cover(ctx, new, cpa_calls, call_id=f"writing-canon-cover-{call}-{attempt}")
        new = _cover_words(ctx, track, names, new)
        shape = rewrite_problem(measured, new, lines, answer.get("column_rows"))
        why = ([shape] if shape else []) + cover_text_problems(ctx, new, subtitles)
        judged = None if why else title_judge(ctx, f"title-judge-cover-{call}-{attempt}", numbered, title, new, cpa_calls, writing=False,
                                              exaggeration_support=support)
        if isinstance(judged, StepOutcome):
            return new, canon_note, None, why, judged
        if judged:
            why.extend(judged["cover"]["fail_reasons"])
            if judged["cover"]["overall"] != "PASS" and not why:
                why.append("封面字未通过事实判官")
        return new, canon_note, judged and judged["cover"], why, None

    def finish(cover):
        """A cover that is made.  When the renderer reports that no font draws two characters of its text unlike each other
        (render.json glyph, COVER_GLYPH_AMBIGUOUS), the writer is told the reason once, by the same mend as a layout refusal; the
        cover that is drawn stays whatever comes of it: this never stops the clip."""
        nonlocal lines, accepted_judge
        glyph = getattr(cover, "glyph", None) or {}
        template = current(intent)
        if glyph.get("status") == GLYPH_AMBIGUOUS and template and not intent.get("glyph_told") and budget.left() > 0:
            intent["glyph_told"] = True
            attempt = budget.spend()
            answer, invalid, unavailable = mend(ctx, f"cover-glyph-mend-{attempt}", title=title, base=lines, context=numbered,
                                                 reasons=[glyph["reason"]], template=template, table=intent["table"], cpa_calls=cpa_calls)
            new, why, outcome = None, invalid, None
            if not (unavailable or invalid):
                new, canon_note, judged, why, outcome = accept(attempt, capacity(template, intent["table"]), answer, "glyph")
            if new is None or why or outcome:
                process.append(f"封面字字形相同的提示（{glyph['reason']}）：改写没有成（{'；'.join(why) or '写手不可用'}），保留已出的封面")
            else:
                before = (lines, accepted_judge, intent.get("column_rows"))
                process.extend([canon_note, f"封面字字形相同，第 {attempt} 次改写：{rewrite_diff(lines, new)}"])
                lines, accepted_judge, intent["column_rows"] = new, judged, answer.get("column_rows")
                again = render(lines)
                cpa_calls.extend(again.cpa)
                process.extend(again.process)
                if again.ok:
                    cover = again
                else:
                    lines, accepted_judge, intent["column_rows"] = before
                    process.append(f"改写后的封面字出图失败（{again.note or again.reason}），保留已出的封面")
        return save_receipt() or cover, lines

    if intent.get("fresh_count") == 0 and intent["templates"]:
        process.append("第一档为空：没有适用且未近期使用的构图，从第二档开始")
    while template := current(intent):
        cpa_calls.extend(cover.cpa)
        process.extend(cover.process)
        tier = intent.get("tiers", {}).get(template["template_id"], 1)
        if tier == 2:
            process.append(f"构图 {template['template_id']}（第二档）：" + ("通过" if cover.ok else (cover.note or cover.reason)))
        if cover.ok:
            return finish(cover)
        if cover.reason not in retry_reasons:
            return cover, lines
        reason = cover.note or cover.reason
        remember_soft(reason)
        failures.append(f"{template['template_id']}：{reason}")
        process.append(f"构图 {template['template_id']} 未通过：{reason}")
        if "GUEST_FACE_UNVERIFIED" in reason and budget.left() > 0 and not intent.get("guest_face_lookup_used"):
            attempt = budget.spend()
            intent.update(guest_face_lookup_used=True, locate_missing_guest_faces=True)
            with ctx.state.lock:
                ctx.state.data.setdefault("cover_retry", {})["guest_face_lookup_used"] = True
                ctx.state.save()
            process.append(f"旧选帧缺嘉宾脸框：使用封面共用预算第 {attempt} 次重试量脸，文字不变")
            try:
                cover = render(lines)
            finally:
                intent["locate_missing_guest_faces"] = False
            cpa_calls.extend(cover.cpa)
            process.extend(cover.process)
            if cover.ok:
                return finish(cover)
            if cover.reason not in retry_reasons:
                return cover, lines
            reason = cover.note or cover.reason
            remember_soft(reason)
            failures.append(f"{template['template_id']} 量脸后：{reason}")
            process.append(f"构图 {template['template_id']} 量脸后仍未通过：{reason}")
        while (cover.reason == "COVER_RENDER_FAILED_RC23" and budget.left() > 0
               and template["template_id"] not in intent.get("no_rewrite_for", ())):
            measured = cover.capacity or capacity(template, intent["table"])
            if unusable(measured):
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
            new, canon_note, judged, why, outcome = accept(attempt, measured, answer, "layout")
            if outcome:
                return CoverRenderResult(False, reason=outcome.reason, note=outcome.note), lines
            if why:
                reason += "；改写未通过：" + "；".join(why)
                process.append(f"构图 {template['template_id']} 第 {attempt} 次改写未通过：{'；'.join(why)}")
                continue
            process.extend([canon_note, f"构图 {template['template_id']} 第 {attempt} 次改写：{rewrite_diff(lines, new)}"])
            lines = new
            accepted_judge = judged
            intent["column_rows"] = answer.get("column_rows")
            cover = render(lines)
            cpa_calls.extend(cover.cpa)
            process.extend(cover.process)
            if cover.ok:
                return finish(cover)
            if cover.reason not in retry_reasons:
                return cover, lines
            reason = cover.note or cover.reason
            remember_soft(reason)
            failures.append(f"{template['template_id']} 改写后：{reason}")
            process.append(f"构图 {template['template_id']} 改写后仍未通过：{reason}")
        intent["index"] += 1
        if next_template := current(intent):
            tid = next_template["template_id"]
            if intent["index"] == intent.get("fresh_count"):
                process.append(f"第一档已尝试：改试近期构图 {tid}（{TIER_NAMES[2]}；"
                               "同场近期和相邻字位排在其他近期构图之后）")
            elif intent.get("tiers", {}).get(tid) == 2:
                process.append(f"改试下一个近期构图 {tid}（第二档）")
            else:
                process.append(f"改试下一个未近期使用的构图 {tid}")
            cover = render(lines)
        else:
            break
    if punch_soft:
        size, intent["index"], lines, rows, accepted_judge = max(punch_soft, key=lambda item: item[0])
        intent.update(accept_soft=True, column_rows=rows)
        process.append(f"优选字号未满足，尝试 {current(intent)['template_id']} 的 {size}px（达到渲染器硬下限）")
        cover = render(lines)
        cpa_calls.extend(cover.cpa)
        process.extend(cover.process)
        if cover.ok:
            return finish(cover)
        if cover.reason not in retry_reasons:
            return cover, lines                 # not the layout (an unreadable thumbnail, a failed call): as in the loop
        reason = cover.note or cover.reason
        remember_soft(reason)
        failures.append(f"优选字号以下的候选复渲未达优选：{reason}")
        intent["accept_soft"] = False
    rewritten = lines                           # keep a successfully shortened text when the face search reaches AI
    if cover := paid_last(ctx, render, lines, cpa_calls, process, failures, remember_soft=remember_soft):
        if cover.ok:
            return finish(cover)
        if not face_soft:
            return cover, lines
        process.append(f"第三档未完成（{cover.reason}：{cover.note}）；保留原因，继续已存在的小脸软候选")
    lines = rewritten
    for size, intent["index"], lines, rows, accepted_judge, paid, accept_punch in sorted(
            face_soft, key=lambda item: item[0], reverse=True):
        intent.update(accept_soft=accept_punch, accept_small_face=True, column_rows=rows,
                      allow_paid_after_refusal=paid, soft_paid=paid)
        template = current(intent)
        tier = 3 if paid else intent.get("tiers", {}).get(template["template_id"], 1)
        process.append(f"各档都未达到脸高 25% 参考线，尝试主播脸最大的 {template['template_id']}（第 {tier} 档，{size}px）")
        try:
            cover = render(lines)
        finally:
            intent.update(accept_small_face=False, allow_paid_after_refusal=False, soft_paid=False)
        cpa_calls.extend(cover.cpa)
        process.extend(cover.process)
        if cover.ok:
            return finish(cover)
        if cover.reason not in retry_reasons:
            return cover, lines
        failures.append(f"{template['template_id']} 小脸候选复渲失败：{cover.note or cover.reason}")
        process.append(failures[-1])
    note = "所有未近期使用的构图未能完成；RECENT_REPEAT_FORCED：" + "；".join(failures)
    process.append(note)
    return CoverRenderResult(False, reason="COVER_LAYOUTS_EXHAUSTED", note=note), lines


def paid_last(ctx, render, lines, cpa_calls, process, failures, *, remember_soft=None):
    """Only after every fresh composition failed with the free pictures (live frame, recrops, official emote): one
    generated picture, tried in the planned order of compositions (U138, U608 admin 12-02).  The image is generated
    once; later compositions reuse it (limit_generated_picture)."""
    intent = ctx._cover_layout_intent
    reasons = intent.get("tier2_exclusions") or {}
    detail = "；".join(f"{tid}：{why}" for tid, why in reasons.items()) or "没有符合条件的近期构图"
    if not intent["templates"]:
        process.append(f"第一档为空；第二档为空：{detail}；第三档没有可用构图")
        return None
    fresh_count = intent.get("fresh_count", len(intent["templates"]))
    if fresh_count and fresh_count < len(intent["templates"]):
        process.append("新鲜构图和近期构图的免费画面均已尝试：最后才出 1 张 AI 图（第三档）")
    elif not fresh_count:
        process.append("新鲜构图为空；第二档近期构图的免费画面已尝试：最后才出 1 张 AI 图（第三档）")
    else:
        process.append(f"第二档为空：{detail}；新鲜构图的免费画面已尝试，最后才出 1 张 AI 图（第三档）")
    intent.update(index=0, allow_paid_after_refusal=True, accept_soft=False, column_rows=None)
    stop = intent.get("fresh_count") or len(intent["templates"])    # the picture is for the fresh ones, if any
    try:
        while (template := current(intent)) and intent["index"] < stop:
            cover = render(lines)
            cpa_calls.extend(cover.cpa)
            process.extend(cover.process)
            if cover.ok:
                process.append(f"构图 {template['template_id']}（第三档）：通过")
                return cover
            reason = cover.note or cover.reason
            failures.append(f"AI 图配 {template['template_id']}：{reason}")
            process.append(f"构图 {template['template_id']}（第三档）：{reason}")
            if cover.reason not in ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE"):
                return cover
            if remember_soft is not None:
                remember_soft(reason, paid=True)
            intent["index"] += 1
    finally:
        intent["allow_paid_after_refusal"] = False
    return None
