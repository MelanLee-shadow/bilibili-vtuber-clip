import json
from pathlib import Path

import pytest

from src.autoslice.selection_scorecard import ADMISSION_POLICY_FIELD, CURRENT_ADMISSION_POLICY, CUTE_ADMISSION_POLICY, LEGACY_ADMISSION_POLICY, SCHEMA_VERSION, SelectionCalibrationPolicyError, _normalize_selection_scorecard, load_selection_calibration_policy, normalize_selection_scorecard, selection_rank_key, selection_scorecard_is_valid


def _raw(*, tier: int, basis: str, dimensions: dict[str, int]) -> dict:
    return {
        "tier": tier,
        "tier_basis": basis,
        "tier_reason": "two-step evidence",
        "tier_evidence_cues": [10, 12],
        "dimensions": dimensions,
        "uncertainty_penalty": 2,
        "fatigue_penalty": 1,
        "candidate_quality": {
            "watchability": "STRONG",
            "differentiation": "DISTINCTIVE",
            "production_disposition": "PRODUCTION",
            "reason": "候选窗内有明确观点、互动或结果兑现。",
            "evidence_cues": [10, 12],
        },
    }


def _dimensions(**overrides: int) -> dict[str, int]:
    base = {
        "lidousha_centrality": 4,
        "stance_intensity": 3,
        "audience_salience": 3,
        "relationship_interaction": 3,
        "persona_reversal": 3,
        "comedic_payoff": 3,
        "self_contained": 4,
    }
    base.update(overrides)
    return base


def _legacy_performance_card(**overrides: int) -> dict[str, object]:
    """Build a v1 card whose historic tier can differ from today's gate."""

    raw = _raw(
        tier=1,
        basis="audience_driven_performance",
        dimensions=_dimensions(**overrides),
    )
    raw["fatigue_penalty"] = 0
    card = normalize_selection_scorecard(
        raw,
        start_cue=8,
        end_cue=20,
    )
    assert card is not None
    card["tier"] = 1
    card["reason_codes"] = []
    card.pop(ADMISSION_POLICY_FIELD)
    return card


def test_scorecard_arithmetic_is_deterministic_and_evidence_bound() -> None:
    scorecard = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="relationship_chain",
            dimensions=_dimensions(),
        ),
        start_cue=8,
        end_cue=20,
    )

    assert scorecard is not None
    assert scorecard["schema_version"] == SCHEMA_VERSION
    assert scorecard["tier"] == 1
    assert scorecard["raw_score"] == 82.5
    assert scorecard["effective_score"] == 79.5


def test_incidental_name_cannot_self_declare_tier_one() -> None:
    scorecard = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="relationship_chain",
            dimensions=_dimensions(relationship_interaction=1),
        ),
        start_cue=8,
        end_cue=20,
    )

    assert scorecard is not None
    assert scorecard["tier"] == 2
    assert "TIER1_ADMISSION_DOWNGRADED" in scorecard["reason_codes"]


def test_current_performance_can_use_a_clear_payoff_without_exceptional_reversal() -> None:
    raw = _raw(
        tier=1,
        basis="audience_driven_performance",
        dimensions=_dimensions(
            lidousha_centrality=3,
            stance_intensity=2,
            audience_salience=2,
            relationship_interaction=4,
            persona_reversal=3,
            comedic_payoff=3,
            self_contained=3,
        ),
    )
    raw["fatigue_penalty"] = 0
    scorecard = normalize_selection_scorecard(
        raw,
        start_cue=8,
        end_cue=20,
    )

    assert scorecard is not None
    assert scorecard["tier"] == 1
    assert scorecard["effective_score"] == 68.0
    assert scorecard[ADMISSION_POLICY_FIELD] == CURRENT_ADMISSION_POLICY
    assert selection_scorecard_is_valid(scorecard)


