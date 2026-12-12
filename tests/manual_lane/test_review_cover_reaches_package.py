"""An explicit review cover change must reach the rebuilt package before it can be sealed."""
from __future__ import annotations

import hashlib
import json
import re

import pytest
from fakes import cover_fail, is_judge, is_quality
from test_pipeline_fake_e2e import ScriptedCpa
import test_review_once as review_once

from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step6_title import COVER_TEXT_FIXES

NEW_LINES = ["被劝少说点话", "你让我现在说一下嘛"]
NEW_TITLE = "【李豆沙】她半分钟后真的破防了"
OLD_LINES = ["破防了", "半分钟就崩"]
OLD_TITLE = "【李豆沙】半分钟后她破防了"
SHORT_LINES = [NEW_LINES[0], "让我说嘛"]
SHORTEST_LINES = [NEW_LINES[0], "让我说"]
TOO_LONG = "这行封面文字明显已经超过了限制"


@pytest.fixture(autouse=True)
def _finish_without_wide_listening(monkeypatch):
    monkeypatch.setattr(sp, "_finish_or_wide", lambda ctx, record, process:
                        sp._finish(ctx, cpa=record["cpa"], process=process))


def _answer(fixes=None, notes=None):
    answer = json.loads(review_once._review(fixes, verdict="PASS"))
    answer["notes"] = notes or []
    return json.dumps(answer, ensure_ascii=False)


class ReviewCoverCpa(ScriptedCpa):
    def __init__(self, answer, rewrites, judge_reason):
        super().__init__({"boundary": review_once.BOUNDARY, "title": [review_once.TITLE], "review": [answer]})
        self.rewrites = iter(rewrites)
        self.judge_reason = judge_reason
        self.rewrite_prompts = []
        self.rewrite_tries = []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, json_object=False,
            cache_key=None):
        if "和标题一起写的封面文字：" in prompt_text:
            self.rewrite_prompts.append(prompt_text)
            self.rewrite_tries.append(tries)
            response = json.dumps({"cover_lines": next(self.rewrites)}, ensure_ascii=False)
        elif self.judge_reason and call_id.startswith("review-") and is_judge(call_id) and not is_quality(call_id):
            response = cover_fail(self.judge_reason)
        else:
            return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                               remote_dir=remote_dir, tries=tries, max_output_tokens=max_output_tokens)
        with self._lock:
            self._rows.append((call_id, prompt_text))
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": response, "stderr_tail": ""}


def _small_title(job):
    chars = [len(line) for line in job["lines"]]
    floor = job["punch_floor_px"]
    return RemoteResult(1, "", f"ValueError: COVER_TITLE_TOO_SMALL: font_px={floor - 12} floor_px={floor} line_chars={chars}\n")


