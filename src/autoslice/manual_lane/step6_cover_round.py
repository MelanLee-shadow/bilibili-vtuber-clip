"""Step 6 cover: the rounds of one cover render (the first make, the redo before the fallback), the choice and the record.

`step6_cover._render_cover` sets the first round up; this module runs the rounds (cover_redo says which routes are made
again and what is kept), picks the cover (thumbnail check, then the fallback among the candidates not vetoed on their
material) and writes choose.json, the route record and the PROCESS lines."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import cover_fold, cover_glyph_redraw, cover_guests, cover_kept, cover_redo, cover_stage
from .adapters import remote_python, root_script
from .cover_emote_pick import pick_emote
from .cover_pick import below_floor, candidate_record, choose_checked, rank, source_host_box
from .cover_redo import RedoLog, RetryBudget
from .cover_run import (
    GroupRun,
    RouteInfeasible,
    cover_groups,
    infeasible_routes,
    run_all,
    timing_line,
    tool_failures,
)
from .cover_thumb import ThumbVerdict, write_cover
from .lane_rules import rules
from .step6_cover import (
    COVER_AI_ROUTES,
    _scored_rows,
    _thumb,
    base_frame,
    frame_ui_spec,
    cover_calls_line,
    cover_candidate_calls,
    cover_composition_key,
    cover_host_side,
    cover_looks_repeated,
    cover_repeats,
    on_action,
    source_guest_state,
    utc_now_iso,
)
from .step6_cover_types import CoverCandidate, CoverPlan, CoverRenderResult, CoverRoute, FrameCall
from .step_io import _local, _run_remote, raise_if_vision_unavailable, vision_cpa_event, vision_models
from .written_cover_review import cover_record

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonValue

    from .step6_cover_types import CoverStack
    from .runner import Ctx
    from .state import CpaEvent
    from .step6_cover_fallback import FallbackResult


def _checked_frames(ctx: Ctx) -> tuple[list[FrameCall], Mapping[str, object] | None]:
    try:
        doc = json.loads((ctx.clip_dir / "cover/frames.json").read_text(encoding="utf-8"))
        return list(doc.get("checked") or []), doc.get("far_search")
    except (OSError, ValueError):
        return [], None


@dataclass
class Cover:
    """What one cover render shares across its rounds: the first round's job and spec, every round's rows (cover_redo.RedoLog),
    the receipts and the PROCESS lines, the retry budget."""

    ctx: Ctx
    job: dict[str, JsonValue]
    spec: dict[str, JsonValue]
    plan: CoverPlan
    routes: list[str]
    times: list[float]
    budget: RetryBudget
    frame_remote: str
    calls: list[CpaEvent] = field(default_factory=list)
    process: list[str] = field(default_factory=list)
    runs: list[GroupRun] = field(default_factory=list)
    failures: list[dict[str, object]] = field(default_factory=list)
    emote_pick: dict[str, JsonValue] = field(default_factory=dict)
    log: RedoLog = field(default_factory=RedoLog)
    stages: list[list[str]] = field(default_factory=list)          # the stages actually made (cover_stages), in order
    thumbs: dict[str, ThumbVerdict] = field(default_factory=dict)   # thumbnail verdicts by candidate id (each read once)
    redo_docs: dict[str, dict[str, Any]] = field(default_factory=dict)   # a redo frame's path -> its frame record (cover_kept)

    _thumb_cache: dict[tuple[str, tuple[str, ...], str | None, str | None], ThumbVerdict] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if not self.stages:
            self.stages.append(list(self.routes))

    def thumb(self, cid: str, cover_lines: Sequence[str], identity: str, punch_line: str | None = None) -> ThumbVerdict:
        cache = self._thumb_cache
        row = next((r for r in self.log.rows if r.get("id") == cid), None) or {}
        if (stack := self.job.get("stack")) and row and (row.get("spec") or {}).get("stack"):
            cover_lines, punch_line = cover_fold.displayed(cast("CoverStack", stack)["blocks"])
        sha_ = row.get("image_sha256")
        key = (cid, tuple(cover_lines), sha_, punch_line)
        if key not in cache:
            if cid in self.thumbs and key == (cid, tuple(cover_lines), None, None):
                return self.thumbs[cid]
            def check(expect: str | None) -> ThumbVerdict:
                return _thumb(self.ctx, cid, rules("cover")["thumb_width_px"], cover_lines, identity, self.calls,
                              job=self.job, expect_sha=expect, punch_line=punch_line)
            # a Chinese character copied as another on a line-template candidate: drawn again in the second font, read again
            if row:
                after_glyph = cover_glyph_redraw.redraw(self.ctx, self.job, row, check(sha_), check, self.process)
                if after_glyph.get("status") == "FAIL" and after_glyph.get("punch_legible") is False:
                    after_glyph = cover_glyph_redraw.legibility_redraw(self.ctx, self.job, row, after_glyph, check, self.process)
                cache[key] = after_glyph
            else:
                cache[key] = check(sha_)
            cache[(cid, tuple(cover_lines), row.get("image_sha256"), punch_line)] = self.thumbs[cid] = cache[key]
        return cache[key]

    def emote_job(self, cover_lines: Sequence[str]) -> dict:
        emote, pick, made = pick_emote(self.ctx, self.plan, cover_lines)
        self.calls.extend(made)
        self.emote_pick.update(cast("dict[str, JsonValue]", pick))
        if emote is None:
            if self.job.get("host_asset") and self.job.get("guest_assets"):
                return {"emote": None, "host_asset": self.job["host_asset"]}
            raise RouteInfeasible("没有主表情包：" + str(pick.get("reason") or "说明里没有一张对得上封面字"))
        return {"emote": emote}

    def make(self, job: dict, routes: Sequence[str], hooks: dict[str, Callable[[], dict]], tag: str = ""
             ) -> tuple[list[GroupRun], list[CoverCandidate], list[dict[str, str]]]:
        """Make `routes` at once (one job per group, cover_run.run_all); returns the runs, the tool's rows and the routes
        that could not be made.  The receipts and PROCESS lines are kept here."""
        runs = run_all(self.ctx, job, cover_groups(routes, has_guests=bool(job["guest_boxes"])), hooks, tag)
        self.runs.extend(runs)
        self.process += [f"封面路线 {run.name}（{run.wall_s}s）：" + (cover_calls_line(run.result) if run.result else run.skipped or f"没有结果（rc={run.rc}）")
                         for run in runs]
        for run in runs:
            self.calls.extend(cover_candidate_calls(run.result))
            for row in run.rows:
                source = ((row.get("spec") or {}).get("live_host_blur") or {}).get("source_face")
                if row.get("route") == "screenshot" and source and job.get("frame") == self.job.get("frame"):
                    self.job["source_host_face"] = source
                    self.job["source_host_face_frame"] = self.job["frame"]
                if row.get("status") == "RENDERED" and (stack := job.get("stack")):
                    spec = row.get("spec") or {}
                    if not spec.get("stack") or spec.get("blocks") != stack["blocks"]:
                        row["status"], row["failure"] = "FAILED", "COVER_RENDERER_OUTDATED: folded words missing or changed"
                fallback = str((row.get("cover_layout") or {}).get("fallback") or "")
                target = job.get("layout_target")
                if row.get("status") == "RENDERED" and (
                        "recent_repeat_forced" in fallback or "adjacent_repeat_forced" in fallback
                        or (target and (row.get("render") or {}).get("template_id") != target)):
                    row["status"], row["failure"] = "FAILED", "COVER_LAYOUT_TARGET_MISMATCH_OR_FORCED_REPEAT"
                    self.process.append(f"封面构图失败：{row['id']} 与所定构图不符或强制重复近期构图")
        from .cover_layout_feedback import remember_generated_picture
        remember_generated_picture(self.ctx, self.calls)
        self.process += cover_kept.remember(self.ctx, [run.result for run in runs], self.redo_docs.get(str(job.get("frame"))))   # the paid picture's handle
        for lost in {(d["name"], d["why"]) for run in runs for row in run.rows for d in cover_guests.faceless(row)}:
            if (line := f"缺{lost[0]}的素材：{lost[1]}；这位不上封面，不拿别的图顶替") not in self.process:
                self.process.append(line)
        infeasible = infeasible_routes(runs, routes)
        if infeasible:
            self.process.append("不可行或没做出的路线（记录，不算失败）：" + "；".join(f"{i['route']}（{i['reason']}）" for i in infeasible))
        failures = tool_failures(runs)
        self.failures += failures
        if failures:
            self.process.append("路线工具失败（完整输出在各自文件里，见 choose.json 的 tool_failures）：" + "；".join(
                f"{f['job']}（{f['reason']}，stdout {f['stdout']}，stderr {f['stderr']}）" for f in failures))
        return runs, [row for run in runs for row in run.rows], infeasible

    def score(self, raw: Sequence[CoverCandidate], frame_t: float | None) -> list[CoverCandidate]:
        rows, _ = _scored_rows(raw, self.plan)
        for row in rows:
            row["on_action"] = on_action(row, self.plan, frame_t)
            fresh = row["status"] != "RENDERED" or row["on_action"]
            row["repeat"] = None if fresh else cover_repeats(row, self.plan)
            row["look_repeat"] = not fresh and cover_looks_repeated(row, self.plan)
        if acted := [r["id"] for r in rows if r.get("on_action") and r["score"]["status"] == "ELIGIBLE"]:
            action = self.plan.get("action_frame") or {}
            self.process.append(f"{'、'.join(acted)} 截在她的标志性动作上（{action.get('what')}）：合格就排在所有候选前面")
        if repeated := [f"{r['id']}（{r['repeat']}）" for r in rows if r.get("repeat")]:
            self.process.append(f"{'、'.join(repeated)} 与最近的封面重复：排在不重复的候选之后（免费的仍可选，不为换样子出 AI 图）")
        if looked := [r["id"] for r in rows if r.get("look_repeat")]:
            self.process.append(f"{'、'.join(looked)} 与本场此前封面同路线、同构图（70-cover 同场创新）：排在不重复的候选之后")
        for row in rows:
            if advice := row["score"].get("advice"):
                self.process.append(f"{row['id']} 的构图建议：{'、'.join(advice)}（参与排序，不作硬否决）")
        for row in rows:
            if row.get("cover_layout_note"):
                self.process.append(f"{row['id']} {row['cover_layout_note']}")
            if row.get("host_face_origin") in ("emote_no_live_host", "emote_subject", "unknown"):
                self.process.append(f"{row['id']} 主体脸来源：{row.get('host_face_reason')}")
        return rows

    def restyle(self, row: CoverCandidate, style: str) -> None:
        """Replace only the unreadable free route. Keep its failed receipt and every other candidate."""
        route, cid = row["route"], row["id"]
        previous = next(run for run in reversed(self.runs) if route in run.routes and run.rows)
        job = json.loads((self.ctx.clip_dir / f"cover/job-{previous.name}.json").read_text())
        job["stack"]["unreadable_styles"] = [style]
        prior, frame_t = self.log.made[cid]
        number = len(self.log.rounds) + 1
        old, = self.log.supersede(self.ctx.clip_dir / "cover/cand", [route])
        original = next(r for r in self.log.rounds if r["round"] == prior)
        for entry in cast("list[dict[str, object]]", original["candidates"]):
            if entry["id"] == cid:
                entry["id"] = old
        self.thumbs[old] = self.thumbs.pop(cid)
        self.process.append(f"{cid} 原样式 {style} 盲读未过：{self.thumbs[old].get('reason')}。"
                            "保留原文、分行和素材，免费换一次深色或双层描边再读。")
        self.budget.spend()
        _, raw, infeasible = self.make(job, [route], {}, tag=f"-r{number}")
        self.log.add_round(number, frame_t, [route], self.score(raw, frame_t), raw,
                           infeasible=infeasible, restyled=old)
        raise_if_vision_unavailable("\n".join(r.note for r in self.runs))

    def redo(self) -> None:
        """While nothing is eligible and a route failed on its material, make those routes again (cover_redo), each round
        spending one of the budget shared with the cover text's shortening."""
        log, ctx = self.log, self.ctx
        while self.budget.left() > 0 and (todo := cover_redo.redo_routes(log.current(), log.rows, self.routes)):
            number = len(log.rounds) + 1
            frame_t, moved = self.new_frame(number, todo)
            if not moved:
                far_search = _checked_frames(ctx)[1]
                if far_search is not None and far_search.get("found") is None:
                    # her face is covered on the frame and no free frame was found: drawing again on it buys nothing
                    todo = {route: row for route, row in todo.items() if not cover_redo.faceless(row)}
            if not todo or (not moved and not any(r in cover_redo.DRAWN for r in todo)):
                break
            self.budget.spend()
            routes = list(todo)
            texts = {route: cover_redo.rejection_text(row) for route, row in todo.items()}
            for new in log.supersede(ctx.clip_dir / "cover/cand", routes):
                for ext in ("png", "jpg"):      # the pictures of the round replaced stay choosable (the fallback reads them there)
                    if (kept := ctx.clip_dir / f"cover/cand/{new}.{ext}").exists():
                        ctx.adapters.remote.put(kept, f"{ctx.remote_dir}/cover/cand/{new}.{ext}")
            brief = cast("dict[str, object]", self.job["brief"])
            words = {route: cover_redo.rejection_text(row, codes=False) for route, row in todo.items()}
            hooks = {route: partial(_retry_brief, brief, words[route]) for route in routes
                     if route in cover_redo.DRAWN and words[route]}
            job = dict(self.job, **moved)
            self.process.append(
                f"封面重做 第 {1 + sum(1 for r in log.rounds if r.get('redone'))}/{self.budget.limit} 次（没有合格候选，{'、'.join(routes)} 被素材类否决）："
                + "；".join(f"{route} {texts[route]}" for route in routes)
                + (f"；换帧 {frame_t}s" if moved else "；没有换帧")
                + "；生成类路线用新的工作目录重新生成，贴纸与场景有判官原话的，原话带进提示")
            _runs, raw, infeasible = self.make(job, routes, hooks, tag=f"-r{number}")
            log.add_round(number, frame_t or log.frames[-1], routes, self.score(raw, frame_t or log.frames[-1]), raw,
                          infeasible=infeasible, frame_changed=bool(moved),
                          redone={route: {"vetoes": cover_redo.material_vetoes(row), "rejection": texts[route],
                                          "regenerated": route in COVER_AI_ROUTES, "reasons_in_prompt": route in hooks}
                                  for route, row in todo.items()})

    def new_frame(self, number: int, todo: Mapping[str, CoverCandidate]) -> tuple[float | None, dict[str, JsonValue]]:
        """(time, job fields) of another frame for this redo (a route that found no face is made again on another of the
        frames the frame step looked at), or (None, {}) when no route lacked a face or no other frame is left or the frame
        could not be cut."""
        ctx, rd = self.ctx, self.ctx.remote_dir
        t = None
        if any(cover_redo.faceless(row) for row in todo.values()):
            checked, far_search = _checked_frames(ctx)
            t = cover_redo.alternate_frame(self.times, self.log.frames, checked, far_search)
        if t is None:
            return None, {}
        frame = f"{rd}/cover/frame-r{number}.png"
        made = _run_remote(ctx, f"s6-cover-redo-frame-{number}",
                           cover_stage.cut_frame(rd, t, frame),
                           timeout=600)
        if made.rc != 0:
            self.process.append(f"封面重做换帧 {t}s 没有取出画面（rc={made.rc}），沿用原帧")
            return None, {}
        local_spec = _local(ctx, f"cover/spec-r{number}.json")
        spec = dict(self.spec, frame=frame)
        boxes_doc: Mapping[str, list[list[int]] | None] | None = None
        frame_size: tuple[int, int] | None = None
        self.frame_remote = frame
        moved: dict[str, JsonValue] = {"frame": frame, "screenshot_spec": f"{rd}/cover/spec-r{number}.json"}
        if self.job.get("guest_assets") or self.spec.get("avoid_src"):
            boxes_doc, frame_size = read_boxes(ctx, frame, f"r{number}", self.calls)
            roster = self.plan.get("roster")
            state = source_guest_state(boxes_doc, roster, self.plan.get("participants") or (), frame_size=frame_size)
            moved.update(state)
            hosts = cast("list[list[int]]", state["source_person_boxes"])
            prior_host = self.job.get("host_box")
            if hosts and (prior_host or len(hosts) == 1 or len((boxes_doc or {}).get("face") or []) == 1):
                moved["host_box"] = source_host_box(boxes_doc, cast("list[int]", prior_host or hosts[0]))
        else:
            moved["source_guest_boxes_unknown"] = False
        from .step6_title import _cover_regions
        blur, keep = _cover_regions(boxes_doc)
        spec.pop("blur", None)
        spec.pop("blur_src", None)
        spec.pop("room_layout", None)
        spec.update(frame_ui_spec(boxes_doc, blur, frame_size=frame_size or (1920,1080)), keep=keep)
        local_spec.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        ctx.adapters.remote.put(local_spec, f"{rd}/cover/spec-r{number}.json")
        self.redo_docs[frame] = {"chosen": t, "boxes": dict(boxes_doc) if boxes_doc else None, "frame_size": list(frame_size or (1920, 1080))}
        cover_kept.tried(ctx, t)     # a stop on this pass refuses this frame too
        return t, moved


