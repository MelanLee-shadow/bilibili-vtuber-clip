
from src.autoslice.review_evidence import SourceCue


def test_source_cue_uses_source_absolute_ms_not_clip_relative_as_identity():
    cue = SourceCue(
        cue_id="u_abs",
        source_start_ms=97_000,
        source_end_ms=101_200,
        text="绝对时间线上的字幕",
    )

    assert cue.to_manifest()["source_start_ms"] == 97_000
    assert "start_ms" not in cue.to_manifest()