def _run(tmp_path, monkeypatch, answer, *, rewrites=(), render_failure=None, judge_reason=None, fmr_calls=None):
    # These review tests start with an ordinary two-line cover.  Do not let a fake renderer
    # pretend it rendered a column template without the column rows the real renderer needs.
    from src.autoslice.manual_lane import cover_layout_feedback

    original_prepare = cover_layout_feedback.prepare

    def prepare(ctx, names):
        intent = original_prepare(ctx, names)
        intent["templates"].sort(key=lambda item: item["template_id"] != "top-two")
        return intent

    monkeypatch.setattr(cover_layout_feedback, "prepare", prepare)
    original_factory = review_once._remote

    def remote_factory():
        remote = original_factory()
        original_script = remote.on_script

        def script(name, body, adapter):
            if name == "s9-cover-render":
                job = json.loads(adapter.files["/r/clip/cover/review-render/job.json"])
                if render_failure and (failure := render_failure(job)):
                    return failure
                image = b"review-render:" + json.dumps(job["lines"], ensure_ascii=False).encode()
                audit = {"status": "PASS", "background_rgb_sha256": job["background_rgb_sha256"]}
                result = {"spec": {**job["spec"], "layout": job.get("target_layout", job["spec"].get("layout")), "lines": [{"text": x} for x in job["lines"]]},
                          "lines": job["lines"], "image_sha256": hashlib.sha256(image).hexdigest(), "pixel_audit": audit,
                          "selection": {"style_id": job["style_id"]}, "rendered": [{"layout": job.get("target_layout", "top"), "size": 180}]}
                for file, data in (("result.json", json.dumps(result, ensure_ascii=False).encode()),
                                   ("cover.png", image), ("cover.jpg", b"jpeg"), ("pre-overlay.png", b"base"), ("title-mask.png", b"mask")):
                    adapter.files[f"/r/clip/cover/review-render/{file}"] = data
                return RemoteResult(0, "", "")
            result = original_script(name, body, adapter)
            if name.startswith("s6-cover-job"):
                job_name = re.search(r"cover/(job-[^ ]+\.json)", body).group(1)
                job = json.loads(adapter.files[f"/r/clip/cover/{job_name}"])
                result_path = f"/r/clip/cover/cand/{job['result']}"
                candidate_result = json.loads(adapter.files[result_path])
                for row in candidate_result["rows"]:
                    image = adapter.files[f"/r/clip/cover/cand/{row['id']}.png"]
                    row["image_sha256"] = hashlib.sha256(image).hexdigest()
                    row["spec"] = {"id": row["id"], "layout": "top", "lines": [{"text": x} for x in job["lines"]]}
                    row["pixel_audit"] = {"status": "PASS", "background_rgb_sha256": "same-background"}
                    row["render"]["style_id"] = "fixture"
                    adapter.files[f"/r/clip/cover/cand/{row['id']}.pre-overlay.png"] = b"base"
                    adapter.files[f"/r/clip/cover/cand/{row['id']}.title-mask.png"] = b"mask"
                adapter.files[result_path] = json.dumps(candidate_result, ensure_ascii=False).encode()
            return result
        remote.on_script = script
        return remote

    monkeypatch.setattr(review_once, "_remote", remote_factory)
    if fmr_calls is not None:
        original_fmr = review_once._fake_fmr

        def fmr(*args):
            fmr_calls.append(args[0])
            return original_fmr(*args)

        monkeypatch.setattr(review_once, "_fake_fmr", fmr)
    cpa = ReviewCoverCpa(answer, rewrites, judge_reason)
    ctx, remote, report = review_once._run(tmp_path, monkeypatch, cpa)
    return ctx, remote, report, cpa


def test_review_title_and_cover_reach_the_rebuilt_package(tmp_path, monkeypatch):
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}))
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    lines = json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"]
    assert lines == NEW_LINES
    assert (ctx.clip_dir / "pkg/title.txt").read_text().strip() == NEW_TITLE
    assert (ctx.clip_dir / "pkg/cover.png").read_bytes() == (ctx.clip_dir / "cover/cover.png").read_bytes()
    assert (ctx.clip_dir / "pkg/cover.png").read_bytes() != b"png-cutout"
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == NEW_LINES
    review = (ctx.clip_dir / "pkg/REVIEW.md").read_text()
    assert "封面字已改" in review and "重建核对：上述实际变更已到达成片包" in review
    assert len([x for x in cpa.calls if x == "title"]) == 1


def test_notes_only_cover_proposal_is_reported_as_not_adopted(tmp_path, monkeypatch):
    notes = [{"item": "4", "text": "封面字替换为两行：第一行「被劝少说点话」；第二行「你让我现在说一下嘛」"}]
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE}, notes))
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "复审在记录里提出了改动但未采用：" in process
    assert "封面字替换为两行" in process
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"] != NEW_LINES


def test_review_cover_only_keeps_the_original_title(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}))
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert report.rewinds == ["package", "review"]
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"] == NEW_LINES
    assert (ctx.clip_dir / "pkg/title.txt").read_text().strip() == "【李豆沙】半分钟后她破防了"
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == NEW_LINES


def test_review_no_changes_does_not_rebuild(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer())
    assert report.stopped_at is None and report.rewinds == []
    assert "未采用" not in (ctx.clip_dir / "pkg/REVIEW.md").read_text()


