"""U608: plan a composition before its text, ranking recent layouts behind alternatives."""

from pathlib import Path

from src.autoslice import cover_layout_rotation as rotation


TABLE = rotation.load_table(Path(__file__).resolve().parents[2] / "assets/lidousha/cover_layout_templates.json")


def _table(*ids):
    return {**TABLE, "templates": [item for item in TABLE["templates"] if item["template_id"] in ids]}


def _facts(lines, **extra):
    return {"people": "solo", "lines": lines, "column_rows": False, "route": "screenshot",
            "fans_emote": False, "watching": False, **extra}


def test_recent_layout_after_side_refusal_is_still_available():
    table = _table("side-left", "top-two")

    def attempt(template):
        if template["template_id"] == "side-left":
            raise rotation.TemplateRefused("RENDER_REFUSED: 最多 58px（下限 120px）")
        return {"punch": 200}

    _, selection = rotation.select(table, _facts(["小李当小不可以吗"]), attempt=attempt, history=["top-two"])
    assert selection["template_id"] == "top-two" and selection["rotation_tier"] == 2


def test_planning_does_not_exclude_diagonal_or_column_for_unwritten_text():
    facts = _facts(["情境", "超过七个字的笑点啊"], before_cover_text=True)
    fresh, _, _ = rotation.order(_table("column-left", "diagonal"), facts)
    assert {item["template_id"] for item in fresh} == {"column-left", "diagonal"}


def test_fitting_text_keeps_the_existing_fresh_rotation_choice():
    table = _table("side-left", "diagonal", "top-two")
    facts = _facts(["情境", "笑点"])
    _, old_choice = rotation.select(table, facts, attempt=lambda _template: {"punch": 180}, history=["top-two"])
    fresh, _, _ = rotation.order(table, {**facts, "before_cover_text": True}, history=["top-two"])
    assert fresh[0]["template_id"] == old_choice["template_id"]


def test_small_face_is_advice_but_covering_it_or_illegible_text_still_fails():
    from fakes import cover_verdict
    from src.autoslice.title_cover_scoring import score_candidate

    verdict = cover_verdict(face=(1300, 300, 1400, 400))
    row = {"route": "screenshot", "verdict": verdict, "punch_font_size": 180,
           "render": {"measured_lines": [{"x": 300, "y": 30, "w": 600, "h": 120}]}}
    def score(candidate):
        return score_candidate(candidate, participants=["李豆沙", "雾深Girimi"], recent={}, host="李豆沙")
    result = score(row)
    assert result["status"] == "ELIGIBLE" and "MAIN_FACE_BELOW_25_PERCENT" in result["advice"]
    overlap = {**row, "render": {"measured_lines": [{"x": 1300, "y": 300, "w": 100, "h": 100}]}}
    assert "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY" in score(overlap)["vetoes"]
    assert "PUNCH_BELOW_120" in score({**row, "punch_font_size": 119})["vetoes"]


def test_frame_window_keeps_small_complete_face_instead_of_rejecting_its_size():
    template = next(row for row in TABLE["templates"] if row["template_id"] == "side-left")
    made, why = rotation.window([900, 400, 1000, 500], 0, [], template["framing"])
    assert why is None and made["face_px"] < 270 and made["limited_by"] == "FACE_BELOW_PREFERRED"


def test_cold_start_does_not_funnel_every_side_refusal_into_top_two():
    """Different content hashes let each eligible fallback win after side layouts are refused."""
    import hashlib

    winners, firsts = set(), set()
    facts = {"people": "solo", "lines": ["想停闹钟却停不了", "等铃响又忘了"], "column_rows": True,
             "route": "screenshot", "fans_emote": False, "watching": False}

    def side_refused(template):
        if template["text"] in ("left", "right"):
            raise rotation.TemplateRefused("RENDER_REFUSED: 脸周围放不下文字")
        return {"punch": 200}

    for i in range(48):
        digest = hashlib.sha256(f"cold-start-{i}".encode()).hexdigest()
        fresh, _, _ = rotation.order(TABLE, facts, content_sha256=digest)
        firsts.add(fresh[0]["template_id"])
        _, sel = rotation.select(TABLE, facts, attempt=side_refused, content_sha256=digest)
        winners.add(sel["template_id"])
    assert firsts == {"column-left", "side-left", "column-right", "side-right", "top-two", "diagonal", "bottom"}
    assert winners == {"top-two", "diagonal", "bottom"}


