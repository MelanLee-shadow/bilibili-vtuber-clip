from pathlib import Path


from scripts.suggest_upload_tags import generate_upload_tags


def _record(tmp_path):
    srt = tmp_path / "candidate.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n最后一句是真实的春雪。\n", encoding="utf-8")
    media = tmp_path / "candidate.mp4"
    media.write_bytes(b"media")
    return {"status": "MATERIALIZED", "candidate_id": "candidate", "subtitle_path": str(srt), "media_path": str(media)}


def test_tags_refuse_subtitle_changed_during_provider_call(tmp_path):
    record = _record(tmp_path)
    srt = Path(record["subtitle_path"])
    def call(_prompt):
        srt.write_text("changed")
        return '{"content_tags": []}'
    result = generate_upload_tags("【李豆沙】读春雪时分享自己的读书感受", srt, llm_call=call)
    assert result["status"] == "FAILED"
    assert "CURRENT_TAG_SUBTITLE_CHANGED_DURING_GENERATION" in result["error"]
