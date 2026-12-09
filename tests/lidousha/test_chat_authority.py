import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


from src.autoslice.chat_authority import ReferentEntity, ReferentGroup, load_referent_groups, recording_start_epoch_ms


def _srt(*texts: str) -> str:
    blocks = []
    for index, text in enumerate(texts, start=1):
        blocks.append(
            f"{index}\n00:00:{index * 5:02d},000 --> 00:00:{index * 5 + 4:02d},000\n{text}"
        )
    return "\n\n".join(blocks) + "\n"


def _audio_entity_verifier(canonical: str):
    def verify(request):
        return {
            "schema_version": "chat-entity-verdict.v1",
            "request_sha256": request["request_sha256"],
            "status": "RESOLVED",
            "canonical_entity": canonical,
            "authority_kind": "audio_forced_choice",
            "confidence": 0.97,
            "heard_syllables": canonical,
            "source_media_sha256": "a" * 64,
            "audio_clip_sha256": "b" * 64,
            "prompt_sha256": "c" * 64,
            "response_sha256": "d" * 64,
        }

    return verify


DREAM_MUJICA_GROUP = ReferentGroup(
    (
        ReferentEntity("梦限大", ("梦限大", "梦现代"), ("meng xian da",)),
        ReferentEntity("Ave Mujica", ("Ave Mujica", "Mujica", "母鸡卡", "木子卡"), ("mujica",)),
    )
)
CHARACTER_GROUP = ReferentGroup(
    (
        ReferentEntity("立希", ("立希", "椎名立希"), ("li xi", "taki")),
        ReferentEntity("祥子", ("祥子", "丰川祥子", "saki"), ("xiang zi", "saki")),
    ),
    audio_verify_all_surfaces=True,
)


def test_v2_entity_config_keeps_aliases_under_one_canonical():
    groups = load_referent_groups(
        Path(__file__).resolve().parents[2] / "assets/lidousha/entity_confusables.json"
    )
    dream_group = next(
        group for group in groups if {entity.canonical for entity in group.entities} == {"梦限大", "Ave Mujica"}
    )
    mujica = next(entity for entity in dream_group.entities if entity.canonical == "Ave Mujica")

    assert {"Mujica", "母鸡卡", "木子卡"} <= set(mujica.surfaces)
    assert all(entity.canonical != "母鸡卡" for entity in dream_group.entities)


KMX_GROUP = ReferentGroup(
    (
        ReferentEntity(
            "kmx",
            ("kmx", "kimo熊", "提莫熊", "提莫的熊"),
            ("ki mo xiong", "kimo xiong"),
        ),
        ReferentEntity("乒乓球", ("乒乓球",), ("ping pang qiu",)),
    ),
    audio_verify_all_surfaces=True,
    uncertain_keep_canonicals=("kmx",),
)


KMX_ASSOC_GROUP = ReferentGroup(
    KMX_GROUP.entities,
    audio_verify_all_surfaces=True,
    uncertain_keep_canonicals=("kmx",),
    association_core_chars=("熊",),
)


OPENING_ADDRESS_GROUP = ReferentGroup(
    (
        ReferentEntity("大家", ("大家",), ("da jia",)),
        ReferentEntity("但是", ("但是",), ("dan shi",)),
    ),
    audio_verify_all_surfaces=True,
    uncertain_keep_canonicals=("大家",),
    positions=("clip_initial",),
)


def _uncertain_verifier(request):
    return {
        "schema_version": "chat-entity-verdict.v1",
        "request_sha256": request["request_sha256"],
        "status": "UNCERTAIN",
        "reason_code": "ENTITY_AUDIO_UNCERTAIN",
    }


def test_loader_parses_uncertain_keep_surfaces_from_asset():
    groups = load_referent_groups(
        Path(__file__).resolve().parents[2] / "assets/lidousha/entity_confusables.json"
    )
    rescue = next(
        g for g in groups
        if "留下" in {s for e in g.entities for s in e.surfaces}
    )
    sure = next(
        g for g in groups if {e.canonical for e in g.entities} == {"素惹", "素人"}
    )

    assert {"留下", "理论上", "小雨"} <= set(rescue.uncertain_keep_surfaces)
    assert rescue.positions == ("transcript_only",)
    assert set(sure.uncertain_keep_surfaces) == {"苏人", "苏惹"}


WD_GROUP = ReferentGroup(
    (
        ReferentEntity("李豆沙", ("李豆沙",), ("li dou sha",)),
        ReferentEntity("小李", ("小李",), ("xiao li",)),
    ),
    audio_verify_all_surfaces=True,
    uncertain_keep_canonicals=("李豆沙", "小李"),
    positions=("witness_disagreement",),
)