def test_settle_splits_column_rows_end_to_end_without_unchanged_text_deadlock(tmp_path, monkeypatch):
    """Reflow the same cover text into short rows for a column layout."""
    import json
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane import cover_layout_feedback as feedback
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    col_left = next(t for t in TABLE["templates"] if t["template_id"] == "column-left")
    top_two = next(t for t in TABLE["templates"] if t["template_id"] == "top-two")
    reply = json.dumps({"cover_lines": ["跑 跑得快"],
                        "column_rows": [{"text": "跑", "punch": True}, {"text": "跑得快", "punch": True}]}, ensure_ascii=False)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([reply]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n跑跑得快\n", encoding="utf-8")
    intent = {"table": TABLE, "templates": [col_left, top_two], "fresh_count": 2,
              "tiers": {"column-left": 1, "top-two": 1}, "index": 0}
    ctx._cover_layout_intent = intent
    usable_cap = {"template_id": "column-left", "rows": "column", "fits": True, "first_max": 8, "punch_max": 8,
                  "zone_limits": {"punch_chars": 6, "rows": 4}, "zones": [[308, 900, 70, 1060]]}
    monkeypatch.setattr(feedback, "capacity", lambda *_a, **_k: usable_cap)
    monkeypatch.setattr(feedback._capacity_tool(), "describe", lambda _c: "构图 column-left")

    refused = CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23",
                                note="LAYOUT_TEXT_REFUSED: column-left: 封面字没有拆成竖列的短行", capacity=usable_cap)

    def render(lines):
        if intent.get("column_rows") == [{"text": "跑", "punch": True}, {"text": "跑得快", "punch": True}]:
            return CoverRenderResult(True, note="rendered column-left")
        return refused

    budget = type("B", (), {"left": lambda self: 1, "spend": lambda self: 1})()
    done, out_lines = feedback.settle(ctx, refused, ["跑 跑得快"], render, [], [], budget, title="【岑屿】跑得快")
    assert done.ok and out_lines == ["跑 跑得快"]


def test_multi_channel_shared_work_root_rotates_visuals_without_leaking_emotes(tmp_path, monkeypatch):
    """Two channels sharing one host work_root rotate layout/style/font across channels while keeping emotes per channel."""
    import json
    from types import SimpleNamespace
    from src.autoslice.manual_lane import cover_scope, step6_cover

    lane = tmp_path / "lane"
    lane.mkdir()
    monkeypatch.setattr(cover_scope, "for_context", lambda _ctx: lane)
    monkeypatch.setattr(cover_scope.channel, "PROFILE_ID", "mip")
    monkeypatch.setattr(cover_scope.channel, "HOST", "星桥")
    monkeypatch.setattr(step6_cover.layout_mod, "task_work_root", lambda _p: None)

    other_row = {
        "task": str(tmp_path / "qepi-task"),
        "cid": "c-qepi",
        "written_ns": 100,
        "route": {
            "method": "skill.candidates",
            "at": "2000-02-02T01:00:00Z",
            "recording_date": "2000-02-01",
            "peers": {"names": ["雾栈Qepi"]},
            "chosen": {
                "route": "emote",
                "main_emote": "qepi_01",
                "style_id": "s5-pink-blue-t3-r85-white",
                "host_side": "right",
                "layout": "top",
                "composition_key": ["emote", "top", "picture"],
                "background_id": None,
                "template_id": "top-two",
                "font_id": "rounded_heavy",
            },
        },
    }
    (lane / ".cover-history-qepi.jsonl").write_text(json.dumps(other_row, ensure_ascii=False) + "\n", encoding="utf-8")

    clip = tmp_path / "mip-task" / "clips" / "c-mip"
    clip.mkdir(parents=True)
    ctx = SimpleNamespace(clip_dir=clip, session={"recording_date": "2000-02-01"})

    own_only = step6_cover._lane_covers(ctx)
    shared = cover_scope.visual_covers(ctx, own_only)
    assert own_only == []
    assert len(shared) == 1 and shared[0]["template_id"] == "top-two"
    assert shared[0]["style_id"] == "s5-pink-blue-t3-r85-white" and shared[0]["font_id"] == "rounded_heavy"
