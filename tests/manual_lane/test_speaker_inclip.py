from dataclasses import dataclass

import pytest

from src.autoslice.manual_lane import speaker_inclip
from src.autoslice.manual_lane.lane_rules import rules


@dataclass
class Clip:
    rows: list[speaker_inclip.EvidenceRow]
    baseline: list[speaker_inclip.BaselineSpan]
    track: speaker_inclip.AnonymousTrack

    def predict(self, *, protected=None, enabled=True, clock_issue=None):
        config = rules("speaker_inclip")
        if not enabled:
            config["enabled"] = False
        return speaker_inclip.predict(
            self.rows, [self.baseline], self.track, config=config,
            protected=protected or {}, clock_issue=clock_issue,
        )


def row(i, p, *, text="abcdef", threshold=0.5, words=()):
    return {"i": i, "a": i * 1000, "b": (i + 1) * 1000,
            "p": p, "threshold": threshold, "text": text, "words": words}


@pytest.fixture
def clip():
    return Clip(
        rows=[row(0, 0.9, threshold=0.8), row(1, 0.8), row(2, 0.2), row(3, 0.1), row(4, 0.5)],
        baseline=[(0, 2000, True), (2000, 4000, False), (4000, 5000, True)],
        track={"duration_ms": 6000, "spans": [
            (0, 1100, "a"), (900, 2000, "a"), (2000, 5000, "b"), (5000, 6000, "c"),
        ]},
    )


def test_anchors_use_strict_score_boundary_and_report_every_cluster(clip):
    result = clip.predict()
    assert result["fallback"] is None
    assert result["names"] == {"a": True, "b": False}
    assert result["votes"] == {
        "a": {"host": 2, "other": 0}, "b": {"host": 0, "other": 2}, "c": {"host": 0, "other": 0},
    }
    assert result["insufficient_anchors"] == ["c"]
    assert [a["i"] for a in result["anchors"]] == [0, 1, 2, 3]
    assert result["anchors"][0] == {"i": 0, "cluster": "a", "host": True, "score": 0.9, "threshold": 0.8}
    assert result["changed"] == [4]
    assert result["rows"][4]["override"] is False
    assert result["rows"][0]["cluster_ms"]["a"] == 1000


@pytest.mark.parametrize("change", ["mid_score", "short", "overlap", "competing_cluster", "old_split"])
def test_rejects_unclean_anchor(clip, change):
    if change == "mid_score":
        clip.rows[0]["p"] = 0.89
    elif change == "short":
        clip.rows[0]["text"] = "a b c d e !"
    elif change == "overlap":
        clip.rows[0]["b"] = 1001
    elif change == "competing_cluster":
        clip.track["spans"] = [*clip.track["spans"], (0, 151, "b")]
    else:
        clip.baseline.append((0, 100, False))
    result = clip.predict()
    assert result["fallback"] == "insufficient_anchors"
    assert result["votes"]["a"]["host"] < 2
    assert result["changed"] == []


def test_baseline_requires_majority_of_all_runs(clip):
    result = speaker_inclip.predict(
        clip.rows, [clip.baseline, [(0, 6000, None)]], clip.track,
        config=rules("speaker_inclip"), protected={},
    )
    assert result["fallback"] == "insufficient_anchors"
    assert result["anchors"] == []
    assert result["changed"] == []


def test_falls_back_if_more_than_one_host_cluster_is_credible(clip):
    clip.rows[2]["p"] = clip.rows[3]["p"] = 0.9
    clip.baseline = [(0, 5000, True)]
    result = clip.predict()
    assert result["fallback"] == "no_unique_host"
    assert result["changed"] == []


def test_falls_back_if_no_other_cluster_is_credible(clip):
    clip.rows[2]["p"] = 0.9
    clip.baseline = [(0, 3000, True), (3000, 4000, False), (4000, 5000, True)]
    result = clip.predict()
    assert result["fallback"] == "no_reliable_other"
    assert result["votes"]["b"] == {"host": 1, "other": 1}
    assert result["changed"] == []


