"""Cover text and the renderer: a text over the line caps is shortened by CPA and rendered again; a text within them
is never shortened for the layout (skill 六: the layout adapts to the words), the step stops with the renderer's reason."""

from __future__ import annotations

import json
import re

from fakes import UNDERSTANDING_CALLS, FakeCpa, FakeRemote, fake_cover, make_ctx, srt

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


def test_a_text_within_the_caps_that_fits_no_picture_is_not_shortened(tmp_path):
    ctx, cpa = _ctx(tmp_path, renders=[(23, "最多只能放到 114px（下限 120px）：缩短文字"), (0, "")],
                    answers=[json.dumps({"cover_lines": ["不会饿死"]}, ensure_ascii=False)])
    out = si.step6_title_cover(ctx)
    assert not out.ok and out.reason == "COVER_RENDER_FAILED_RC23"
    assert cpa.calls == [*UNDERSTANDING_CALLS, "title", "title-judge-r0-1", "title-judge-r0-q1",
                         "title-judge-r0-q2", "cover-brief", "cover-emote"]
    assert any("不为排版缩短" in line and "114px" in line for line in out.process)
    assert not any("封面文字缩短" in line for line in out.process)


def _bare(tmp_path, answers):
    """A clip with no title round: the CPA answers go to the shortening calls."""
    cpa = FakeCpa(answers)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs" / "final.srt").write_text(srt(3), encoding="utf-8")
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
    assert cover.ok and lines == ["不会饿死", "笑点"] and cpa.calls == ["title-cover-retry-1"]
    assert "笑点行（最后一行）最多 9 个字" in cpa.prompts[0]
    assert any("封面文字缩短（第 1 次）" in line for line in process)


def test_a_shortened_text_within_the_caps_is_not_shortened_again(tmp_path):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    still = CoverRenderResult(False, reason=si.COVER_TEXT_TOO_LONG, note="放不下")
    cover, lines, cpa, process = _over_cap(tmp_path, [json.dumps({"cover_lines": ["甲", "乙"]}, ensure_ascii=False)],
                                           [still])
    assert not cover.ok and lines == ["甲", "乙"] and cpa.calls == ["title-cover-retry-1"]
    assert "不为排版缩短" in process[-1]


def test_shortening_cannot_reintroduce_an_anonymous_label_as_a_name(tmp_path):
    from src.autoslice.manual_lane import step6_title
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx, cpa = _bare(tmp_path, [json.dumps({"cover_lines": ["让连线放心"]}, ensure_ascii=False)])
    ctx.session["participants"] = [["李豆沙"], ["连线"]]
    first = CoverRenderResult(False, reason=si.COVER_TEXT_TOO_LONG, note="封面字过长")
    process: list[str] = []
    cover, lines = step6_title._shortened_cover(ctx, first, ["这一行有十一个字那么长"], lambda lines: first, [], process)
    assert not cover.ok and lines == ["这一行有十一个字那么长"] and cpa.calls == ["title-cover-retry-1"]
    assert not any("封面文字缩短" in line for line in process)


def test_a_failed_render_keeps_its_paid_calls_in_the_record(tmp_path):
    """The first attempt's jobs paid for their images, then the text did not fit (rc 23, nothing rendered): the text is
    within the caps, so the step stops there, and the paid calls stay in the record."""
    def script(name, body, remote):
        if not name.startswith("s6-cover-job"):
            return RemoteResult(0, "", "")
        routes = json.loads(remote.files[f"{RD}/cover/{re.search(r'cover/(job-[^ ]+[.]json)', body).group(1)}"])["routes"]
        calls = ([{"kind": "image_edit", "candidate": route, "rc": 0, "selected_model": "gpt-image-2.5",
                   "reported_model": "UNKNOWN"} for route in routes if route in ("cutout", "ai_sticker", "ai_scene")]
                 + [{"kind": "vision", "candidate": route, "model": "gpt-6.1-sol", "rc": 0} for route in routes])
        fake_cover(remote, RD, rows=[], calls=calls, body=body)
        return RemoteResult(23, "文字放不下", "")

    remote = FakeRemote(on_script=script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([TITLE]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    out = si.step6_title_cover(ctx)
    assert not out.ok and out.reason == "COVER_RENDER_FAILED_RC23"
    ids = [str(call.get("call_id")) for call in out.cpa]
    assert sum(call.startswith("cover-image-") for call in ids) == 1
    assert not any(call.startswith("title-cover-retry") for call in ids)
    assert any(line.startswith("封面路线 ") and "付费调用" in line for line in out.process)
