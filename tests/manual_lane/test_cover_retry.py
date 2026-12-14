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
