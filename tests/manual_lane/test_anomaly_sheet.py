"""The anomaly sheet (owner, on 426670: one line of the whole clip in another colour, a single 「嗯」, and the
step-9 review and the admin's read both missed it).  One rule over every attribute, content-blind, material only."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from test_review_once import _package, _review, _srt

from src.autoslice.manual_lane import anomaly_sheet as A
from src.autoslice.manual_lane import speaker_v8
from src.autoslice.manual_lane import stage_package as sp

H, G = speaker_v8.HOST, speaker_v8.GUEST_LABEL
TALK = ["谢谢你送的礼物", "今天也是开心的一天", "我们继续往下聊", "这个游戏真的好难", "你们看这里怎么办", "我觉得可以再试一次",
        "不对不对不是这样", "等一下我想想", "哈哈哈这也太好笑了", "那就这样决定吧", "好的我知道了", "下一个问题是什么",
        "我先喝口水再说", "你说得对我同意", "这个我之前也遇到过", "后来是怎么解决的呢"]


def _cues(n: int = 24, *, speakers: dict[int, str] | None = None, texts: dict[int, str] | None = None,
          spans: dict[int, tuple[float, float]] | None = None) -> list[A.Cue]:
    out = []
    for i in range(1, n + 1):
        a, b = (i * 4.0, i * 4.0 + 3.0)
        a, b = (spans or {}).get(i, (a, b))
        out.append(A.Cue(i, a, b, (texts or {}).get(i, f"{TALK[i % len(TALK)]}，{i}号"), (speakers or {}).get(i, H)))
    return out


def _clip_dir(root: Path, cues: list[A.Cue], *, labels: bool = True) -> Path:
    from src.autoslice.manual_lane import subtitle_track as st

    track = [{"start_s": c.start, "end_s": c.end, "text": c.text, "speaker": c.speaker} for c in cues]
    st.write_track(root, track, speakers=labels)      # type: ignore[arg-type]
    (root / "pkg").mkdir(exist_ok=True)
    return root


def test_one_line_in_another_speakers_label_is_marked_with_the_line(tmp_path):
    """The 426670 shape: a clip of the host's lines with a single non-host 「嗯」."""
    cues = _cues(speakers={13: G}, texts={13: "嗯"}, spans={13: (32.5, 33.2)})
    sheet = A.compute(_clip_dir(tmp_path, cues), "talk", norms={})
    text = A.render(sheet)
    assert [(m.attr, m.label, m.cues) for m in sheet["marks"] if m.attr == "speaker"] == [("speaker", G, [13])]
    assert "第 13 句" in text and "「嗯」" in text and "他声偏少" in text


def test_the_one_rule_covers_every_attribute(tmp_path):
    """Each attribute, with one cue deviating on it alone, is marked by `isolated` and by nothing attribute-specific."""
    base = _cues(24)
    deviant = {
        "speaker": _cues(24, speakers={5: G}),
        "style": [A.Cue(c.n, c.start, c.end, c.text, c.speaker, "GUEST-x" if c.n == 5 else "LDS") for c in base],
        "script": _cues(24, texts={5: "Nine eight seven six five four"}),
        "repeat": _cues(24, texts={5: "一模一样的一句", 6: "一模一样的一句"}),
        "duration": _cues(24, spans={5: (20.0, 40.0)}),
        "chars": _cues(24, texts={5: "字" * 60}),
        "density": _cues(24, texts={5: "字" * 60}, spans={5: (20.0, 21.0)}),
        "gap": _cues(24, spans={i: (i * 4.0 + (60 if i >= 5 else 0), i * 4.0 + 3.0 + (60 if i >= 5 else 0)) for i in range(5, 25)}),
    }
    assert set(deviant) == {a.name for a in A.ATTRIBUTES}, "a new attribute needs its deviating case here"
    for attr in A.ATTRIBUTES:
        marks = A.isolated(attr, deviant[attr.name])
        assert marks, f"{attr.name}: an isolated deviation is not marked"
        assert all(len(m.cues) <= A.MAX_ISOLATED for m in marks)
    # the clip with none deviating is marked on no attribute: the rule fires on what is isolated, not on what exists
    assert A.all_marks(base) == []


