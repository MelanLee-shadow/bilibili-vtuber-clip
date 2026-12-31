"""Before the first clip: is everything the steps will read there, on this side and on the media host?

`manual_lane.py preflight` asks once what the steps would otherwise find out one at a time, some of them after an hour
of work (a new channel's first clip stopped at step 5 and at step 6 on two files its template did not have).  Nothing is
changed and no model is called.  Each check is one line: what is fine, what is missing and which step needs it.
A missing thing is a problem (exit code 2); a note (the voiceprint, the optional recognisers, no intro) only says what
the pipeline will do without it."""

from __future__ import annotations

import json
import os
import shlex
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from . import channel, layout as _layout_mod
from .adapters import REMOTE_SYSTEM_PY, LocalRemote, Remote, host_system_python
from .auto_run import PAUSE_MARKER
from .colour_metrics import OUTLINE_MIN_CONTRAST, rel_luminance
from .local_runtime import credential_loaded, credential_probe, local_directory_probe
from .layout import LAYOUT_FILE, PRODUCTION_HOST_ROOT, REPO_ROOT, Layout, effective_layout_strings, layout


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    problems: int = 0

    def ok(self, text: str) -> None:
        self.lines.append(f"正常  {text}")

    def note(self, text: str) -> None:
        self.lines.append(f"提示  {text}")

    def problem(self, text: str) -> None:
        self.problems += 1
        self.lines.append(f"缺    {text}")

    def tried(self, what: str, step: str, load: Callable[[], object]) -> None:
        """One file the steps load, loaded the way they load it."""
        try:
            load()
        except Exception as exc:            # each loader has its own error class; the message is what the reader needs
            self.problem(f"{what}（{step}要用）：{str(exc)[:240]}")
        else:
            self.ok(what)


def _is_placeholder_value(val: str, *, required: bool = False) -> bool:
    low = val.strip().lower()
    if ("replace_me" in low) or ("/path/to/" in low) or low == "/path/to" or low.endswith("/path/to"):
        return True
    return required and not low


