"""Cover text repair after a renderer refusal, with bounded calls and retained receipts."""

from __future__ import annotations

import json
import re

from fakes import FakeCpa, FakeRemote, fake_cover, make_ctx, srt, write_title
from test_cover_u608_flow import _intent

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult

RD = "/r/clip"
TITLE = json.dumps({"candidates": [{"title": "【李豆沙】半分钟后她破防了", "on_stage": ["李豆沙"], "punchline_person": "她破防了", "swap_check": {"holds_with_other_host": False, "reason": "测试"}}], "recommended": 0,
                    "cover_lines": ["关进QQ空间会饿死", "真的很长"]}, ensure_ascii=False)


def _render_script(renders):
    """`renders[n]` = (rc, note) of every route job of the n-th cover attempt (an attempt = one frame extraction)."""
    def script(name, body, remote):
        if name.startswith("s6-cover-job"):
            attempt = sum(n == "s6-cover-frame" for n, _ in remote.scripts) - 1
            rc, note = renders[min(attempt, len(renders) - 1)]
            if rc == 0:
                fake_cover(remote, "/r/clip", body=body)
            return RemoteResult(rc, note, "")
        return RemoteResult(0, "", "")
    return script


def _ctx(tmp_path, renders, answers):
    remote = FakeRemote(on_script=_render_script(renders))
    cpa = FakeCpa([TITLE] + answers)
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs" / "final.srt").write_text(srt(3), encoding="utf-8")
    return ctx, cpa


def test_a_text_within_the_caps_is_shortened_after_renderer_refusal(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import cover_layout_feedback
    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda ctx, names: _intent("side-left"))
    ctx, cpa = _ctx(tmp_path, renders=[(23, "最多只能放到 114px（下限 120px）：缩短文字"), (0, "")],
                    answers=[json.dumps({"cover_lines": ["不会饿死"]}, ensure_ascii=False)])
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    assert "cover-layout-mend-1" in cpa.calls
    assert any("114px" in line for line in out.process)
    assert any("改写" in line for line in out.process)


def _bare(tmp_path, answers):
    """A clip with no title round: the CPA answers go to the shortening calls."""
    cpa = FakeCpa(answers)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs" / "final.srt").write_text(srt(3), encoding="utf-8")
    ctx._cover_layout_intent = _intent("side-left")
    write_title(ctx.clip_dir, "【李豆沙】半分钟后她破防了")
    return ctx, cpa


def _over_cap(tmp_path, answers, renders):
    """_shortened_cover on a text over the caps (none passes the title half now; the guard is what stays)."""
    from src.autoslice.manual_lane import step6_title
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx, cpa = _bare(tmp_path, answers)
    left = iter(renders)

    def render(lines):
        return next(left)
    process: list[str] = []
    first = CoverRenderResult(False, reason=si.COVER_TEXT_TOO_LONG, note="封面字过长")
    cover, lines = step6_title._shortened_cover(ctx, first, ["这一行有十一个字那么长", "笑点"], render, [], process)
    return cover, lines, cpa, process


def test_a_text_over_the_caps_is_shortened_and_rendered_again(tmp_path):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    cover, lines, cpa, process = _over_cap(tmp_path, [json.dumps({"cover_lines": ["不会饿死", "笑点"]}, ensure_ascii=False)],
                                           [CoverRenderResult(True)])
    assert cover.ok and lines == ["不会饿死", "笑点"] and "cover-layout-mend-1" in cpa.calls
    assert "笑点行（最后一行）最多 9 个字" in cpa.prompts[0]
    assert any("第 1 次改写" in line for line in process)


def test_a_shortened_text_that_still_does_not_fit_stops_when_no_fresh_layout_remains(tmp_path):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    still = CoverRenderResult(False, reason=si.COVER_TEXT_TOO_LONG, note="放不下")
    answer = json.dumps({"cover_lines": ["甲", "乙"]}, ensure_ascii=False)
    cover, lines, cpa, process = _over_cap(tmp_path, [answer, answer], [still, still, still])
    assert not cover.ok and lines == ["甲", "乙"]
    assert {"cover-layout-mend-1", "cover-layout-mend-2"} <= set(cpa.calls)
    assert any("最后才出 1 张 AI 图" in line for line in process)   # the generated picture comes after every free try
    assert "RECENT_REPEAT_FORCED" in process[-1]


def test_shortening_cannot_reintroduce_an_anonymous_label_as_a_name(tmp_path):
    from src.autoslice.manual_lane import step6_title
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    answer = json.dumps({"cover_lines": ["让连线放心"]}, ensure_ascii=False)
    ctx, cpa = _bare(tmp_path, [answer, answer])
    ctx.session["participants"] = [["李豆沙"], ["连线"]]
    first = CoverRenderResult(False, reason=si.COVER_TEXT_TOO_LONG, note="封面字过长")
    process: list[str] = []
    cover, lines = step6_title._shortened_cover(ctx, first, ["这一行有十一个字那么长"], lambda lines: first, [], process)
    assert not cover.ok and lines == ["这一行有十一个字那么长"] and "cover-layout-mend-1" in cpa.calls
    assert not any("→ 让连线放心" in line for line in process)


def test_failed_free_render_keeps_its_calls_and_limits_picture_generation(tmp_path, monkeypatch):
    """A free-layout refusal is mended first; later attempts share the existing one-picture budget."""
    jobs = []
    def script(name, body, remote):
        if not name.startswith("s6-cover-job"):
            return RemoteResult(0, "", "")
        job = json.loads(remote.files[f"{RD}/cover/{re.search(r'cover/(job-[^ ]+[.]json)', body).group(1)}"])
        jobs.append(job)
        routes = job["routes"]
        calls = ([{"kind": "image_edit", "candidate": route, "rc": 0, "selected_model": "gpt-image-2.5",
                   "reported_model": "UNKNOWN"} for route in routes if route in ("cutout", "ai_sticker", "ai_scene")]
                 + [{"kind": "vision", "candidate": route, "model": "gpt-6.1-sol", "rc": 0} for route in routes])
        fake_cover(remote, RD, rows=[], calls=calls, body=body)
        return RemoteResult(23, "文字放不下", "")

    from src.autoslice.manual_lane import cover_layout_feedback
    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda ctx, names: _intent("side-left"))
    remote = FakeRemote(on_script=script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([TITLE, json.dumps({"cover_lines": ["不会饿死"]}, ensure_ascii=False)]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    out = si.step6_title_cover(ctx)
    assert not out.ok and out.reason == "COVER_LAYOUTS_EXHAUSTED"
    ids = [str(call.get("call_id")) for call in out.cpa]
    paid = [job for job in jobs if any(route in ("cutout", "ai_sticker", "ai_scene") for route in job["routes"])]
    assert sum(not job.get("layout_reuse_only") for job in paid) <= 1
    assert any(call.startswith("cover-image-") for call in ids)
    assert any(call.startswith("cover-layout-mend") for call in ids)
    assert any(line.startswith("封面路线 ") and "付费调用" in line for line in out.process)