@pytest.mark.parametrize("fixes, expected_title, rewinds", [
    ({"cover": None}, OLD_TITLE, []),
    ({"cover": OLD_LINES}, OLD_TITLE, []),
    ({"title": NEW_TITLE}, NEW_TITLE, ["tags", "package", "review"]),
])
def test_review_does_not_rewrite_when_cover_is_unchanged(tmp_path, monkeypatch, fixes, expected_title, rewinds):
    fmr_calls = []
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer(fixes), fmr_calls=fmr_calls)
    assert report.stopped_at is None and report.rewinds == rewinds
    assert not cpa.rewrite_prompts
    assert not any(name == "s9-cover-render" for name, _ in remote.scripts)
    assert (ctx.clip_dir / "pkg/title.txt").read_text().strip() == expected_title
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == OLD_LINES
    assert fmr_calls[-2:] == ["attest", "seal"]


def test_review_keeps_the_published_cover_reused_by_a_subtitle_revision(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer())
    assert report.stopped_at is None
    ctx.state.data["revised_from"] = {"cid": "published"}
    path = ctx.clip_dir / "cover/cand/choose.json"
    choice = json.loads(path.read_text())
    choice.update(source="imported", decided_by="修订沿用已发布的封面")
    path.write_text(json.dumps(choice, ensure_ascii=False))
    original = (ctx.clip_dir / "cover/cover.png").read_bytes()
    applied = sp.apply_fixes(ctx, {"fixes": {"cover": NEW_LINES}})
    assert not applied["cover"] and any("修订沿用已发布的封面" in line for line in applied["skipped"])
    assert (ctx.clip_dir / "cover/cover.png").read_bytes() == original
    assert not (ctx.clip_dir / "cover/review-cover-pending.json").exists()


def test_review_title_and_cover_reach_package_after_shortening_for_render(tmp_path, monkeypatch):
    jobs = []

    def render_failure(job):
        jobs.append(job)
        if job["lines"] == NEW_LINES:
            return _small_title(job)

    fmr_calls = []
    answer = {**json.loads(_answer({"title": NEW_TITLE, "cover": NEW_LINES})),
              "review_md": "标题有依据。原封面提前揭晓了结尾，新封面把揭晓留给正片。"}
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, json.dumps(answer, ensure_ascii=False),
                               rewrites=[SHORT_LINES], render_failure=render_failure, fmr_calls=fmr_calls)
    assert report.stopped_at is None and report.rewinds == ["tags", "package", "review"]
    assert [job["lines"] for job in jobs] == [NEW_LINES, SHORT_LINES]
    assert len(cpa.rewrite_prompts) == 1
    prompt, = cpa.rewrite_prompts
    assert NEW_TITLE in prompt and " / ".join(NEW_LINES) in prompt and "COVER_TITLE_TOO_SMALL" in prompt
    # the shortening keeps what the review changed the cover for (926880: a de-spoiled cover must stay de-spoiled)
    assert "复审要求改封面字的原因（改写后仍要做到）：原封面提前揭晓了结尾，新封面把揭晓留给正片。" in prompt
    assert "标题有依据" not in prompt
    floor = jobs[0]["punch_floor_px"]
    assert f"font_px={floor - 12} floor_px={floor} line_chars={[len(line) for line in NEW_LINES]}" in prompt
    prompts = [prompt for call_id, prompt in cpa._rows
               if call_id.startswith("review-") and is_judge(call_id) and not is_quality(call_id)]
    assert any(NEW_TITLE in prompt and all(line in prompt for line in SHORT_LINES) for prompt in prompts)
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"] == SHORT_LINES
    receipt = json.loads((ctx.clip_dir / "title/accepted.json").read_text())
    assert (receipt["title"], receipt["cover_lines"], receipt["judge"]["cover"]["overall"]) == (NEW_TITLE, SHORT_LINES, "PASS")
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == SHORT_LINES
    assert (ctx.clip_dir / "pkg/title.txt").read_text().strip() == NEW_TITLE
    image = b"review-render:" + json.dumps(SHORT_LINES, ensure_ascii=False).encode()
    assert (ctx.clip_dir / "cover/cover.png").read_bytes() == (ctx.clip_dir / "pkg/cover.png").read_bytes() == image
    assert fmr_calls[-2:] == ["attest", "seal"]