def _local_checks(report: Report) -> tuple[bool, bool]:
    """The channel's files the steps read on the controller.

    Returns `(intro_enabled, layout_ready)` where `layout_ready` is True only when `manual_lane.json`
    passes both placeholder checks and `load_layout()`.
    """
    from src.autoslice import branding_intro
    from src.autoslice.title_editorial_method import load_title_editorial_method
    from src.autoslice.upload_tag_policy import load_selected_upload_tag_policy

    from src.autoslice.title_policy import gate_section

    from . import title_verdicts
    from .subtitle_shape import word_boundaries

    report.tried("系统 ICU 库 libicu（Debian/Ubuntu/WSL 请安装发行版的 libicu 运行库）", "第 3 步分词",
                 lambda: word_boundaries("字幕"))

    layout_ready = False
    layout_file = _layout_mod._profile_dir(os.environ) / LAYOUT_FILE
    try:
        layout_doc = json.loads(layout_file.read_text(encoding="utf-8"))
        if not isinstance(layout_doc, dict):
            raise _layout_mod.LayoutError(f"{layout_file}: expected a JSON object")
    except (OSError, ValueError) as exc:
        report.problem(f"{LAYOUT_FILE}（主机、目录、录像位置）：{str(exc)[:240]}")
    else:
        effective = effective_layout_strings(layout_doc, os.environ)
        remote_host = _layout_mod._optional_str(layout_doc, "remote_host", os.environ)
        local_topology = _layout_mod.is_local_host(remote_host)
        required_keys = _layout_mod.required_layout_keys(layout_doc, local_topology=local_topology)
        for req_key in sorted(required_keys):
            if req_key not in effective:
                effective[req_key] = os.environ.get(_layout_mod.ENV_PREFIX + req_key.upper(), "")

        unfilled = [key for key, value in effective.items() if _is_placeholder_value(value, required=key in required_keys)]
        layout_err: str | None = None
        try:
            _layout_mod.load_layout(os.environ)
        except _layout_mod.LayoutError as exc:
            layout_err = str(exc)[:240]

        if unfilled:
            report.problem(f"{LAYOUT_FILE} 里这些键还是模板占位值：{'、'.join(unfilled)}")
        elif layout_err is not None:
            report.problem(f"{LAYOUT_FILE}（主机、目录、录像位置）：{layout_err}")
        else:
            layout_ready = True
            report.ok(f"{LAYOUT_FILE}（主机、目录、录像位置）")
    report.tried("manual_lane_channel.json（提示词里关于频道的话）", "各步提示词", channel.text)
    _identity_still_template(report)
    _assets_still_template(report)
    for name, step in (("proper_nouns.json", "第 3、6 步"), ("mishearing_pairs.json", "第 3 步")):
        table = channel.name_table(name)
        report.tried(f"本频道的{'名字表' if name.startswith('proper') else '误听对照表'} {table.relative_to(REPO_ROOT)}", step,
                     lambda table=table: json.loads(table.read_text(encoding="utf-8")))
    report.tried("投稿标签规则 upload_tag_policy.json", "选片和第 7 步", load_selected_upload_tag_policy)
    _host_name_in_base_tags(report, load_selected_upload_tag_policy)
    report.tried("标题方法 title_editorial_method.json", "第 6 步", load_title_editorial_method)
    report.tried("发布前代码会查的几条（title_policy.json）", "第 6 步", gate_section)
    report.tried("频道主对标题的评语 title_owner_verdicts.v1.json（可以是空列表）", "第 6 步", title_verdicts.load_verdicts)
    _models_override_check(report)
    _thinly_measured_numbers(report)
    manifest = REPO_ROOT / branding_intro.BRANDING_INTRO_MANIFEST_RELPATH
    try:
        enabled = json.loads(manifest.read_text(encoding="utf-8")).get("enabled") is not False
    except (OSError, ValueError) as exc:
        report.problem(f"片头清单 {manifest.name}（第 5 步要用）：{exc}")
        return False, layout_ready
    if enabled:
        report.tried("片头清单（启用）", "第 5 步", lambda: branding_intro.load_branding_intro_policy(manifest))
    else:
        report.note("片头清单写明不用片头（enabled: false）：第 5 步不加片头，第 8 步按没有片头检查成片")
    return enabled, layout_ready


def local_checks(report: Report) -> bool:
    """The channel's files the steps read on the controller.  Returns whether the channel uses an intro."""
    intro, _layout_ready = _local_checks(report)
    return intro


def _thinly_measured_numbers(report: Report) -> None:
    """The lane_rules numbers that are starting values: `measured_on` names fewer than two clips for them.  A note, not a
    problem: the pipeline runs on them, but a new channel or a new kind of watched video is where they are checked first."""
    from .lane_rules import thinly_measured

    thin = thinly_measured("other_voices")
    if thin:
        listed = "、".join(f"{key}（{'/'.join(clips) or '无'}）" for key, clips in thin.items())
        report.note(f"lane_rules other_voices 有 {len(thin)} 个数量过的片不足 2 条（measured_on）：{listed}；"
                    "遇到新频道或新的看视频片先核对这些")



def _models_override_check(report: Report) -> None:
    """Validate optional `config/models.json` through the single-source-of-truth loader."""
    from src.autoslice import provider_failure_class as pfc
    from . import lane_rules

    ov_path = pfc.models_override_path(lane_rules.RULES_FILE)
    if ov_path is None:
        return
    try:
        pfc.load_models_override(ov_path)
        cpa = lane_rules.rules("cpa")
        listen = (lane_rules.rules("listening").get("models") or {}).get("38m") or []
    except Exception as exc:
        report.problem(f"本地模型配置 {ov_path}（各步模型调用要用）：{str(exc)[:240]}")
    else:
        report.ok(f"本地模型配置 {ov_path.name}（文字={cpa.get('model')}、看图={cpa.get('vision_model')}、复听={'/'.join(listen)}）")