def test_a_minority_that_is_not_isolated_or_has_no_bulk_is_not_marked():
    three = _cues(24, speakers={5: G, 9: G, 13: G})
    assert [m for m in A.all_marks(three) if m.attr == "speaker"] == []                         # three lines are not "once or twice"
    half = _cues(24, speakers={i: G for i in range(1, 13)})
    assert [m for m in A.all_marks(half) if m.attr == "speaker"] == []                          # a collab: no bulk to be a minority of
    assert A.all_marks(_cues(8, speakers={3: G})) == []                                          # too short to have a majority


def test_composition_counts_lines_seconds_and_the_longest_run():
    cues = _cues(24, speakers={4: G, 5: G, 6: G, 12: G})
    comp = A.composition(cues, H)
    assert (comp.nonhost_lines, comp.longest_run_lines) == (4, 3)
    assert comp.nonhost_seconds == pytest.approx(12.0) and comp.longest_run_seconds == pytest.approx(11.0)
    assert A.composition_marks(A.composition(_cues(24), H), "collab")          # a collab with nobody else
    assert not A.composition_marks(A.composition(_cues(24), H), "talk")        # a single-host clip with nobody else: normal
    assert A.composition_marks(A.composition(_cues(24, speakers={i: G for i in range(1, 24)}), H), "collab")   # the host nearly absent


def test_presence_json_is_quoted_line_by_line_and_an_unreadable_one_is_said(tmp_path):
    clip = _clip_dir(tmp_path, _cues())
    (clip / "speaker").mkdir(exist_ok=True)
    (clip / "speaker/presence.json").write_text(json.dumps({
        "verdict": "none", "evidence": "声纹", "nonhost_total_s": 0, "nonhost_longest_run_s": 0,
        "reverted": [{"index": 7, "time": "00:28.0", "text": "嗯", "original_label": G, "reason": "孤立"}]}, ensure_ascii=False), encoding="utf-8")
    text = A.render(A.compute(clip, "talk", norms={}))
    assert "请专门听这几句" in text and "第 7 句 00:28.0「嗯」原标签" in text
    (clip / "speaker/presence.json").write_text("{not json", encoding="utf-8")
    assert "读不了" in A.render(A.compute(clip, "talk", norms={}))


def test_a_kind_with_few_normal_clips_says_so_and_still_marks(tmp_path):
    cues = _cues(speakers={13: G})
    norms = {"kinds": {"talk": {"clips": 3, "attrs": {"speaker": {"clips": 3, "rate": 0.0}}}}}
    text = A.render(A.compute(_clip_dir(tmp_path, cues), "talk", norms=norms))
    assert "只有 3 片（少于 8）" in text and "只和本片自身比" in text and "「" + G + "」" in text


def test_common_marks_are_listed_not_headlined(tmp_path):
    cues = _cues(texts={5: "Nine eight seven six five four"})
    norms = {"kinds": {"talk": {"clips": 20, "attrs": {"script": {"clips": 20, "rate": 0.6}}}}}
    text = A.render(A.compute(_clip_dir(tmp_path, cues, labels=False), "talk", norms=norms))
    assert "也常出现的孤例（仅列出）" in text and "常态 60%" in text


def test_the_step_9_materials_start_with_the_sheet_and_the_package_gets_the_same_file(tmp_path, monkeypatch):
    final = _srt([(i * 4.0, i * 4.0 + 3.0, "嗯" if i == 13 else f"{TALK[i % len(TALK)]}，{i}号") for i in range(1, 25)])
    labelled = _srt([(i * 4.0, i * 4.0 + 3.0, f"[{G if i == 13 else H}] " + ("嗯" if i == 13 else f"{TALK[i % len(TALK)]}，{i}号"))
                     for i in range(1, 25)])
    ctx, _cpa, _ = _package(tmp_path, monkeypatch, _review(), final=final, doubts=[], speaker=labelled)
    _session_line, _speaker_item, materials = sp._review_materials(ctx, focused=False)
    assert materials.startswith(A.HEADING) and "「嗯」" in materials.split("## FMR 检查")[0]
    assert materials.index(A.HEADING) < materials.index("## FMR 检查") < materials.index("## 最终字幕")
    written = (ctx.clip_dir / "pkg" / A.OUT_NAME).read_text(encoding="utf-8")
    assert written.startswith("# 全片异常面") and "第 13 句" in written
    assert A.HEADING.removeprefix("## ") in written
    assert "全片异常面" in sp.review_prompt(ctx)       # and the prompt asset tells the reviewer to read it first


