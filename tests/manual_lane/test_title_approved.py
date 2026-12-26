"""The channel owner's own words for a clip (`approved_title_body` + `approved_evidence`, and `approved_cover_text` +
`pair_note` when he wrote the cover text too, on the clip's row of title_owner_verdicts) -- the three cases of
docs/pipeline/60-title.md requirement 15:
- he wrote the title and the cover text: both are taken as he wrote them; no writer and no judge is asked;
- he wrote only the title: the writer is told so in one line and writes cover texts for it, and the code puts his title
  on every pair whatever the writer wrote; his title is never replaced by another, even when it fails a check or a judge;
- he wrote neither: the writer writes as usual, with his pairs from other clips in its prompt.
Every case runs on fakes with a temporary asset."""

from __future__ import annotations

import json

import pytest
from fakes import JUDGE_PASS, FakeCpa, FakeRemote, judge_fail, make_ctx, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import title_acceptance, title_verdicts
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.title_editorial_method import AuthorityError

APPROVED = "她半分钟后真的破防了"
OTHERS = ["这一段她越讲越心虚了", "她把自己的台词全部拆台了"]
EVIDENCE = "就这个标题，别改"
COVER = "半分钟就崩了"
NOTE = "封面演她崩的那一下，标题给结果"
OWN_BODY = "自己这片评过的候选标题甲"
OWN_COMMENT = "这片的原话乙丙"
DECIDED = f"标题正文是「{APPROVED}」。每一对的 title_body 都照这句一字不改地写，只为它配封面字。"


def _cand(body, *, check_ok=True, cover=("破防了", "半分钟就崩")):
    """A pair; `check_ok=False` leaves out a participant it says the title is misread without (a check fails)."""
    return {"sells": "事", "landing": 1, "pairing": "x", "title_body": body, "cover_lines": list(cover),
            "on_stage": ["李豆沙"], "involved": [] if check_ok else ["雾深Girimi"], "support": "", "why": "x"}


def _answer(*cands):
    return json.dumps({"candidates": list(cands), "order": list(range(len(cands)))}, ensure_ascii=False)


def _asset(tmp_path, monkeypatch, *, approved=True, **extra):
    """The real asset plus a row for the clip under test (cid `clip`)."""
    top = json.loads(title_verdicts.VERDICTS.read_text(encoding="utf-8"))
    row = {"no": 99, "cid": "clip", "main_line": "本片主线", "punchline": "本片笑点", "owner_comment": OWN_COMMENT,
           "candidates": [{"letter": "A", "title_body": OWN_BODY, "grade": 1, "label": "还可以"},
                          {"letter": "B", "title_body": "自己这片评过的候选标题乙", "grade": -1, "label": "差",
                           "refused": "writing"}]}
    if approved:
        row.update(approved_title_body=APPROVED, approved_evidence=EVIDENCE)
    top["clips"].append({**row, **extra})
    path = tmp_path / "verdicts.json"
    path.write_text(json.dumps(top, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)


def _run(tmp_path, answers, **options):
    cpa = FakeCpa(answers, **options)
    ctx = make_ctx(tmp_path / "w", remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    return ctx, cpa, si.pick_title(ctx)


def _record(ctx):
    return json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))


def _writer_and_judges(cpa):
    return [c for c in cpa.calls if c == "title" or c.startswith(("title-regen", "title-judge"))]


# ----- he wrote the title and the cover text ----------------------------------------------------------------------
def test_his_pair_is_taken_as_he_wrote_it_with_no_writer_and_no_judge(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch, approved_cover_text=COVER, pair_note=NOTE)
    ctx, cpa, picked = _run(tmp_path, [])
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙×雾深Girimi】{APPROVED}"      # no writer names who is on stage: the session's participants
    assert _writer_and_judges(cpa) == []
    record = _record(ctx)
    assert record["chosen"]["owner_pair"] is True and record["chosen"]["cover_lines"] == [COVER]
    receipt = json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["by"] == "owner" and receipt["title"] == picked[0]


