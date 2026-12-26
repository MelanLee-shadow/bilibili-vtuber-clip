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

WORDS_DO_NOT_FIT = "COVER_WORDS_DO_NOT_FIT"    # settle: the pair's cover words fit no composition on this frame (sent back)
GLYPH_AMBIGUOUS = "COVER_GLYPH_AMBIGUOUS"      # the skill renderer's status (glyph_twins.py): no font draws two characters of the text unlike each other
FRAME = "frame"                                # a refusal's `capacity["refused_by"]`: it is about the frame, not the words (frame_refusal)
FRAME_REFUSED = "FRAME_REFUSED："              # the note of a stop whose every composition refused the frame: other words would not have fit it either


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


def frame_refusal(cap=None):
    """`cap` (the refused composition's capacity, or nothing) marked as a refusal of the frame: what step 6 reads to change the
    frame, not the words (cover_capacity.refused_by_frame is the one definition of when that is)."""
    return dict(cap or {}, refused_by=FRAME)


def by_frame(cover):
    """Whether the refusal `cover` (a CoverRenderResult) is the frame's: marked so (frame_refusal), or its measured capacity holds no
    legal punch line."""
    cap = cover.capacity or {}
    return cap.get("refused_by") == FRAME or bool(_capacity_tool().refused_by_frame(cap))


def prepare(ctx, names):
    """Freeze the history and initial text-independent template order under the cover lock."""
    from . import cover_guests, cover_scope
    from .step6_cover import _lane_covers, cover_layout_table

    table = cover_layout_rotation.load_table(cover_layout_table())
    covers = _lane_covers(ctx)
    history = [cover.get("template_id") for cover in cover_scope.visual_covers(ctx, covers)]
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
    retry = ctx.state.data.get("cover_retry") or {}
    if not retry.get("active") or retry.get("words"):     # a pair sent back is written again, not kept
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


BLOCKS_FRAMING_PREF = ("diagonal", "panels-diagonal", "bottom", "side-left", "side-right", "top-two")


def prefer_blocks_framing(intent):
    """For a multi-beat `blocks` cover (e.g. 2 lines above + 1 punchline below, or 2-3 side/chest blocks),
    order templates within their freshness tier so centered smaller-face (`diagonal`) and roomy side/bottom crops
    are tried before tight 43%-face `top-two` crops."""
    fresh_n = intent.get("fresh_count", 0)
    templates = list(intent.get("templates") or ())
    if not templates or intent.get("index", 0) != 0:
        return
    rank = {tid: i for i, tid in enumerate(BLOCKS_FRAMING_PREF)}
    head = sorted(templates[:fresh_n], key=lambda t: rank.get(t["template_id"], 99))
    tail = sorted(templates[fresh_n:], key=lambda t: rank.get(t["template_id"], 99))
    intent["templates"] = head + tail


def current(intent):
    return intent["templates"][intent["index"]] if intent["index"] < len(intent["templates"]) else None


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
    best = max(measured, key=lambda item: (bool(item.get("stack_refusal")), item.get("zone_limits", {}).get("punch_chars", -1)), default=None)
    refusals = [row for row in rows if str(row.get("failure") or "").startswith(("LAYOUT_TEXT_REFUSED:", "LAYOUT_INAPPLICABLE:"))]
    frame = [row for row in refusals if _capacity_tool().refused_by_frame(row.get("capacity"), row.get("cause"))]
    words = [row for row in refusals if row not in frame and str(row["failure"]).startswith("LAYOUT_TEXT_REFUSED:")]
    return CoverRenderResult(False, reason=code, note=note, cpa=cover.calls, process=cover.process,
                             capacity=frame_refusal(best) if frame and not words else best)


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
    """Once the clip's one picture was paid for, the job may only reuse it: by its request, or by its handle on the frame it
    was drawn on (cover_kept.pictures; a rerun after a send-back writes new words, so its prompt never matches)."""
    from . import cover_kept

    intent = getattr(ctx, "_cover_layout_intent", None)
    if intent is not None:
        job["layout_reuse_only"] = bool(intent.get("paid_attempted") or intent.get("soft_paid"))
        if job["layout_reuse_only"] and (kept := cover_kept.pictures(ctx)):
            job["kept_pictures"] = kept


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


