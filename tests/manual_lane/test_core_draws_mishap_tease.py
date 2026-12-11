"""The mishap draw covers audience teasing / self-bullying arcs where self-deprecation or a verbal slip is the main payoff,
while excluding passing nickname mentions without a teasing/self-own payoff (维护者, Scheme A)."""
import pytest

from src.autoslice.manual_lane import core_draws as cd

from test_core_draws import CUES, candidate


RETIRED = "她本人当场出糗、穿帮、被抓包、自爆：直播腔带进现实被嫌弃、偷进舰长群被骂快滚、3D 打歌服没召唤出来、毛被乌鸦叼走、承认买弹幕吃回扣"


def _mishap_line(prompt: str) -> str:
    return next(line for line in prompt.splitlines() if line.startswith("- mishap（"))


def _holds_tease_and_passing_guard(prompt: str) -> None:
    line = _mishap_line(prompt)
    assert all(term in line for term in ("欺负", "自己迫害自己", "自嘲")), line
    assert "顺带提一句" in line and "不算" in line, line


def _with_mishap(asset: dict, definition: str) -> dict:
    return dict(asset, draws=[dict(d, definition=definition) if d["key"] == "mishap" else d for d in asset["draws"]])


def test_labelling_prompt_carries_tease_self_deprecation_and_passing_mention_guard():
    asset = cd.load()
    pool = [candidate("a")]
    _holds_tease_and_passing_guard(cd.prompt(pool, asset, cues=CUES))
    _holds_tease_and_passing_guard(cd.prompt(pool, asset))
    _holds_tease_and_passing_guard(cd.prompt(pool, asset, cues=CUES, vote=2))
    beat_defs = {row["name"]: row["definition"] for row in asset["beats"]["categories"]}
    assert "自嘲" in beat_defs["她自己出岔子"] and "嘴硬" in beat_defs["她自己出岔子"]


def test_guard_fails_on_retired_narrow_mishap_wording():
    old = _with_mishap(cd.load(), RETIRED)
    with pytest.raises(AssertionError):
        _holds_tease_and_passing_guard(cd.prompt([candidate("a")], old, cues=CUES))


def test_mishap_points_and_host_only_contract_stay_intact():
    asset = cd.load()
    mishap = next(d for d in asset["draws"] if d["key"] == "mishap")
    assert mishap["points"] == 8.1 and mishap["host_only"] is True and not mishap.get("must_cut")
    drawn = {"core_draws": {"draws": ["mishap"], "story": "self", "role": "party"}}
    assert cd.points(drawn) == 8.1 and cd.must_cut(drawn) == []
