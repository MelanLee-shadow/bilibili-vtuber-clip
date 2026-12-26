"""A composition refused because of the FRAME changes the frame in the same pass; only a refusal of the WORDS goes back to the writer.

Production 252580_444690 (12-09, frame 165.0 s): the host leans into the camera and her head is out of the picture, so most
compositions were refused HEAD_TOP_UNMEASURED and the left column said "first line at most 0 characters, punch line at most 0".
No shorter words fit that picture, yet the pair was sent back to the writer once, then the pass stopped on COVER_LAYOUTS_EXHAUSTED.
A refusal is about whatever it cannot be fixed without: the frame (nothing legal fits it, however short) or the words (shorter
ones would fit).  Frame refusals change the frame and keep the title and cover words; one refusal of the words keeps the
old way (the writer writes the pair again).

The runs below go through the real step 6 (step6_title_cover: composition order, settle, the frame swap with its cut, boxes
read and budget, the frame bookkeeping of cover_kept).  Only what a model or the media host answers is a fake: the cover jobs
refuse or render by the frame they were cut at, the way cover_compose.py's rows say it."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
import test_cover_u608_order as order
from fakes import FakeCpa, FakeRemote, cover_verdict, fake_cover, make_ctx, srt
from test_cover_u608_flow import _intent, _title

from src.autoslice.manual_lane import cover_blocks, cover_kept, cover_layout_feedback, step6_cover, step6_title
from src.autoslice.manual_lane.adapters import RemoteResult

RD = "/r/clip"
TIMES = [12.0, 20.0, 28.0, 36.0]
FRAMES = {"chosen": 12.0, "times": TIMES, "checked": [{"t": t, "verdict": "CLEAN"} for t in TIMES], "frame_size": [1920, 1080],
          "boxes": {"danmaku": [[1650, 700, 1830, 1080]], "person": [[1256, 298, 1755, 909]], "face": [[1380, 300, 1620, 560]]}}
ORIGINAL_WORDS = ["她破防了", "怎么搞"]
TEMPLATES = ("top-two", "side-left", "bottom")
CAP = {"template_id": "x", "text": "top", "rows": "lines", "semantic_lines": 2, "first_max": 6, "punch_max": 6, "font_min_px": 120,
       "font_preferred_px": 160, "zones": [[0, 1920, 0, 100]], "min_lines": 1, "max_lines": 2}
NOTHING_FITS = dict(CAP, first_max=0, punch_max=0, fits=False, zone_limits={"punch_chars": 0, "context_chars": 0, "rows": 0})
SHORTER_FITS = dict(CAP, first_max=4, punch_max=4, fits=True, zone_limits={"punch_chars": 4, "context_chars": 4, "rows": 2})
HEAD_TOP = ("LAYOUT_INAPPLICABLE", {"cause": "HEAD_TOP_UNMEASURED"}, 0)          # the head is out of the picture: nothing can be framed
ZERO_ROOM = ("LAYOUT_TEXT_REFUSED", {"capacity": NOTHING_FITS}, 23)               # the text area holds no legal punch line
TOO_LONG = ("LAYOUT_TEXT_REFUSED", {"capacity": SHORTER_FITS}, 23)                # four characters would fit: the words are too long


class World:
    """The media host: a cover job renders when the frame it was cut at is not in `refusing`, else every route of it is refused as
    `refusal[template]` (kind, extra row fields, exit code) says.  `answers[t]` overrides one frame's answer."""

    def __init__(self, tmp_path, monkeypatch, *, refusing, refusal=HEAD_TOP, retry=None):
        self.refusing, self.refusal, self.now, self.jobs = set(refusing), refusal, None, []
        self.remote = FakeRemote(on_script=self.script)
        self.cpa = FakeCpa([_title(ORIGINAL_WORDS)])
        self.ctx = make_ctx(tmp_path, remote=self.remote, cpa=self.cpa)
        self.ctx.state.data["cover_retry"] = dict(retry or {})
        (self.ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
        (self.ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
        monkeypatch.setattr(cover_layout_feedback, "prepare", lambda ctx, names: _intent(*TEMPLATES))

    def script(self, name, body, remote):
        if name == "s6-frame":
            remote.files[f"{RD}/cover/frames.json"] = json.dumps(FRAMES).encode()
        elif cut := re.search(r"-ss (\S+) -i", body):                     # the pass's own frame cut, or the swap's
            self.now = float(cut.group(1))
        elif name.startswith("s6-cover-redo-boxes"):                      # pick_frame.py --boxes-only <frame> <boxes json>
            target = re.search(r"--boxes-only \S+ (\S+)", body).group(1)
            remote.files[target] = json.dumps({"boxes": FRAMES["boxes"], "frame_size": [1920, 1080], "calls": []}).encode()
        elif name.startswith("s6-cover-job"):
            job = json.loads(remote.files[f"{RD}/cover/{re.search(r'cover/(job-[^ ]+[.]json)', body).group(1)}"])
            self.jobs.append(dict(job, at=self.now))
            if self.now not in self.refusing:
                fake_cover(remote, RD, rows=[("screenshot", cover_verdict(people=("李豆沙",), face=(1250, 300, 1650, 760)))], calls=[], body=body)
                return RemoteResult(0, "", "")
            kind, more, rc = self.refusal[job["layout_target"]] if isinstance(self.refusal, dict) else self.refusal
            rows = [{"id": r, "route": r, "status": "RENDER_FAILED", "failure": f"{kind}: {job['layout_target']}: refused", **more}
                    for r in job["routes"]]
            remote.files[f"{RD}/cover/cand/{job['result']}"] = json.dumps({"rows": rows, "calls": []}).encode()
            return RemoteResult(rc, "", "")
        return RemoteResult(0, "", "")

    def run(self):
        return step6_title.step6_title_cover(self.ctx)

    @property
    def retry(self):
        return self.ctx.state.data["cover_retry"]

    def frames_of(self, template):
        """The frames the composition was made on, in order, once each (a composition is one job per route group)."""
        return list(dict.fromkeys(j["at"] for j in self.jobs if j["layout_target"] == template))

    def names(self):
        return [n for n, _ in self.remote.scripts]

    def words_asked(self):
        """The calls that write words: the title writer, the cover text mends."""
        return [c for c in self.cpa.calls if c == "title" or "mend" in c or "fix" in c]


def test_every_composition_refusing_the_frame_changes_the_frame_and_keeps_the_words(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, refusing={12.0})
    out = world.run()
    assert out.ok, (out.reason, out.note, out.process)
    assert world.frames_of(TEMPLATES[0]) == [12.0, 20.0]       # same first composition, next frame
    assert [world.frames_of(t) for t in TEMPLATES[1:]] == [[12.0], [12.0]]
    cands = json.loads((world.ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert cands["cover_lines"] == ORIGINAL_WORDS                                                       # the words the writer wrote
    assert not [c for c in world.cpa.calls if "mend" in c or "fix" in c]             # no mend, no second title write
    assert world.names().count("s6-cover-swap-frame-1") == 1 and "s6-cover-redo-boxes-s1" in world.names()
    assert world.retry["refused_frames"] == [12.0] and world.retry["used"] == 1 and not world.retry.get("words")
    assert not any(set(j["routes"]) & {"cutout", "ai_sticker", "ai_scene"} for j in world.jobs)         # no paid picture on the refused frame
    assert any("是这一帧的问题，不改字" in line and "20.00s" in line for line in out.process)
    assert cands["cover_route"]["frame_s"] == 20.0 and world.retry["kept_frame"]["chosen"] == 20.0      # a rerun keeps the frame it lives on


def test_a_capacity_of_zero_characters_is_the_frames_refusal_too(tmp_path, monkeypatch):
    """The left column of production: `first line at most 0 characters, punch line at most 0` is no refusal of the words."""
    world = World(tmp_path, monkeypatch, refusing={12.0}, refusal=ZERO_ROOM)
    out = world.run()
    assert out.ok, (out.reason, out.note)
    assert {j["at"] for j in world.jobs} == {12.0, 20.0} and not world.words_asked()[1:] and "words" not in world.retry
    assert world.retry["refused_frames"] == [12.0]


def test_the_frame_it_moved_to_refused_as_well_is_recorded_and_the_next_one_is_tried(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, refusing={12.0, 20.0})
    out = world.run()
    assert out.ok, (out.reason, out.note)
    assert world.frames_of(TEMPLATES[0]) == [12.0, 20.0, 28.0]
    assert world.retry["refused_frames"] == [12.0, 20.0] and world.retry["used"] == 2 and not world.retry.get("words")


def test_every_alternate_refused_stops_on_the_frame_and_names_every_frame_it_stood_on(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, refusing=set(TIMES))
    out = world.run()
    assert not out.ok and out.reason == "COVER_LAYOUTS_EXHAUSTED" and out.note.startswith(cover_layout_feedback.FRAME_REFUSED)
    assert world.retry["used"] == 2 and not world.retry.get("words") and len(world.words_asked()) == 1     # the budget, not the writer
    assert world.retry["refused_frames"] == [12.0, 20.0, 28.0] and world.retry["released"] is True       # the last frame is refused by the stop
    assert world.frames_of(TEMPLATES[0]) == [12.0, 20.0, 28.0]


def test_the_alternates_running_out_before_the_budget_stops_on_the_frame(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, refusing=set(TIMES), retry={"refused_frames": [28.0, 36.0]})
    out = world.run()
    assert not out.ok and out.note.startswith(cover_layout_feedback.FRAME_REFUSED) and "没有别的帧可换" in out.note
    assert world.retry["used"] == 1 and sorted(world.retry["refused_frames"]) == [12.0, 20.0, 28.0, 36.0]
    assert len(world.words_asked()) == 1


def test_one_refusal_of_the_words_among_frame_refusals_still_goes_back_to_the_writer(tmp_path, monkeypatch):
    refusal = {"top-two": HEAD_TOP, "side-left": TOO_LONG, "bottom": ZERO_ROOM}
    world = World(tmp_path, monkeypatch, refusing={12.0}, refusal=refusal)
    out = world.run()
    assert out.ok and out.rewind and world.retry["words"]["by"] == "title_cover"        # the pair is sent back with the room it has
    assert "封面字放不下" in world.retry["words"]["why"][0] and "4" in world.retry["words"]["why"][0]
    assert "s6-cover-swap-frame-1" not in world.names() and not world.retry.get("used") and "refused_frames" not in world.retry


def test_a_composition_that_does_not_apply_for_its_own_reasons_does_not_hold_back_the_frame_swap(tmp_path, monkeypatch):
    other = ("LAYOUT_INAPPLICABLE", {}, 0)                                              # e.g. no free corner for the emote: not the frame, not the words
    world = World(tmp_path, monkeypatch, refusing={12.0}, refusal={"top-two": HEAD_TOP, "side-left": other, "bottom": HEAD_TOP})
    out = world.run()
    assert out.ok and {j["at"] for j in world.jobs} == {12.0, 20.0} and not world.retry.get("words")


def test_a_refusal_with_no_head_top_is_the_frames_whatever_the_capacity_says():
    assert cover_layout_feedback._capacity_tool().refused_by_frame(SHORTER_FITS, "HEAD_TOP_UNMEASURED")
    assert cover_layout_feedback._capacity_tool().refused_by_frame(NOTHING_FITS)
    assert not cover_layout_feedback._capacity_tool().refused_by_frame(SHORTER_FITS)
    assert not cover_layout_feedback._capacity_tool().refused_by_frame(None)           # nothing measured: the old way, the words
    tool = cover_layout_feedback._capacity_tool()
    assert [tool.frame_cause(w) for w in ("HEAD_TOP_UNMEASURED", "x: KEEPS_OUTSIDE", "FACE_EMPTY", "RENDER_REFUSED: 58px")] == [
        "HEAD_TOP_UNMEASURED", "KEEPS_OUTSIDE", "FACE_EMPTY", None]


def test_the_composer_records_why_a_frame_with_no_head_top_refused_the_composition(monkeypatch):
    """cover_compose.py itself (the producer), with the renderer's window refusal: the row says the cause as a code."""
    compose, run, _tries = order._compose_run(monkeypatch, {})

    def make():
        raise compose.layouts.TemplateRefused("HEAD_TOP_UNMEASURED")
    run.make = make
    compose.compose(run, "screenshot", run.make)
    row = run.failed[0]
    assert row["failure"].startswith("LAYOUT_INAPPLICABLE:") and row["cause"] == "HEAD_TOP_UNMEASURED"
    cover = SimpleNamespace(process=[], calls=[], runs=[])
    result = cover_layout_feedback.free_failure(cover, run.failed)
    assert cover_layout_feedback.by_frame(result) and result.reason == "COVER_LAYOUT_INAPPLICABLE"


def test_the_aggregate_of_a_frames_rows_says_frame_only_when_no_row_is_the_words():
    cover = SimpleNamespace(process=[], calls=[], runs=[])
    row = {"id": "screenshot", "route": "screenshot", "status": "RENDER_FAILED"}
    zero = dict(row, failure="LAYOUT_TEXT_REFUSED: t: x", capacity=NOTHING_FITS)
    long = dict(row, id="emote", route="emote", failure="LAYOUT_TEXT_REFUSED: t: x", capacity=SHORTER_FITS)
    unmeasured = dict(row, failure="LAYOUT_TEXT_REFUSED: t: x")
    assert cover_layout_feedback.by_frame(cover_layout_feedback.free_failure(cover, [zero]))
    assert not cover_layout_feedback.by_frame(cover_layout_feedback.free_failure(cover, [zero, long]))
    assert not cover_layout_feedback.by_frame(cover_layout_feedback.free_failure(cover, [unmeasured]))


def test_a_stop_refuses_every_frame_the_pass_moved_to_not_only_the_one_it_started_on(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.state.data["cover_retry"] = {}
    cover_kept.passed(ctx, (12.0, "note", None))
    cover_kept.tried(ctx, 20.0)
    cover_kept.tried(ctx, 20.0)
    cover_kept.release(ctx, "CPA_CALL_FAILED")                    # a service that did not answer says nothing of any frame
    assert "refused_frames" not in ctx.state.data["cover_retry"]
    cover_kept.release(ctx, "COVER_NO_ELIGIBLE_CANDIDATE")
    assert ctx.state.data["cover_retry"]["refused_frames"] == [12.0, 20.0]


def test_the_redos_other_frame_is_one_the_pass_stood_on(tmp_path):
    """cover_redo's alternate frame (a route that found no face is made again on another frame) is recorded the same way."""
    from test_cover_redo import NO_FACE, Cover

    host = Cover(tmp_path, [{"screenshot": NO_FACE}])
    host.ctx.state.data["cover_retry"] = {}
    out = step6_title.step6_title_cover(host.ctx)
    assert not out.ok
    retry = host.ctx.state.data["cover_retry"]
    assert len(retry["pass_frames"]) >= 2 and sorted(retry["refused_frames"]) == sorted(retry["pass_frames"])


def test_blocks_that_no_zone_of_the_picture_can_hold_are_not_written_again(monkeypatch):
    """cover_blocks FIXABLE: the writer is asked for shorter words only when some zone could hold a punch line."""
    monkeypatch.setattr(cover_blocks, "rules", lambda name: {"blocks_enabled": True, "blocks_writes": 2})
    monkeypatch.setattr(step6_cover, "COVER_RENDERER", cover_blocks.BLOCKS_TOOL)           # a file that names BLOCKS_SCHEMA
    refused = {"status": "REFUSED", "code": "BLOCKS_NO_ROOM", "message": "BLOCKS_NO_ROOM: no room"}
    blocks = {"blocks": [{"rows": ["两边都有仇"], "zone": "head", "punch": True, "who": "李豆沙"}]}
    ctx = SimpleNamespace(remote_dir="/r", clip_dir=__import__("pathlib").Path("/c"))
    cv = SimpleNamespace(ctx=ctx, calls=[], job={"renderer": "r", "styles": "s", "font": "f", "line_speakers": ["李豆沙"]})
    winner = {"id": "screenshot", "punch_font_size": 160, "face_measured": [760, 330, 1160, 800], "guest_faces_measured": None,
              "spec": {"frame": "/r/f.png", "crop": [0, 0, 1920], "face": [100, 300, 1800, 900], "keep": [[760, 330, 1160, 800]],
                       "lines": [{"text": "x"}], "layout": "top"}}

    def attempt(capacity):
        asked = []

        def ask(ctx, call_id, prompt, *, problem, **kw):
            asked.append(call_id)
            return blocks, ""
        def run(kind, payload):
            return ({"status": "CAPACITY", "zones": ["head"], "guests": [], "style_id": "s", "capacity": capacity}
                    if kind == "capacity" else refused)
        out = cover_blocks.try_blocks(cv, winner, ["两边都有仇"], run=run, ask=ask, title="两边都有仇", identity="id", names=["李豆沙"],
                                      subtitles="1 [李豆沙] 两边都有仇", plain="两边都有仇", text_problems=lambda rows: [])
        return out, asked

    out, asked = attempt({"head": {"punch_120px_clear": None, "other_120px_clear": {"rows": 1, "chars": 5}}})
    assert out.frame_refused and out.writes == 1 and len(asked) == 1 and not out.applied       # no punch line fits anywhere: no 2nd write
    out, asked = attempt({"head": {"punch_120px_clear": {"rows": 1, "chars": 3, "by_rows": {"1": 3}}}})
    assert not out.frame_refused and out.writes == 2 and len(asked) == 2                       # a zone could hold one: shorter words may do


@pytest.mark.parametrize(("near", "expected"), [(0.01, 13.5), (3.0, 20.0)])
def test_the_swap_does_not_stop_next_to_a_frame_it_left(near, expected):
    from src.autoslice.manual_lane import cover_redo

    checked = [{"t": t, "verdict": "CLEAN"} for t in (12.0, 13.5, 20.0, 28.0)]
    assert cover_redo.alternate_frame([12.0, 13.5, 20.0, 28.0], [12.0], checked, near=near) == expected


def test_three_line_blocks_overflow_on_full_solo_table_including_columns_skips_paid_tier(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    table = cover_layout_feedback.cover_layout_rotation.load_table(step6_cover.cover_layout_table())
    facts = {"people": "solo", "lines": [], "column_rows": True, "fans_emote": False, "watching": False,
             "small_game_host": True, "guest_line": False, "before_cover_text": True}
    ordered, second, _ = cover_layout_feedback.cover_layout_rotation.order(table, facts, [], [], "a" * 64)
    templates = ordered + second
    assert any(t.get("rows") == "column" for t in templates) and any(t["template_id"] == "diagonal" for t in templates)
    ctx._cover_layout_intent = {"templates": templates, "fresh_count": len(ordered), "tiers": {}, "index": 0, "table": table}
    monkeypatch.setattr(cover_layout_feedback, "paid_last", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("paid_last must not run")))
    col_cpa_calls = []
    monkeypatch.setattr(cover_layout_feedback, "column_rows_for", lambda *a, **kw: col_cpa_calls.append(True) or (None, "COVER_TEXT_SHAPE"))

    def render_for_current(_lines):
        tpl = cover_layout_feedback.current(ctx._cover_layout_intent)
        if tpl.get("rows") == "column":
            return CoverRenderResult(
                False, reason="COVER_RENDER_FAILED_RC23",
                note=f"LAYOUT_TEXT_REFUSED: {tpl['template_id']}: 封面字没有拆成竖列的短行",
                capacity=cover_layout_feedback.capacity(tpl, table),
            )
        return CoverRenderResult(
            False, reason="COVER_RENDER_FAILED_RC23",
            note="LAYOUT_TEXT_REFUSED: 多位置分块未排下（BLOCKS_NONE_QUALIFIED：没有一种排法能让每块都放到下限字号以上）",
            capacity=None,
        )

    res, _ = cover_layout_feedback.settle(
        ctx, render_for_current([]), ["第一行很长放不下", "第二行也很长放不下", "第三行还是放不下"],
        render_for_current, [], [], SimpleNamespace(left=lambda: 0), title="标题",
    )
    assert res.reason == cover_layout_feedback.WORDS_DO_NOT_FIT
    assert not col_cpa_calls  # 8+9+8 needs >=5 rows > column_rows_max=4: pruned deterministically without CPA call


def test_single_line_and_two_line_nominal_overflows_on_full_solo_table_skip_paid_tier(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    table = cover_layout_feedback.cover_layout_rotation.load_table(step6_cover.cover_layout_table())
    facts = {"people": "solo", "lines": [], "column_rows": True, "fans_emote": False, "watching": False,
             "small_game_host": True, "guest_line": False, "before_cover_text": True}
    ordered, second, _ = cover_layout_feedback.cover_layout_rotation.order(table, facts, [], [], "b" * 64)
    templates = ordered + second
    monkeypatch.setattr(cover_layout_feedback, "paid_last", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("paid_last must not run")))

    # Case A: 1-line 17-char nominal overflow across all 7 templates (diagonal says '字数：要 2 行', column needs 5 rows > 4)
    ctx._cover_layout_intent = {"templates": list(templates), "fresh_count": len(ordered), "tiers": {}, "index": 0, "table": table}

    def render_1line(_lines):
        tpl = cover_layout_feedback.current(ctx._cover_layout_intent)
        cap = cover_layout_feedback.capacity(tpl, table)
        if tpl["template_id"] == "diagonal":
            return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23",
                                     note="LAYOUT_TEXT_REFUSED: diagonal: 字数：要 2 行，这张 1 行", capacity=cap)
        if tpl.get("rows") == "column":
            return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23",
                                     note=f"LAYOUT_TEXT_REFUSED: {tpl['template_id']}: 封面字没有拆成竖列的短行", capacity=cap)
        return CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23",
                                 note=f"LAYOUT_TEXT_REFUSED: {tpl['template_id']}: 字数：笑点行 17 字，超过 9", capacity=cap)

    res1, _ = cover_layout_feedback.settle(
        ctx, render_1line([]), ["这一行一共十七个字肯定放不下竖列也"],
        render_1line, [], [], SimpleNamespace(left=lambda: 2),
        title="标题", frame=SimpleNamespace(can_swap=lambda _b: True, boxes={"face": [[700, 300, 1100, 700]]}),
    )
    assert res1.reason == cover_layout_feedback.WORDS_DO_NOT_FIT

    # Case B: 2-line 11-char nominal overflow alongside 1 HEAD_TOP frame refusal -> still skips paid_last!
    two_tpls = [t for t in templates if t["template_id"] in ("top-two", "side-left")]
    ctx._cover_layout_intent = {"templates": two_tpls, "fresh_count": 2, "tiers": {}, "index": 0, "table": table}
    first_frame_refusal = CoverRenderResult(
        False, reason="COVER_LAYOUT_INAPPLICABLE", note="LAYOUT_INAPPLICABLE: HEAD_TOP_UNMEASURED",
        capacity=cover_layout_feedback.frame_refusal(),
    )
    second_nominal_overflow = CoverRenderResult(
        False, reason="COVER_RENDER_FAILED_RC23",
        note="LAYOUT_TEXT_REFUSED: side-left: 字数：笑点行 11 字，超过 9",
        capacity=cover_layout_feedback.capacity(two_tpls[1], table),
    )
    res2, _ = cover_layout_feedback.settle(
        ctx, first_frame_refusal, ["短句", "这一行超过九个字放不下"],
        lambda _l: second_nominal_overflow, [], [], SimpleNamespace(left=lambda: 2),
        title="标题", frame=SimpleNamespace(can_swap=lambda _b: True, boxes={"face": [[700, 300, 1100, 700]]}),
    )
    assert res2.reason == cover_layout_feedback.WORDS_DO_NOT_FIT
    assert not cover_layout_feedback.by_frame(res2)


def test_faceless_frame_is_order_independent_even_when_diagonal_precedes_host_presence_check(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    table = cover_layout_feedback.cover_layout_rotation.load_table(step6_cover.cover_layout_table())
    diag_tpl = next(t for t in table["templates"] if t["template_id"] == "diagonal")
    line_tpl = next(t for t in table["templates"] if t["template_id"] == "top-two")
    col_tpl = next(t for t in table["templates"] if t.get("rows") == "column")
    # diagonal runs FIRST (before boxes has 'face' key and before top-two emits HOST_PRESENCE_UNVERIFIED)
    ctx._cover_layout_intent = {"templates": [diag_tpl, line_tpl, col_tpl], "fresh_count": 3, "tiers": {}, "index": 0, "table": table}
    monkeypatch.setattr(cover_layout_feedback, "paid_last", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("paid_last must not run")))

    def render_seq(_lines):
        tpl = cover_layout_feedback.current(ctx._cover_layout_intent)
        if tpl["template_id"] == "diagonal":
            return CoverRenderResult(
                False, reason="COVER_RENDER_FAILED_RC23",
                note="LAYOUT_TEXT_REFUSED: diagonal: 字数：笑点行 8 字，超过 7",
                capacity=cover_layout_feedback.capacity(diag_tpl, table),
            )
        if tpl.get("rows") == "column":
            return CoverRenderResult(
                False, reason="COVER_RENDER_FAILED_RC23",
                note=f"LAYOUT_TEXT_REFUSED: {tpl['template_id']}: 封面字没有拆成竖列的短行",
                capacity=cover_layout_feedback.capacity(col_tpl, table),
            )
        return CoverRenderResult(
            False, reason="COVER_LAYOUT_INAPPLICABLE",
            note="LAYOUT_INAPPLICABLE: top-two: HOST_PRESENCE_UNVERIFIED",
            capacity=cover_layout_feedback.frame_refusal(),
        )

    res, _ = cover_layout_feedback.settle(
        ctx, render_seq([]), ["第一行正常", "八个字笑点行正常"],
        render_seq, [], [], SimpleNamespace(left=lambda: 2),
        title="标题", frame=SimpleNamespace(can_swap=lambda _b: True, boxes=None),
    )
    assert cover_layout_feedback.by_frame(res) and res.note.startswith(cover_layout_feedback.FRAME_REFUSED)
