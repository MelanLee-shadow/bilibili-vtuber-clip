"""U608 review-layout fallback and package transaction coverage."""

import hashlib
import json

from test_review_cover_reaches_package import (
    COVER_TEXT_FIXES, NEW_LINES, SHORTEST_LINES, SHORT_LINES, TOO_LONG, _answer, _run, _small_title,
)


def test_review_retries_another_fresh_layout_without_an_extra_rewrite(tmp_path, monkeypatch):
    attempts = []

    def first_three_fail(job):
        attempts.append(job)
        return _small_title(job) if len(attempts) <= 3 else None

    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=first_three_fail)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert any(job.get("target_layout") for job in attempts[3:])
    selected = json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_route"]["chosen"]
    choice = json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text())
    assert selected["template_id"] == choice["review_render"]["render"]["template_id"]
    assert any("改试未近期使用的构图" in line for line in (ctx.clip_dir / "PROCESS.md").read_text().splitlines())


def test_invalid_repairs_still_try_fresh_layouts_with_the_last_judged_text(tmp_path, monkeypatch):
    attempts = []

    def first_fails(job):
        attempts.append(job)
        return _small_title(job) if len(attempts) == 1 else None

    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[[TOO_LONG], [TOO_LONG]], render_failure=first_fails)
    assert report.stopped_at is None and len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert len(attempts) >= 2 and all(job["lines"] == NEW_LINES for job in attempts)
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == NEW_LINES


def test_review_does_not_call_untried_pack_recomposition_a_forced_repeat(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import cover_layout_feedback

    order = cover_layout_feedback.review_order

    def one_layout_and_an_untried_pack(ctx, names):
        table, options = order(ctx, names)
        ctx._review_layout_untried = ["collab-stacked"]
        return table, options[:1]

    monkeypatch.setattr(cover_layout_feedback, "review_order", one_layout_and_an_untried_pack)
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                              rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=_small_title)
    assert report.reason == "REVIEW_COVER_NOT_APPLIED"
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "REVIEW_LAYOUT_RECOMPOSE_REQUIRED" in process and "collab-stacked" in process and "未尝试" in process


def test_review_adopts_an_audited_recomposition_without_overwriting_the_original(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cover_layout_feedback, review_cover_recompose

    order = cover_layout_feedback.review_order
    calls, attempts = [], []

    def order_with_pack(ctx, names):
        table, options = order(ctx, names)
        target = next(item for item in table["templates"] if item["template_id"] == "collab-stacked")
        return table, [options[0], target]

    def first_three_fail(job):
        attempts.append(job)
        return _small_title(job)

    def recompose(ctx, **kwargs):
        calls.append(kwargs)
        assert len(attempts) == COVER_TEXT_FIXES + 1
        assert kwargs["template"]["template_id"] == "collab-stacked"
        original = (ctx.clip_dir / "cover/cover.png").read_bytes()
        assert original in (b"png-cutout", b"png-screenshot")
        image, new_id = b"new-audited-composition", "review-recompose-test"
        audit = {"status": "PASS", "background_rgb_sha256": "new-background"}
        layout = {"template_id": "collab-stacked", "fallback": None, "skipped": [],
                  "facts": {"people": "panels", "small_game_host": True, "guest_line": False}}
        picture = {"template_id": "collab-stacked", "layout": "top", "style_id": "fixture",
                   "composition": "collab_stacked", "host_side": "middle", "colors": ["white"]}
        row = {"id": new_id, "route": "screenshot", "status": "RENDERED", "score": {"status": "ELIGIBLE", "total": 12, "C": 2},
               "face_status": "MEASURED", "face_px": 320, "face_measured": [1300, 300, 1600, 700],
               "punch_font_size": 180, "render": picture,
               "pixel_audit": audit, "cover_layout": layout}
        spec = {"id": new_id, "composition": "collab_stacked", "layout": "top", "face": [1300, 300, 1600, 700],
                "lines": [{"text": line} for line in kwargs["lines"]]}
        rendered = {"lines": kwargs["lines"], "image_sha256": hashlib.sha256(image).hexdigest(),
                    "pixel_audit": audit, "spec": spec, "rendered": [{"layout": "top", "size": 180}],
                    "selection": {"style_id": "fixture"}, "template_id": "collab-stacked", "punch_floor_px": 140}
        artifact_dir = tmp_path / "recomposition-artifacts"
        artifact_dir.mkdir(exist_ok=True)
        artifacts = {}
        for name, data in (("cover.png", image), ("cover.jpg", b"jpeg"), ("pre-overlay.png", b"base"), ("title-mask.png", b"mask")):
            artifacts[name] = artifact_dir / name
            artifacts[name].write_bytes(data)
        return SimpleNamespace(candidate_id=new_id, rendered=rendered, row=row, artifacts=artifacts,
                               guest_receipt={"source": "pack", "on_cover": []},
                               evidence={"source_image_sha256": hashlib.sha256(original).hexdigest(), "model_calls": []})

    monkeypatch.setattr(cover_layout_feedback, "review_order", order_with_pack)
    monkeypatch.setattr(review_cover_recompose, "render", recompose)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=first_three_fail)
    assert report.stopped_at is None and len(calls) == 1 and len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    choice = json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text())
    route = json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_route"]
    assert choice["chosen"] == route["chosen"]["id"] == "review-recompose-test"
    assert route["chosen"]["template_id"] == "collab-stacked" and route["guests"]["source"] == "pack"
    assert (ctx.clip_dir / "cover/cand/screenshot.png").read_bytes() in (b"png-cutout", b"png-screenshot")
    assert (ctx.clip_dir / "cover/cand/review-recompose-test.png").read_bytes() == (ctx.clip_dir / "pkg/cover.png").read_bytes()
    assert choice["review_render"]["recomposition"]["source_image_sha256"] == choice["review_render"]["source_image_sha256"]
    assert choice["review_render"]["route"] == "screenshot"
    _, later_options = order(ctx, ["李豆沙", "雾深Girimi"])
    assert any(item["template_id"] == "collab-stacked" for item in later_options)


def test_recomposition_transaction_recovers_the_original_and_removes_new_candidate(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import review_cover

    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer())
    assert report.stopped_at is None
    choice = json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text())
    before = (ctx.clip_dir / "cover/cover.png").read_bytes()
    new = ctx.clip_dir / "cover/cand/review-recompose-test.png"
    review_cover._begin(ctx, choice["chosen"], "review-recompose-test")
    (ctx.clip_dir / "cover/cover.png").write_bytes(b"interrupted")
    new.write_bytes(b"partial")
    review_cover.recover(ctx)
    assert (ctx.clip_dir / "cover/cover.png").read_bytes() == before and not new.exists()
