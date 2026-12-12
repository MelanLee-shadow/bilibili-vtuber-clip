"""Why the owner graded a title bad decides what step 6 does with it (U608 行政 on 676950): only a moment he
refused as such (「这句话根本不是笑点」) is not written on again, by the title and the cover text alike, through the one
definition `title_verdicts.refused_lines`; a title he faulted for its writing (：这个选题不错，但写法还要再好一点) leaves its moment open and goes to the writer and the title polish as what to write better."""
from __future__ import annotations

import json

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx
from test_review_once import _srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step6_title, title_verdicts
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.title_editorial_method import AuthorityError

ASSET = title_verdicts.VERDICTS
PET = "semantictalk_676950_759940_11242230"
NOT_THE_DRAW = "semantictalk_897000_1054280_11232231"


def _real():
    verdicts = title_verdicts.load_verdicts()
    if not verdicts.clips:
        pytest.skip("public export: title_owner_verdicts.v1.json carries no clips")
    return verdicts


def test_every_title_he_graded_bad_says_whether_he_refused_the_moment_or_the_writing():
    verdicts = _real()
    bad = [(clip, c) for clip in verdicts.clips for c in clip["candidates"]
           if c["grade"] is not None and c["grade"] <= title_verdicts.DISLIKED_MAX]
    assert bad and all(c["refused"] in (title_verdicts.REFUSED_MOMENT, title_verdicts.REFUSED_WRITING) for _clip, c in bad)
    moments = [(clip, c) for clip, c in bad if c["refused"] == title_verdicts.REFUSED_MOMENT]
    assert all(c["refused_evidence"] in clip["owner_comment"] for clip, c in moments)     # his words, verbatim
    by = {clip["cid"]: [c["refused"] for c in clip["candidates"] if "refused" in c] for clip in verdicts.clips}
    assert by[PET] == ["writing"] * 4                     # the channel's request
    assert by[NOT_THE_DRAW] == ["moment"]                 # 「这句话根本不是笑点啊」
    assert len(moments) < len(bad) / 4                    # 12-03 sweep: 3 of 63; a bad grade is mostly about the writing


@pytest.mark.parametrize("damage,fragment", [
    (lambda c: c.pop("refused"), "refused"),
    (lambda c: c.update(refused="topic"), "neither moment"),
    (lambda c: c.update(refused="moment"), "refused_evidence"),
    (lambda c: c.update(refused="moment", refused_evidence="他没说过的话"), "not his words"),
    (lambda c: c.update(refused_evidence="首先这里人名全错"), "neither moment"),
    (lambda c: c.update(grade=1), "not graded bad"),
])
def test_a_bad_grade_without_its_reason_or_with_a_reason_not_his_is_an_authority_error(tmp_path, monkeypatch, damage,
                                                                                         fragment):
    top = json.loads(ASSET.read_text(encoding="utf-8"))
    if not top["clips"]:
        pytest.skip("public export: title_owner_verdicts.v1.json carries no clips")
    damage(top["clips"][0]["candidates"][0])            # no1 A: 差, for the writing (「首先这里人名全错」)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(top, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    with pytest.raises(AuthorityError, match=fragment):
        title_verdicts.load_verdicts()


def _one_clip(monkeypatch, kind, tmp_path):
    evidence = {"refused_evidence": "这句话根本不是笑点"} if kind == "moment" else {}
    entry = {"no": 1, "cid": "clip", "main_line": "", "punchline": "", "owner_comment": "这句话根本不是笑点，写得也不好",
             "candidates": [{"letter": "A", "title_body": "我在卡我在无响应，但你刚刚在抓耶", "grade": -1, "label": "差",
                             "refused": kind, **evidence}]}
    path = tmp_path / "verdicts.json"
    path.write_text(json.dumps({"schema_version": title_verdicts.SCHEMA, "recorded_at": "2026-12-03T00:00:00Z", "_doc": "x",
                                "clips": [entry]}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)


SUBS = _srt([(0, 2, "我在卡，我在无响应。"), (3, 5, "哎，但你刚刚在抓耶。"), (6, 8, "它没有暂停"), (9, 11, "这游戏咋这样")])


@pytest.mark.parametrize("kind", ["moment", "writing"])
def test_the_title_and_the_cover_text_are_held_to_the_one_definition(tmp_path, monkeypatch, kind):
    """676950 stopped on its cover text while its title, on the same moment, passed: the title had no such check."""
    _one_clip(monkeypatch, kind, tmp_path)
    names = ["李豆沙", "礼墨Sumi"]
    title = {"title": "【李豆沙×礼墨Sumi】礼墨Sumi：你刚刚还在抓耶！", "on_stage": ["李豆沙", "礼墨Sumi"]}
    checks = step6_title.title_checks(title, names, SUBS, self_report=False, cid="clip")       # type: ignore[arg-type]
    cover = title_verdicts.refused_lines("clip", ["你刚刚还在抓耶！"], SUBS, names, "封面字")
    assert ("owner_refused_moment" in checks["failed"]) == bool(cover) == (kind == "moment")
    assert ("owner_refused_moment" in step6_title._HARD_VETO_RULES)
    open_moment = step6_title.title_checks({**title, "title": "【李豆沙×礼墨Sumi】这游戏咋这样，它没有暂停"}, names, SUBS,
                                           self_report=False, cid="clip")                     # type: ignore[arg-type]
    assert "owner_refused_moment" not in open_moment["failed"]


def test_the_writer_and_the_polish_are_told_what_he_faulted_in_the_writing(tmp_path, monkeypatch):
    _one_clip(monkeypatch, "writing", tmp_path)
    answer = json.dumps({"candidates": [{"title_body": "她半分钟后真的破防了", "on_stage": ["李豆沙"],
                                         "punchline_person": "她越长大越讨厌看那种有规矩的",
                                         "swap_check": {"holds_with_other_host": False, "reason": "换主播不成立"}}] * 2,
                         "recommended": 0, "cover_lines": ["破防了", "半分钟就崩"]}, ensure_ascii=False)
    cpa = FakeCpa([answer])
    ctx = make_ctx(tmp_path / "w", remote=FakeRemote(), cpa=cpa)
    ctx.state.data["clip"]["cid"] = "clip_r2"                  # a revision of the manuscript he went through
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(SUBS, encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    polish = [p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if c.startswith("title-polish")]
    for prompt in (cpa.title_prompts[0], *polish):
        assert "## 频道主看过本片之前的标题：毛病在写法" in prompt
        assert "- 我在卡我在无响应，但你刚刚在抓耶" in prompt and "这句话根本不是笑点，写得也不好" in prompt
    assert polish, cpa.calls