def test_current_performance_with_complete_payoff_stays_tier_one() -> None:
    scorecard = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="audience_driven_performance",
            dimensions=_dimensions(
                audience_salience=2,
                relationship_interaction=3,
                persona_reversal=3,
                comedic_payoff=4,
                self_contained=3,
            ),
        ),
        start_cue=8,
        end_cue=20,
    )

    assert scorecard is not None
    assert scorecard["tier"] == 1
    assert selection_scorecard_is_valid(scorecard)


def test_current_performance_without_audience_gate_is_tier_two() -> None:
    scorecard = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="audience_driven_performance",
            dimensions=_dimensions(audience_salience=1),
        ),
        start_cue=8,
        end_cue=20,
    )

    assert scorecard is not None
    assert scorecard["tier"] == 2
    assert selection_scorecard_is_valid(scorecard)


def test_v5_tier_one_no_longer_asks_self_contained_three_and_a_v4_card_keeps_its_own_rule() -> None:
    """2010-05-26: whether a viewer of the circle can follow a clip is a pass/fail gate of the selection
    (manual_lane/core_draws.gate), not a threshold inside Tier 1.  A v4 card is receipt-bound: under its own
    policy the same dimensions still stay Tier 2, and its bytes still validate."""

    raw = _raw(tier=1, basis="personal_stance", dimensions=_dimensions(self_contained=2))
    current = normalize_selection_scorecard(raw, start_cue=8, end_cue=20)
    previous = _normalize_selection_scorecard(
        raw, start_cue=8, end_cue=20, admission_policy=CUTE_ADMISSION_POLICY
    )

    assert current is not None and previous is not None
    assert current[ADMISSION_POLICY_FIELD] == CURRENT_ADMISSION_POLICY == "selection-scorecard-admission.v5"
    assert current["tier"] == 1 and current["reason_codes"] == []
    assert previous["tier"] == 2 and "TIER1_COMMON_DIMENSION_GATE_FAILED" in previous["reason_codes"]
    assert selection_scorecard_is_valid(current) and selection_scorecard_is_valid(previous)


def test_only_a_channel_whose_selection_judges_if_a_clip_can_be_followed_drops_the_self_contained_threshold(
    tmp_path,
) -> None:
    """The threshold inside Tier 1 is a channel's only readability gate unless its selection has its own pass/fail
    gate (a draws asset with stories: manual_lane/core_draws `understood`).  A channel without it keeps v4."""

    import types

    from src.autoslice import selection_scorecard as sc

    profile = types.SimpleNamespace(asset_root=tmp_path)
    assert sc.channel_has_follow_gate(profile) is False                      # no draws asset at all
    (tmp_path / "core_draws.json").write_text(json.dumps({"draws": []}), encoding="utf-8")
    assert sc.channel_has_follow_gate(profile) is False                      # draws, but no stories
    (tmp_path / "core_draws.json").write_text(json.dumps({"draws": [], "stories": [], "roles": []}), encoding="utf-8")
    assert sc.channel_has_follow_gate(profile) is True
    # the default channel has the gate; the others' metric assets keep the threshold in their own words
    assert CURRENT_ADMISSION_POLICY == sc.FOLLOW_GATED_ADMISSION_POLICY and not sc.SELF_CONTAINED_IN_TIER_ONE
    root = Path(sc.__file__).resolve().parents[2]
    for metric in ("assets/huali", "assets/sumi", "assets/sumire", "docs/oss/assets/_template"):
        assert not sc.channel_has_follow_gate(types.SimpleNamespace(asset_root=root / metric))
        assert "`self_contained>=3`" in (root / metric / "slice_selection_metric.md").read_text(encoding="utf-8")
    from src.autoslice.semantic_candidate_selector import _SCORECARD_RUBRIC_BLOCK

    assert f"新卡使用 {CURRENT_ADMISSION_POLICY}" in _SCORECARD_RUBRIC_BLOCK
    assert "audience_salience>=2、comedic_payoff>=3" in _SCORECARD_RUBRIC_BLOCK      # the recall is told the same rule