def test_missing_or_empty_tracks_preserve_old_labels(clip):
    empty = {"duration_ms": clip.track["duration_ms"], "spans": []}
    for anonymous in (None, empty):
        result = speaker_inclip.predict(
            clip.rows, [clip.baseline], anonymous, config=rules("speaker_inclip"), protected={},
        )
        assert result["fallback"] == "no_cached_tracks"
        assert result["changed"] == []
        assert result["anchors"] == []


def test_wrong_clock_preserves_old_labels(clip):
    result = clip.predict(clock_issue="different audio")
    assert result["fallback"] == "wrong_clock"
    assert result["clock_issue"] == "different audio"
    tolerance = rules("speaker_inclip")["clock_tolerance_ms"]
    clip.track["duration_ms"] = 6000 - tolerance
    assert clip.predict()["fallback"] != "wrong_clock"
    clip.track["duration_ms"] = 6000 - tolerance - 1
    result = clip.predict()
    assert result["fallback"] == "wrong_clock"
    assert result["clock_issue"]
    assert result["changed"] == []


@pytest.mark.parametrize("protection", ["owner_lock", "old_split", "screen_subtitles"])
def test_protects_existing_decisions(clip, protection):
    result = clip.predict(protected={4: protection})
    assert result["fallback"] is None
    assert result["changed"] == []
    assert result["rows"][4]["override"] is None
    assert result["rows"][4]["protection"] == protection
    assert result["rows"][4]["eligible"] is False


def test_strong_score_protects_long_but_not_short_cue(clip):
    clip.rows[4]["p"] = 0.9
    assert clip.predict()["changed"] == []
    clip.rows[4]["text"] = "abcde"
    assert clip.predict()["changed"] == [4]


def test_agreement_with_existing_label_is_not_a_change(clip):
    clip.baseline[-1] = (4000, 5000, False)
    result = clip.predict()
    assert result["rows"][4]["eligible"] is True
    assert result["rows"][4]["override"] is None
    assert result["changed"] == []


@pytest.mark.parametrize(("words", "method", "override"), [
    ([(4010, 4020), (4020, 4030), (4030, 4040), None], "words", True),
    ([(4010, 4020), (4020, 4030), None], "duration", None),
    ([(4010, 4020), (4810, 4820)], "duration", None),
    ([(3990, 4010), (4020, 4030), (4990, 5010)], "duration", None),
])
def test_cross_cluster_prefers_covered_word_majority(clip, words, method, override):
    clip.baseline[-1] = (4000, 5000, False)
    clip.track["spans"] = [(0, 2000, "a"), (2000, 4000, "b"), (4000, 4200, "a"), (4200, 5000, "b")]
    clip.rows[4]["words"] = words
    result = clip.predict()
    assert result["rows"][4]["cross"] is True
    assert result["rows"][4]["method"] == method
    assert result["rows"][4]["override"] is override
    assert result["rows"][4]["cluster_ms"] == {"a": 200, "b": 800}


def test_disabled_switch_keeps_the_old_labels(clip):
    assert rules("speaker_inclip")["enabled"] is True
    result = clip.predict(enabled=False)
    assert result["fallback"] == "disabled"
    assert result["changed"] == []
    assert result["anchors"] == []



def test_an_empty_segment_is_ignored_but_a_segment_past_the_clip_is_not(clip):
    clip.track["spans"] = [*clip.track["spans"], (9000, 9000, "z")]
    result = clip.predict()
    assert result["fallback"] is None and result["clock_issue"] is None
    tolerance = rules("speaker_inclip")["clock_tolerance_ms"]
    clip.track["spans"] = [*clip.track["spans"][:-1], (5900, 6000 + tolerance + 1, "z")]
    assert clip.predict()["fallback"] == "wrong_clock"


def test_the_replay_date_in_the_rule_note_is_the_utc_date_of_the_replay():
    doc = rules("speaker_inclip")["_doc"]
    assert "2010-05-31" in doc and "2010-06-02" not in doc
