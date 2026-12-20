"""Whether a burned clip still looks the way the channel looks now: the one definition .

The look of a finished clip is two things burned into it: the intro in front and the subtitle style on the picture.  The channel
registers both (the intro manifest's `video.sha256` per `intro_id`; `subtitle_burn_style.json`'s host and guest lines, drawn in a font
file under assets/<channel>/fonts or assets/manual_lane/fonts).  A package sealed before one of them changed keeps the old look for
as long as it waits, so nothing may go online with a look that is not the registered one.

Written once, at the burning end: step 5 puts `subtitle_style` (`style_identity`) into burn/intro_result.json, the intro receipt that
the package seals beside the video (the intro's own identity, `intro_id` and `intro_media_sha256`, is in it already).  Read once, at
the checking end: `stale_parts` takes that receipt and says which of 片头 / 字幕样式 is not the registered one; the upload manifest
(lane_publish/manifest.make) and `status` both ask it, nobody else decides.

A receipt without a `subtitle_style` (a package burned before step 5 recorded it) counts as current when its intro is current: the
channel's current intro was registered, after the subtitle font changed (e44c22656), so a package carrying
the current intro was burned with the current font.  When its intro is not current, or the channel has no intro and so no such
evidence, it counts as old.  An intro whose id the registry no longer lists (retired) is old; a one-shot intro is compared with its
own registered hash like any other."""

from __future__ import annotations

import functools
import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .layout import REPO_ROOT

if TYPE_CHECKING:
    from .state import ClipState

INTRO, STYLE = "片头", "字幕样式"
_FONT_SUFFIXES = {".ttf", ".otf", ".ttc"}
_LANE_FONTS = "assets/manual_lane/fonts"      # the fallback fonts of every channel; the channel's own are assets/<channel>/fonts


class LookUnreadable(ValueError):
    """What says how a clip looks (a registry, a style file, a receipt) cannot be read, so the look cannot be judged."""


def _profile() -> Any:
    from src.autoslice.profile.channel_profile import load_channel_profile

    return load_channel_profile(REPO_ROOT)