def _assert_cover_stop(ctx, report, fmr_calls):
    assert (report.stopped_at, report.reason, report.rewinds) == (9, "REVIEW_COVER_NOT_APPLIED", [])
    assert not report.halted_before_upload
    assert "attest" not in fmr_calls and "seal" not in fmr_calls
    assert (ctx.clip_dir / "pkg/title.txt").read_text().strip() == OLD_TITLE
    assert (ctx.clip_dir / "title/title.txt").read_text().strip() == OLD_TITLE
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"] == OLD_LINES
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == OLD_LINES
    old_cover = (ctx.clip_dir / "cover/cover.png").read_bytes()
    assert old_cover in (b"png-cutout", b"png-screenshot")
    assert (ctx.clip_dir / "pkg/cover.png").read_bytes() == old_cover


def test_review_cover_font_floor_exhaustion_stops_before_sealing(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import auto_run, package_guards
    from src.autoslice.manual_lane.runner import run_clip

    rendered_lines = []

    def render_failure(job):
        rendered_lines.append(job["lines"])
        return _small_title(job)

    fmr_calls = []
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=render_failure,
                               fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert len(rendered_lines) > COVER_TEXT_FIXES + 1
    assert rendered_lines[:3] == [NEW_LINES, SHORT_LINES, SHORTEST_LINES]
    assert all(lines in (NEW_LINES, SHORT_LINES, SHORTEST_LINES) for lines in rendered_lines[3:])
    renders_before_resume = len(rendered_lines)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert all("COVER_TITLE_TOO_SMALL" in prompt and " / ".join(NEW_LINES) in prompt
               for prompt in cpa.rewrite_prompts)
    assert auto_run.stopped_at(ctx.state) == ("review", "REVIEW_COVER_NOT_APPLIED")
    assert not auto_run.provider_failed(ctx.state, "review")
    assert auto_run._stuck_after(report.reason) == auto_run.STUCK_AFTER
    assert package_guards.check(ctx, sp.package_dir(ctx))[0].reason == report.reason

    resumed = run_clip(ctx, review_once.STEPS)
    _assert_cover_stop(ctx, resumed, fmr_calls)
    assert len(rendered_lines) == renders_before_resume
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES


def test_new_deployment_retries_the_original_review_without_bypassing_it(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import auto_run
    from src.autoslice.manual_lane.runner import run_clip

    deployment = {"version": "old", "accept_short": False}
    monkeypatch.setattr(auto_run, "deployed_version", lambda: deployment["version"])

    def render_failure(job):
        if deployment["accept_short"] and job["lines"] == SHORT_LINES:
            return None
        return _small_title(job)

    fmr_calls = []
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=render_failure, fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert run_clip(ctx, review_once.STEPS).reason == report.reason
    assert cpa.calls.count("review") == 1 and len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    deployment.update(version="new", accept_short=True)
    resumed = run_clip(ctx, review_once.STEPS)
    assert resumed.stopped_at is None and cpa.calls.count("review") == 1
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == SHORT_LINES
    assert fmr_calls[-2:] == ["attest", "seal"]


def test_rewrite_to_prior_cover_text_does_not_count_as_adopting_a_review_change(tmp_path, monkeypatch):
    fmr_calls = []
    rendered_lines = []

    def reject(job):
        rendered_lines.append(job["lines"])
        return _small_title(job)

    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                                    rewrites=[OLD_LINES] * COVER_TEXT_FIXES, render_failure=reject,
                                    fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert rendered_lines and all(lines != OLD_LINES for lines in rendered_lines)
    assert sum(name == "s9-cover-render" for name, _ in remote.scripts) == len(rendered_lines)


def test_rebuilt_package_tampering_stops_attestation(tmp_path, monkeypatch):
    from dataclasses import replace

    package_step = next(step for step in review_once.STEPS if step.key == "package")
    calls = []

    def package_with_corruption(ctx):
        outcome = package_step.run(ctx)
        calls.append(1)
        if len(calls) == 2 and outcome.ok:
            (ctx.clip_dir / "pkg/cover.png").write_bytes(b"stale picture")
        return outcome

    monkeypatch.setattr(review_once, "STEPS", [replace(step, run=package_with_corruption) if step.key == "package" else step
                                               for step in review_once.STEPS])
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}))
    assert report.stopped_at == 9 and report.reason == "REVIEW_FIX_NOT_IN_PACKAGE"
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "cover 未到达 pkg/cover.png" in process and "不 attest、不封存" in process
    assert "FMR attest" not in process