def read_boxes(ctx: Ctx, frame: str, label: str, calls: list[CpaEvent]
               ) -> tuple[Mapping[str, list[list[int]] | None] | None, tuple[int, int] | None]:
    """pick_frame.py --boxes-only on the cut frame `frame` (`label`: the files' and calls' suffix, r<round> of a redo): the boxes
    it read and the frame's size, None where the tool gave none.  The redo's frame and the same-pass swap read it the same way."""
    rd = ctx.remote_dir
    boxes_remote, boxes_local = f"{rd}/cover/boxes-{label}.json", _local(ctx, f"cover/boxes-{label}.json")
    box_run = _run_remote(ctx, f"s6-cover-redo-boxes-{label.removeprefix('r')}",
                          root_script(remote_python(f"{rd}/cover/pick_frame.py --boxes-only {frame} {boxes_remote}"),
                                      env=["cpa"], owned=f"{rd}/cover", recursive=True), timeout=600)
    raise_if_vision_unavailable(box_run.stdout + "\n" + box_run.stderr)
    if box_run.rc != 0:
        return None, None
    try:
        ctx.adapters.remote.get(boxes_remote, boxes_local)
        doc = json.loads(boxes_local.read_text(encoding="utf-8"))
    except (RuntimeError, OSError, ValueError):
        return None, None
    for idx, call in enumerate(doc.get("calls") or [], 1):
        if isinstance(call, Mapping):
            calls.append(vision_cpa_event(f"cover-redo-boxes-{label}-{idx}-{call.get('kind') or 'boxes'}", cast("FrameCall", call), vision_models()[0]))
    raw_size = doc.get("frame_size")
    size = (int(raw_size[0]), int(raw_size[1])) if (isinstance(raw_size, list) and len(raw_size) == 2
                                                    and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in raw_size)) else None
    parsed = doc.get("boxes")
    return (cast("Mapping[str, list[list[int]] | None]", parsed) if isinstance(parsed, Mapping) else None), size