def test_legacy_weak_performance_remains_valid_but_ranks_as_tier_two() -> None:
    scorecard = _legacy_performance_card(
        lidousha_centrality=3,
        stance_intensity=2,
        audience_salience=2,
        relationship_interaction=4,
        persona_reversal=3,
        comedic_payoff=3,
        self_contained=3,
    )
    before = json.dumps(scorecard, ensure_ascii=False, sort_keys=True)

    assert selection_scorecard_is_valid(scorecard)
    key = selection_rank_key(
        {
            "cid": "historic-performance",
            "confidence": 0.9,
            "selection_scorecard": scorecard,
        }
    )

    assert key[0] == 2.0
    assert key[1] == -68.0
    assert json.dumps(scorecard, ensure_ascii=False, sort_keys=True) == before


def test_legacy_strong_performance_keeps_historic_tier_one_priority() -> None:
    scorecard = _legacy_performance_card(comedic_payoff=4, self_contained=3)

    assert selection_scorecard_is_valid(scorecard)
    assert selection_rank_key(
        {"cid": "historic-strong-performance", "selection_scorecard": scorecard}
    )[0] == 1.0


def test_fabricated_score_span_invalidates_scorecard() -> None:
    raw = _raw(
        tier=1,
        basis="relationship_chain",
        dimensions=_dimensions(),
    )
    raw["tier_evidence_cues"] = [10, 999]
    assert normalize_selection_scorecard(raw, start_cue=8, end_cue=20) is None


def test_hard_tier_beats_higher_numeric_lower_tier() -> None:
    tier_one = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="explicit_gl_stance",
            dimensions=_dimensions(comedic_payoff=3),
        ),
        start_cue=8,
        end_cue=20,
    )
    tier_two = normalize_selection_scorecard(
        _raw(
            tier=2,
            basis="personal_stance",
            dimensions=_dimensions(
                lidousha_centrality=4,
                stance_intensity=4,
                audience_salience=4,
                relationship_interaction=4,
                persona_reversal=4,
                comedic_payoff=4,
            ),
        ),
        start_cue=8,
        end_cue=20,
    )
    assert tier_one is not None and tier_two is not None
    assert tier_two["effective_score"] > tier_one["effective_score"]

    rows = [
        {"cid": "signoff", "confidence": 0.99, "selection_scorecard": tier_two},
        {"cid": "sumi-reversal", "confidence": 0.80, "selection_scorecard": tier_one},
    ]
    assert [row["cid"] for row in sorted(rows, key=selection_rank_key)] == [
        "sumi-reversal",
        "signoff",
    ]


def test_unknown_basis_and_tampered_arithmetic_fail_closed() -> None:
    raw = _raw(
        tier=2,
        basis="model_invented_category",
        dimensions=_dimensions(),
    )
    assert normalize_selection_scorecard(raw, start_cue=8, end_cue=20) is None

    valid = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="relationship_chain",
            dimensions=_dimensions(),
        ),
        start_cue=8,
        end_cue=20,
    )
    assert valid is not None
    valid["effective_score"] = 100.0
    assert selection_scorecard_is_valid(valid) is False

    unknown_policy = dict(valid)
    unknown_policy["effective_score"] = 79.5
    unknown_policy[ADMISSION_POLICY_FIELD] = "selection-scorecard-admission.unknown"
    assert selection_scorecard_is_valid(unknown_policy) is False

    tampered_tier = dict(valid)
    tampered_tier["effective_score"] = 79.5
    tampered_tier["tier"] = 2
    assert selection_scorecard_is_valid(tampered_tier) is False

    tampered_cues = dict(valid)
    tampered_cues["effective_score"] = 79.5
    tampered_cues["tier_evidence_cues"] = [10]
    assert selection_scorecard_is_valid(tampered_cues) is False