def test_oversize_cover_fix_reports_length_and_later_judge_rejection(tmp_path, monkeypatch):
    fmr_calls = []
    why = "字幕里的这句话是嘉宾说的，封面写成了主播说的"
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": [TOO_LONG]}),
                                    rewrites=[SHORT_LINES, SHORTEST_LINES], judge_reason=why, fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert not any(name == "s9-cover-render" for name, _ in remote.scripts)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    first, second = cpa.rewrite_prompts
    assert f"「{TOO_LONG}」{len(TOO_LONG)} 字，笑点行最多" in first
    assert f"「{TOO_LONG}」{len(TOO_LONG)} 字，笑点行最多" in second and why in second
    assert all(f"和标题一起写的封面文字：{TOO_LONG}" in prompt for prompt in cpa.rewrite_prompts)


def test_rejected_rewrite_shape_is_concrete_feedback_on_the_next_attempt(tmp_path, monkeypatch):
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": [TOO_LONG]}),
                                rewrites=[[TOO_LONG], SHORT_LINES])
    assert report.stopped_at is None
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert f"「{TOO_LONG}」{len(TOO_LONG)} 字，笑点行最多" in cpa.rewrite_prompts[-1]
    assert "改写格式未通过：COVER_TEXT_SHAPE" in cpa.rewrite_prompts[-1]
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == SHORT_LINES


def test_invalid_rewrites_exhaust_the_limit_and_stop_as_a_clip_failure(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import auto_run

    fmr_calls = []
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": [TOO_LONG]}),
                                    rewrites=[[TOO_LONG]] * COVER_TEXT_FIXES,
                                    fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert cpa.rewrite_tries == [1] * COVER_TEXT_FIXES
    assert not auto_run.provider_failed(ctx.state, "review")
    assert not any(name == "s9-cover-render" for name, _ in remote.scripts)
    assert "改写格式未通过：COVER_TEXT_SHAPE" in (ctx.clip_dir / "PROCESS.md").read_text()


def test_provider_failure_retries_the_same_review_after_service_recovers(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import auto_run
    from src.autoslice.manual_lane.runner import run_clip

    original_ask = ReviewCoverCpa.ask
    down = True     # the outage covers the fallback model too: one failed model alone is absorbed by the fallback

    def ask(cpa, **kwargs):
        if down and "和标题一起写的封面文字：" in kwargs["prompt_text"]:
            return {"call_id": kwargs["call_id"], "model": kwargs["model"], "effort": kwargs["effort"],
                    "rc": 1, "response_text": "", "stderr_tail": "synthetic provider unavailable"}
        return original_ask(cpa, **kwargs)

    monkeypatch.setattr(ReviewCoverCpa, "ask", ask)
    fmr_calls = []
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}), rewrites=[SHORT_LINES],
                               render_failure=lambda job: _small_title(job) if job["lines"] == NEW_LINES else None,
                               fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert auto_run.provider_failed(ctx.state, "review")
    assert cpa.calls.count("review") == 1
    down = False
    resumed = run_clip(ctx, review_once.STEPS)
    assert resumed.stopped_at is None and cpa.calls.count("review") == 1
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == SHORT_LINES


def test_a_different_notes_only_proposal_is_not_hidden_by_an_adopted_cover_fix(tmp_path, monkeypatch):
    note = {"item": "4", "text": "封面字改为「另一种完全不同的说法」"}
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}, [note]))
    assert report.stopped_at is None
    assert "复审在记录里提出了改动但未采用：封面字改为「另一种完全不同的说法」" in (
        ctx.clip_dir / "PROCESS.md").read_text()


def test_review_judge_receives_the_new_cover_together_with_the_new_title(tmp_path, monkeypatch):
    _, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}))
    assert report.stopped_at is None
    prompts = [prompt for call_id, prompt in cpa._rows if call_id.startswith("review-title-judge-") and re.search(r"-\d+$", call_id)]
    assert prompts and all(NEW_TITLE in prompt and all(line in prompt for line in NEW_LINES) for prompt in prompts)