@dataclass
class CoverFrame:
    """The frame step's choice the cover pass works on, and the next frame when every composition refuses this one
    (cover_layout_feedback.settle_frames).  The frame is refused when it is left (cover_kept.refuse: not chosen again by any
    way of choosing one), the next is the redo's alternate (cover_redo.alternate_frame: a frame the frame step looked at, not
    refused, not known unclean), the frame-retry budget it spends is the redo's own (`budget`), and the boxes read on it are
    the redo's (`read_boxes`).  `t`, `blur`, `keep`, `boxes`, `s` are what each render of the cover is given."""

    ctx: Ctx
    t: float
    s: float
    blur: list[list[int]]
    keep: list[list[int]]
    boxes: Mapping[str, list[list[int]] | None] | None
    used: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.used.append(self.t)

    def next_time(self) -> float | None:
        checked, far_search = _checked_frames(self.ctx)
        return cover_redo.alternate_frame(cover_kept.looked_at(self.ctx), self.used, checked, far_search, near=cover_kept.REFUSED_NEAR_S)

    def can_swap(self, budget: RetryBudget) -> bool:
        return budget.left() > 0 and self.next_time() is not None

    def swap(self, budget: RetryBudget, calls: list[CpaEvent], process: list[str]) -> bool:
        """Leave this frame (every composition refused it) for the next one: cut, read, recorded as the frame the rerun keeps.
        False when no next frame could be cut."""
        from .step6_cover import _frame_choice
        from .step6_title import _cover_regions

        ctx, rd, left = self.ctx, self.ctx.remote_dir, self.t
        cover_kept.refuse(ctx, left)
        while budget.left() > 0 and (t := self.next_time()) is not None:
            self.used.append(t)
            number = len(self.used) - 1
            frame = f"{rd}/cover/frame-s{number}.png"
            if (made := _run_remote(ctx, f"s6-cover-swap-frame-{number}", cover_stage.cut_frame(rd, t, frame), timeout=600)).rc != 0:
                process.append(f"换帧 {t}s 没有取出画面（rc={made.rc}），试下一张")
                continue
            attempt = budget.spend()
            boxes_doc, size = read_boxes(ctx, frame, f"s{number}", calls)
            doc = {"chosen": t, "boxes": dict(boxes_doc) if boxes_doc else None, "frame_size": list(size or (1920, 1080))}
            cover_kept.note_frame(ctx, doc)
            cover_kept.tried(ctx, t)
            _, _, self.boxes = _frame_choice(doc, t, [t])
            self.t, (self.blur, self.keep) = t, _cover_regions(self.boxes)
            process.append(f"封面帧 {left:.2f}s 上所试构图都放不下，是这一帧的问题，不改字：用换帧预算第 {attempt}/{budget.limit} 次，"
                           f"换到选帧看过的 {t:.2f}s 重排同一份标题和封面字（{left:.2f}s 记入不再取的帧）")
            return True
        return False


