"""init_channel_profile：确定性脚手架一次做完（骨架复制+全量 REPLACE_ME 替换）。"""

import json
import shutil
from pathlib import Path

import pytest

from scripts.init_channel_profile import init_profile

try:  # 私库：骨架由导出器现场构建；OSS：导出器已剥离，用仓内现成骨架
    from scripts.export_oss_snapshot import build_template_assets
except ModuleNotFoundError:
    build_template_assets = None

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def mini_repo(tmp_path: Path) -> Path:
    if build_template_assets is not None:
        build_template_assets(tmp_path)  # 写出 assets/_template
    else:
        shutil.copytree(
            ROOT / "assets/_template", tmp_path / "assets/_template"
        )
    shutil.copytree(ROOT / "profiles/_template", tmp_path / "profiles/_template")
    if not (tmp_path / "assets/_template/title_method").exists():      # the public template's own files (docs/oss)
        shutil.copytree(ROOT / "docs/oss/assets/_template/title_method", tmp_path / "assets/_template/title_method")
        shutil.copy2(ROOT / "docs/oss/assets/_template/title_owner_verdicts.v1.json", tmp_path / "assets/_template/")
    return tmp_path


def test_init_materializes_profile_with_zero_replace_me(mini_repo: Path) -> None:
    result = init_profile(
        "ake",
        display_name="阿珂",
        prompt_name="Ake",
        room="424242",
        repo_root=mini_repo,
    )

    manifest = json.loads(
        (mini_repo / "profiles/ake/profile.json").read_text(encoding="utf-8")
    )
    assert manifest["profile_id"] == "ake"
    assert manifest["identity"]["display_name"] == "阿珂"
    assert manifest["identity"]["prompt_name"] == "Ake"
    assert manifest["identity"]["room_id"] == "424242"
    assert manifest["assets"]["root"] == "assets/ake"
    assert result["replace_me_files_rewritten"] >= 10

    leftovers = [
        path.name
        for path in (mini_repo / "assets/ake").rglob("*")
        if path.is_file()
        and path.suffix in {".json", ".md", ".txt"}
        and "REPLACE_ME" in path.read_text(encoding="utf-8")
    ]
    assert leftovers == []
    ledger = json.loads(
        (mini_repo / "assets/ake/speech_memory_ledger.v1.json").read_text()
    )
    assert ledger["schema_version"] == "ake-speech-memory-ledger.v1"
    assets = mini_repo / "assets/ake"
    texts = {p.name: p.read_text(encoding="utf-8") for p in assets.glob("*.json")}
    assert not [name for name, text in texts.items() if '"schema_version": "lidousha' in text]      # no other channel's names
    assert not [name for name, text in texts.items() if "ake（" in text or "ake-canonical" in text]   # a hint is not a value
    assert json.loads(texts["timely_term_seeds.json"])["terms"] == []                                # no example read as a term
    assert "待填" not in texts["timely_term_seeds.json"]
    assert json.loads(texts["timely_term_sources.json"])["bilibili_community"]["entity_watches"] == []
    method = json.loads(texts["title_editorial_method.json"])       # built from the template's own method, named after it
    assert method["sources"][0]["name"] == "title_method/SKILL.md" and "李豆沙" not in json.dumps(method, ensure_ascii=False)
    assert (mini_repo / "profiles/ake/manual_lane_channel.json").is_file()
    # the files a new channel's first clip stopped on (2010-05-12): the template has them and the loaders take them
    from src.autoslice.upload_tag_policy import load_upload_tag_policy

    assert load_upload_tag_policy(assets / "upload_tag_policy.json").max_dynamic_tag_chars > 0
    base = json.loads(texts["upload_tag_policy.json"])["base_tags"]      # goldfish report 7 (#61): her name is a tag
    assert base[0] == "阿珂" and len(base) == 4 and "李豆沙" not in base
    verdicts = json.loads(texts["title_owner_verdicts.v1.json"])
    assert verdicts["schema_version"] == "title-owner-verdicts.v1" and verdicts["clips"] == []
    assert json.loads((assets / "intro/branding_intro.v1.json").read_text())["enabled"] is False     # no intro: step 5 goes on without
    assert "替换为主播名" not in json.dumps(manifest, ensure_ascii=False) and manifest["titles"]["talk_prefix"] == "【阿珂】"
    assert manifest["identity"]["self_reference_aliases"] == ["阿珂"] and manifest["identity"]["short_name"] == "阿珂"
    assert manifest["identity"]["speaker_identity_aliases"] == ["阿珂", "ake"]
    from src.autoslice.channel_profile import load_channel_profile      # what init wrote is a profile the loader accepts

    assert load_channel_profile(mini_repo, profile_id="ake", environ={}).profile_id == "ake"
    if isinstance(result["validator"], dict):          # the validator ran: its answer is an object, and it names what
        unfilled = result["validator"]["lane_config_unfilled"]      # the pipeline's own file still needs
        assert "manual_lane.json: remote_host" in unfilled and "manual_lane.json: archive_root" in unfilled


def test_init_refuses_to_overwrite_existing_channel(mini_repo: Path) -> None:
    init_profile("ake", repo_root=mini_repo)
    with pytest.raises(SystemExit, match="不覆盖既有频道"):
        init_profile("ake", repo_root=mini_repo)


def test_init_rejects_builtin_and_bad_ids(mini_repo: Path) -> None:
    with pytest.raises(SystemExit, match="内置"):
        init_profile("lidousha", repo_root=mini_repo)
    with pytest.raises(SystemExit, match="不合法"):
        init_profile("Bad ID!", repo_root=mini_repo)


def test_init_seeds_the_channel_name_table_with_its_host(mini_repo: Path) -> None:
    # goldfish 4: step 3 stopped half an hour in on assets/<id>/proper_nouns.json, which nothing had created
    result = init_profile("ake", repo_root=mini_repo, display_name="枝堇Sumire")
    rows = json.loads((mini_repo / "assets/ake/proper_nouns.json").read_text(encoding="utf-8"))
    assert [r["name"] for r in rows] == ["枝堇Sumire"] and rows[0]["role"] == "主播"
    assert str(mini_repo / "assets/ake/proper_nouns.json") in result["name_tables"]


def test_init_points_the_cover_at_the_shipped_open_font(mini_repo: Path) -> None:
    # goldfish 5: the default cover font is not shipped; the open font beside the channel's assets is
    from src.autoslice.manual_lane.layout import load_layout
    fonts = mini_repo / "assets/_template/fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    (fonts / "ZCOOLKuaiLe-Regular.ttf").write_bytes(b"font")
    init_profile("ake", repo_root=mini_repo)
    lane = mini_repo / "profiles/ake/manual_lane.json"
    assert json.loads(lane.read_text(encoding="utf-8"))["cover_font"] == "assets/ake/fonts/ZCOOLKuaiLe-Regular.ttf"
    assert load_layout({}, path=lane).cover_font.endswith("/current/repo/assets/ake/fonts/ZCOOLKuaiLe-Regular.ttf")