def _calibration_payload() -> dict:
    path = (
        Path(__file__).resolve().parents[2]
        / "assets/lidousha/selection_score_calibration.v1.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


def test_selection_calibration_policy_loader_binds_valid_source(tmp_path) -> None:
    path = tmp_path / "calibration.json"
    path.write_text(
        json.dumps(_calibration_payload(), ensure_ascii=False),
        encoding="utf-8",
    )

    policy = load_selection_calibration_policy(path)

    assert policy.source_path == path.resolve()
    assert policy.source_sha256.startswith("sha256:")
    assert "auto_172430_0573_3665" in policy.anchors
    assert len(policy.ordering_constraints) == 1


@pytest.mark.parametrize(
    ("mutation", "reason_code"),
    [
        (
            lambda payload: payload.update(schema_version="stale"),
            "SELECTION_CALIBRATION_POLICY_SCHEMA_INVALID",
        ),
        (
            lambda payload: payload["anchors"].append("not-an-object"),
            "SELECTION_CALIBRATION_ANCHOR_INVALID",
        ),
        (
            lambda payload: payload["anchors"].append(
                dict(payload["anchors"][0])
            ),
            "SELECTION_CALIBRATION_CANDIDATE_ID_INVALID",
        ),
    ],
)
def test_selection_calibration_policy_never_degrades_invalid_asset_to_empty(
    tmp_path, mutation, reason_code
) -> None:
    payload = _calibration_payload()
    mutation(payload)
    path = tmp_path / "calibration.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(SelectionCalibrationPolicyError) as raised:
        load_selection_calibration_policy(path)

    assert raised.value.reason_code == reason_code


def test_selection_calibration_policy_missing_and_bad_json_fail_closed(
    tmp_path,
) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(SelectionCalibrationPolicyError) as missing_error:
        load_selection_calibration_policy(missing)
    assert (
        missing_error.value.reason_code
        == "SELECTION_CALIBRATION_POLICY_UNREADABLE"
    )

    malformed = tmp_path / "malformed.json"
    malformed.write_text("{", encoding="utf-8")
    with pytest.raises(SelectionCalibrationPolicyError) as malformed_error:
        load_selection_calibration_policy(malformed)
    assert (
        malformed_error.value.reason_code
        == "SELECTION_CALIBRATION_POLICY_JSON_INVALID"
    )


def test_selection_calibration_ordering_constraint_is_executable(tmp_path) -> None:
    payload = _calibration_payload()
    constraint = payload["ordering_constraints"][0]
    constraint["higher_candidate_id"], constraint["lower_candidate_id"] = (
        constraint["lower_candidate_id"],
        constraint["higher_candidate_id"],
    )
    path = tmp_path / "calibration.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(SelectionCalibrationPolicyError) as raised:
        load_selection_calibration_policy(path)

    assert (
        raised.value.reason_code
        == "SELECTION_CALIBRATION_ORDERING_CONTRADICTED"
    )


def test_v3_single_personal_stance_can_reach_tier_one() -> None:
    scorecard = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="personal_stance",
            dimensions=_dimensions(
                lidousha_centrality=4,
                stance_intensity=4,
                relationship_interaction=1,
                persona_reversal=1,
                comedic_payoff=3,
            ),
        ),
        start_cue=8,
        end_cue=20,
    )

    assert scorecard is not None
    assert scorecard[ADMISSION_POLICY_FIELD] == CURRENT_ADMISSION_POLICY
    assert scorecard["tier"] == 1
    assert scorecard["tier_evidence_cues"] == [10, 12]


def test_v3_strong_generic_event_competes_in_same_tier_by_effective_score() -> None:
    relation = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="relationship_chain",
            dimensions=_dimensions(
                lidousha_centrality=3,
                stance_intensity=2,
                audience_salience=2,
                relationship_interaction=3,
                persona_reversal=2,
                comedic_payoff=3,
                self_contained=3,
            ),
        ),
        start_cue=8,
        end_cue=20,
    )
    generic_raw = _raw(
        tier=1,
        basis="generic_event",
        dimensions=_dimensions(
            lidousha_centrality=4,
            stance_intensity=4,
            audience_salience=4,
            relationship_interaction=1,
            persona_reversal=1,
            comedic_payoff=4,
            self_contained=4,
        ),
    )
    generic_raw["tier_evidence_cues"] = [11]
    generic_raw["candidate_quality"]["evidence_cues"] = [11]
    generic = normalize_selection_scorecard(
        generic_raw,
        start_cue=8,
        end_cue=20,
    )

    assert relation is not None and generic is not None
    assert relation["tier"] == generic["tier"] == 1
    assert generic["effective_score"] > relation["effective_score"]
    rows = [
        {"cid": "relationship", "confidence": 0.99, "selection_scorecard": relation},
        {"cid": "generic-event", "confidence": 0.60, "selection_scorecard": generic},
    ]
    assert [row["cid"] for row in sorted(rows, key=selection_rank_key)] == [
        "generic-event",
        "relationship",
    ]


