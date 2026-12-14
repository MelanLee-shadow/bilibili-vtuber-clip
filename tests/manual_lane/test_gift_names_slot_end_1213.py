"""The gift name is the END of the gift slot (Fable h1213-context-decide 补记二 E1/E3; h1213-gift-fix).

On adc7afc91, with the real 44-name table, 「谢谢你的主机推荐」 was rewritten as 「足迹推荐」 (an equal-length prefix window of the
slot) and 「谢谢小明的好运永夜哦」 was held instead of rewritten (a window that took the particle).  The rule: the candidate
window's right edge is the slot's end, the slot's trailing fillers (doubt_policy.FILLERS) not counted.
"""

from __future__ import annotations

import json

import pytest
from fakes import make_ctx
from fakes import push_dir as _push
from test_review_doubt_authority import _answer, _row, _runner
from test_wide_listen_level import _providers

from src.autoslice.manual_lane import gift_names, speaker_v8
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane import subtitle_track as st
from src.autoslice.manual_lane.runner import run_clip


def _real_table():
    return [("gift_table", gift_names.table_names())]


@pytest.mark.parametrize(("text", "expected"), [
    ("谢谢你的主机推荐", "谢谢你的主机推荐"),                      # a prefix window is not the end of the slot
    ("谢谢小明的好运永夜哦", "谢谢小明的好运柚叶哦"),              # the particle at the slot's end is not counted
    ("谢谢小明的好运永夜", "谢谢小明的好运柚叶"),
    ("谢谢小明的好运永夜啊，我们继续", "谢谢小明的好运柚叶啊，我们继续"),
    ("谢谢小明的好运永夜我真的很喜欢", "谢谢小明的好运永夜我真的很喜欢"),   # accepted miss: more words follow the name
    ("谢谢你们，好运永夜", "谢谢你们，好运永夜"),                  # accepted miss: no 的 / 送, no slot
], ids=["ordinary-words", "particle", "bare", "clause-then-more", "name-then-words", "no-slot"])
def test_the_gift_name_is_the_end_of_the_slot_on_the_real_table(text, expected):
    found = gift_names.scan(text, _real_table())
    assert gift_names.rewritten(text, found.fixes) == expected and not found.holds


# ----- step 9's wide-window relisten write-back goes through the gift check ------------------------------------------------
def test_apply_fixes_the_door_of_every_review_round_gives_a_rewritten_gift_slot_the_table_name(tmp_path):
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    track = [{"start_s": 0.0, "end_s": 2.5, "text": "谢谢小明的好运柚叶", "speaker": speaker_v8.HOST},
             {"start_s": 3.0, "end_s": 5.5, "text": "今天天气不错呀", "speaker": speaker_v8.HOST}]
    st.write_track(ctx.clip_dir, track, speakers=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】标题\n", encoding="utf-8")
    changed = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 1, "text": "谢谢小明的好运永夜哦"}]}})
    assert changed["subtitles"] == 1
    assert [c["text"] for c in st.read_track(ctx.clip_dir)][0] == "谢谢小明的好运柚叶哦"


def test_the_wide_window_round_writes_back_through_apply_fixes_and_the_gift_check(tmp_path, monkeypatch):
    """The real wide round (a vote-pending cue, text-only main fix rejected, then the wide relisten's fix applied)."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "只看文字"}
    wide = {**main, "reason": "结合宽窗听写"}
    fix = {"subtitles": [{"cue_id": 1, "text": "谢谢小明的好运用夜哦"}]}
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _answer([main], fixes=fix), text="谢谢小明的好运永夜哦")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(vote_pending=True, candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]}
                                                 for t in ("好运永夜哦", "好运用夜哦")])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=fix), _answer([wide], fixes=fix)])
    assert run_clip(ctx, steps).stopped_at is None
    assert "wide_held" in ctx.state.data["review"]
    final = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert "好运柚叶哦" in final and "用夜" not in final and "永夜" not in final
    assert _row(ctx)["id"] == "d493"



def test_an_imported_reviewed_draft_keeps_its_gift_slot_and_is_never_read_by_the_gift_check(tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("an imported draft's text is decided; the gift check must not read it")

    monkeypatch.setattr(gift_names, "scan", refuse)
    rows = [(0.0, 2.0, "李豆沙", "谢谢小明的好运永夜哦"), (2.0, 5.0, "李豆沙", "谢谢你的主机推荐")]
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    si.record_import(ctx.state, ctx.clip_dir, _push(tmp_path, ctx.state.data["clip"], rows), source="push-test", authority="U130")
    out = si.step3_subtitles(ctx)
    assert out.ok, (out.reason, out.note)
    final = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert "好运永夜哦" in final and "好运柚叶" not in final and "主机推荐" in final
    assert not (ctx.clip_dir / gift_names.RECORD).exists()
    doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    assert not any(d.get("vote_conflicts") or d.get("vote_pending") for d in doubts)
