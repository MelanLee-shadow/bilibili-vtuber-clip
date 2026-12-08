"""发布/声纹 lane 的资产路径按 profile 派生（默认 profile 字节等价）。"""

from pathlib import Path

from src.autoslice.channel_profile import load_channel_profile

ROOT = Path(__file__).resolve().parents[1]
PROFILE = load_channel_profile(ROOT)


def test_publication_registry_path_follows_profile() -> None:
    from src.autoslice.publication_registry import DEFAULT_REGISTRY_PATH

    assert DEFAULT_REGISTRY_PATH == PROFILE.asset_file("publication_registry")
    assert DEFAULT_REGISTRY_PATH.is_file()


def test_term_lexicon_discovery_uses_profile_output_directory(tmp_path) -> None:
    from src.autoslice.term_lexicon import discover_term_lexicon

    nested = tmp_path / PROFILE.output_directory
    nested.mkdir()
    lexicon = nested / "term_lexicon.json"
    lexicon.write_text("{}", encoding="utf-8")
    probe = tmp_path / "2009-12-15" / "clip.mp4"
    probe.parent.mkdir()
    probe.write_bytes(b"x")

    assert discover_term_lexicon(probe) == lexicon.resolve()


def test_default_profile_paths_are_byte_equal_to_legacy_layout() -> None:
    # 默认 profile 下派生结果必须与旧硬编码路径逐字相同（回归锚）
    assert PROFILE.asset_file("publication_registry") == (
        ROOT / "assets/lidousha/publication_registry.v1.json"
    )
    assert PROFILE.asset_file("final_media_review_contracts") == (
        ROOT / "assets/lidousha/final_media_review_contracts.v1.json"
    )
    assert PROFILE.asset_directory("manual_title_repair_authorities") == (
        ROOT / "assets/lidousha/manual_title_repair_authorities"
    )
