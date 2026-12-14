"""CPA bookkeeping (admin 12-02): the call count is the requests actually sent, and a refused answer's `.rejected-*`
marker lands only in the clip's cpa/, where the rerun counts it (a fake record's bare "fake" path used to drop eleven
`review-c.rejected-*.completion.txt` files into the working directory)."""

from __future__ import annotations

from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane.state import ClipState


def test_the_call_count_leaves_out_cached_answers(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    ctx.state.data["steps"]["title_cover"] = {"cpa": [{"call_id": "title"}, {"call_id": "cover", "cached": True},
                                                      {"call_id": "cover-2"}]}
    ctx.state.data["retitle_attempts"] = [{"cpa": [{"call_id": "judge", "cached": True}],
                                           "archived_cpa": [{"call_id": "judge-old"}]}]
    ctx.state.save()
    assert ClipState.load(ctx.state.path).cpa_call_count() == 3


def test_a_refused_answer_is_marked_only_beside_the_clips_cpa_records(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "clip" / "cpa").mkdir(parents=True)
    for file in ("fake", str(tmp_path / "clip" / "review-c")):
        step_io._mark_unparseable_rejected({"rc": 0, "call_id": "review-c", "file": file, "response_text": "{}"})
    assert sorted(p.name for p in tmp_path.rglob("*.rejected-*")) == []
    step_io._mark_unparseable_rejected({"rc": 0, "call_id": "review-c", "file": str(tmp_path / "clip" / "cpa" / "review-c"),
                                        "response_text": "{}"})
    assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.rejected-*")] == [
        "clip/cpa/review-c.rejected-1.completion.txt"]