def test_v3_weak_cp_does_not_get_automatic_tier_one_priority() -> None:
    raw = _raw(
        tier=1,
        basis="cp_positioning",
        dimensions=_dimensions(relationship_interaction=2),
    )

    scorecard = normalize_selection_scorecard(raw, start_cue=8, end_cue=20)

    assert scorecard is not None
    assert scorecard["tier"] == 2
    assert "TIER1_ADMISSION_DOWNGRADED" in scorecard["reason_codes"]


def test_v3_missing_quality_cannot_admit_tier_one() -> None:
    raw = _raw(tier=1, basis="personal_stance", dimensions=_dimensions())
    raw.pop("candidate_quality")

    scorecard = normalize_selection_scorecard(raw, start_cue=8, end_cue=20)

    assert scorecard is not None
    assert scorecard["tier"] == 2
    assert "TIER1_COMMON_QUALITY_GATE_FAILED" in scorecard["reason_codes"]


def test_v3_quality_evidence_outside_window_is_rejected() -> None:
    raw = _raw(tier=1, basis="personal_stance", dimensions=_dimensions())
    raw["candidate_quality"]["evidence_cues"] = [999]

    assert normalize_selection_scorecard(raw, start_cue=8, end_cue=20) is None


@pytest.mark.parametrize(
    ("dimension", "value"),
    [
        ("audience_salience", 1),
        ("comedic_payoff", 2),
    ],
)
def test_v3_common_dimension_gate_blocks_each_insufficient_dimension(
    dimension: str, value: int
) -> None:
    raw = _raw(
        tier=1,
        basis="personal_stance",
        dimensions=_dimensions(**{dimension: value}),
    )

    scorecard = normalize_selection_scorecard(raw, start_cue=8, end_cue=20)

    assert scorecard is not None
    assert scorecard["tier"] == 2
    assert "TIER1_COMMON_DIMENSION_GATE_FAILED" in scorecard["reason_codes"]


def test_v2_card_is_validated_under_original_policy_without_mutation() -> None:
    scorecard = normalize_selection_scorecard(
        _raw(
            tier=1,
            basis="relationship_chain",
            dimensions=_dimensions(),
        ),
        start_cue=8,
        end_cue=20,
    )
    assert scorecard is not None
    scorecard[ADMISSION_POLICY_FIELD] = LEGACY_ADMISSION_POLICY
    scorecard.pop("candidate_quality")
    before = json.dumps(scorecard, ensure_ascii=False, sort_keys=True)

    assert selection_scorecard_is_valid(scorecard)
    assert json.dumps(scorecard, ensure_ascii=False, sort_keys=True) == before


def test_v2_performance_gate_remains_strict_without_becoming_unknown() -> None:
    raw = _raw(
        tier=1,
        basis="audience_driven_performance",
        dimensions=_dimensions(comedic_payoff=3),
    )
    scorecard = normalize_selection_scorecard(raw, start_cue=8, end_cue=20)
    assert scorecard is not None
    scorecard["tier"] = 1
    scorecard["reason_codes"] = []
    scorecard[ADMISSION_POLICY_FIELD] = LEGACY_ADMISSION_POLICY
    scorecard.pop("candidate_quality")

    assert selection_scorecard_is_valid(scorecard) is False
