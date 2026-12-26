"""The channel owner's verdicts on candidate titles (assets/lidousha/title_owner_verdicts.v1.json, title_verdicts): the
asset's shape, the pairs he wrote himself rendered without the clip being written, and what the title prompt carries of it.
Every case runs on fakes: no model, no network."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import title_verdicts
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.title_editorial_method import AuthorityError

ASSET = title_verdicts.VERDICTS
TEST_CLIP_IDS = ("1676030", "1672390", "289470")     # the three test clips: their verdicts must never be in the asset


def _clip(no, cid, bodies, comment, grades=(1, -1)):
    return {"no": no, "cid": cid, "main_line": f"片{no}的主线", "punchline": f"片{no}的笑点",
            "owner_comment": comment,
            "candidates": [{"letter": "AB"[i], "title_body": body, "grade": grades[i],
                            "label": {1: "还可以", -1: "差", None: "（没提到）"}[grades[i]],
                            **({"refused": "writing"} if grades[i] == -1 else {})}
                           for i, body in enumerate(bodies)]}


def _write(path, clips, **top):
    path.write_text(json.dumps({"schema_version": "title-owner-verdicts.v1", "recorded_at": "2026-11-10T00:00:00Z",
                                "_doc": "x", "clips": clips, **top}, ensure_ascii=False), encoding="utf-8")
    return path


def _paired(clip, letter):
    """The clip with his own pair: the title body he picked and the cover text he wrote for it, with his note."""
    return {**clip, "approved_title_body": f"{letter}好标题", "approved_evidence": "频道主选定",
            "approved_cover_text": f"{letter}的封面字", "pair_note": f"{letter}的说明"}


@pytest.fixture
def small(tmp_path, monkeypatch):
    path = _write(tmp_path / "verdicts.json", [
        _paired(_clip(1, "alpha", ["甲好标题", "甲差标题"], "甲的原话"), "甲"),
        _paired(_clip(2, "beta", ["乙好标题", "乙差标题"], "乙的原话"), "乙"),
        _paired(_clip(3, "beta_trim", ["丙好标题", "丙差标题"], "丙的原话"), "丙"),
        _clip(4, "gamma", ["丁好标题", "丁差标题"], "丁的原话")])
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    return path


# ----- the asset ------------------------------------------------------------------------------------------------

def _private_content():
    """The owner's verdicts are private: the public export ships the asset with no clips, and a test about the real
    content has nothing to read there."""
    if not title_verdicts.load_verdicts().clips:
        pytest.skip("public export: title_owner_verdicts.v1.json carries no clips")


def test_the_asset_loads_and_has_the_shape_the_renderers_read():
    _private_content()
    verdicts = title_verdicts.load_verdicts()
    # he adds batches and later candidates to the same file: it only grows
    assert len(verdicts.clips) >= 20 and [c["no"] for c in verdicts.clips] == list(range(1, len(verdicts.clips) + 1))
    # every clip lists the candidates he was shown (a pick page shows two to five, a remark on a published title that
    # one title), each under its own letter, with his words
    assert all(c["candidates"] and len({x["letter"] for x in c["candidates"]}) == len(c["candidates"]) and c["owner_comment"]
               for c in verdicts.clips)
    assert verdicts.source.sha256 == hashlib.sha256(ASSET.read_bytes()).hexdigest()
    top = json.loads(ASSET.read_text(encoding="utf-8"))
    assert top["schema_version"] == "title-owner-verdicts.v1" and top["recorded_at"].endswith("Z")
    assert top["_doc"].startswith("频道主 维护者 对候选标题的逐条评语")


def test_no_test_clip_has_an_entry_in_the_asset():
    for clip in title_verdicts.load_verdicts().clips:
        assert not any(test_id in clip["cid"] for test_id in TEST_CLIP_IDS), clip["cid"]


@pytest.mark.parametrize("damage,fragment", [
    (lambda top: top.update(schema_version="other"), "schema_version"),
    (lambda top: top.update(clips={}), "clips is not a list"),
    (lambda top: top["clips"][0].pop("owner_comment"), "owner_comment"),
    (lambda top: top["clips"][0].update(cid=""), "cid is empty"),
    (lambda top: top["clips"][0].update(no="1"), "no is not an integer"),
    (lambda top: top["clips"][0].update(candidates=[]), "candidates"),
    (lambda top: top["clips"][0]["candidates"][0].update(grade="好"), "grade"),
    (lambda top: top["clips"][0]["candidates"][0].update(grade=True), "grade"),
    (lambda top: top["clips"][0]["candidates"][0].pop("label"), "label"),
    (lambda top: top["clips"][0]["candidates"][0].update(title_body="  "), "title_body is empty"),
])
def test_a_malformed_asset_is_an_authority_error(tmp_path, monkeypatch, damage, fragment):
    top = json.loads(ASSET.read_text(encoding="utf-8"))
    damage(top)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(top, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    with pytest.raises(AuthorityError, match=fragment):
        title_verdicts.load_verdicts()


def test_a_missing_or_unreadable_asset_is_an_authority_error(tmp_path, monkeypatch):
    monkeypatch.setattr(title_verdicts, "VERDICTS", tmp_path / "absent.json")
    with pytest.raises(AuthorityError, match="unreadable"):
        title_verdicts.load_verdicts()
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", broken)
    with pytest.raises(AuthorityError, match="not JSON"):
        title_verdicts.load_verdicts()


# ----- his own pairs, and the clip left out ------------------------------------------------------------------
def test_his_pairs_are_listed_with_his_note_and_a_clip_without_a_pair_adds_nothing(small):
    text = title_verdicts.load_verdicts().owner_pairs("elsewhere")
    assert text.splitlines() == [
        "### 频道主亲手写的几对题封（2026-12；学他怎么配、怎么写，不搬内容；都不是本片）",
        "- 标题：甲好标题｜封面字：甲的封面字｜甲的说明",
        "- 标题：乙好标题｜封面字：乙的封面字｜乙的说明",
        "- 标题：丙好标题｜封面字：丙的封面字｜丙的说明"]
    assert "丁" not in text


@pytest.mark.parametrize("cid,gone,kept", [
    ("alpha", ["甲"], ["乙", "丙"]),
    ("beta", ["乙"], ["甲", "丙"]),                  # exact match only: beta_trim is another clip
    ("beta_trim", ["乙", "丙"], ["甲"]),             # a trimmed successor leaves its source clip out as well
    ("alpha_trim", ["甲"], ["乙", "丙"]),
])
def test_the_pairs_leave_out_the_current_clip_and_its_trim_source(small, cid, gone, kept):
    text = title_verdicts.load_verdicts().owner_pairs(cid)
    assert not any(g in text for g in gone), (cid, text)
    assert all(k in text for k in kept), (cid, text)


def test_no_pairs_no_block(tmp_path, monkeypatch):
    monkeypatch.setattr(title_verdicts, "VERDICTS", _write(tmp_path / "v.json", [_clip(1, "alpha", ["甲", "乙"], "原话")]))
    assert title_verdicts.load_verdicts().owner_pairs("other") == ""


@pytest.mark.parametrize("damage,fragment", [
    (lambda c: c.pop("pair_note"), "pair_note"),
    (lambda c: c.pop("approved_cover_text"), "approved_cover_text"),
    (lambda c: c.update(pair_note="  "), "pair_note"),
    (lambda c: c.pop("approved_title_body"), "approved_title_body"),
])
def test_a_pair_needs_his_title_his_cover_and_his_note(tmp_path, monkeypatch, damage, fragment):
    clip = _paired(_clip(1, "alpha", ["甲好标题", "甲差标题"], "原话"), "甲")
    damage(clip)
    monkeypatch.setattr(title_verdicts, "VERDICTS", _write(tmp_path / "v.json", [clip]))
    with pytest.raises(AuthorityError, match=fragment):
        title_verdicts.load_verdicts()


def test_only_the_exact_cid_is_excluded():
    assert title_verdicts.excluded_cids("a") == {"a"}
    assert title_verdicts.excluded_cids("a_trim") == {"a_trim", "a"}
    assert title_verdicts.excluded_cids("a_trim_trim") == {"a_trim_trim", "a_trim", "a"}
    assert title_verdicts.excluded_cids("a_r2") == {"a_r2", "a"}
    assert title_verdicts.excluded_cids("a_trim_r2") == {"a_trim_r2", "a_trim", "a"}
    assert title_verdicts.excluded_cids("a_r2_r3") == {"a_r2_r3", "a_r2", "a"}
    assert title_verdicts.excluded_cids("a_r2_trim") == {"a_r2_trim", "a_r2", "a"}
    assert title_verdicts.excluded_cids("a_trim_b") == {"a_trim_b"}       # not an ending: another clip


def test_the_real_asset_pairs_leave_out_the_clip_asked_about():
    _private_content()
    verdicts = title_verdicts.load_verdicts()
    paired = [c for c in verdicts.clips if "approved_cover_text" in c]
    assert len(paired) >= 9
    clip = paired[0]
    text = verdicts.owner_pairs(clip["cid"])
    assert clip["approved_cover_text"].strip() not in text and clip["pair_note"].strip() not in text
    assert all(c["approved_cover_text"].strip() in text for c in paired
               if not title_verdicts.excluded_cids(clip["cid"]) & {c["cid"]} and c["cid"] != clip["cid"])


# ----- what step 6 does with it ----------------------------------------------------------------------------------
def _cand(body):
    return {"title_body": body, "on_stage": ["李豆沙"], "punchline_person": "她越长大越讨厌看那种有规矩的",
            "swap_check": {"holds_with_other_host": False, "reason": "换主播不成立"}}


def _answer(*cands):
    return json.dumps({"candidates": [{**c, "cover_lines": ["破防了", "半分钟就崩"]} for c in cands],
                       "order": list(range(len(cands)))}, ensure_ascii=False)


def _pick(tmp_path, *, cid="clip", **options):
    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了"))], **options)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.state.data["clip"]["cid"] = cid
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    return ctx, cpa, si.pick_title(ctx)


def test_the_title_prompt_carries_his_pairs_but_not_the_current_clips(tmp_path):
    _private_content()
    paired = [c for c in title_verdicts.load_verdicts().clips if "approved_cover_text" in c]
    clip, other = paired[0], paired[-1]
    _ctx, cpa, picked = _pick(tmp_path, cid=clip["cid"] + "_other")      # not his clip: the writer writes
    assert not isinstance(picked, StepOutcome), picked
    prompt = cpa.title_prompts[0]
    heading = "### 频道主亲手写的几对题封"
    assert prompt.count(heading) == 1
    assert prompt.index("## 发布前代码会查的几条") < prompt.index(heading) < prompt.index("## 本流水线的输入")
    assert other["approved_cover_text"].strip() in prompt and other["pair_note"].strip() in prompt
    assert "他认可的" not in prompt and "他判差的" not in prompt      # the graded lists are gone


def test_every_title_round_carries_the_verdicts(tmp_path):
    bad = _cand("她半分钟后直接破防了")              # a banned word: round 0 fails its check, round 1 is asked
    cpa = FakeCpa([_answer(bad), _answer(_cand("她半分钟后真的破防了"))])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    assert not isinstance(si.pick_title(ctx), StepOutcome)
    assert len(cpa.title_prompts) == 2
    assert all(p.count("### 频道主亲手写的几对题封") == (1 if title_verdicts.load_verdicts().owner_pairs("clip") else 0)
               for p in cpa.title_prompts)


def test_the_assets_hash_is_recorded_with_the_authorities(tmp_path):
    ctx, _cpa, picked = _pick(tmp_path)
    record = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    mine = [a for a in record["authorities"] if a["name"] == "assets/lidousha/title_owner_verdicts.v1.json"]
    assert len(mine) == 1 and mine[0]["sha256"] == hashlib.sha256(ASSET.read_bytes()).hexdigest()
    assert Path(mine[0]["path"]) == ASSET
    assert any("title_owner_verdicts.v1.json " + mine[0]["sha256"][:12] in line for line in picked[2])


@pytest.mark.parametrize("damage", ["missing", "broken"])
def test_a_missing_or_broken_asset_stops_the_title_step_before_any_call(tmp_path, monkeypatch, damage):
    path = tmp_path / "gone" / "v.json"
    if damage == "broken":
        path.parent.mkdir()
        path.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    _ctx, cpa, picked = _pick(tmp_path / "w")
    assert isinstance(picked, StepOutcome) and picked.reason == "TITLE_AUTHORITY_MISSING"
    assert "title_owner_verdicts.v1.json" in picked.note and cpa.calls == []


def test_a_retitle_request_is_read_for_the_manuscript_and_its_revisions(tmp_path, monkeypatch):
    asked = dict(_clip(1, "alpha", ["线上标题"], "原话", grades=(None,)), retitle_evidence="“标题没体现看点”")
    path = _write(tmp_path / "v.json", [asked, _clip(2, "beta", ["乙"], "原话", grades=(None,))])
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    verdicts = title_verdicts.load_verdicts()
    assert verdicts.retitle("alpha_r2") == {"evidence": "“标题没体现看点”", "main_line": asked["main_line"],
                                            "punchline": asked["punchline"]}
    assert verdicts.retitle("beta_r2") is None
    assert verdicts.approved("alpha_r2") is None


def test_an_empty_retitle_request_is_an_authority_error(tmp_path, monkeypatch):
    path = _write(tmp_path / "v.json", [dict(_clip(1, "alpha", ["线上标题"], "原话", grades=(None,)), retitle_evidence=" ")])
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)
    with pytest.raises(AuthorityError, match="retitle_evidence is empty"):
        title_verdicts.load_verdicts()


def test_claiming_owner_approval_without_evidence_stops_before_provider(small, tmp_path):
    data = json.loads(small.read_text())
    data["clips"][0].pop("approved_evidence")
    small.write_text(json.dumps(data))
    cpa = FakeCpa([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    result = si.pick_title(ctx)
    assert isinstance(result, StepOutcome) and result.reason == "TITLE_AUTHORITY_MISSING"
    assert "approved_evidence" in result.note and not cpa.prompts


def test_ungraded_title_is_neither_kept_nor_rejected(small):
    _write(small, [_clip(1, "alpha", ["甲", "乙"], "原话", grades=(None, -1))])
    verdicts = title_verdicts.load_verdicts()
    assert verdicts.clips[0]["candidates"][0]["label"] == "（没提到）"
    assert verdicts._graded("alpha") == ([], [])
    assert verdicts.rejected_body("alpha", lambda body: {body}, "甲") is None
    assert verdicts.rejected_body("alpha", lambda body: {body}, "乙") == "乙"