@functools.lru_cache(maxsize=16)
def _file_sha(path: str, mtime_ns: int, size: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _sha(path: Path) -> str:
    stat = path.stat()
    return _file_sha(str(path), stat.st_mtime_ns, stat.st_size)


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _fonts_of(style: str, profile: Any) -> dict[str, str]:
    """{<asset directory>/fonts/<file>: sha256} of the font files that draw the style's family (its first field): the file in the
    channel's or the lane's font directory whose name, letters and digits only, is the family's (`Resource Han Rounded CN Heavy` is
    ResourceHanRoundedCN-Heavy.ttf).  A family with no file there is a system font of the host: only the style line identifies it."""
    family = _letters(style.split(",", 1)[0])
    found: dict[str, str] = {}
    for directory in (Path(profile.asset_root) / "fonts", REPO_ROOT / _LANE_FONTS):
        for path in sorted(directory.iterdir()) if directory.is_dir() else ():
            if path.suffix.lower() in _FONT_SUFFIXES and _letters(path.stem) == family:
                found[f"{directory.parent.name}/fonts/{path.name}"] = _sha(path)
    return found


def style_identity() -> dict[str, Any]:
    """The subtitle style the channel burns now: {host, guest, fonts}, the two style lines of subtitle_burn_style.json and the font
    files that draw them.  Step 5 records it; `stale_parts` compares with it."""
    profile = _profile()
    try:
        doc = json.loads(profile.asset_file("subtitle_burn_style").read_text(encoding="utf-8"))
        host, guest = doc["host"], doc["guest"]
        if not (isinstance(host, str) and isinstance(guest, str)):
            raise ValueError("host / guest are not style lines")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LookUnreadable(f"频道的字幕样式（subtitle_burn_style）读不了：{type(exc).__name__}: {exc}") from exc
    return {"host": host, "guest": guest, "fonts": {**_fonts_of(host, profile), **_fonts_of(guest, profile)}}


def _registered_intros() -> dict[str, str] | None:
    """{intro_id: registered media sha256} of the channel's intro manifest, one-shot entries included; None when the channel's intro
    is off (the manifest absent or `enabled: false`)."""
    from src.autoslice.branding_intro import BrandingIntroError
    from src.autoslice.profile.branding_intro import load_branding_intro_policy, policy_intros

    try:
        policy = load_branding_intro_policy(_profile().asset_file("branding_intro_manifest"))
        if policy is None:
            return None
        return {str(e["intro_id"]): str((e.get("video") or {}).get("sha256") or "").removeprefix("sha256:")
                for e in policy_intros(policy)}
    except (BrandingIntroError, OSError, ValueError) as exc:
        raise LookUnreadable(f"频道的片头登记读不了：{type(exc).__name__}: {exc}") from exc


def _intro_current(receipt: Mapping[str, Any]) -> bool:
    from src.autoslice.profile.intro_receipt import declared_no_intro

    registered = _registered_intros()
    if declared_no_intro(receipt):
        return registered is None             # a clip without intro is current only while the channel has none
    if registered is None or receipt.get("status") != "PREPENDED":
        return False
    wanted = registered.get(str(receipt.get("intro_id") or ""))     # None: the intro is retired
    return wanted is not None and str(receipt.get("intro_media_sha256") or "").removeprefix("sha256:") == wanted


def stale_parts(receipt: Mapping[str, Any]) -> list[str]:
    """Which of 片头 / 字幕样式 the clip with this intro receipt carries in an old version ([] when both are the registered ones)."""
    intro_ok = _intro_current(receipt)
    recorded = receipt.get("subtitle_style")
    style_ok = (recorded == style_identity()) if recorded is not None else (intro_ok and receipt.get("status") == "PREPENDED")
    return [part for part, ok in ((INTRO, intro_ok), (STYLE, style_ok)) if not ok]


def sealed_receipt(package: Path) -> dict[str, Any]:
    """The intro receipt a sealed package carries (the file its review_manifest.json names as `intro_receipt`)."""
    try:
        seal = json.loads((package / "review_manifest.json").read_text(encoding="utf-8"))
        items = [i for i in seal.get("items") or [] if isinstance(i, dict) and i.get("stem") == package.name]
        if len(items) != 1:
            raise ValueError(f"封存清单里名为 {package.name} 的条目有 {len(items)} 条")
        receipt = json.loads((package / str(items[0]["intro_receipt"])).read_text(encoding="utf-8"))
        if not isinstance(receipt, dict):
            raise ValueError("收据不是 JSON 对象")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise LookUnreadable(f"{package} 的片头收据读不了：{type(exc).__name__}: {exc}") from exc
    return receipt


def redo_command(task_dir: str, cid: str) -> str:
    return f"python3 scripts/manual_lane.py redo --task-dir {task_dir} --cid {cid} --from burn --on-media-host（再 run 同一片）"


def clip_of(package: Path) -> tuple[Path, str] | None:
    """(task dir, cid) of a package the lane built (<task>/clips/<cid>/fmr/out/<date>/<package>), else None."""
    p = package.absolute().parents
    return (p[5], p[3].name) if len(p) > 5 and p[2].name == "fmr" and p[4].name == "clips" else None


def refusal(package: Path, parts: list[str]) -> str:
    """The text for an upload manifest that is refused because the package's look is old."""
    task_cid = clip_of(package)
    command = redo_command(*(map(str, task_cid) if task_cid else ("<任务目录>", "<片号>")))
    return f"成片包 {package.name} 的外观是旧的：{'／'.join(parts)}不是频道现在登记的，要先重烧：{command}"


def status_lines(state: ClipState, task_dir: Path, cid: str, *, command: bool = False) -> list[str]:
    """What `status` says of a clip: the published-retitle lines (published_retitle.status_lines), and, for a sealed clip not yet
    uploaded, that its look is old (or cannot be checked)."""
    from . import published_retitle, terminal

    lines = published_retitle.status_lines(state)
    clip_dir = task_dir / "clips" / cid
    if (state.step("package").get("status") != "DONE" or state.step("upload").get("status") == "DONE"
            or terminal.ends(state, clip_dir) is not None):
        return lines
    packages = sorted(p.parent for p in clip_dir.glob("fmr/out/*/*/review_manifest.json"))
    if not packages:
        return lines
    try:
        parts = stale_parts(sealed_receipt(packages[-1]))
    except LookUnreadable as exc:
        return [*lines, f"外观没法核对：{exc}"]
    if not parts:
        return lines
    return [*lines, f"外观是旧的：{'／'.join(parts)}，要先重烧" + (f"：{redo_command(str(task_dir), cid)}" if command else "")]