@pytest.mark.parametrize("why", ["selected cover background changed", "selected cover font changed",
                                  "selected cover pixel audit failed", "remote failure after COVER_TITLE_TOO_SMALL"])
def test_non_text_render_failure_immediately_stops_without_adopting_the_title(tmp_path, monkeypatch, why):
    fmr_calls = []
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}),
                                    render_failure=lambda _job: RemoteResult(1, "", f"ValueError: {why}\n"),
                                    fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert sum(name == "s9-cover-render" for name, _ in remote.scripts) == 1
    assert not cpa.rewrite_prompts
    assert why in (ctx.clip_dir / "PROCESS.md").read_text()


def test_unrecognized_review_fix_is_reported_instead_of_disappearing(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"new_output_field": "future proposal"}))
    assert report.stopped_at is None and report.rewinds == []
    assert "unsupported field new_output_field" in (ctx.clip_dir / "PROCESS.md").read_text()


def test_fail_without_written_reason_is_still_a_rejection():
    from src.autoslice.manual_lane.step6_title import judged_whole

    assert judged_whole({"overall": "PASS", "fail_reasons": [],
                         "cover": {"overall": "FAIL", "fail_reasons": []}})
    assert judged_whole({"overall": "FAIL", "fail_reasons": [],
                         "cover": {"overall": "PASS", "fail_reasons": []}})
    assert judged_whole({"overall": "PASS", "fail_reasons": [],
                         "cover": {"overall": "PASS", "fail_reasons": ["保留既有拒绝理由"]}})


def test_fact_judge_can_reject_the_new_pair_without_a_written_reason(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import step6_title

    original_judge = step6_title.title_judge

    def judge(ctx, call_id, *args, **kwargs):
        if call_id.startswith("review-"):
            return {"overall": "PASS", "fail_reasons": [], "cover": {"overall": "FAIL", "fail_reasons": []}}
        return original_judge(ctx, call_id, *args, **kwargs)

    monkeypatch.setattr(step6_title, "title_judge", judge)
    fmr_calls = []
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}),
                                    rewrites=[SHORT_LINES, SHORTEST_LINES], fmr_calls=fmr_calls)
    _assert_cover_stop(ctx, report, fmr_calls)
    assert not any(name == "s9-cover-render" for name, _ in remote.scripts)
    assert len(cpa.rewrite_prompts) == COVER_TEXT_FIXES
    assert all("未通过判官" in prompt for prompt in cpa.rewrite_prompts)
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "未通过判官" in process