# identity keys the template fills with an explanation or a placeholder; its speaker labels (主播/嘉宾) are usable as they are
_TEMPLATE_PLACEHOLDERS = ("display_name", "prompt_name", "room_id", "output_directory", "cover_identity.")


def _identity_still_template(report: Report) -> None:
    """profile.json's identity keys whose text is still the template's (a goldfish's channel ran with the template's
    prompt_name and its nine cover_identity explanations: the validator accepts them, the cover judge reads them)."""
    from src.autoslice.channel_profile import resolve_channel_profile_manifest

    def strings(node: object, at: str = "") -> dict[str, str]:
        if isinstance(node, dict):
            return {k: v for key, value in node.items() for k, v in strings(value, f"{at}.{key}" if at else key).items()}
        return {at: node} if isinstance(node, str) and node.strip() else {}

    template = REPO_ROOT / "profiles/_template/profile.json"
    manifest = resolve_channel_profile_manifest(REPO_ROOT, environ=os.environ)
    if not template.is_file() or manifest.resolve() == template.resolve():
        return
    ours = strings(json.loads(manifest.read_text(encoding="utf-8")).get("identity"))
    theirs = strings(json.loads(template.read_text(encoding="utf-8")).get("identity"))
    left = sorted(key for key, value in ours.items() if theirs.get(key) == value and key.startswith(_TEMPLATE_PLACEHOLDERS))
    if left:
        report.problem(f"profile.json 的 identity 里这些键还是模板原文：{'、'.join('identity.' + k for k in left)}"
                       "（第 6 步封面判官和各步提示词会照它读）")
    else:
        report.ok("profile.json 的 identity 都已改成本频道的内容")


_IDENTITY_ASSETS = ("glossary", "persona", "cover_identity_prompt")   # title_style.md runs as the template (SETUP §3; goldfish 5)


def _assets_still_template(report: Report) -> None:
    """The channel's own words (layer-1 identity files) still the template's, or its host subtitle style the default
    channel's (goldfish 4: persona.md carried the example channel's real-case lines; the public template's style was
    the default channel's blue)."""
    from src.autoslice.channel_profile import load_channel_profile

    profile = load_channel_profile(REPO_ROOT)
    template = REPO_ROOT / "assets/_template"
    if not template.is_dir() or profile.asset_root.resolve() == template.resolve():
        return
    same = []
    for key in _IDENTITY_ASSETS:
        try:
            ours = profile.asset_file(key)
        except (KeyError, ValueError):
            continue
        theirs = template / ours.name
        if ours.is_file() and theirs.is_file() and ours.read_bytes() == theirs.read_bytes():
            same.append(ours.name)
    if same:
        report.problem(f"assets/{profile.profile_id}/ 里这些文件还是模板原文：{'、'.join(same)}（各步提示词照它读，要换成本频道的）")
    try:
        default = load_channel_profile(REPO_ROOT, environ={})      # the tree's default channel (no AUTOSLICE_PROFILE)
        mine = json.loads(profile.asset_file("subtitle_burn_style").read_text(encoding="utf-8"))
        theirs = json.loads(default.asset_file("subtitle_burn_style").read_text(encoding="utf-8"))
    except Exception:                       # no default channel in this tree, or the style is reported elsewhere
        return
    if default.profile_id != profile.profile_id and mine.get("host") == theirs.get("host"):
        report.problem("subtitle_burn_style.json 的 host 和示例频道的主播样式一样：换成本频道自己的颜色（第 5 步烧进成片）")
    contrast = outline_contrast(str(mine.get("host") or ""))
    if contrast is not None and contrast < OUTLINE_MIN_CONTRAST:
        report.problem(f"subtitle_burn_style.json 的 host 描边和字色对比只有 {contrast:.1f}（至少 {OUTLINE_MIN_CONTRAST}）："
                       "代表色当描边看不清时改用形象的主色（如眼睛颜色）")