def _retry_brief(brief: Mapping[str, object], rejected: str) -> dict:
    return {"brief": cover_redo.retry_brief(brief, rejected)}


@dataclass
class Picked:
    chosen: str
    why: str
    thumbs: dict[str, ThumbVerdict]
    fallback: FallbackResult | None
    flag: dict[str, object] | None


class LayoutRetry(Exception):
    """Try the next composition while retaining the current small-face candidate for the last soft pass."""

    def __init__(self, result: CoverRenderResult) -> None:
        super().__init__(result.note)
        self.result = result


def floor_px() -> int:
    return round(rules("cover")["face_floor_frac"] * 1080)


def _face_retry(cv: Cover, ranked: Sequence[CoverCandidate], *, paid: bool = False) -> None:
    """Try the remaining compositions before accepting an eligible face under the 25% reference line."""
    rest = list(ranked)
    if not rest or not all(below_floor(row, floor_px()) for row in rest):
        return
    intent = getattr(getattr(cv, "ctx", None), "_cover_layout_intent", None) or {}
    if not intent.get("templates") or intent.get("accept_small_face") or (intent.get("allow_paid_after_refusal") and not paid):
        return
    live = [row for row in rest if row.get("face_source") != "emote_no_live_host"] or rest
    best = max(cast("int", row.get("host_face_px") or row["face_px"]) for row in live)
    note = (f"face_below_floor: {best}px < {floor_px()}px（{'、'.join(row['id'] for row in rest)} 的脸都低于画面高 25%："
            "先按顺序试换帧、重裁、换构图及后续档位）")
    cv.process.append(f"免费候选的脸都低于 25% 参考线：{note}")
    raise LayoutRetry(CoverRenderResult(False, reason="COVER_LAYOUT_INAPPLICABLE", note=note, cpa=cv.calls,
                                        process=cv.process))