def test_selected_spec_reuses_the_real_step6_renderer_and_pixel_audit(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    from PIL import Image

    from src.autoslice.manual_lane import step6_cover
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    font = Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf"
    if not font.is_file() or not step6_cover.COVER_RENDERER.is_file():
        pytest.skip("step 6 renderer or its font is unavailable")
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    from cover_fast_text import fast_renderer
    from cover_pixel_audit import audit

    def load(path, name):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    renderer = fast_renderer(load(step6_cover.COVER_RENDERER, "test_real_cover_renderer"))
    renderer.install_table(renderer.load_styles(str(step6_cover.COVER_STYLES)))
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (100, 140, 180)).save(frame)
    spec = {"id": "screenshot", "frame": str(frame), "crop": [0, 0, 1920], "layout": "top",
            "face": [1250, 500, 1650, 950], "lines": [{"text": "原来的话"}, {"text": "旧的笑点"}]}
    old_image, old_rows, selection = renderer.render(spec, str(font), content_sha256="0" * 64)
    _, _, old_audit = audit(renderer, spec, old_rows, str(font), old_image)
    job = {"renderer": str(step6_cover.COVER_RENDERER), "styles": str(step6_cover.COVER_STYLES), "font": str(font),
           "spec": spec, "lines": ["被劝少说点话", "你让我现在说一下嘛"], "style_id": selection["style_id"],
           "background_rgb_sha256": old_audit["background_rgb_sha256"], "font_sha256": old_audit["font_sha256"],
           "punch_floor_px": 120, "content_sha256": "0" * 64, "out": str(tmp_path / "out")}
    job_path = tmp_path / "job.json"
    wrapper = load(REMOTE_TOOLS / "review_cover_render.py", "test_review_render")
    job_path.write_text(json.dumps({**job, "punch_floor_px": 2000}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^COVER_TITLE_TOO_SMALL: font_px=\d+ floor_px=2000 line_chars=\[6, 9\]$"):
        wrapper.main(str(job_path))
    assert not (tmp_path / "out").exists()
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    wrapper.main(str(job_path))
    output = json.loads((tmp_path / "out/result.json").read_text(encoding="utf-8"))
    assert output["lines"] == job["lines"] and output["pixel_audit"]["status"] == "PASS"
    assert output["pixel_audit"]["background_rgb_sha256"] == old_audit["background_rgb_sha256"]
    assert output["pixel_audit"]["final_rgb_sha256"] != old_audit["final_rgb_sha256"]
    assert output["spec"]["layout"] == spec["layout"] and output["spec"]["frame"] == str(frame)
    line = output["rendered"][-1]
    observed_face = [line["x"], line["y"], line["x"] + line["w"], line["y"] + line["h"]]
    job_path.write_text(json.dumps({**job, "protected_faces": [observed_face], "max_face_cover_share": .05,
                                    "out": str(tmp_path / "over-face")}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="COVER_TITLE_TOO_SMALL: RENDER_REFUSED: 文字压到实测人脸"):
        wrapper.main(str(job_path))
    monkeypatch.setattr(wrapper.cover_pixel_audit, "audit",
                        lambda *_args: (None, None, {**old_audit, "status": "FAIL"}))
    job_path.write_text(json.dumps({**job, "punch_floor_px": 2000, "out": str(tmp_path / "bad")},
                                    ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="selected cover pixel audit failed"):
        wrapper.main(str(job_path))
    assert not (tmp_path / "bad").exists()


def test_no_op_review_keeps_the_previous_summary_text(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer())
    assert report.stopped_at is None and report.rewinds == []
    review = (ctx.clip_dir / "pkg/REVIEW.md").read_text()
    assert ("本次执行实际变更：字幕 0 条，说话人 0 条，标题未改，标签未改；"
            "复审新增定不下 0 句；明确处置疑点 0 条") in review
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "标题未改，标签未改，新增定不下且影响意思 0 句（修改直接采用）" in process


def test_field_proposal_misfiled_as_interval_is_still_reported(tmp_path, monkeypatch):
    note = {"item": "3", "text": "封面字改成「别急着走」"}
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer(notes=[note]))
    assert report.stopped_at is None
    assert "复审在记录里提出了改动但未采用：封面字改成「别急着走」" in (ctx.clip_dir / "PROCESS.md").read_text()


def test_interval_suggestion_remains_a_note(tmp_path, monkeypatch):
    note = {"item": "3", "text": "建议起点提前两秒以保留故事开头"}
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer(notes=[note]))
    assert report.stopped_at is None and report.rewinds == []
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "复审记录：3" in process and "复审在记录里提出了改动但未采用" not in process


def test_notes_that_keep_a_field_or_argue_a_point_are_not_reported_as_unadopted_changes(tmp_path, monkeypatch):
    """12-02 replay over 115 host reviews: notes that keep a field (「标题保留…对应第23条」), find nothing to change or
    reject a change (「不凭句面反差改成「吃番」」) are explanations; only a concrete instruction counts as a proposal."""
    notes = [{"item": "4", "text": "标题保留。前半句对应第23条，后半句由第24条支持；封面两行均不超过9字。"},
             {"item": "1", "text": "两处「吃饭」均有弹幕记录，不凭句面反差改成「吃番」。"},
             {"item": "5", "text": "现有标签对应改名、抽卡，未发现需要调整的项。"}]
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer(notes=notes))
    assert report.stopped_at is None
    assert "复审在记录里提出了改动但未采用" not in (ctx.clip_dir / "PROCESS.md").read_text()


def test_interrupted_cover_write_is_restored_and_replayed(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import package_guards, review_cover
    from src.autoslice.manual_lane.runner import run_clip

    original_write = review_cover._write_receipt
    first = True

    def interrupt(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            raise RuntimeError("simulated interruption after cover files were changed")
        return original_write(*args, **kwargs)

    monkeypatch.setattr(review_cover, "_write_receipt", interrupt)
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}))
    assert report.stopped_at == 9 and report.reason == "STEP_EXCEPTION:RuntimeError"
    assert (ctx.clip_dir / "cover/review-transaction/pending.json").is_file()
    refused, _ = package_guards.check(ctx, sp.package_dir(ctx))
    assert refused.reason == "REVIEW_COVER_INCOMPLETE"
    report = run_clip(ctx, review_once.STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert (ctx.clip_dir / "pkg/title.txt").read_text().strip() == NEW_TITLE
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == NEW_LINES
    assert not (ctx.clip_dir / "cover/review-transaction").exists()


def test_interrupted_cover_replay_preserves_prior_subtitle_rebuild(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import review_cover
    from src.autoslice.manual_lane.runner import run_clip

    original_write = review_cover._write_receipt
    first = True

    def interrupt(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            raise RuntimeError("synthetic interrupted cover adoption")
        return original_write(*args, **kwargs)

    monkeypatch.setattr(review_cover, "_write_receipt", interrupt)
    fixes = {"cover": NEW_LINES, "subtitles": [{"cue_id": 2, "text": "复审改后的句子"}]}
    ctx, remote, report, cpa = _run(tmp_path, monkeypatch, _answer(fixes))
    assert (report.stopped_at, report.reason) == (9, "STEP_EXCEPTION:RuntimeError")
    resumed = run_clip(ctx, review_once.STEPS)
    assert resumed.stopped_at is None and resumed.rewinds == review_once.SUBS_REWIND
    assert cpa.calls.count("review") == 1
    assert sum(name == "s5-burn" for name, _ in remote.scripts) == 2
    assert "复审改后的句子" in (ctx.clip_dir / "pkg/final.srt").read_text()


def test_saved_rewind_request_can_resume_before_the_runner_applies_it(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}))
    assert report.stopped_at is None
    record = ctx.state.data["review"]
    record["rebuild"] = True
    record["pending_rewind"] = ["package", "review"]
    ctx.state.data.pop("rewind", None)
    outcome = sp.step9_review(ctx)
    assert outcome.rewind == ("package", "review")
    from src.autoslice.manual_lane.runner import _products_exist

    assert not _products_exist(ctx.state, "review")


def test_a_later_review_reuses_the_new_selected_render_spec(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.runner import run_clip

    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}))
    assert report.stopped_at is None
    next_lines = ["她还想再说", "就一小会嘛"]
    cpa.answers["review"] = [_answer({"cover": next_lines})]
    sp.forget_review(ctx.state, ctx.clip_dir)
    ctx.state.data["steps"].pop("review", None)
    ctx.state.save()
    report = run_clip(ctx, review_once.STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == next_lines


def test_runner_resumes_if_interrupted_before_applying_review_rewind(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import runner

    saved = {}
    original_run = review_once.run_clip
    original_rewind = runner._Schedule.apply_rewind

    def capture(ctx, *args, **kwargs):
        saved["ctx"] = ctx
        return original_run(ctx, *args, **kwargs)

    def interrupt(_schedule):
        raise RuntimeError("simulated interruption before the runner applies the rewind")

    monkeypatch.setattr(review_once, "run_clip", capture)
    monkeypatch.setattr(runner._Schedule, "apply_rewind", interrupt)
    with pytest.raises(RuntimeError, match="before the runner"):
        _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}))
    ctx = saved["ctx"]
    assert ctx.state.data["review"]["rebuild"] is True
    assert ctx.state.step("review")["status"] == "DONE"
    monkeypatch.setattr(runner._Schedule, "apply_rewind", original_rewind)
    report = runner.run_clip(ctx, review_once.STEPS)
    assert report.stopped_at is None and report.rewinds == ["package", "review"]
    assert json.loads((ctx.clip_dir / "pkg/clip.member.json").read_text())["cover_claims"]["lines"] == NEW_LINES
