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
    assert not [name for name, text in texts.items() if name != "psplive_roster_sources.json"
                and '"schema_version": "lidousha' in text]  # PSPLive uses a shared legacy wire schema
    assert not [name for name, text in texts.items() if "ake（" in text or "ake-canonical" in text]   # a hint is not a value
    assert json.loads(texts["timely_term_seeds.json"])["terms"] == []                                # no example read as a term
    assert "待填" not in texts["timely_term_seeds.json"]
    assert json.loads(texts["timely_term_sources.json"])["bilibili_community"]["entity_watches"] == []
    method = json.loads(texts["title_editorial_method.json"])       # built from the template's own method, named after it
    assert method["sources"][0]["name"] == "title_method/SKILL.md" and "李豆沙" not in json.dumps(method, ensure_ascii=False)
    assert "单核换话写足" in method["pair_rules"]
    assert "@@PAIR_RULES@@" in method["quality_template"] and '"pronouns"' in method["quality_template"]
    assert '"title_hit_rule"' in method["judge_template"] and '"cover_hit_rule"' in method["judge_template"]
    from src.autoslice.profile.streamer_registry_crawler import load_source_config as load_registry
    from src.autoslice.psplive_roster_crawler import load_source_config as load_roster

    registry = load_registry(assets / "streamer_registry_sources.json")
    assert registry["reviewed_accounts"] == []
    assert {source["kind"] for source in registry["sources"]} == {
        "psplive_bilibili_video", "virtuareal_member_api", "virtuareal_bilibili_announcements",
    }
    psplive = next(source for source in registry["sources"] if source["kind"] == "psplive_bilibili_video")
    assert load_roster(assets / psplive["legacy_config"])["member_overrides"] == {}
    assert (mini_repo / "profiles/ake/manual_lane_channel.json").is_file()
    # the files a new channel's first clip stopped on : the template has them and the loaders take them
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
    result = init_profile("ake", repo_root=mini_repo, display_name="枝堇Sumire")
    rows = json.loads((mini_repo / "assets/ake/proper_nouns.json").read_text(encoding="utf-8"))
    assert [r["name"] for r in rows] == ["枝堇Sumire", "枝堇"] and all(r["role"] == "主播" for r in rows)
    assert str(mini_repo / "assets/ake/proper_nouns.json") in result["name_tables"]


@pytest.mark.parametrize(("display", "override", "short"), [
    ("枝堇Sumire", None, "枝堇"), ("米汀Nagisa", None, "米汀"), ("帕可 Pako", None, "帕可"),
    ("枝堇Sumire", "堇堇", "堇堇"), ("枝堇Sumire", "枝堇Sumire", "枝堇Sumire"),
    ("枝堇", None, "枝堇"), ("枝Sumire", None, "枝Sumire"),
])
def test_init_seeds_equal_spoken_forms(mini_repo: Path, display, override, short) -> None:
    result = init_profile("ake", repo_root=mini_repo, display_name=display, short_name=override)
    forms = list(dict.fromkeys([display, short]))
    identity = json.loads(Path(result["manifest"]).read_text())["identity"]
    assert identity["short_name"] == short
    assert identity["self_reference_aliases"] == forms
    assert identity["speaker_identity_aliases"] == [*forms, "ake"]
    names = mini_repo / "assets/ake/proper_nouns.json"
    rows = json.loads(names.read_text(encoding="utf-8"))
    assert [row["canonical"] for row in rows] == forms
    for form, row in zip(forms, rows, strict=True):
        assert row["name"] == form and row["role"] == "主播"
        assert row["variants"] == [form] and row["aliases"] == []
        if len(forms) == 2:
            assert "简称与全名平等" in row["condition"]
    assert str(names) in result["name_tables"]


def test_init_points_the_cover_at_the_shipped_open_font(mini_repo: Path) -> None:
    from src.autoslice.manual_lane.layout import load_layout

    init_profile("ake", repo_root=mini_repo)
    lane = mini_repo / "profiles/ake/manual_lane.json"
    expected = "assets/ake/fonts/ResourceHanRoundedCN-Heavy.ttf"
    assert json.loads(lane.read_text(encoding="utf-8"))["cover_font"] == expected
    assert load_layout({}, path=lane).cover_font.endswith(f"/current/repo/{expected}")


def test_init_falls_back_to_zcool_cover_font_when_rounded_is_absent(mini_repo: Path) -> None:
    from src.autoslice.manual_lane.layout import load_layout

    fonts = mini_repo / "assets/_template/fonts"
    (fonts / "ResourceHanRoundedCN-Heavy.ttf").unlink()
    init_profile("ake", repo_root=mini_repo)
    lane = mini_repo / "profiles/ake/manual_lane.json"
    expected = "assets/ake/fonts/ZCOOLKuaiLe-Regular.ttf"
    assert json.loads(lane.read_text(encoding="utf-8"))["cover_font"] == expected
    assert load_layout({}, path=lane).cover_font.endswith(f"/current/repo/{expected}")


@pytest.mark.skipif(build_template_assets is None, reason="private exporter SSOT derivation test")
def test_exporter_derives_burn_style_and_validates_title_method_against_lidousha_ssot(tmp_path: Path) -> None:
    from scripts import export_oss_snapshot as exporter
    from src.autoslice.title_editorial_method import extract_title_editorial_method, projection_data

    tmpl_text = (ROOT / "docs/oss/templates/subtitle_burn_style.json").read_text(encoding="utf-8")
    custom_auth = tmp_path / "authority_burn_style.json"
    custom_auth.write_text(
        json.dumps({
            "schema_version": "channel-subtitle-burn-style.v1",
            "note": "authority",
            "host": "Test Rounded Heavy,90,&H00112233,&H000000FF,&H00BA520F,&H80000000,-1,0,0,0,100,100,1,0,1,8,3,2,72,72,48,1",
            "guest": "Test Rounded Heavy,90,&H00112233,&H000000FF,&H00203050,&H80000000,0,0,0,0,100,100,1,0,1,8,3,2,72,72,48,1",
        }),
        encoding="utf-8",
    )
    derived = json.loads(exporter._derive_template_burn_style(tmpl_text, custom_auth))
    assert derived["host"] == "Test Rounded Heavy,90,&H00FFFFFF,&H000000FF,&H00A0307A,&H80000000,-1,0,0,0,100,100,1,0,1,8,3,2,72,72,48,1"
    assert derived["guest"] == "Test Rounded Heavy,90,&H00FFFFFF,&H000000FF,&H00203050,&H80000000,0,0,0,0,100,100,1,0,1,8,3,2,72,72,48,1"

    tmpl_proj = projection_data(extract_title_editorial_method(exporter._TEMPLATE_TITLE_METHOD))
    auth_proj = json.loads((ROOT / "assets/lidousha/title_editorial_method.json").read_text(encoding="utf-8"))
    exporter._validate_title_method_ssot(tmpl_proj, auth_proj)
    with pytest.raises(RuntimeError, match="drifted from lidousha"):
        exporter._validate_title_method_ssot(tmpl_proj, {**auth_proj, "pair_rules": auth_proj["pair_rules"] + "\n- 新规则"})