def test_self_reference_wd_group_loads_from_asset():
    groups = load_referent_groups(
        Path(__file__).resolve().parents[2] / "assets/lidousha/entity_confusables.json"
    )
    group = next(
        g for g in groups if {e.canonical for e in g.entities} == {"李豆沙", "小李"}
    )

    assert group.positions == ("witness_disagreement",)
    assert set(group.uncertain_keep_canonicals) == {"李豆沙", "小李"}


def test_loader_parses_known_positions_and_drops_unknown(tmp_path):
    doc = {
        "schema_version": "lidousha-referent-groups.v2",
        "groups": [
            {
                "audio_verify_all_surfaces": True,
                "positions": ["clip_initial", "transcript_only", "made_up"],
                "entities": [
                    {"canonical": "甲", "surfaces": [], "readings": ["jia"]},
                    {"canonical": "乙", "surfaces": [], "readings": ["yi"]},
                ],
            }
        ],
    }
    path = tmp_path / "groups.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    groups = load_referent_groups(path)

    assert groups[0].positions == ("clip_initial", "transcript_only")


OPENING_CONFIG = {
    "connectives": [
        {"surface": "但是", "readings": ["dan shi"]},
        {"surface": "就是", "readings": ["jiu shi"]},
    ],
    "addresses": [
        {"canonical": "大家", "readings": ["da jia"]},
        {"canonical": "各位", "readings": ["ge wei"]},
    ],
    "reason": "test",
}


    # 短句（谢谢A/谢谢B）低于最小长度不成组——真·答谢复读不受干扰。


def test_recording_start_prefers_blrec_meta_over_filename(tmp_path):
    segment = tmp_path / "22966160_20091111-17-43-00.mp4"
    segment.with_suffix(".meta.json").write_text(
        json.dumps(
            {
                "description": {
                    "RecordStartTime": "2009-11-11 17:43:00+08:00"
                }
            }
        ),
        encoding="utf-8",
    )
    expected = int(
        datetime(2009, 11, 11, 20, 0, 9, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp() * 1000
    )

    assert recording_start_epoch_ms(segment) == expected


def test_only_zhinv_rule_is_unbypassable_at_final_surface():
    from src.autoslice.chat_authority import canonicalize_hard_meme_surfaces

    output, repairs = canonicalize_hard_meme_surfaces(
        "直女在看难崩小视频，还说哇库哇库"
    )
    assert output == "侄女在看难崩小视频，还说哇库哇库"
    assert [(row["surface"], row["canonical"]) for row in repairs] == [
        ("直女", "侄女")
    ]


def _authorized_drop_cue_row() -> dict:
    request_sha256 = "f" * 64
    witness_request_sha256 = "a" * 64
    prompt_sha256 = "b" * 64
    completion_sha256 = "c" * 64
    return {
        "mode": "final_review_context_adjudication",
        "action": "DROP_CUE",
        "repair_class": "acoustic_drop_cue",
        "decision_authority": "CPA_JUDGE",
        "policy_branch": "CPA_JUDGE_APPLY_INAUDIBLE_DROP_CUE",
        "request_sha256": request_sha256,
        "timing_immutable": True,
        "acoustic_witness": {
            "schema_version": "subtitle-span-acoustic-witness.v1",
            "status": "OBSERVED",
            "request_sha256": witness_request_sha256,
            "target_audible": False,
        },
        "judge": {
            "schema_version": "acoustic-witness-adjudication.v1",
            "status": "JUDGED",
            "choice": "DROP",
            "decision_contract": "inaudible-current-proposed-drop.v1",
            "choice_set": ["CURRENT", "DROP", "PROPOSED"],
            "check_request_sha256": request_sha256,
            "prompt_sha256": prompt_sha256,
            "completion_sha256": completion_sha256,
        },
        "drop_authority": {
            "schema_version": "subtitle-cpa-inaudible-drop-authority.v1",
            "status": "PASS",
            "decision_authority": "CPA_JUDGE",
            "choice": "DROP",
            "decision_contract": "inaudible-current-proposed-drop.v1",
            "original_request_sha256": "sha256:" + request_sha256,
            "effective_drop_request_sha256": "sha256:" + request_sha256,
            "original_witness_request_sha256": (
                "sha256:" + witness_request_sha256
            ),
            "effective_witness_request_sha256": (
                "sha256:" + witness_request_sha256
            ),
            "judge_prompt_sha256": "sha256:" + prompt_sha256,
            "judge_completion_sha256": "sha256:" + completion_sha256,
            "target_audible": False,
            "timing_immutable": True,
        },
        "mutation_authority": {
            "schema_version": (
                "subtitle-correction-mutation-authority.v1"
            ),
            "status": "PASS",
            "basis": "CPA_EXPLICIT_INAUDIBLE_DROP",
        },
        "before": ["咳咳咳"],
        "after": [""],
        "structured_exact_text": "",
        "matched_start_ms": 5_000,
        "matched_end_ms": 9_000,
    }