def _luminance(ass_colour: str) -> float:
    bgr = int(ass_colour.strip().removeprefix("&H")[-6:], 16)
    return rel_luminance((bgr & 0xFF, (bgr >> 8) & 0xFF, (bgr >> 16) & 0xFF))


def outline_contrast(style: str) -> float | None:
    """Contrast of an ASS style's fill (field 3) against its outline (field 5); None when the fields are not colours."""
    fields = style.split(",")
    try:
        a, b = sorted((_luminance(fields[2]), _luminance(fields[4])))
    except (IndexError, ValueError):
        return None
    return (b + 0.05) / (a + 0.05)


def _channel_tree_digest() -> tuple[list[str], str] | None:
    """The channel's profile and asset directories as `sha256sum` lists them, hashed (the host runs the same pipe):
    goldfish 4 had to remember to rsync after every profile edit, and a missed sync runs the old files silently."""
    import hashlib

    from src.autoslice.channel_profile import load_channel_profile

    try:
        profile = load_channel_profile(REPO_ROOT)
    except Exception:                       # reported by the profile checks
        return None
    roots = [profile.manifest_path.parent, profile.asset_root]
    dirs = [r.resolve().relative_to(REPO_ROOT.resolve()).as_posix() for r in roots]
    files = sorted((p for r in roots for p in r.rglob("*") if p.is_file()),
                   key=lambda p: p.resolve().relative_to(REPO_ROOT.resolve()).as_posix().encode())
    lines = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.resolve().relative_to(REPO_ROOT.resolve()).as_posix()}\n"
                    for p in files)
    return dirs, hashlib.sha256(lines.encode()).hexdigest()


def _host_name_in_base_tags(report: Report, load: Callable[[], object]) -> None:
    """`init --display-name` puts the host's name first in base_tags of a channel it creates; a channel made before
    that, or edited by hand, may lack it, and then no clip carries the host's name as a tag."""
    from src.autoslice.channel_profile import load_channel_profile

    try:
        base = tuple(getattr(load(), "base_tags"))
        name = load_channel_profile(REPO_ROOT).display_name
    except Exception:                       # the lines above already reported an unreadable policy or profile
        return
    if name not in base:
        report.note(f"投稿标签的基础位（upload_tag_policy.json 的 base_tags）里没有主播名「{name}」："
                    "第 7 步出的标签不会带主播名；要带就把它写进 base_tags 第一位")


def _resolves_in_production(key: str, path: str) -> str:
    """Shell test: `path` exists and, with its links followed, still lies under the production root (a venv's python is a
    link to the system interpreter by design, so for it the venv directory is the one resolved)."""
    target = str(PurePath(path).parent.parent) if key == "python" else path
    code = ("import sys; from pathlib import Path; p, target, root = map(Path, sys.argv[1:]); "
            "sys.exit(not (p.exists() and root in target.resolve().parents))")
    return shlex.join([REMOTE_SYSTEM_PY, "-I", "-c", code, path, target, PRODUCTION_HOST_ROOT])


def _resolves_locally(key: str, path: str, *, python: str = REMOTE_SYSTEM_PY) -> str:
    """Shell test for standalone/local mode: `path` exists and is not a broken symlink."""
    del key
    code = "import os, sys; from pathlib import Path; p = Path(sys.argv[1]); sys.exit(not (os.path.lexists(p) and p.exists()))"
    return shlex.join([python, "-I", "-c", code, path])


def _host_credential(lay: Layout, name: str, *, local: bool, python: str = REMOTE_SYSTEM_PY) -> str:
    path = lay.env_file(name)
    probe = credential_probe(path, python=python, local=local)
    if not local:
        return "sudo -n " + probe
    return f"{probe} || {{ [ \"$?\" = 1 ] && {credential_loaded(name)}; }}"