def mend(ctx, call_id, *, title, base, context, reasons, template, table, cpa_calls, spec=None, cap=None, previous=None,
         cache_only=False, rejected_out=None, keep_words=False):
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
        check = (column_split_problem(lines, base, value.get("column_rows")) if keep_words
                 else rewrite_problem(cap, lines, previous if previous is not None else base, value.get("column_rows")))
        return "；".join(filter(None, (check, why)))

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
    sem = cap.get("semantic_lines")
    min_l = cap.get("min_lines", sem if isinstance(sem, int) else 1)
    max_l = cap.get("max_lines", sem if isinstance(sem, int) else (2 if sem == "1–2" else 3))
    if not (min_l <= len(lines) <= max_l):
        return f"构图要求 {min_l if min_l == max_l else f'1–{max_l}'} 行"
    z_rows = (cap.get("zone_limits") or {}).get("rows")
    if cap.get("rows") != "column" and isinstance(z_rows, int) and z_rows > 0 and len(lines) > z_rows:
        return f"当前画面文字区最多放 {z_rows} 行（当前 {len(lines)} 行）"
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


def column_split_problem(lines, base, column_rows):
    from .cover_column import rows_of

    if list(lines) != list(base):
        return "只拆竖列短行，不得改动封面文字"
    return "" if rows_of(lines, column_rows, rules("cover")) else "竖列短行必须逐字对应封面文字并符合短行容量"


def column_rows_for(ctx, call_id, *, title, lines, context, template, table, cpa_calls, cap=None):
    """The display rows a column composition stacks the cover words in, the words themselves unchanged: (column_rows,
    why-not).  Splitting the lines into short rows is layout; a reply that changes a character is refused."""
    extra = ["单行封面拆出的所有短行都是笑点行（punch 全填 true）"] if len(lines) == 1 else []
    answer, invalid, unavailable = mend(ctx, call_id, title=title, base=lines, context=context, template=template, table=table,
                                        reasons=["只把现有封面字拆成竖列的短行：每一行的字一个不改、不增不删、不换顺序", *extra],
                                        cpa_calls=cpa_calls, cap=cap, previous=lines, keep_words=True)
    if unavailable or invalid:
        return None, "；".join(invalid) or "写手不可用"
    from .step6_cover import cover_line

    if [cover_line(x) for x in answer.get("cover_lines") or []] != list(lines) or not answer.get("column_rows"):
        return None, "拆竖列时改了封面字"
    return answer["column_rows"], ""


