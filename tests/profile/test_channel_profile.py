import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.autoslice.profile.channel_profile import (
    CHANNEL_PROFILE_SCHEMA_VERSION,
    ChannelProfileError,
    load_channel_profile,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


def _default_document() -> dict:
    return json.loads((REPO_ROOT / "profiles/lidousha/profile.json").read_text(encoding="utf-8"))


def _other_profile_document() -> dict:
    document = _default_document()
    document["profile_id"] = "other_host"
    document["identity"] = {
        "display_name": "另一位主播",
        "prompt_name": "Another Host",
        "short_name": "小主",
        "self_reference_aliases": ["另一位主播", "小主"],
        "speaker_identity_aliases": ["另一位主播", "another_host"],
        "room_id": "123456",
        "output_directory": "other_host",
        "host_speaker_label": "主播",
        "guest_speaker_label": "嘉宾",
        "cover_identity": {
            "gate_appearance_zh": "红发的小个子形象",
            "gate_rival_note_zh": "（示例相似角色说明）",
            "gate_imitation_zh": "加红发",
            "locator_zh": "红发和可见名牌",
            "composition_decoys_zh": "其他红发角色",
            "prompt_tag_en": "example-tag",
            "feature_en": "example ears",
            "scene_prop_meme_note_zh": "示例梗说明，",
            "emote_companion_lore_zh": "示例分身梗",
        },
    }
    document["runtime"]["voiceprint_reference_subdirectory"] = "other_host"
    document["titles"] = {
        "talk_prefix": "【另一位主播】",
        "song_prefix": "【另一位主播】歌切，",
        "song_plain_template": "【另一位主播】歌切，《{song_title}》",
    }
    document["text_normalization"] = {"canonical_surfaces": []}
    document["decisions"] = {
        "host_vocal_present": "HOST_VOCAL_PRESENT",
        "host_vocal_absent": "NO_HOST_VOCAL_DETECTED",
        "verified_host_singing": "VERIFIED_HOST_SINGING",
        "host_not_singing_reason": "SONG_NOT_HOST_SINGING",
        "lyric_vocal_subject": "HOST",
    }
    return document


def test_default_style_profile_freezes_the_pre_profile_runtime_contract():
    profile = load_channel_profile(REPO_ROOT, environ={})

    assert profile.profile_id == "lidousha"
    assert profile.display_name == "李豆沙"
    assert profile.prompt_name == "Li Dousha"
    assert profile.short_name == "小李"
    assert profile.self_reference_aliases == ("李豆沙", "小李", "豆沙")
    assert profile.speaker_identity_aliases == ("李豆沙", "shadow")
    assert profile.room_id == "22966160"
    assert profile.delivery_root == REPO_ROOT / "lidousha"
    assert profile.asset_root == REPO_ROOT / "assets/lidousha"
    assert profile.asset_file("voiceprint_profile") == (
        REPO_ROOT / "assets/lidousha/voiceprint_profile.v1.json"
    )
    assert profile.asset_file("cover_art_direction") == (
        REPO_ROOT / "assets/lidousha/cover_art_direction.md"
    )
    assert profile.asset_file("cover_art_direction") in profile.fingerprint_paths()
    assert "cover_style_reference" not in _default_document()["assets"]["files"]
    assert not any(path.name == "ordinary_talk_reference.png" for path in profile.fingerprint_paths())
    assert profile.asset_file("branding_intro_manifest") == (
        REPO_ROOT / "assets/lidousha/intro/branding_intro.v1.json"
    )
    assert profile.asset_file("known_songs") == REPO_ROOT / "assets/lidousha/known_songs.json"
    assert profile.asset_file("manual_archive_metadata") == (
        REPO_ROOT / "assets/lidousha/manual_archive_metadata.v1.json"
    )
    assert profile.asset_file("psplive_roster") == (
        REPO_ROOT / "assets/lidousha/psplive_roster.v1.md"
    )
    assert profile.asset_file("psplive_roster_sources") == (
        REPO_ROOT / "assets/lidousha/psplive_roster_sources.v1.json"
    )
    assert profile.asset_file("timely_term_seeds") == (
        REPO_ROOT / "assets/lidousha/timely_term_seeds.json"
    )
    assert profile.asset_file("timely_term_sources") == (
        REPO_ROOT / "assets/lidousha/timely_term_sources.json"
    )
    assert profile.asset_file("title_policy") == (
        REPO_ROOT / "assets/lidousha/title_policy.json"
    )
    assert profile.asset_file("upload_tag_policy") == (
        REPO_ROOT / "assets/lidousha/upload_tag_policy.json"
    )
    assert profile.asset_file("subtitle_truth_ledger") == (
        REPO_ROOT / "assets/lidousha/subtitle_truth_ledger.v1.json"
    )
    assert profile.asset_directory("fonts") == REPO_ROOT / "assets/lidousha/fonts"
    assert profile.asset_directory("reviewed_subtitle_baselines") == (
        REPO_ROOT / "assets/lidousha/reviewed_subtitle_baselines"
    )
    assert profile.voiceprint_reference_subdirectory == "lidousha"
    assert profile.song_title_prefix == "【李豆沙】豆沙歌，"
    assert profile.talk_title_prefix == "【李豆沙】"
    assert [(rule.surface, rule.canonical) for rule in profile.canonical_surface_rules] == [
        ("哇哭哇哭", "ワクワク"),
        ("哇库哇库", "ワクワク"),
        ("wakuwaku", "ワクワク"),
        ("boku", "ぼく"),
        ("ore", "おれ"),
        ("atashi", "あたし"),
            ("直女", "侄女"),
            ("林墨", "礼墨"),
            ("小诗", "小室"),
            ("粉丝灯牌", "粉丝团灯牌"),
            ("粉团灯牌", "粉丝团灯牌"),
            ("难崩小视频", "难绷小视频"),
        ("gala game", "Galgame"),
        ("嘎啦 game", "Galgame"),
        ("嘎啦game", "Galgame"),
        ("kimo熊", "kmx"),
        ("kimo 熊", "kmx"),
        ("Kimo熊", "kmx"),
        ("kimoxiong", "kmx"),
        ("基默熊", "kmx"),
        ("李豆莎", "李豆沙"),
        ("苏马奶", "十麻乃"),
        ("日嘎多", "ありがとう"),
        ("superchat", "SC"),
        ("姐0", "姐零"),            # the spelling table's entries, carried by the knowledge graph since 864766820 (11-10)
        ("年上0", "年上零"),
    ]

    assert profile.format_song_title("芽吹くとき", hook="下播前的温柔哄睡小歌") == (
        "【李豆沙】豆沙歌，《芽吹くとき》"
    )
    assert profile.format_song_title("芽吹くとき") == "【李豆沙】豆沙歌，《芽吹くとき》"
    assert profile.decision("host_vocal_present") == (
        "LIDOUSHA_VOCAL_PRESENT_ON_LYRIC_CHECKPOINTS"
    )
    assert profile.decision("host_vocal_absent") == "NO_LIDOUSHA_VOCAL_DETECTED"
    assert profile.decision("verified_host_singing") == "VERIFIED_LIDOUSHA_SINGING"
    assert profile.decision("host_not_singing_reason") == "SONG_NOT_LIDOUSHA_SINGING"
    # every asset file and directory must exist; the one tool slot names a script of the earlier pipeline
    # (profiles/SETUP.md) and is not a runtime path
    assert not profile.missing_runtime_paths()
    assert profile.tool("cover_regenerator") not in profile.missing_runtime_paths()

    manual_metadata = json.loads(
        profile.asset_file("manual_archive_metadata").read_text(encoding="utf-8")
    )
    manual_archive = manual_metadata["archives"]["BV1024617082"]
    assert manual_archive["tag_authority"] == "manual"
    assert manual_archive["preserve_on_metadata_edits"] is True
    assert manual_archive["tags"] == [
        "李豆沙",
        "虚拟UP主",
        "周次",
        "恋死",
        "非人少女",
        "百合",
        "恋人不行",
        "终将",
    ]


def test_lidousha_cover_identity_uses_source_visible_headwear():
    profile = load_channel_profile(REPO_ROOT, environ={})

    assert profile.cover_identity.gate_appearance_zh.startswith(
        "以源图可见的实际发型、头部特征、服装和头戴物为准"
    )
    assert "不是固定熊猫头套/帽子" in profile.cover_identity.gate_appearance_zh
    assert "熊猫耳仅在源图可见时采用" in profile.cover_identity.locator_zh
    assert profile.cover_identity.prompt_tag_en == "source-visible-appearance"

    identity_prompt = profile.asset_file("cover_identity_prompt").read_text(
        encoding="utf-8"
    )
    assert "source image is authoritative for her visible appearance" in identity_prompt
    assert "Never add a panda hood, hat, headwear, or accessory" in identity_prompt
    assert "never remove or forbid headwear that the source actually shows" in identity_prompt


def test_committed_profile_can_drive_a_different_channel_without_code_changes(tmp_path):
    repo = tmp_path / "repo"
    manifest_dir = repo / "profiles/other_host"
    asset_root = repo / "profiles/other_host/assets"
    manifest_dir.mkdir(parents=True)
    document = _other_profile_document()
    document["assets"]["root"] = "profiles/other_host/assets"
    asset_root.mkdir(parents=True)
    for relative in document["assets"]["files"].values():
        path = asset_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
    for relative in document["assets"]["directories"].values():
        (asset_root / relative).mkdir(parents=True, exist_ok=True)
    (manifest_dir / "profile.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    profile = load_channel_profile(repo, environ={"AUTOSLICE_PROFILE": "other_host"})

    assert profile.display_name == "另一位主播"
    assert profile.room_id == "123456"
    assert profile.delivery_root == repo / "other_host"
    assert profile.asset_file("known_songs") == asset_root / "known_songs.json"
    assert profile.format_song_title("测试歌", hook="测试钩子") == (
        "【另一位主播】歌切，《测试歌》"
    )
    assert profile.decision("host_vocal_present") == "HOST_VOCAL_PRESENT"
    assert profile.canonical_surface_rules == ()
    assert not profile.missing_runtime_paths()


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda doc: doc.update({"unknown": True}), "unknown keys"),
        (lambda doc: doc["assets"].update({"root": "../escape"}), "safe repository-relative"),
        (
            lambda doc: doc["decisions"].update({"host_vocal_present": "not-a-token"}),
            "uppercase protocol token",
        ),
    ],
)
def test_profile_validation_fails_closed(tmp_path, mutate, message):
    document = _default_document()
    mutate(document)
    manifest = tmp_path / "profile.json"
    manifest.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ChannelProfileError, match=message):
        load_channel_profile(REPO_ROOT, manifest_path=manifest, environ={})


def test_profile_schema_constant_matches_default_manifest():
    assert _default_document()["schema_version"] == CHANNEL_PROFILE_SCHEMA_VERSION


def test_neutral_profile_template_is_config_valid_but_runtime_incomplete():
    manifest = REPO_ROOT / "profiles/_template/profile.json"

    config_only = subprocess.run(
        [
            sys.executable,
            "scripts/validate_channel_profile.py",
            "--manifest",
            str(manifest),
            "--config-only",
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    strict = subprocess.run(
        [
            sys.executable,
            "scripts/validate_channel_profile.py",
            "--manifest",
            str(manifest),
        ],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert config_only.returncode == 0, config_only.stderr
    assert json.loads(config_only.stdout)["status"] == "READY"
    assert strict.returncode == 2
    blocked = json.loads(strict.stdout)
    assert blocked["status"] == "BLOCKED"
    assert str(REPO_ROOT / "assets/replace_me/glossary.txt") in blocked[
        "missing_runtime_paths"
    ]
    assert str(REPO_ROOT / "scripts/regenerate_channel_cover.py") not in blocked[
        "missing_runtime_paths"
    ]