def pick_free(cv: Cover, cover_lines: Sequence[str], identity: str, *, restyled: bool = False) -> Picked | None:
    """The free stage's choice: the first eligible free candidate whose thumbnail passes, or None (then one picture is
    generated, cover_stages; U138: 免费合格即选，都不合格才生 1 张).  A candidate that repeats the covers before it
    (step6_cover.cover_repeats: a composition template of the last covers, the route the last covers all used; 70-cover-layout
    构图样板) goes behind one that does not, and so does one that looks like a cover this
    stream already has (the channel's request); among those a picture from the stream goes
    before a library sticker (the channel's request).  A repeat still passes when nothing else does: it is no
    reason to generate a picture.  An eligible candidate whose thumbnail fails does not end the free stage."""
    ranked = rank(cv.log.current() if restyled else cv.log.rows, repeats=lambda r: bool(r.get("repeat") or r.get("look_repeat")),
                  target_px=round(rules("cover")["face_target_frac"] * 1080), floor_px=floor_px())
    ranked = [row for row in ranked if not cover_fold.awaiting_owner(row)]
    intent = getattr(getattr(cv, "ctx", None), "_cover_layout_intent", None) or {}
    if intent.get("soft_paid") or (intent.get("allow_paid_after_refusal") and ranked
                                  and all(below_floor(row, floor_px()) for row in ranked)):
        cv.process.append("免费候选主播脸仍低于参考线，按第三档尝试 AI 图")
        return None
    _face_retry(cv, ranked)
    if intent.get("accept_small_face") and ranked:
        live = [row for row in ranked if row.get("face_source") != "emote_no_live_host"] or ranked
        for best in sorted(live, key=lambda row: row.get("host_face_px") or row.get("face_px") or 0, reverse=True):
            thumb = cv.thumb(best["id"], cover_lines, identity)
            if thumb.get("punch_legible") is not False:
                subject = "确认源帧无主播的表情包例外" if best.get("face_source") == "emote_no_live_host" else "主播本人脸最大的软候选"
                return Picked(best["id"], f"各档已尝试，取{subject}；缩略图 {thumb['status']}", {**cv.thumbs}, None, None)
        cv.process.append("小脸软候选的缩略图字都无法读清；停片")
        raise LayoutRetry(CoverRenderResult(False, reason="COVER_TEXT_UNREADABLE", note="所有小脸软候选缩略图的字都无法读清",
                                            cpa=cv.calls, process=cv.process))
    matching_emote = any(r.get("route") == "emote" and r["score"].get("H") == 2 for r in ranked)
    # A cover that sells a mood (the brief's `mood`) goes to a sticker that shows it when no
    # screenshot does.  "Shows it" is one standard for both kinds: hook_fit 2 and a face not under the
    # reference line (a screenshot that fails any of these would lose the ranking by itself, so it does not count).  A sticker
    # that repeats the last covers' way of making or look (`repeat`, `look_repeat`) does not move up: "no same cover twice in
    # a row" ranks first, as before.  Anything else, and every cover with no mood, ranks as before.
    mood = str((cv.plan.get("brief") or {}).get("mood") or "").strip()

    # The judge flags room UI on the whole picture. Only a difference between candidates is informative.
    def clean(r: CoverCandidate) -> bool:
        return "CPA_VETO:clean_layers" not in (r["score"].get("advice") or ())

    prefer_clean = bool(mood) and any(clean(r) and not below_floor(r, floor_px()) for r in ranked)

    def shows(r: CoverCandidate) -> bool:
        return r["score"].get("H") == 2 and not below_floor(r, floor_px()) and (not prefer_clean or clean(r))
    screenshot_shows = any(r.get("route") == "screenshot" and shows(r) for r in ranked)

    def mood_first(r: CoverCandidate) -> bool:
        return (bool(mood) and not screenshot_shows and r.get("route") == "emote" and shows(r)
                and not r.get("repeat") and not r.get("look_repeat"))

    def order(r: CoverCandidate) -> tuple[bool, bool, int, bool, bool, bool, bool]:
        return (r.get("face_source") == "emote_no_live_host", below_floor(r, floor_px()), -(r.get("host_face_px") or r.get("face_px") or 0) if below_floor(r, floor_px()) else 0,
                r.get("route") == "screenshot" and matching_emote and r["score"].get("H") == 0,
                bool(r.get("repeat")), bool(r.get("look_repeat")), r.get("route") == "emote")
    as_before = [r["id"] for r in sorted(ranked, key=order)]
    ranked.sort(key=lambda r: (not mood_first(r), *order(r)))
    if [r["id"] for r in ranked] != as_before:
        cv.process.append(f"这条题封卖的是「{mood}」这种心情，截图没有一张表现得出，{'、'.join(r['id'] for r in ranked if mood_first(r))} 表现得出，"
                          "表情包排在截图前面")
    is_game = bool((getattr(cv, "spec", None) or {}).get("game_screen"))
    for position, row in enumerate(ranked):
        tv = cv.thumb(row["id"], cover_lines, identity)
        if (not restyled and tv["status"] == "FAIL" and tv.get("punch_legible") is False
                and (cv.plan.get("stack") or {}).get("owner_words") and cv.budget.left() > 0
                and row.get("route") in ("emote", "screenshot") and (style := (row.get("render") or {}).get("style_id"))):
            cv.restyle(row, style)
            return pick_free(cv, cover_lines, identity, restyled=True)
        face_ok = is_game or row.get("face_source") == "emote_no_live_host" or tv.get("face_recognizable") is not False
        if tv["status"] != "FAIL" and face_ok:
            lead = f"免费候选排第 {position + 1} 的 {row['id']}" if position else f"免费候选中排最前的 {row['id']}"
            if row.get("repeat"):
                lead += f"（{row['repeat']}；没有不重复的免费候选合格，不为换样子出 AI 图）"
            skipped = f"；前 {position} 名缩略图未过" if position else ""
            return Picked(row["id"], f"{lead}（{row['score']['total']} 分）缩略图{cv.thumbs[row['id']]['status']}{skipped}",
                          dict(cv.thumbs) if restyled else {r["id"]: cv.thumbs[r["id"]] for r in ranked[:position + 1]},
                          None, None)
    return None