@judge_reuse.scoped("process")
def settle(ctx, cover, lines, render, cpa_calls, process, budget, *, title, frame=None):
    """Try fresh templates in order with the pair's words as written: no step after the writer rewrites them.  A column
    composition gets its display rows (column_rows_for, the words unchanged); a renderer refusal spends the shared retry
    budget.  When the words fit no composition on this frame, the result is COVER_WORDS_DO_NOT_FIT with the largest
    measured capacity: step 6 sends the pair back to its writer with it (cover_rewind).  A refusal is the frame's
    (cover_capacity.refused_by_frame: no head top, no room for even the shortest legal punch line), the words' (a render
    refused for the text) or neither.  When some are the frame's and none the words', the result is a stop marked `by_frame`,
    and with another frame to move to (`frame.can_swap`) it comes before any paid picture: settle_frames moves to it."""
    from .config import participant_names
    from .step6_cover_types import CoverRenderResult
    from .step6_title import title_inputs

    from . import text_overlap

    intent = ctx._cover_layout_intent
    _track, numbered, _subtitles = title_inputs(ctx, participant_names(ctx.session))
    failures: list[str] = []
    entries: list[tuple[int, object, object, bool]] = []
    punch_soft, face_soft = [], []
    unreadable_last = None
    col_split_impossible_why: str = ""
    retry_reasons = ("COVER_RENDER_FAILED_RC23", "COVER_LAYOUT_INAPPLICABLE", "COVER_TEXT_UNREADABLE")

    def frame_lacks_face_so_far() -> bool:
        boxes = getattr(frame, "boxes", None) if frame is not None else None
        return (
            any("HOST_PRESENCE_UNVERIFIED" in f or "HOST_FACE_NOT_FOUND" in f for f in failures)
            or (isinstance(boxes, dict) and "face" in boxes and not boxes["face"])
        )

    def min_column_rows_needed() -> tuple[int, int]:
        cov_rules = rules("cover")
        row_cap = int(cov_rules.get("column_rows_max", 4))
        c_max = max(1, int(cov_rules.get("column_context_row_max_chars", 8)))
        p_max = max(1, int(cov_rules.get("column_punch_row_max_chars", 4)))
        if not lines:
            return 0, row_cap
        c_len = len(text_overlap.letters("".join(lines[:-1])))
        p_len = len(text_overlap.letters(lines[-1]))
        needed = (-(-c_len // c_max) if lines[:-1] else 0) + max(1, -(-p_len // p_max))
        return needed, row_cap

    def record_refusal(note: str, cov: object, cap_obj: object = None, *, col_failed: bool = False, replace: bool = False) -> None:
        idx = int(intent.get("index", 0))
        if replace and failures:
            failures[-1] = note
            entries[-1] = (idx, cov, cap_obj, col_failed)
        else:
            failures.append(note)
            entries.append((idx, cov, cap_obj, col_failed))

    def remember_soft(reason, *, paid=False):
        here = (intent["index"], list(lines), intent.get("column_rows"), None)
        if not paid and not intent.get("accept_soft"):
            for size in re.findall(r"punch_below_floor:\s*(\d+)px", reason):
                if int(size) >= _renderer().MIN_PUNCH:
                    punch_soft.append((int(size), *here))
        for face in re.findall(r"face_below_floor:\s*(\d+)px", reason):
            face_soft.append((int(face), *here, paid, bool(intent.get("accept_soft"))))

    def finish(cover):
        """A cover that is made.  A glyph doubt the renderer reports (render.json glyph, COVER_GLYPH_AMBIGUOUS) is noted; the
        words are not rewritten for it and the cover stays: this never stops the clip."""
        glyph = getattr(cover, "glyph", None) or {}
        if glyph.get("status") == GLYPH_AMBIGUOUS:
            process.append(f"封面字字形相同的提示（{glyph['reason']}）：字不改，保留已出的封面")
        return cover, lines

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
        if cover.reason == "COVER_TEXT_UNREADABLE":
            unreadable_last = cover
        if cover.reason not in retry_reasons:
            return cover, lines
        reason = cover.note or cover.reason
        remember_soft(reason)
        measured = (
            (cover.capacity or capacity(template, intent["table"]))
            if cover.reason == "COVER_RENDER_FAILED_RC23" and not by_frame(cover)
            else cover.capacity
        )
        record_refusal(f"{template['template_id']}：{reason}", cover, measured)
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
            measured = (
                (cover.capacity or capacity(template, intent["table"]))
                if cover.reason == "COVER_RENDER_FAILED_RC23" and not by_frame(cover)
                else cover.capacity
            )
            record_refusal(f"{template['template_id']} 量脸后：{reason}", cover, measured, replace=True)
            process.append(f"构图 {template['template_id']} 量脸后仍未通过：{reason}")
        if cover.reason == "COVER_RENDER_FAILED_RC23" and not by_frame(cover):
            measured = cover.capacity or capacity(template, intent["table"])
            if template.get("rows") == "column" and not intent.get("column_rows") and not frame_lacks_face_so_far():
                needed_rows, max_col_rows = min_column_rows_needed()
                if needed_rows > max_col_rows:
                    why_col = f"竖列最少需拆成 {needed_rows} 行，超过上限 {max_col_rows} 行"
                    process.append(f"构图 {template['template_id']} 拆竖列短行没成：{why_col}")
                    record_refusal(f"{template['template_id']}：{reason}（{why_col}）", cover, measured, col_failed=True, replace=True)
                elif col_split_impossible_why:
                    process.append(f"构图 {template['template_id']} 拆竖列短行没成：{col_split_impossible_why}")
                    record_refusal(f"{template['template_id']}：{reason}（{col_split_impossible_why}）", cover, measured, col_failed=True, replace=True)
                else:
                    # line breaks only, on the same frame: no frame-retry budget (admin 12-12); once per column template of the pass
                    attempt = intent["column_splits"] = intent.get("column_splits", 0) + 1
                    rows, why = column_rows_for(ctx, f"cover-column-rows-{attempt}", title=title, lines=lines, context=numbered,
                                                template=template, table=intent["table"], cpa_calls=cpa_calls, cap=measured)
                    if rows:
                        intent["column_rows"] = rows
                        process.append(f"构图 {template['template_id']}：封面字拆成竖列短行（字不改）")
                        cover = render(lines)
                        cpa_calls.extend(cover.cpa)
                        process.extend(cover.process)
                        if cover.ok:
                            return finish(cover)
                        if cover.reason not in retry_reasons:
                            return cover, lines
                        reason = cover.note or cover.reason
                        remember_soft(reason)
                        measured = cover.capacity or measured
                        record_refusal(f"{template['template_id']} 拆竖列后：{reason}", cover, measured, replace=True)
                    else:
                        process.append(f"构图 {template['template_id']} 拆竖列短行没成：{why}")
                        if why != "写手不可用":
                            col_split_impossible_why = why
                            record_refusal(f"{template['template_id']}：{reason}（{why}）", cover, measured, col_failed=True, replace=True)
                    intent["column_rows"] = None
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
        size, intent["index"], _lines, rows, _judge = max(punch_soft, key=lambda item: item[0])
        intent.update(accept_soft=True, column_rows=rows)
        process.append(f"优选字号未满足，尝试 {current(intent)['template_id']} 的 {size}px（达到渲染器硬下限）")
        cover = render(lines)
        cpa_calls.extend(cover.cpa)
        process.extend(cover.process)
        if cover.ok:
            return finish(cover)
        if cover.reason == "COVER_TEXT_UNREADABLE":
            unreadable_last = cover
        if cover.reason not in retry_reasons:
            return cover, lines                 # not the layout (an unreadable thumbnail, a failed call): as in the loop
        reason = cover.note or cover.reason
        remember_soft(reason)
        record_refusal(f"优选字号以下的候选复渲未达优选：{reason}", cover, cover.capacity)
        intent["accept_soft"] = False

    faceless_final = frame_lacks_face_so_far()
    kinds: list[str] = []
    too_long = []
    paid_blocked: list[bool] = []
    all_templates = list(intent.get("templates") or ())
    for t_idx, cov_obj, cap_obj, col_failed in entries:
        cnote = str(getattr(cov_obj, "note", "") or "")
        c_cap = getattr(cov_obj, "capacity", None) or {}
        tpl = all_templates[t_idx] if 0 <= t_idx < len(all_templates) else {}
        ap = tpl.get("applies") or {}
        nominal_impossible_on_paid = len(lines) <= 2 and (
            tpl.get("rows") == "column"
            or ("lines" in ap and len(lines) != int(ap["lines"]))
            or ("max_lines" in ap and len(lines) > int(ap["max_lines"]))
            or (bool(lines) and len(lines[-1]) > int(ap.get("max_punch_chars", 9)))
            or (len(lines) > 1 and len(lines[0]) > int(ap.get("max_first_chars", 9)))
        )
        if by_frame(cov_obj):  # type: ignore[no-untyped-call]
            kinds.append(FRAME)
            paid_blocked.append(nominal_impossible_on_paid)
        elif getattr(cov_obj, "reason", None) == "COVER_RENDER_FAILED_RC23":
            if "字数：要 " in cnote or ("没有拆成竖列的短行" in cnote and not col_failed):
                kinds.append("shape")
                paid_blocked.append(True)
            elif faceless_final and not c_cap.get("zone_limits"):
                kinds.append("shape")
                paid_blocked.append(True)
            else:
                kinds.append("words")
                paid_blocked.append(True)
                if cap_obj is not None:
                    too_long.append(cap_obj)
        else:
            kinds.append("other")
            paid_blocked.append(nominal_impossible_on_paid)

    frame_only = FRAME in kinds and "words" not in kinds and not face_soft and unreadable_last is None
    if frame_only and frame is not None and frame.can_swap(budget):     # the frame, not the words: another frame before any paid picture
        note = f"{FRAME_REFUSED}所试各构图都是对这一帧的拒绝，不改字，换帧重排（{'；'.join(failures)[:600]}）"
        process.append(note)
        return CoverRenderResult(False, reason="COVER_LAYOUTS_EXHAUSTED", note=note, capacity=frame_refusal()), lines
    if too_long and not face_soft and unreadable_last is None and all(paid_blocked):  # no composition can hold these words even on Tier 3
        return _too_long(too_long, lines, failures, process)
    if unreadable_last is None and (cover := paid_last(ctx, render, lines, cpa_calls, process, failures, remember_soft=remember_soft)):
        if cover.ok:
            return finish(cover)
        if not face_soft:
            return cover, lines
        process.append(f"第三档未完成（{cover.reason}：{cover.note}）；保留原因，继续已存在的小脸软候选")
    for size, intent["index"], _lines, rows, _judge, paid, accept_punch in sorted(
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
        if cover.reason == "COVER_TEXT_UNREADABLE":
            unreadable_last = cover
        if cover.reason not in retry_reasons:
            return cover, lines
        record_refusal(f"{template['template_id']} 小脸候选复渲失败：{cover.note or cover.reason}", cover, cover.capacity)
        if cover.reason == "COVER_RENDER_FAILED_RC23" and not by_frame(cover) and not faceless_final:
            too_long.append(cover.capacity or capacity(template, intent["table"]))
        process.append(failures[-1])
    if too_long:     # the words are longer than every composition holds on this frame: the writer writes them again
        return _too_long(too_long, lines, failures, process)
    if unreadable_last is not None:
        return unreadable_last, lines
    note = "所有未近期使用的构图未能完成；RECENT_REPEAT_FORCED：" + "；".join(failures)
    if frame_only:      # no other frame to move to: the stop says it is the frame's, not the words'
        note = f"{FRAME_REFUSED}所试各构图都是对这一帧的拒绝，没有别的帧可换；" + note
    process.append(note)
    return CoverRenderResult(False, reason="COVER_LAYOUTS_EXHAUSTED", note=note, capacity=frame_refusal() if frame_only else None), lines


def settle_frames(ctx, first, lines, render, cpa_calls, process, budget, *, title, frame):
    """`settle`, and while it stops on a frame every composition refused, the same title and cover words on the next frame
    (`frame.swap`: the frame step's other frames, the redo's way of choosing it and its budget): a refusal of the frame is not
    sent back to the writer, which would write shorter words for a picture that holds none."""
    from .step6_cover_types import CoverRenderResult
    from .step_io import CpaVisionUnavailable

    cover = first
    while True:
        cover, lines = settle(ctx, cover, lines, render, cpa_calls, process, budget, title=title, frame=frame)
        if cover.ok or not by_frame(cover) or not frame.can_swap(budget):
            return cover, lines
        try:
            moved = frame.swap(budget, cpa_calls, process)
        except CpaVisionUnavailable as exc:
            return CoverRenderResult(False, reason="CPA_CALL_FAILED", note=str(exc), cpa=cpa_calls, process=process), lines
        if not moved:
            return cover, lines
        ctx._cover_layout_intent.update(index=0, accept_soft=False, column_rows=None)       # the compositions again, from the first
        cover = render(lines)


def _too_long(too_long, lines, failures, process):
    from .step6_cover_types import CoverRenderResult

    best = max(too_long, key=lambda cap: (cap.get("zone_limits", {}).get("punch_chars", -1), cap.get("punch_max", -1)))
    note = (f"封面字「{' / '.join(lines)}」在这一帧的各构图里都放不下（{'；'.join(failures)[:600]}）；"
            f"能放下的最大容量：{_capacity_tool().describe(best)}")
    process.append(note)
    return CoverRenderResult(False, reason=WORDS_DO_NOT_FIT, note=note, capacity=best), lines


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