def test_the_sheet_changes_nothing_else_in_the_clip(tmp_path, monkeypatch):
    final = _srt([(i * 4.0, i * 4.0 + 3.0, f"{TALK[i % len(TALK)]}，{i}号") for i in range(1, 25)])
    ctx, _cpa, _ = _package(tmp_path, monkeypatch, _review(), final=final, doubts=[])
    def snapshot() -> dict[str, str]:
        return {str(p.relative_to(ctx.clip_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(ctx.clip_dir.rglob("*")) if p.is_file()}
    before = snapshot()
    sp._review_materials(ctx, focused=False)
    after = snapshot()
    assert set(after) - set(before) == {"pkg/" + A.OUT_NAME}
    assert {k: v for k, v in after.items() if k in before} == before


def test_a_failure_to_compute_is_written_into_the_section_and_blocks_nothing(tmp_path):
    section = A.review_section(tmp_path, linked=False)      # no subtitles at all
    assert section.startswith(A.HEADING) and "没有算出来" in section


def test_live_callin_regime_renders_audience_callin_kind_label_and_solo_stays_talk(tmp_path):
    # 1) Pure LIVE_CALLIN (single-segment presence.json) -> "观众连麦"
    clip_callin = _clip_dir(tmp_path / "callin_single", _cues(24, speakers={i: G for i in range(1, 13)}))
    (clip_callin / "speaker").mkdir(exist_ok=True)
    (clip_callin / "speaker/presence.json").write_text(
        json.dumps({"verdict": "others_present", "regime": "LIVE_CALLIN", "evidence": "声纹", "reverted": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    sheet_callin = A.compute(clip_callin, "talk", norms={})
    assert sheet_callin["kind"] == "talk" and sheet_callin["kind_label"] == "观众连麦"
    assert A.render(sheet_callin).startswith("片型：观众连麦；24 句。")

    # 2) Mixed HOST_ONLY + LIVE_CALLIN segments -> "单人谈话 / 观众连麦"
    clip_mixed = _clip_dir(tmp_path / "callin_mixed", _cues(24, speakers={i: G for i in range(13, 20)}))
    (clip_mixed / "speaker").mkdir(exist_ok=True)
    (clip_mixed / "speaker/presence.json").write_text(
        json.dumps(
            {
                "verdict": "others_present",
                "segments": [
                    {"start_s": 0.0, "end_s": 40.0, "regime": "HOST_ONLY"},
                    {"start_s": 40.0, "end_s": 100.0, "regime": "LIVE_CALLIN"},
                ],
                "reverted": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    text_mixed = A.render(A.compute(clip_mixed, "talk", norms={}))
    assert text_mixed.startswith("片型：单人谈话 / 观众连麦；24 句。")

    # 3) Pure HOST_ONLY / PLAYED_MEDIA / BROADCAST_ONLY stays "单人谈话", collab stays "联动"
    for regime in ("HOST_ONLY", "PLAYED_MEDIA", "BROADCAST_ONLY"):
        c_solo = _clip_dir(tmp_path / f"solo_{regime}", _cues(24))
        (c_solo / "speaker").mkdir(exist_ok=True)
        (c_solo / "speaker/presence.json").write_text(
            json.dumps({"verdict": "none", "regime": regime, "reverted": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        assert A.render(A.compute(c_solo, "talk", norms={})).startswith("片型：单人谈话；24 句。")
    assert A.render(A.compute(clip_callin, "collab", norms={})).startswith("片型：联动；24 句。")