def _is_under_root(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _uses_production_speaker_guard(lay: Layout, *, local: bool) -> bool:
    if not local or not lay.is_local_topology:
        return True
    prod_root = Path(PRODUCTION_HOST_ROOT).resolve()
    return _is_under_root(Path(lay.autoslice_base).resolve(), prod_root)


def _check_speaker_v8_roots(report: Report, lay: Layout, *, prod_guarded: bool) -> None:
    if prod_guarded:
        for key in lay.speaker_v8_off_production():
            report.problem(f"speaker_v8.{key}（{lay.speaker_v8[key]}）不在登记的生产根 {PRODUCTION_HOST_ROOT} 下：生产依赖不放在工作/实验目录里"
                           "（会被清理），请将声纹环境放到登记的生产目录，再更新配置")
        return
    if not any(lay.speaker_v8.values()):
        return
    work_roots: list[tuple[str, Path]] = [(lay.work_root, Path(lay.work_root).resolve())]
    if lay.production_work_root:
        prod_work = Path(lay.production_work_root).resolve()
        if all(prod_work != existing for _, existing in work_roots):
            work_roots.append((lay.production_work_root, prod_work))
    bound_task = _layout_mod.bound_task_dir()
    if bound_task:
        task_resolved = Path(bound_task).resolve()
        if all(task_resolved != existing for _, existing in work_roots):
            work_roots.append((str(bound_task), task_resolved))
    tmp_roots = [Path("/tmp").resolve(), Path("/var/tmp").resolve()]
    env_tmpdir = (os.environ.get("TMPDIR") or "").strip()
    if env_tmpdir:
        tmp_roots.append(Path(env_tmpdir).resolve())
    for key, raw_val in lay.speaker_v8.items():
        if not raw_val:
            continue
        target = (Path(raw_val).parent.parent if key == "python" else Path(raw_val)).resolve()
        hit_work = next((label for label, root in work_roots if _is_under_root(target, root)), None)
        if hit_work is not None:
            report.problem(
                f"speaker_v8.{key}（{raw_val}）位于工作根 {hit_work} 内：声纹工作区不能放在工作/临时目录里（会被清理），请放到独立持久化目录"
            )
        elif any(_is_under_root(target, t) for t in tmp_roots):
            report.problem(
                f"speaker_v8.{key}（{raw_val}）位于临时目录内：声纹工作区不能放在临时目录里（会被清理），请放到独立持久化目录"
            )


def host_checks(report: Report, remote: Remote, *, intro: bool, repo_root: Path | None = None) -> None:
    """What the steps need on the media host, asked in one script."""
    lay = layout()
    q = shlex.quote
    local = isinstance(remote, LocalRemote) and not remote.uses_sudo()
    sys_py = host_system_python(local=local)
    archive_room_dir: str | None = None
    archive_err: str | None = None
    try:
        archive_room_dir = lay.archive_room_dir
    except _layout_mod.LayoutError as exc:
        archive_err = str(exc)
    archive = str(PurePath(archive_room_dir).parent) if archive_room_dir else ""
    work_is_placeholder = _is_placeholder_value(lay.work_root, required=True)
    archive_is_placeholder = archive_room_dir is None or _is_placeholder_value(lay.archive_root)
    def directory(path: str, *, writable: bool = True) -> str:
        return (local_directory_probe(path, python=sys_py, writable=writable) if local
                else f"sudo -n test -d {q(path)}")

    voice = [v for v in lay.speaker_v8.values() if v]
    prod_speaker_guard = _uses_production_speaker_guard(lay, local=local)
    _check_speaker_v8_roots(report, lay, prod_guarded=prod_speaker_guard)
    rows = [
        ("sudo", "sudo -n true", "免密 sudo（需要密钥的命令在 root 子 shell 里跑）", True),
        ("python3", "test -x /usr/bin/python3", "/usr/bin/python3（脚本与 root 命令的超时看门狗、root 命令的截止时刻靠它）", True),
        ("sudo_python3", "sudo -n /usr/bin/python3 -I -c pass", "免密 sudo 能起 /usr/bin/python3（root 命令的看门狗）", True),
        ("ffmpeg", "command -v ffmpeg && command -v ffprobe", "ffmpeg、ffprobe（第 2、5 步）", True),
        ("repo", f"test -f {q(lay.remote_repo)}/scripts/manual_lane.py", f"仓库副本 {lay.remote_repo}", True),
        ("python", f"cd {q(lay.remote_repo)} && {q(lay.remote_py)} -c 'import src.autoslice'",
         f"主机端解释器 {lay.remote_py} 能导入仓库代码", True),
        ("cpa", _host_credential(lay, "cpa", local=local, python=sys_py), f"模型网关凭据 {lay.env_file('cpa')}", True),
        ("mai", _host_credential(lay, "mai", local=local, python=sys_py), "整片识别 mai.env（没有就不用这一家）", False),
        ("moss", _host_credential(lay, "moss", local=local, python=sys_py), "整片识别 moss.env（没有就不用这一家）", False),
        ("font", f"test -r {q(lay.cover_font)}", f"封面字体 {lay.cover_font}（第 6 步）", True),
        ("work", "false" if work_is_placeholder else (
            f"test -w {q(lay.work_root)} && {directory(lay.work_root, writable=True)}"
            if local
            else f"mkdir -p {q(lay.work_root)} && test -w {q(lay.work_root)}"
        ), f"工作根 {lay.work_root} 可写", True),
        ("archive", "false" if archive_is_placeholder else directory(archive, writable=False),
         f"录像根 {archive}" if archive else f"录像根（{archive_err or '未配置 archive_root'}）", True),
        ("room", "false" if archive_is_placeholder else directory(archive_room_dir or "", writable=False),
         f"这个直播间的录像目录 {archive_room_dir}（没有＝还没录过）" if archive_room_dir else "这个直播间的录像目录（未配置 archive_root）", False),
        ("ocr", 'ocr="${AUTOSLICE_OCR_PYTHON:-}"; '
         f'[ -n "$ocr" ] || ocr={q(str(Path(lay.autoslice_base) / "venv-ocr/bin/python"))}; '
         "\"$ocr\" -c 'from rapidocr import RapidOCR'", "RapidOCR（第 6 步 OCR，安装到 venv-ocr 或设置 AUTOSLICE_OCR_PYTHON）", False),
    ]
    if local:
        rows = [row for row in rows if row[0] not in {"sudo", "sudo_python3", "python3"}]
    in_place_local = local and Path(lay.remote_repo).resolve() == REPO_ROOT.resolve()
    tree = None if in_place_local else _channel_tree_digest()
    if in_place_local:
        rows.append(("sync", "true", "单机就地模式：直接使用本地仓库，无需同步", True))
    elif tree is not None:
        dirs, digest = tree
        hash_cmd = (
            "if command -v sha256sum >/dev/null 2>&1; then xargs -0 sha256sum | sha256sum | cut -d' ' -f1; "
            "elif command -v shasum >/dev/null 2>&1; then xargs -0 shasum -a 256 | shasum -a 256 | cut -d' ' -f1; "
            f"else {shlex.quote(sys_py)} -I -c 'import hashlib,sys; from pathlib import Path; "
            "paths=[Path(p) for p in sys.stdin.buffer.read().decode(\"utf-8\",\"surrogateescape\").split(\"\\0\") if p]; "
            "lines=\"\".join(f\"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.as_posix()}\\n\" for p in paths); "
            "print(hashlib.sha256(lines.encode()).hexdigest())'; fi"
        )
        listing = (f"cd {q(lay.remote_repo)} && find {' '.join(q(d) for d in dirs)} -type f -print0 | LC_ALL=C sort -z"
                   f" | ( {hash_cmd} )")
        if local:
            code = ("import hashlib, sys; from pathlib import Path; "
                    "paths = sorted({p.resolve().relative_to(Path.cwd()) for d in sys.argv[1:] for p in Path(d).rglob('*') "
                    "if p.is_file()}, key=lambda p: p.as_posix().encode()); "
                    "lines = ''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.as_posix()}\\n' for p in paths); "
                    "print(hashlib.sha256(lines.encode()).hexdigest())")
            listing = f"cd {q(lay.remote_repo)} && " + shlex.join([sys_py, "-I", "-c", code, *dirs])
        rows.append(("sync", f"test \"$({listing})\" = {digest}",
                     f"主机仓库副本里本频道的 {'、'.join(dirs)} 和这边一致（改了 profile 或资产要同步过去）", True))
    if intro:
        rows.append(("intro", f"test -n \"$(ls {q(lay.intro_dir)} 2>/dev/null)\"", f"片头素材目录 {lay.intro_dir}（第 5 步）", True))
    if voice:
        if not prod_speaker_guard or not lay.is_managed_production():
            rows.append(("voice", " && ".join(_resolves_locally(k, v, python=sys_py) for k, v in lay.speaker_v8.items() if v),
                         "声纹工作区（speaker_v8 的各本地路径存在且非断链）", True))
        else:
            rows.append(("voice", " && ".join(_resolves_in_production(k, v) for k, v in lay.speaker_v8.items() if v),
                         f"声纹工作区（speaker_v8 的各路径存在，且解掉软链后仍在 {PRODUCTION_HOST_ROOT} 下）", True))
    pause_path = f"{lay.autoslice_base}/{PAUSE_MARKER}"
    probes = [*((key, cmd) for key, cmd, _t, _r in rows), ("pause_switch", f"test -e {q(pause_path)}")]
    body = "".join(f"if detail=$( ({cmd}) 2>&1 >/dev/null); then echo PF {key} OK; "
                   f"elif [ -n \"$detail\" ]; then echo PF {key} ERROR; printf '[{key}] %s\\n' \"$detail\" >&2; "
                   f"else echo PF {key} MISSING; fi\n" for key, cmd in probes)
    if isinstance(remote, LocalRemote):
        with tempfile.TemporaryDirectory(prefix="autoslice-preflight-") as tmp_scripts:
            result = LocalRemote(scripts_dir=tmp_scripts).run_script(name="preflight", body=body, timeout=180)
    else:
        result = remote.run_script(name="preflight", body=body, timeout=180)
    seen = dict(line.split()[1:3] for line in result.stdout.splitlines() if line.startswith("PF ") and len(line.split()) == 3)
    if not seen:
        report.problem(f"连不上媒体主机或脚本没跑起来（rc={result.rc}）：{(result.stdout + result.stderr)[-200:]}")
        return
    for key, _cmd, text, required in rows:
        if seen.get(key) == "OK":
            report.ok(text)
        elif seen.get(key) == "ERROR":
            if required:
                report.problems += 1
                report.lines.append(f"失败  {text}（见探针 stderr）")
            else:
                report.note(f"没有：{text}")
        elif required:
            report.problem(text)
        else:
            report.note(f"没有：{text}")
    if result.stderr.strip():
        report.note(f"媒体主机探针 stderr:\n{result.stderr.rstrip()}")
    local_paused = ((repo_root or REPO_ROOT) / PAUSE_MARKER).exists()
    host_paused = seen.get("pause_switch") == "OK"
    if local_paused or host_paused:
        where = "、".join([*(f"仓库根 {PAUSE_MARKER}" for _ in (1,) if local_paused), *(pause_path for _ in (1,) if host_paused)])
        report.ok(f"无人值守自动投稿已由 {PAUSE_MARKER} 暂停（{where}）")
    else:
        report.note(f"未设置 {PAUSE_MARKER}（仓库根与 {pause_path} 均不存在）：新频道启用 --upload 前请先 touch {pause_path}")
    if not voice:
        report.note("没有配置声纹工作区：默认不使用声纹证据，单人、看视频与联动切片照常按画面字幕、到达时间差与上下文继续执行")


def preflight(remote: Remote | None, *, repo_root: Path | None = None) -> Report:
    report = Report()
    intro, layout_ready = _local_checks(report)
    if remote is not None:
        if layout_ready:
            host_checks(report, remote, intro=intro, repo_root=repo_root)
        else:
            report.note("manual_lane.json 尚未就绪，已跳过媒体主机探针")
    return report
