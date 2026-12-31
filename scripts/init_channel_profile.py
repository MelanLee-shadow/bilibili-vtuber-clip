#!/usr/bin/env python3
"""一条命令初始化新频道 profile：复制骨架 + 全部确定性替换一次做完。

此前新频道要手动 cp 模板、逐个改 16+ 个文件里的 `REPLACE_ME-…` schema、再改
profile.json 的占位——全是确定性机械动作。本脚本只做机械部分：

  python3 scripts/init_channel_profile.py <profile-id> \\
      [--display-name 主播名] [--short-name 中文简称] [--prompt-name "English Name"] [--room 房间号]

做的事：`assets/_template` → `assets/<id>`；`profiles/_template/profile.json`
→ `profiles/<id>/profile.json`（REPLACE_ME/replace_me/assets 路径全替换 +
可选身份字段）；资产文本里的 `REPLACE_ME` 全替换为 `<id>`；最后跑一次
`validate_channel_profile --config-only` 给出下一步指引。

Agent 建档前先用 scripts/research_channel.py 查公开资料，见 profiles/SETUP.md 第 3 节。
已确认主播和房间时也可加 --research 同时查资料。默认只建模板，可离线执行。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SCOPED = re.compile(r'("(?:schema_version|profile_id)":\s*")(?:REPLACE_ME|lidousha)(?:（[^"]*）)?')   # names scoped to the channel
_TODO = re.compile(r"REPLACE_ME[-（]?")                # every other placeholder is a field the owner still has to fill
_BILINGUAL_NAME = re.compile(
    r"([\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]{2,})[ _-]*[A-Za-z]+(?:[ .'-][A-Za-z]+)*"
)
_OPEN_COVER_FONTS = ("ResourceHanRoundedCN-Heavy.ttf", "ZCOOLKuaiLe-Regular.ttf")
_FIXED_SCHEMA_FILES = {"psplive_roster_sources.json"}
_EXAMPLE_ROWS = {"timely_term_seeds.json": "terms", "timely_term_sources.json": "entity_watches"}    # rows read as real terms


def _fill_template(path: Path, profile_id: str) -> bool:
    """One copied template file: channel-scoped names become the id, example rows go, the rest is marked as unfilled."""
    text = path.read_text(encoding="utf-8")
    new = text if path.name in _FIXED_SCHEMA_FILES else _SCOPED.sub(lambda m: m.group(1) + profile_id, text)
    key = _EXAMPLE_ROWS.get(path.name)
    if key:
        doc = json.loads(new)
        node = doc["bilibili_community"] if key == "entity_watches" else doc
        node[key] = []
        if key == "terms":                             # an empty, already expired list: a valid file with nothing in it
            doc["generated_at"], doc["expires_at"] = "1970-01-01T00:00:00Z", "1970-01-02T00:00:00Z"
        new = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    new = _TODO.sub(lambda m: "（待填）" if m.group(0).endswith("-") or m.group(0) == "REPLACE_ME" else "（待填：", new)
    if new != text:
        path.write_text(new, encoding="utf-8")
    return new != text


def init_profile(
    profile_id: str,
    *,
    display_name: str | None = None,
    short_name: str | None = None,
    prompt_name: str | None = None,
    room: str | None = None,
    work_root: str | None = None,
    archive_root: str | None = None,
    repo_root: Path = ROOT,
) -> dict:
    if not _ID_RE.match(profile_id):
        raise SystemExit(f"profile id 不合法（小写字母/数字/-_）：{profile_id!r}")
    if profile_id in {"_template", "lidousha"}:
        raise SystemExit(f"不能覆盖内置 profile：{profile_id}")
    assets_src = repo_root / "assets/_template"
    assets_dst = repo_root / "assets" / profile_id
    manifest_src = repo_root / "profiles/_template/profile.json"
    manifest_dst = repo_root / "profiles" / profile_id / "profile.json"
    if assets_dst.exists() or manifest_dst.exists():
        raise SystemExit(
            f"目标已存在（{assets_dst} 或 {manifest_dst}）——不覆盖既有频道"
        )

    shutil.copytree(assets_src, assets_dst)
    replaced_files = 0
    for path in assets_dst.rglob("*"):
        if path.is_file() and path.suffix in {".json", ".md", ".txt"}:
            replaced_files += _fill_template(path, profile_id)

    tags = assets_dst / "upload_tag_policy.json"     # the host's name is the first base tag (the example channel's too)
    if display_name and tags.is_file():
        policy = json.loads(tags.read_text(encoding="utf-8"))
        policy["base_tags"] = [display_name, *(t for t in policy.get("base_tags", []) if t != display_name)][:4]
        tags.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    method_dir = assets_dst / "title_method"          # the title method's editable text; the pipeline reads its projection
    if method_dir.is_dir():
        from src.autoslice.title_editorial_method import extract_title_editorial_method, projection_data
        (assets_dst / "title_editorial_method.json").write_text(json.dumps(
            projection_data(extract_title_editorial_method(method_dir)), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    doc = json.loads(manifest_src.read_text(encoding="utf-8"))

    def walk(node):
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value) for value in node]
        if isinstance(node, str):
            if display_name:                           # the host's name wherever the template wrote its placeholder
                node = node.replace("替换为主播名", display_name)
            return (
                node.replace("assets/replace_me", f"assets/{profile_id}")
                .replace("replace_me", profile_id)
                .replace("REPLACE_ME", profile_id)
            )
        return node

    doc = walk(doc)
    doc["profile_id"] = profile_id
    identity = doc.get("identity")
    if isinstance(identity, dict):
        if display_name:
            identity["display_name"] = display_name
            if identity.get("host_speaker_label") == "主播":
                identity["host_speaker_label"] = display_name
        if display_name or short_name:
            host = identity["display_name"]
            bilingual = _BILINGUAL_NAME.fullmatch(host)
            template_short = identity.get("short_name")
            inferred_short = bilingual[1] if bilingual else host
            if template_short and template_short != "主播":
                inferred_short = template_short
            identity["short_name"] = short_name or inferred_short
            for key in ("self_reference_aliases", "speaker_identity_aliases"):
                existing = [alias for alias in identity.get(key, []) if alias != "主播"]
                identity[key] = list(dict.fromkeys([host, identity["short_name"], *existing]))
        if prompt_name:
            identity["prompt_name"] = prompt_name
        if room:
            identity["room_id"] = str(room)
    manifest_dst.parent.mkdir(parents=True, exist_ok=True)
    manifest_dst.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for name in ("manual_lane.json", "manual_lane_channel.json"):      # the clip pipeline's two files beside the manifest
        shutil.copyfile(repo_root / "profiles/_template" / name, manifest_dst.parent / name)
    cover_font = next((name for name in _OPEN_COVER_FONTS if (assets_dst / "fonts" / name).is_file()), None)
    lane = manifest_dst.parent / "manual_lane.json"
    if cover_font or work_root or archive_root:
        lane_doc = json.loads(lane.read_text(encoding="utf-8"))
        if cover_font:
            lane_doc["cover_font"] = f"assets/{profile_id}/fonts/{cover_font}"
        if work_root:
            lane_doc["work_root"] = str(Path(work_root).expanduser())
        if archive_root:
            lane_doc["archive_root"] = str(Path(archive_root).expanduser())
        lane.write_text(json.dumps(lane_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    from src.autoslice.profile_manifest_history import archive_manifest
    archive_manifest(repo_root, manifest_dst)
    name_tables = _seed_name_tables(repo_root, profile_id, doc)

    validator_script = repo_root / "scripts/validate_channel_profile.py"
    if validator_script.is_file():
        validate = subprocess.run(
            [
                sys.executable,
                str(validator_script),
                "--profile",
                profile_id,
                "--config-only",
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=repo_root,
        )
        validator_output = (validate.stdout or validate.stderr).strip()
        try:
            validator_output = json.loads(validator_output)
        except ValueError:
            pass
    else:
        validator_output = "(validator script not found — run it manually)"
    return {
        "profile_id": profile_id,
        "assets_dir": str(assets_dst),
        "manifest": str(manifest_dst),
        "replace_me_files_rewritten": replaced_files,
        "name_tables": name_tables,
        "validator": validator_output,
        "next_steps": [
            "按 profiles/SETUP.md 第 3 节逐项填：profiles/<id>/ 下的 profile.json、manual_lane.json、manual_lane_channel.json，和 assets/<id>/",
            "profile.json 里还要手改的键：identity.prompt_name（没给 --prompt-name 时）、cover_identity 九键、titles 里的歌切前缀",
            "首次录制前按 profiles/SETUP.md 第 3 节核对 pre_recording_review，未查时运行 scripts/research_channel.py --room <直播间号>。Agent 补查缺项，未知留空，不耽误录制",
            "profile.json 的 identity（display_name/room_id/cover_identity 九键）按真实频道改——封面外貌事实务必先抽真实直播帧取证；每次改完运行 scripts/archive_channel_profile.py",
            "外貌事实三处必须同步：profile.json cover_identity + persona.md + cover_identity_prompt.txt",
            "标题方法在 assets/<id>/title_method/（通用写法）；改了就运行 scripts/build_title_editorial_method.py 重新生成 title_editorial_method.json",
            "assets/<id>/ 里写着「（待填」的字段是还没填的说明，不是值",
        ],
    }


def _seed_name_tables(repo_root: Path, profile_id: str, doc: dict) -> list[str]:
    """Seed separate spoken forms of the host's name and generate the step 3 mishearing table."""
    identity = doc.get("identity") or {}
    host = str(identity.get("display_name") or "").strip()
    names = repo_root / "assets" / profile_id / "proper_nouns.json"
    written = []
    if host and not names.exists():
        short = str(identity.get("short_name") or host).strip()
        forms = [(host, "说的是主播的名字；aliases 是同一个人的称呼，不是拼写等价关系")]
        if short and short != host:
            forms = [
                (host, "简称与全名平等：仅当实际说出带英文/完整音节全名时写全名，绝不把简称扩写成全名"),
                (short, "简称与全名平等：口播或念弹幕只说简称音节时按简称写，绝不扩写成全名"),
            ]
        aliases = [a for a in identity.get("self_reference_aliases", []) if a not in {host, short}]
        rows = [{"name": form, "aliases": aliases if form == host else [], "role": "主播",
                 "canonical": form, "variants": [form], "condition": condition,
                 "source": "init_channel_profile（profile.json identity）"}
                for form, condition in forms]
        names.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(str(names))
    pairs = names.with_name("mishearing_pairs.json")
    if names.exists() and not pairs.exists() and (repo_root / "src/autoslice").is_dir():   # generated by the repo's own code
        subprocess.run([sys.executable, "-m", "src.autoslice.manual_lane.mishearing", "--output", str(pairs)],
                       cwd=repo_root, env={**os.environ, "AUTOSLICE_PROFILE": profile_id}, check=True)
        written.append(str(pairs))
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("profile_id")
    parser.add_argument("--display-name")
    parser.add_argument("--short-name")
    parser.add_argument("--prompt-name")
    parser.add_argument("--room")
    parser.add_argument("--work-root", help="单机工作根目录（写入 manual_lane.json work_root）")
    parser.add_argument("--archive-root", help="单机录像根目录（写入 manual_lane.json archive_root）")
    parser.add_argument("--research", action="store_true", help="按已确认的 --room 查公开资料，仅返回核对清单")
    args = parser.parse_args()
    if args.research and not args.room:
        parser.error("--research 需要 --room")
    result = init_profile(
        args.profile_id,
        display_name=args.display_name,
        short_name=args.short_name,
        prompt_name=args.prompt_name,
        room=args.room,
        work_root=args.work_root,
        archive_root=args.archive_root,
    )
    if args.research:
        from scripts.research_channel import CrawlError, lookup

        try:
            result["research"] = lookup(room=args.room)
        except (CrawlError, OSError, ValueError) as exc:
            result["research"] = {"warnings": [
                f"公开资料读取失败（{type(exc).__name__}），Agent 按 profiles/SETUP.md 第 3 节从官方空间补查。"
            ]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