def pick_cover(cv: Cover, cover_lines: Sequence[str], title: str, identity: str) -> Picked | CoverRenderResult:
    """The eligible candidate whose thumbnail passes, else the fallback: CPA's look among the candidates not vetoed on their
    material and not leaving out a guest (cover_redo.fallback_pool), else (all of them are) the one with the fewest
    vetoes, flagged (step 10 sends nothing on it)."""
    ctx, rows, calls, process = cv.ctx, cv.log.rows, cv.calls, cv.process
    ranked = rank(rows, repeats=lambda r: bool(r.get("repeat") or r.get("look_repeat")),
                  target_px=round(rules("cover")["face_target_frac"] * 1080), floor_px=floor_px())
    intent = getattr(ctx, "_cover_layout_intent", None) or {}
    if intent.get("allow_paid_after_refusal"):
        paid_ranked = [r for r in ranked if r.get("route") in COVER_AI_ROUTES]
        if not paid_ranked and ranked and all(below_floor(r, floor_px()) for r in ranked):
            return CoverRenderResult(False, reason="COVER_LAYOUT_INAPPLICABLE", note="AI 图没有合格候选，继续下一个构图", cpa=calls, process=process)
        if paid_ranked:
            _face_retry(cv, paid_ranked, paid=True)
            ranked = paid_ranked
    if ranked:
        chosen, why, thumbs = choose_checked(ranked, lambda cid: cv.thumb(cid, cover_lines, identity))
        if thumbs and all(v.get("punch_legible") is False for v in thumbs.values()):
            process.append("所有候选在缩略图上字都无法读清；停片")
            return CoverRenderResult(False, reason="COVER_TEXT_UNREADABLE", note="所有候选缩略图的字都无法读清", cpa=calls, process=process)
        return Picked(chosen, why, {**cv.thumbs, **thumbs}, None, None)
    from .step6_cover_fallback import choose_vetoed
    clean, rendered = cover_redo.fallback_pool(rows)
    if not rendered:
        codes = list(dict.fromkeys(str(r.get("failure") or v) for r in rows for v in ([r.get("failure")] if r.get("failure") else cover_redo.vetoes_of(r))))
        detail = f"no rendered image ({'、'.join(codes)})" if codes else "no rendered image"
        return CoverRenderResult(False, reason="COVER_NO_ELIGIBLE_CANDIDATE", note=detail, cpa=calls, process=process)
    safe = [row for row in rendered if not cover_redo.hard_visual_vetoes(row)]
    if not safe:
        detail = "；".join(f"{row['id']}：{'、'.join(cover_redo.hard_visual_vetoes(row))}，"
                          f"字号 {row.get('punch_font_size')}px，文字框 {(row.get('render') or {}).get('measured_lines')}，"
                          f"人脸框 {(row.get('verdict') or {}).get('face')}" for row in rendered)
        process.append("所有候选均触及字遮脸或字号下限：" + detail)
        return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", note=detail, cpa=calls, process=process)
    vetoed = "全部候选被代码否决：" + "；".join(f"{r['id']}（{'、'.join(r['score'].get('vetoes') or [])}）" for r in rows)
    if not clean:
        best = cover_redo.fewest_vetoes(safe)
        flag = cover_redo.material_flag(best)
        process.extend([vetoed, cover_redo.flag_line(flag)])
        return Picked(best["id"], f"所有候选都被素材类否决或漏了该上封面的嘉宾，取否决项最少的 {best['id']}（{len(cover_redo.vetoes_of(best))} 项；上线前停下）",
                       {**cv.thumbs, best["id"]: cv.thumb(best["id"], cover_lines, identity)}, None, flag)
    try:
        fallback = choose_vetoed(ctx, clean, title=title, lines=list(cover_lines), model=vision_models()[0], frame=cv.frame_remote)
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        reason = "CPA_CALL_FAILED" if ("CPA_FALLBACK_FAILED" in str(exc) or "CPA_QUOTA_REFUSED" in str(exc)) else "COVER_VISION_CHOICE_FAILED"
        return CoverRenderResult(False, reason=reason, note=str(exc), cpa=calls, process=process)
    if fallback is None:
        return CoverRenderResult(False, reason="COVER_NO_ELIGIBLE_CANDIDATE", note="no rendered image", cpa=calls, process=process)
    chosen = fallback["choice"]["chosen"]
    calls.extend(cover_candidate_calls({"calls": fallback["calls"]}))
    process.append(vetoed + f"；CPA 看图选择 {chosen}：{fallback['choice']['reason']}")
    thumb = cv.thumb(chosen, cover_lines, identity)
    if thumb.get("punch_legible") is False:      # the chooser's pick is read like any candidate (213850 went out through here unread)
        process.append(f"CPA 看图选中的 {chosen} 缩略图上的字读不对：{str(thumb.get('reason', ''))[:200]}；停片")
        return CoverRenderResult(False, reason="COVER_TEXT_UNREADABLE", note=f"{chosen}：{str(thumb.get('reason', ''))[:300]}",
                                 cpa=calls, process=process)
    return Picked(chosen, f"全部候选被代码否决，CPA 看图选择 {fallback['choice']['reason']}", {**cv.thumbs, chosen: thumb}, fallback, None)


def blocks_cover(cv: Cover | Rechoice, winner: Mapping[str, object], cover_lines: Sequence[str], *, title: str, identity: str,
                 names: Sequence[str], tag: str = "", adopted: bool = False):
    """The chosen cover again with its words in blocks (cover_blocks), or the outcome that says why it stays as it is.  `adopted`: the
    words were fixed by a later step (the review): the blocks only lay out exactly those lines."""
    from .cover_blocks import Outcome, try_blocks
    from .step6_title import cover_text_problems, title_inputs

    if (winner.get("spec") or {}).get("stack"):
        return Outcome(reason="已按定稿逐组折行", process=["封面字已在候选图上逐组折行，沿用盲读核对过的原图"])
    if not title:
        return Outcome(reason="没有标题，块文字无从核对")
    track, subtitles, srt_text = title_inputs(cv.ctx, names)
    return try_blocks(cv, winner, cover_lines, title=title, identity=identity, names=names, subtitles=subtitles,
                      plain=" ".join(str(c["text"]) for c in track), cues=[str(c["text"]) for c in track],
                      text_problems=lambda rows: cover_text_problems(cv.ctx, rows, srt_text), tag=tag, adopted=adopted,
                      thumb=lambda cid, lines=None, punch_line=None: (
                          cv.thumb(cid, list(lines if lines is not None else cover_lines), identity, punch_line)
                          if punch_line is not None else cv.thumb(cid, list(lines if lines is not None else cover_lines), identity)))


class Rechoice:
    """What the layout choice (blocks_cover) needs of a Cover when the cover already exists and only its words changed (step 9's
    review): the context, the job step 6 sent the media host, the calls made, and the thumbnail verdicts by candidate id."""

    def __init__(self, ctx: Ctx, job: dict, calls: list[CpaEvent]) -> None:
        self.ctx, self.job, self.calls, self.thumbs = ctx, job, calls, cast("dict[str, ThumbVerdict]", {})

    def thumb(self, cid: str, cover_lines: Sequence[str], identity: str, punch_line: str | None = None) -> ThumbVerdict:
        cache = getattr(self, "_thumb_cache", None)
        if cache is None:
            cache = self._thumb_cache = {}
        key = (cid, tuple(cover_lines), punch_line)
        if key not in cache:
            cache[key] = _thumb(self.ctx, cid, rules("cover")["thumb_width_px"], cover_lines, identity, self.calls,
                                job=self.job, punch_line=punch_line)
            self.thumbs[cid] = cache[key]
        return cache[key]

    def glyph(self, pairs: Sequence[Sequence[str]], lines: Sequence[str]):
        from .cover_blocks import glyph_doubts
        return glyph_doubts(self.ctx, self.job, pairs, lines)


def rechoose_layout(ctx: Ctx, winner: Mapping[str, object], cover_lines: Sequence[str], *, title: str, identity: str,
                    names: Sequence[str], calls: list[CpaEvent], tag: str):
    """THE layout choice again for a cover whose words changed after step 6 (70-cover: 「改过的封面字重新选版式」; the channel's request to 「流浪小狗」 and drew it again on the layout chosen before, though the blocks layout
    he had chosen was open to it).  The layouts that are new to this picture come first: the text blocks (blocks_cover: the same
    writer, renderer, face rule and post-render check as step 6); the caller keeps the layout it had when the outcome says it does not
    apply.  `tag` names the redraw's files (they never replace step 6's)."""
    job = json.loads((ctx.clip_dir / "cover/job.json").read_text(encoding="utf-8"))
    return blocks_cover(Rechoice(ctx, job, calls), winner, cover_lines, title=title, identity=identity, names=names, tag=tag, adopted=True)


