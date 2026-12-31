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


def test_manifest_history_allows_monotonic_prefix_extension_of_surface_table():
    from src.autoslice.profile.profile_manifest_history import HISTORY, manifest_extension

    current_bytes = (REPO_ROOT / "profiles/lidousha/profile.json").read_bytes()
    archives = [
        p
        for p in sorted((REPO_ROOT / HISTORY).glob("*.json"))
        if json.loads(p.read_text(encoding="utf-8")).get("profile_id") == "lidousha"
    ]
    assert archives
    for archive in archives:
        ext = manifest_extension(
            REPO_ROOT,
            old_sha256=archive.stem,
            current_bytes=current_bytes,
            profile_id="lidousha",
        )
        assert ext is None or ext.new_sha256
