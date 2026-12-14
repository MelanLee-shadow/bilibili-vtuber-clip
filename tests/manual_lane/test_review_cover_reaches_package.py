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


def test_review_no_changes_does_not_rebuild(tmp_path, monkeypatch):
    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer())
    assert report.stopped_at is None and report.rewinds == []
    assert "未采用" not in (ctx.clip_dir / "pkg/REVIEW.md").read_text()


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
