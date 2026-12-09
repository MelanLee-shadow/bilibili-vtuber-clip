import json
from pathlib import Path

from src.autoslice.cpa_semantic_qa import CpaSemanticQaRequest, CpaSemanticSourceRef, CpaTerminologyContext, validate_cpa_semantic_request_payload, write_cpa_semantic_request_artifact


ROOT = Path(__file__).resolve().parents[1]


def base_request(tmp_path: Path, **overrides) -> CpaSemanticQaRequest:
    data = {
        "candidate_id": "clip-cpa",
        "room_id": "123456",
        "source": CpaSemanticSourceRef(
            video_path=str(tmp_path / "source.mp4"),
            srt_path=str(tmp_path / "source.srt"),
            start_ms=1000,
            end_ms=6000,
            source_cues_path=str(tmp_path / "source-cues.json"),
            review_evidence_path=str(tmp_path / "review-evidence.json"),
        ),
        "candidate_text": "阿呆被骗到了，大家都笑了。",
        "normalized_text": "甲甲被骗到了，大家都笑了。",
        "response_path": str(tmp_path / "cpa.response.json"),
        "terminology": CpaTerminologyContext(
            applied_terms=("甲甲",),
            evidence_paths=("channel/2009-10-14/example.manual-edited.zh.srt",),
        ),
    }
    data.update(overrides)
    return CpaSemanticQaRequest(**data)


def test_request_artifact_is_parseable_and_fail_closed_fields_present(tmp_path):
    request = base_request(tmp_path)
    request_path = tmp_path / "cpa.request.json"
    request = write_cpa_semantic_request_artifact(request, request_path)

    payload = json.loads(request_path.read_text(encoding="utf-8"))
    assert validate_cpa_semantic_request_payload(payload) == ()
    assert payload["artifact_paths"]["request_path"] == str(request_path)
    assert payload["artifact_paths"]["response_path"] == str(tmp_path / "cpa.response.json")
    assert payload["checks_requested"]