def place_cover(cover_path: Path, cand_dir: Path, chosen: str, blocks, thumbs: Mapping[str, ThumbVerdict], glyph: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write cover.png (the blocks picture when the blocks applied, else the chosen candidate's) through cover_thumb.write_cover, and return
    what choose.json records about it: step 9 compares and reviews exactly this picture (`cover_blocks.is_written_cover`), never a guess by file name."""
    shown = Path(blocks.image) if blocks.applied else cand_dir / f"{chosen}.png"
    data = shown.read_bytes()
    verdict = blocks.verdict if blocks.applied else thumbs.get(chosen)
    write_cover(cover_path, data, verdict)
    return cover_record(data, "blocks" if blocks.applied else "candidate", shown.name, verdict, glyph)   # the verdict and glyph record of THIS picture: the package review reads them, not the candidate row's


def record_cover(cv: Cover, picked: Picked, cover_lines: Sequence[str], boxes: Mapping[str, list[list[int]] | None] | None,
                  *, frame_s: float | None, thumb_s: float, started: float, title: str = "", identity: str = "",
                  names: Sequence[str] = ()) -> CoverRenderResult:
    """choose.json (every round's candidates and why the next round was made), the contact sheet, cover.png, the route record
    and the PROCESS lines of the chosen cover."""
    from src.autoslice.title_cover_scoring import contact_sheet

    ctx, plan, rows, calls, process = cv.ctx, cv.plan, cv.log.rows, cv.calls, cv.process
    chosen, why, thumbs, fallback = picked.chosen, picked.why, picked.thumbs, picked.fallback
    for row in rows:
        row["thumb"] = thumbs.get(row["id"])
    for record in cv.log.rounds:       # the thumbnail verdicts exist only now
        for candidate in cast("list[dict[str, object]]", record["candidates"]):
            candidate["thumb"] = thumbs.get(str(candidate["id"]))
    cand_dir = ctx.clip_dir / "cover/cand"
    winner = next(r for r in rows if r["id"] == chosen)
    guests = cover_record_guests(ctx, plan, winner, process)
    full_lines = plan.get("full_cover_lines")
    target_lines = list(full_lines) if isinstance(full_lines, list) and full_lines else list(cover_lines)
    must_blocks = bool(isinstance(full_lines, list) and full_lines and rules("cover").get("blocks_enabled"))
    blocks = blocks_cover(cv, winner, target_lines, title=title, identity=identity, names=names)
    if (must_blocks and not blocks.applied and "没有多块字" not in blocks.reason
            and not (len(target_lines) <= 2 and "逐像素的脸蒙版" in blocks.reason)):
        note = f"LAYOUT_TEXT_REFUSED: 多位置分块未排下（{blocks.reason}）"
        process.extend(blocks.process or [note])
        from .cover_layout_feedback import frame_refusal
        return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", note=note, cpa=calls, process=process,
                                 capacity=frame_refusal() if blocks.frame_refused else None)
    cover_lines = target_lines
    cover_path = _local(ctx, "cover/cover.png")
    process.extend(blocks.process or [f"多块字：{winner['id']} 留现行版式：{blocks.reason}"])
    drawn = blocks.result if blocks.applied else ((winner.get("render") or {}).get("style_selection") or {})   # the picture that becomes the cover
    glyph = drawn.get("glyph")
    cover_written = place_cover(cover_path, cand_dir, chosen, blocks, thumbs, glyph)
    if read := [d for d in cover_written["verdict"].get("glyph_doubts") or [] if d.get("status") == "COVER_GLYPH_AMBIGUOUS"]:
        process.append("封面字字形相同的提示（缩略图判官存疑，实测画成同一个样子）：" + "；".join(str(d.get("reason")) for d in read)
                       + "；英文字母和数字不换字体、字不改，交第 9 步复审单独看")
    timing = timing_line(cv.runs, frame_s=frame_s, thumb_s=thumb_s, total_s=time.monotonic() - started)
    choose_path = _local(ctx, "cover/cand/choose.json")
    first = cv.log.rounds[0]
    generated = winner["route"] in COVER_AI_ROUTES
    from .cover_layout_feedback import tier_record
    tier = tier_record(ctx, (winner.get("render") or {}).get("template_id"), generated)
    made_t = cv.log.made[chosen][1]       # the frame the chosen cover was made on (a redo can have changed it)
    if made_t != first["frame_t"] and (redone := next((d for d in cv.redo_docs.values() if d["chosen"] == made_t), None)):
        cover_kept.note_frame(ctx, redone)     # a rerun keeps the redo frame the cover is on
    choose_path.write_text(json.dumps({
        "rows": [candidate_record(r) for r in rows], "chosen": chosen,
        "selected": {"id": chosen, "reason": why, "thumb": (thumbs.get(chosen) or {}).get("status"),
                     "thumb_all_failed": bool(thumbs) and all(t["status"] == "FAIL" for t in thumbs.values())},
        "infeasible_routes": first["infeasible"], "tool_failures": cv.failures,
        "vetoed": [{"id": r["id"], "vetoes": r["score"].get("vetoes") or []} for r in rows if r["score"]["status"] != "ELIGIBLE"],
        "recent": plan["recent"], "participants": plan["participants"], "roster": plan.get("roster"),
        "cover": cover_written, "cover_lines": list(cover_lines), "stages": cv.stages, "emote_pick": cv.emote_pick, "timing": timing,
        "rounds": cv.log.rounds, "redo": {"limit": cv.budget.limit, "used": cv.budget.used},
        "material_flag": picked.flag, "layout_tier": tier,
        "cover_blocks": {"applied": blocks.applied, "reason": blocks.reason, "writes": blocks.writes, "rewrote_for": blocks.rewrote_for, "result": blocks.result},
        "model_calls": [{"call": c.get("call_id"), "kind": c.get("kind"), "model": c.get("model"), "elapsed_s": c.get("elapsed_s")}
                        for c in calls], "fallback_choice": fallback and fallback["choice"]
        or picked.flag and {"chosen": chosen, "reason": why, "method": "fewest_vetoes"}}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    try:
        sheet = str(contact_sheet(cand_dir, cast("list[dict[str, JsonValue]]", rows), chosen))
    except (OSError, ValueError):
        sheet = ""
    src_row = next((r for r in cv.log.raw if r["id"] == chosen), cast(CoverCandidate, {}))
    own = (src_row.get("generation") or {}).get(winner["route"]) or {}
    route: CoverRoute = {"method": "skill.candidates", "route_schema": "lidousha-title-cover-route.v1", "at": utc_now_iso(),
             "recording_date": ctx.session.get("recording_date"),
             "chosen": {"id": chosen, "route": winner["route"], "main_emote": winner.get("main_emote"),
                        "score": winner["score"], "style_id": blocks.result.get("style_id") if blocks.applied else (winner.get("render") or {}).get("style_id"),
                        "layout": "blocks" if blocks.applied else (winner.get("render") or {}).get("layout"),
                        "host_side": (winner.get("render") or {}).get("host_side"),
                        "colors": (winner.get("render") or {}).get("colors"),
                        "background_id": (winner.get("background") or {}).get("id"),
                        "punch_font_size": blocks.result.get("punch_font_size") if blocks.applied else winner.get("punch_font_size"),
                        "composition_key": cover_composition_key(winner["route"], winner.get("render"),
                                                                 winner.get("main_emote"), plan.get("brief")),
                        "template_id": "blocks" if blocks.applied else (winner.get("render") or {}).get("template_id"),
                        "cover_layout": winner.get("cover_layout"), "layout_tier": tier, "font_id": drawn.get("font_id")},
             "peers": plan.get("peers"), "host_side_reason": cover_host_side(plan, boxes)[1],
             "guests": guests,
             "image_generation_used": generated,
             "image_gen_model": (own.get("model") or "UNKNOWN") if generated else "none",
             "reported_model": (own.get("reported_model") or "UNKNOWN") if generated else None,
             "generation": src_row.get("generation") or {},
             "candidates": [{"id": r["id"], "route": r["route"], "status": r["status"], "score": r["score"],
                             "note": r.get("note")} for r in rows],
             "choose": str(choose_path), "sheet": sheet}
    if picked.flag:
        route["material_flag"] = picked.flag
    if made_t != first["frame_t"]:
        route["frame_s"] = cast(float, made_t)
    route["base_frame"] = base_frame(ctx, float(made_t))
    process.extend(_cover_summary_lines(cv, rows, winner, route, why, generated, timing))
    if tier:
        process.append(f"封面走的档位：{tier['name']}（构图 {tier['template_id']}）")
    return CoverRenderResult(True, products={"cover": str(cover_path), "choose": str(choose_path), "route": route},
                       note=f"cover t={made_t:.2f}s lines={list(cover_lines)} chosen={chosen}", cpa=calls, process=process, glyph=glyph)


def cover_record_guests(ctx: Ctx, plan: CoverPlan, winner: CoverCandidate, process: list[str]) -> dict[str, JsonValue]:
    """The chosen cover's guests (cover_guests: the four sets, the last read off the chosen picture by the judge), and,
    when the cover goes without a guest for want of a picture, the day's record of pictures to fetch and a PROCESS line."""
    roster = plan.get("roster")
    if not roster:
        return {}
    missing = [*roster["missing"], *({"name": d["name"], "why": d["why"]} for d in cover_guests.faceless(winner))]
    seen = cover_guests.visible(winner, plan["participants"][0] if plan["participants"] else "")
    lost = {m["name"] for m in missing}
    unseen = [name for name in roster["required"] if name not in seen and name not in lost]   # the flag stops step 10 on them
    out: dict[str, JsonValue] = {
        "source": roster["source"], "present": list(roster["present"]), "mentioned": list(roster["mentioned"]),
        "needed_on_cover": list(roster["needed_on_cover"]), "actually_visible": cast("JsonValue", seen),
        "missing": cast("JsonValue", missing), "not_visible": cast("JsonValue", unseen),
        "on_cover": [{k: g[k] for k in ("name", "asset_id", "sha256", "source_url")} for g in winner.get("guests_on_cover") or []]}
    if roster["needed_on_cover"]:
        process.append(f"封面上的嘉宾：该交代 {'、'.join(roster['needed_on_cover'])}；判官在成图上看得见 {'、'.join(seen) or '无'}"
                       + (f"；缺图 {'、'.join(m['name'] for m in missing)}" if missing else "")
                       + (f"；有图却在成图上看不见 {'、'.join(unseen)}（上线前停下）" if unseen else ""))
    if missing:
        path = cover_guests.note_wanted(ctx, missing)
        process.append(f"缺图的嘉宾记进当天待补：{path}（{'、'.join(m['name'] + '：' + m['why'] for m in missing)}）")
    return out


def _cover_summary_lines(cv: Cover, rows: Sequence[CoverCandidate], winner: CoverCandidate, route: CoverRoute, why: str,
                         generated: bool, timing: str) -> list[str]:
    chosen = winner["id"]
    out = ["封面候选得分（人物×3、字号×2、贴合、真实、新鲜；CPA 看图逐项给理由）：" + "；".join(
        f"{r['id']} " + (f"{r['score']['total']} 分（P{r['score']['P']} T{r['score']['T']} H{r['score']['H']} "
                         f"C{r['score']['C']} V{r['score']['V']}；脸 {r.get('face_px')}px/{r.get('face_status')}）"
                         if r["score"]["status"] == "ELIGIBLE" else "淘汰 " + "、".join(r["score"].get("vetoes") or []))
        for r in rows)]
    if redos := sum(1 for rec in cv.log.rounds if rec.get("redone")):
        out.append(f"封面重做共 {redos} 次（上限 {cv.budget.limit}，与封面字缩短共用）；各轮：" + "；".join(
            f"第 {rec['round']} 轮（帧 {rec['frame_t']}s）" + "、".join(
                f"{c['id']} " + ("合格" if cast("dict[str, object]", c["score"])["status"] == "ELIGIBLE" else "淘汰")
                for c in cast("list[dict[str, object]]", rec["candidates"])) for rec in cv.log.rounds))
    winner_score = f"{winner['score']['total']} 分" if "total" in winner["score"] else "未评分"
    out.append(f"封面采用：{chosen}（{winner['route']}，{winner_score}）：{why}；"
               + (f"生图 {route['image_gen_model']}（上游报告 {route['reported_model'] or 'UNKNOWN'}）" if generated
                  else "这张没有用生图（image_generation_used=false）")
               + ("；这张图是本片前一遍已出的，这一遍没有再生图" if generated and (route["generation"].get(winner["route"]) or {}).get("kept") else ""))
    if flagged := [f"{r['id']} 笑点 {r.get('punch_font_size')}px 低于 {r.get('punch_floor_px')}px" for r in rows
                   if r.get("punch_below_floor")]:
        out.append("笑点字没有达到下限（记录并标注，不阻塞）：" + "；".join(flagged))
    picked = route["chosen"]
    out.append(f"封面字的风格（仓库风格表轮换）：{picked['style_id']}，字色 {'/'.join(picked['colors'] or [])}，"
               f"梗字 {picked['punch_font_size']}px，版式 {picked['layout']}；主播在{picked['host_side']}（{route['host_side_reason']}）")
    out.append(f"封面采用的{winner.get('cover_layout_note') or '构图样板：没有记录（这条路线没有走样板选择）'}")
    out.append(timing)
    return out