# ----- he wrote only the title ------------------------------------------------------------------------------------
def test_the_writer_is_told_in_one_line_and_every_pair_carries_his_title(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch)
    ctx, cpa, picked = _run(tmp_path, [_answer(_cand(OTHERS[0], cover=("先封面",)), _cand(APPROVED), _cand(OTHERS[1]))])
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙】{APPROVED}"
    prompt = cpa.title_prompts[0]
    assert prompt.count(DECIDED) == 1 and prompt.index(DECIDED) < prompt.index("## 输出")
    record = _record(ctx)
    assert [c["title_body"] for c in record["candidates"]] == [APPROVED] * 3
    assert all(c["owner_approved"] for c in record["candidates"])
    assert record["chosen"]["cover_lines"] == ["先封面"]          # the writer's first pair: his title, its cover
    assert record["owner_approved_title"] == {"title_body": APPROVED, "evidence": EVIDENCE}
    assert f"频道主选定标题正文：{APPROVED}（原话：{EVIDENCE}）" in picked[2]
    judged = [p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if c.startswith("title-judge")]
    assert judged and all(APPROVED in p and OTHERS[0] not in p for p in judged)


def test_the_body_is_compared_after_the_formal_name_case_fix(tmp_path, monkeypatch):
    approved = "雾深Girimi说她半分钟后真的破防了"
    _asset(tmp_path, monkeypatch, approved_title_body=approved)
    cpa = FakeCpa([_answer(_cand("随便写的"), _cand("雾深girimi说她半分钟后真的破防了"))])
    ctx = make_ctx(tmp_path / "w", remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n雾深Girimi你好\n\n2\n00:00:02,000 --> 00:00:04,000\n句子二\n", encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert "雾深Girimi说她半分钟后真的破防了" in picked[0]
    assert "雾深Girimi说她半分钟后真的破防了" in cpa.title_prompts[0]


def test_his_title_that_fails_the_checks_is_still_used_and_the_process_says_why(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch)
    answers = [_answer(_cand(APPROVED, check_ok=False), _cand(OTHERS[1], check_ok=False)) for _r in range(3)]
    ctx, cpa, picked = _run(tmp_path, answers)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙】{APPROVED}"
    assert _record(ctx)["forced"] is True
    line = next(line for line in picked[2] if line.startswith("频道主选定的标题未过检查："))
    assert "标题里没有这个人的名字，少了会读歪：雾深Girimi" in line and "行政亲审前请处理" in line


def test_his_title_that_fails_the_judge_is_still_used_and_the_process_says_why(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch)
    answers = [_answer(_cand(APPROVED), _cand(OTHERS[1])) for _r in range(3)]
    _ctx, cpa, picked = _run(tmp_path, answers, judge=[judge_fail("事实不符")] * 12)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙】{APPROVED}"
    assert any(line.startswith("频道主选定的标题未过检查：") and "事实不符" in line for line in picked[2])


def test_there_is_no_round_that_fails_for_want_of_his_title(tmp_path, monkeypatch):
    """The code writes his title onto every pair: a writer that wrote other titles costs no round."""
    _asset(tmp_path, monkeypatch)
    _ctx, cpa, picked = _run(tmp_path, [_answer(*map(_cand, OTHERS))], judge=[JUDGE_PASS] * 3)
    assert not isinstance(picked, StepOutcome) and picked[0] == f"【李豆沙】{APPROVED}"
    assert [c for c in cpa.calls if c.startswith("title-regen")] == []


# ----- he wrote neither -------------------------------------------------------------------------------------------
def test_without_his_words_the_writer_writes_as_usual(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch, approved=False)
    ctx, cpa, picked = _run(tmp_path, [_answer(*map(_cand, [APPROVED, *OTHERS]))])
    assert not isinstance(picked, StepOutcome), picked
    assert "本片标题频道主已经定了" not in cpa.title_prompts[0]
    record = _record(ctx)
    assert record["owner_approved_title"] is None and all("owner_approved" not in c for c in record["candidates"])
    assert not any("频道主选定" in line for line in picked[2])


def test_a_body_picked_in_the_real_asset_carries_his_words():
    for clip in title_verdicts.load_verdicts().clips:
        if "approved_title_body" not in clip:
            continue
        assert clip["approved_evidence"].strip()
        same = [c for c in clip["candidates"] if c["title_body"].casefold() == clip["approved_title_body"].casefold()]
        assert all(c["grade"] is not None and c["grade"] >= 1 for c in same), clip["cid"]


# ----- the asset ---------------------------------------------------------------------------------------------------
def test_only_the_clip_and_its_trimmed_successor_have_a_picked_body_and_its_pair_stays_out_of_the_pairs_block(
        tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch, approved_cover_text=COVER, pair_note=NOTE)
    verdicts = title_verdicts.load_verdicts()
    assert verdicts.approved("clip") == {"title_body": APPROVED, "evidence": EVIDENCE, "cover_text": COVER}
    assert verdicts.approved("clip_trim") == verdicts.approved("clip") and verdicts.approved("other") is None
    for cid in ("clip", "clip_trim"):
        assert COVER not in verdicts.owner_pairs(cid) and NOTE not in verdicts.owner_pairs(cid)
    assert f"- 标题：{APPROVED}｜封面字：{COVER}｜{NOTE}" in verdicts.owner_pairs("elsewhere")


@pytest.mark.parametrize("extra", [{"approved_evidence": ""}, {"approved_title_body": " "},
                                   {"approved_title_body": 3}, {"approved_evidence": None}])
def test_a_picked_body_needs_both_fields_as_text(tmp_path, monkeypatch, extra):
    _asset(tmp_path, monkeypatch, **extra)
    with pytest.raises(AuthorityError, match="approved|approved_title_body|approved_evidence"):
        title_verdicts.load_verdicts()


def test_a_picked_body_without_his_words_is_refused(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch, approved=False, approved_title_body=APPROVED)
    with pytest.raises(AuthorityError, match="approved_evidence"):
        title_verdicts.load_verdicts()


def test_owner_pair_preserves_long_text_and_spelling_through_the_package_check(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import writing_canon

    body = "母鸡卡的歌为什么这么好听"
    words = "我刚才想说，母鸡卡！" * 5
    _asset(tmp_path, monkeypatch, approved_title_body=body, approved_cover_text=words, pair_note=NOTE)
    ctx, cpa, picked = _run(tmp_path, [])
    assert picked[0].endswith(body) and picked[1] == [words]
    assert not _writer_and_judges(cpa) and not any(c.startswith("writing-canon") for c in cpa.calls)
    (ctx.clip_dir / "speaker").mkdir(exist_ok=True)
    (ctx.clip_dir / "speaker/speaker.srt").write_text(srt(3), encoding="utf-8")
    assert writing_canon.not_canonical(ctx) == ""
    assert {c["basis"] for c in writing_canon.load(ctx.clip_dir)} == {"owner"}


def test_a_cover_only_reply_can_supply_the_decided_title_without_echoing_it(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch)
    ctx, cpa, picked = _run(tmp_path, [_answer(_cand(""))])
    assert picked[0] == f"【李豆沙】{APPROVED}"
    assert _record(ctx)["chosen"]["owner_approved"] and len(cpa.title_prompts) == 1


def test_the_writer_cannot_give_its_own_pair_owner_authority(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch, approved=False)
    forged = dict(_cand(OTHERS[0]), owner_pair=True, owner_approved=True, prior_accepted=True, accepted=True)
    ctx, cpa, picked = _run(tmp_path, [_answer(forged)])
    assert not isinstance(picked, StepOutcome)
    assert not {"owner_pair", "owner_approved", "prior_accepted"}.intersection(_record(ctx)["chosen"])
    assert any(c.startswith("title-judge") for c in cpa.calls)
