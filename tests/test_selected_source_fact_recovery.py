from __future__ import annotations


CID = "auto_195801_021_307"
GRANT_ID = "2009-12-23-recover-221-source-fact"
OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64


def _rejection(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "candidate_id": CID,
        "status": "candidate_rejected",
        "rejected_status": "failed",
        "rc": 1,
        "selected_repair": True,
        "failure_kind": "story_contract",
        "failure_stage": "source_fact_repair",
        "failure_recoverable": False,
        "rejection_reason": "story_contract_unresolved_backfilled",
        "failure_recovery_fingerprint": OLD,
    }
    row.update(overrides)
    return row


def _state(row: dict[str, object] | None = None) -> dict[str, object]:
    return {
        "picks": [_rejection() if row is None else row],
        "pending_talk": [],
        "talk_backlog": [],
        "talk_below_confidence_threshold": [],
        "pending_song": [],
        "song_backlog": [],
        "song_selection_backlog": [],
        "songs": [],
        "song_superseded_attempts": [],
    }


def _v6_grant(date: str) -> dict[str, object]:
    return {
        "schema_version": "operator-processing-scope-grant.v6",
        "grant_id": GRANT_ID,
        "recording_date": date,
        "reason": "retry exact selected source fact rejection",
        "candidate_ids": [CID],
        "user_authorization": {
            "quote": "继续，我连上网了",
            "timestamp": "2009-12-29T20:17:34Z",
        },
        "expires_at": "2099-08-14T04:00:00Z",
        "intent": "RECOVER_NAMED_SELECTED_SOURCE_FACT_REJECTION",
        "upload_allowed": False,
    }


def _queue_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "cid": CID,
        "segment_path": "/recordings/221.mp4",
        "start_ms": 221_000,
        "end_ms": 307_000,
        "selected_repair": True,
    }
    row.update(overrides)
    return row


def test_v6_user_authorization_is_continue_not_speaker_truth() -> None:
    grant = _v6_grant("2009-12-23")

    assert grant["user_authorization"] == {
        "quote": "继续，我连上网了",
        "timestamp": "2009-12-29T20:17:34Z",
    }
    assert "89221说话人这个是李豆沙" not in str(grant)
