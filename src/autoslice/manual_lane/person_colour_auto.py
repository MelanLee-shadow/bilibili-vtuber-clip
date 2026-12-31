"""Automatic on-the-spot subtitle outline colour discovery for named guests without a registered colour.

Resolution order follows the owner's priority:
0. Committed registry (`assets/manual_lane/person_colours.v1.json`) and writable runtime auto-cache
   (`<work_root>/assets/person_colours_auto.v1.json`), merged by `person_colours.people()`.
1. Sibling channel profile (`profiles/*/profile.json` -> `subtitle_burn_style.json` host outline).
2. Official fan/representative colour (hex from wiki lookup), verified for white-text WCAG contrast
   (`>= OUTLINE_MIN_CONTRAST`; pastel chromatic hues darkened along the same hue) and separation from
   the host and co-speakers (`CIE76 ΔE >= 25`).
3. Signature appearance colour (eye colour -> official/hair colour -> vivid upper-body accent) sampled
   from official standing art/avatars (`<people_dir>/<mid>/`, psplive config, or vrp.live API).
4. Wiki-verified colour word palette fallback when no portrait image is reachable.

Offline/unconfigured callers or ungrounded names fall back to the channel's generic guest style cleanly.
"""

from __future__ import annotations

import colorsys
from functools import wraps
import hashlib
import importlib
import inspect
import io
import json
import logging
import math
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, TypeVar, cast

from src.autoslice.profile.channel_profile import load_channel_profile

from . import person_colours, text_overlap
from .adapters import AdapterNotConfigured, _Forbidden
from .colour_metrics import (
    OUTLINE_MIN_CONTRAST as MIN_CONTRAST,
    contrast_with_white,
    hex_to_rgb as _hex_to_rgb,
    lab_distance,
    rgb_to_hex as _rgb_to_hex,
    rgb_to_lab,
)
from .layout import REPO_ROOT, layout
from .person_colours import PersonColourEntry
from .subtitle_visual_ass import (
    _bgr_to_rgb,
    _rgb_to_bgr,
    is_neutral_pill_outline,
    pill_palette_from_outline,
)

if TYPE_CHECKING:
    _F = TypeVar("_F", bound=Callable[..., Any])

    def ensure(cond: Callable[..., object], description: str = "") -> Callable[[_F], _F]: ...

else:
    _F = TypeVar("_F", bound=Callable[..., Any])

    def _fallback_ensure(cond: Callable[..., object], _description: str = "") -> Callable[[_F], _F]:
        sig = inspect.signature(cond)
        params = tuple(sig.parameters)

        def deco(fn: _F) -> _F:
            fn_sig = inspect.signature(fn)

            @wraps(fn)
            def wrapped(*args: object, **kwargs: object) -> object:
                bound = fn_sig.bind(*args, **kwargs)
                bound.apply_defaults()
                res = fn(*args, **kwargs)
                env = {**bound.arguments, "result": res}
                check_args = {k: env[k] for k in params if k in env}
                if not cond(**check_args):
                    raise AssertionError(f"Postcondition failed on {fn.__name__}")
                return res

            return cast(_F, wrapped)

        return deco

    try:
        from icontract import ensure
    except ImportError:
        ensure = _fallback_ensure

_LOG = logging.getLogger(__name__)

TARGET_DARKEN_CONTRAST = 3.2
MIN_LAB_DISTANCE = 25.0
MIN_PILL_LAB_DISTANCE = 18.0
MIN_OUTLINE_VALUE = 0.28
MIN_OUTLINE_L_STAR = 22.0
MIN_OUTLINE_CHROMA = 0.08
MIN_OUTLINE_C_STAR = 10.0
MIN_PASTEL_SAT = 0.15
MIN_PASTEL_CHROMA = 0.12
TIMEOUT_S = 15.0
USER_AGENT = "vtuber-slice-manual-lane/1.0 (guest colour lookup)"
PSPLIVE_HOME = "https://psplive.com/"
PSPLIVE_MEDIA_BASE = "https://psplive.com/static/images/"
VRP_MEMBERS_URL = "https://vrp.live/api/members/search/list?locale=zh_CN&size=1000&sort=updatedAt,desc"
VRP_BASE = "https://vrp.live"
WIKI_HOSTS = ("zh.moegirl.org.cn", "mzh.moegirl.org.cn", "moegirl.icu", "wiki.biligame.com", "factpedia.org")

_HUE_BANDS: dict[str, tuple[tuple[float, float], ...]] = {
    "red": ((330.0, 360.0), (0.0, 15.0)), "pink": ((310.0, 355.0),), "orange": ((15.0, 38.0),),
    "gold": ((32.0, 62.0),), "green": ((80.0, 165.0),), "cyan": ((165.0, 200.0),),
    "blue": ((195.0, 255.0),), "purple": ((255.0, 315.0),), "brown": ((12.0, 42.0),),
}
_COLOUR_WORDS: tuple[tuple[str, str], ...] = (
    ("金", "gold"), ("黄", "gold"), ("黃", "gold"), ("橙", "orange"), ("橘", "orange"),
    ("粉", "pink"), ("樱", "pink"), ("櫻", "pink"), ("桃", "pink"), ("玫", "pink"),
    ("红", "red"), ("紅", "red"), ("绯", "red"), ("緋", "red"), ("赤", "red"),
    ("紫", "purple"), ("堇", "purple"), ("蓝", "blue"), ("藍", "blue"), ("靛", "blue"),
    ("青", "cyan"), ("碧", "cyan"), ("绿", "green"), ("綠", "green"), ("翠", "green"),
    ("棕", "brown"), ("褐", "brown"), ("茶", "brown"),
)
_BAND_FALLBACK_HEX: dict[str, str] = {
    "purple": "#7B4F9E", "red": "#A63A4B", "pink": "#B84A7A", "blue": "#2663A8",
    "cyan": "#1B7A8C", "green": "#3C7A57", "gold": "#C48A18", "orange": "#C25E1A", "brown": "#7D4E38",
}
_HEX_RX = re.compile(r"(?<![0-9A-Fa-f])\\?#([0-9A-Fa-f]{6})(?![0-9A-Fa-f])")
_MD_LINK_RX = re.compile(r"\[([^\]]+)\]\([^)]+\)")

FetchBytes = Callable[[str], bytes]


class WikiFacts(TypedDict):
    page_url: str
    official_hexes: list[str]
    official_bands: list[str]
    eye_bands: list[str]
    hair_bands: list[str]


class PortraitCandidate(TypedDict):
    data: bytes
    source_url: str
    face: list[int] | None
    hint_bands: list[str]


class PortraitMember(TypedDict):
    name: str
    name_en: str
    mid: int | None
    body_url: str
    avatar_url: str
    hint_text: str


_PSPLIVE_CACHE: tuple[float, list[PortraitMember]] | None = None
_VRP_CACHE: tuple[float, list[PortraitMember]] | None = None
_ROSTER_TTL_S = 1800.0


def _lab(hex_colour: str) -> tuple[float, float, float]:
    return rgb_to_lab(_hex_to_rgb(hex_colour))


def _in_outline_domain(hex_colour: str) -> bool:
    """True iff hex_colour lies in the valid outline domain D_outline."""
    r, g, b = _hex_to_rgb(hex_colour)
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    v = max(rf, gf, bf)
    chroma = v - min(rf, gf, bf)
    l_star, a_star, b_star = _lab(hex_colour)
    c_star = math.hypot(a_star, b_star)
    return (
        contrast_with_white(hex_colour) >= MIN_CONTRAST
        and v >= MIN_OUTLINE_VALUE
        and l_star >= MIN_OUTLINE_L_STAR
        and chroma >= MIN_OUTLINE_CHROMA
        and c_star >= MIN_OUTLINE_C_STAR
    )


def _ensure_legible_impl(hex_colour: str, *, allow_darken: bool) -> tuple[str, bool] | None:
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", hex_colour):
        return None
    norm = hex_colour.upper()
    r, g, b = _hex_to_rgb(norm)
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    h, s, v = colorsys.rgb_to_hsv(rf, gf, bf)
    chroma = max(rf, gf, bf) - min(rf, gf, bf)
    if contrast_with_white(norm) >= MIN_CONTRAST:
        return (norm, False) if _in_outline_domain(norm) else None
    # Light near-achromatic colours (white/silver/cream below MIN_CONTRAST) have unidentifiable hue.
    if not allow_darken or s < MIN_PASTEL_SAT or chroma < MIN_PASTEL_CHROMA:
        return None
    sat = min(1.0, max(s, 0.45))
    lo, hi = 0.0, v
    for _ in range(20):
        mid = (lo + hi) * 0.5
        rr, gg, bb = (round(c * 255) for c in colorsys.hsv_to_rgb(h, sat, mid))
        cand = _rgb_to_hex(rr, gg, bb)
        if contrast_with_white(cand) >= TARGET_DARKEN_CONTRAST:
            lo = mid
        else:
            hi = mid
    rr, gg, bb = (round(c * 255) for c in colorsys.hsv_to_rgb(h, sat, lo))
    best = _rgb_to_hex(rr, gg, bb)
    return (best, True) if _in_outline_domain(best) else None


@ensure(
    lambda allow_darken, result: result is None
    or (
        _in_outline_domain(result[0])
        and (
            not result[1]
            or _ensure_legible_impl(result[0], allow_darken=allow_darken) == (result[0], False)
        )
    ),
    "Output outline must lie in D_outline and satisfy exact projection idempotence.",
)
def _ensure_legible(hex_colour: str, *, allow_darken: bool) -> tuple[str, bool] | None:
    """Verify white-text legibility; optionally darken pastel chromatic hues along the same hue."""
    return _ensure_legible_impl(hex_colour, allow_darken=allow_darken)


def _pill_fill_hex(hex_colour: str) -> str:
    pal = pill_palette_from_outline(_rgb_to_bgr(_hex_to_rgb(hex_colour)))
    pr, pg, pb = _bgr_to_rgb(pal.fill_bgr)
    return _rgb_to_hex(pr, pg, pb)


def _distinct(hex_colour: str, avoid: Sequence[str]) -> bool:
    c_neutral = is_neutral_pill_outline(_hex_to_rgb(hex_colour))
    c_pill = "" if c_neutral else _pill_fill_hex(hex_colour)
    for other in avoid:
        if lab_distance(hex_colour, other) < MIN_LAB_DISTANCE:
            return False
        if (
            not c_neutral
            and not is_neutral_pill_outline(_hex_to_rgb(other))
            and lab_distance(c_pill, _pill_fill_hex(other)) < MIN_PILL_LAB_DISTANCE
        ):
            return False
    return True


def _pick_distinct_with_raw(
    candidates: Sequence[str], *, allow_darken: bool, avoid_hard: Sequence[str], avoid_soft: Sequence[str]
) -> tuple[str, str, bool] | None:
    """Return `(raw_hex, chosen_hex, darkened)` for the first legible candidate satisfying avoid_soft, else avoid_hard."""
    for avoid in (avoid_soft, avoid_hard):
        for raw in candidates:
            adjusted = _ensure_legible(raw, allow_darken=allow_darken)
            if adjusted is not None and _distinct(adjusted[0], avoid):
                return raw.upper(), adjusted[0], adjusted[1]
    return None


def _pick_distinct(
    candidates: Sequence[str], *, allow_darken: bool, avoid_hard: Sequence[str], avoid_soft: Sequence[str]
) -> tuple[str, bool] | None:
    """Return the first legible candidate satisfying avoid_soft, else falling back to avoid_hard."""
    picked = _pick_distinct_with_raw(candidates, allow_darken=allow_darken, avoid_hard=avoid_hard, avoid_soft=avoid_soft)
    return None if picked is None else (picked[1], picked[2])


def make_person_id(name: str, existing_ids: Collection[str]) -> str:
    """Deterministic lowercase `[a-z0-9]+` ASS style identifier that does not collide with `existing_ids`."""
    ascii_slug = "".join(re.findall(r"[a-z0-9]+", name.lower()))
    if len(ascii_slug) >= 3 and ascii_slug not in existing_ids:
        return ascii_slug
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()
    for length in (8, 10, 12):
        candidate = f"g{digest[:length]}"
        if candidate not in existing_ids:
            return candidate
    idx = 2
    while f"g{digest[:8]}{idx}" in existing_ids:
        idx += 1
    return f"g{digest[:8]}{idx}"


def _extract_colour_bands(text: str) -> list[str]:
    clean = _MD_LINK_RX.sub(r"\1", text)
    bands: list[str] = []
    for ch, band in _COLOUR_WORDS:
        if ch in clean and band not in bands:
            bands.append(band)
    return bands


def _roster_aliases_map() -> dict[str, set[str]]:
    """Extra aliases from channel roster files (when present) without hardcoding names in code."""
    aliases: dict[str, set[str]] = {}
    try:
        profile = load_channel_profile(REPO_ROOT)
    except (OSError, ValueError):
        return aliases
    for asset_key in ("psplive_roster_sources", "streamer_registry_sources"):
        try:
            path = profile.asset_file(asset_key)
        except (KeyError, ValueError, FileNotFoundError):
            continue
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for raw_name, meta in (doc.get("member_overrides") or {}).items():
            if not isinstance(meta, dict):
                continue
            group = [str(raw_name), str(meta.get("canonical") or "").strip(), *(str(a) for a in meta.get("aliases") or [])]
            keys = {text_overlap.key(g) for g in group if len(text_overlap.key(g)) >= 2}
            for k in keys:
                aliases.setdefault(k, set()).update(keys)
    return aliases


def _name_match_keys(name: str) -> tuple[set[str], list[str]]:
    exact: set[str] = set()
    stems: list[str] = []
    if full := text_overlap.key(name):
        exact.add(full)
    for tok in [*re.findall(r"[\u4e00-\u9fff]{2,}", name), *re.findall(r"[a-z0-9]{3,}", name.lower())]:
        exact.add(tok)
        stems.append(tok)
    alias_map = _roster_aliases_map()
    for base in list(exact):
        for extra in alias_map.get(base, ()):
            exact.add(extra)
            if len(extra) >= 2:
                stems.append(extra)
    return exact, list(dict.fromkeys(stems))


def _matches_person(candidate_text: str, exact_keys: set[str], stems: Sequence[str]) -> bool:
    ck = text_overlap.key(candidate_text)
    if not ck:
        return False
    return ck in exact_keys or any(len(stem) >= 2 and stem in ck for stem in stems)


def _match_sibling_profile(name: str, *, avoid_hard: Sequence[str], avoid_soft: Sequence[str]) -> tuple[str, str, list[str]] | None:
    """Check `profiles/*/profile.json` + `subtitle_burn_style.json` for a guest who has her own channel profile."""
    exact, _stems = _name_match_keys(name)
    profiles_dir = REPO_ROOT / "profiles"
    if not profiles_dir.is_dir():
        return None
    for manifest in sorted(profiles_dir.glob("*/profile.json")):
        if manifest.parent.name == "_template":
            continue
        try:
            doc = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        identity = doc.get("identity") or {}
        if not isinstance(identity, dict):
            continue
        known_names = [identity.get("display_name"), identity.get("short_name"), *(identity.get("self_reference_aliases") or []), *(identity.get("speaker_identity_aliases") or [])]
        if not any(text_overlap.key(k) in exact for k in known_names if k):
            continue
        assets = doc.get("assets") or {}
        asset_root = str(assets.get("root") or f"assets/{manifest.parent.name}")
        style_rel = str((assets.get("files") or {}).get("subtitle_burn_style") or "subtitle_burn_style.json")
        style_path = REPO_ROOT / asset_root / style_rel
        if not style_path.is_file():
            continue
        try:
            raw_hex = person_colours.outline_hex(str(json.loads(style_path.read_text(encoding="utf-8")).get("host") or ""))
        except (OSError, ValueError, IndexError):
            continue
        picked = _pick_distinct([raw_hex], allow_darken=True, avoid_hard=avoid_hard, avoid_soft=avoid_soft)
        if picked is None:
            continue
        chosen, darkened = picked
        how = f"来自同仓频道 profile {asset_root}/{style_rel} 的主播样式 {raw_hex}" + (f"（已加深至 {chosen}）" if darkened else "")
        return chosen, how, [f"{asset_root}/{style_rel}"]
    return None


def _default_fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        return cast(bytes, resp.read())


def _web_search_available(lookup: object) -> bool:
    if lookup is None or isinstance(lookup, _Forbidden):
        return False
    try:
        return bool(getattr(lookup, "web_configured", False))
    except AdapterNotConfigured:
        return False


def _lookup_configured(lookup: object) -> bool:
    if lookup is None or isinstance(lookup, _Forbidden):
        return False
    try:
        _ = getattr(lookup, "web_configured", False)
        return True
    except AdapterNotConfigured:
        return False


def _wiki_score(title: str, url: str, exact: set[str], stems: Sequence[str]) -> int:
    head = re.split(r"\s+[-–—_]\s+", title, maxsplit=1)[0].strip()
    tail = urllib.parse.unquote(url.rsplit("/", 1)[-1])
    if not (_matches_person(head, exact, stems) or _matches_person(tail, exact, stems)):
        return -1
    score = 1 + (20 if text_overlap.key(head) in exact or text_overlap.key(tail) in exact else 0)
    lower_url = url.lower()
    for idx, host in enumerate(WIKI_HOSTS):
        if host in lower_url:
            return score + (len(WIKI_HOSTS) - idx) * 10
    return score


def _parse_wiki_text(text: str, page_url: str) -> WikiFacts:
    official_hexes: list[str] = []
    official_bands: list[str] = []
    eye_bands: list[str] = []
    hair_bands: list[str] = []
    for raw_line in text.splitlines():
        line = _MD_LINK_RX.sub(r"\1", raw_line).strip()
        if not line:
            continue
        if re.search(r"(?:代表色|应援色|印象色|主题色|個人代表色|个人代表色)", line):
            for hx in _HEX_RX.findall(line):
                cand = f"#{hx.upper()}"
                if cand not in official_hexes:
                    official_hexes.append(cand)
            official_bands.extend(b for b in _extract_colour_bands(line) if b not in official_bands)
        if "瞳色" in line:
            eye_bands.extend(b for b in _extract_colour_bands(line) if b not in eye_bands)
        if re.search(r"(?:发色|髮色)", line):
            hair_bands.extend(b for b in _extract_colour_bands(line) if b not in hair_bands)
    return {"page_url": page_url, "official_hexes": official_hexes, "official_bands": official_bands, "eye_bands": eye_bands, "hair_bands": hair_bands}


def _lookup_wiki_facts(name: str, lookup: object) -> WikiFacts | None:
    if not _web_search_available(lookup):
        return None
    web_fn = getattr(lookup, "web", None)
    if not callable(web_fn):
        return None
    try:
        try:
            rows = web_fn(f"{name} 应援色 代表色 萌娘百科", limit=5, timeout=TIMEOUT_S, snippet_max=300)
        except TypeError:
            rows = web_fn(f"{name} 应援色 代表色 萌娘百科", limit=5)
    except Exception as exc:  # noqa: BLE001 - network lookup must never abort burning
        _LOG.info("自动补色检索失败 (%s): %s", name, exc)
        return None
    if not isinstance(rows, Sequence):
        return None
    exact, stems = _name_match_keys(name)
    scored = [
        (score, str(r.get("url") or ""), str(r.get("snippet") or ""))
        for r in rows if isinstance(r, Mapping) and r.get("url")
        and (score := _wiki_score(str(r.get("title") or ""), str(r.get("url") or ""), exact, stems)) >= 0
    ]
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    _score, url, snippet = scored[0]
    page_text = snippet
    page_fn = getattr(lookup, "page", None)
    if callable(page_fn):
        try:
            try:
                fetched = str(page_fn(url, "代表色 应援色 印象色 瞳色 发色", timeout=TIMEOUT_S) or "")
            except TypeError:
                fetched = str(page_fn(url, "代表色 应援色 印象色 瞳色 发色") or "")
            if fetched.strip():
                page_text = fetched
        except Exception as exc:  # noqa: BLE001
            _LOG.info("自动补色读词条页失败，回退摘要 (%s): %s", url, exc)
    return _parse_wiki_text(page_text, url)


def _known_person_mid(name: str) -> int | None:
    exact, _stems = _name_match_keys(name)
    assets_manifest = REPO_ROOT / "assets/manual_lane/person_assets.v1.json"
    if assets_manifest.is_file():
        try:
            for row in json.loads(assets_manifest.read_text(encoding="utf-8")).get("people") or []:
                if text_overlap.key(row.get("name")) in exact and row.get("bilibili_mid"):
                    return int(row["bilibili_mid"])
        except (OSError, ValueError, TypeError):
            pass
    try:
        reg_path = load_channel_profile(REPO_ROOT).asset_file("streamer_registry_sources")
        if reg_path.is_file():
            for row in json.loads(reg_path.read_text(encoding="utf-8")).get("reviewed_accounts") or []:
                if isinstance(row, dict) and row.get("official_mid") and any(text_overlap.key(row.get(k)) in exact for k in ("canonical", "account_name") if row.get(k)):
                    return int(row["official_mid"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _local_portrait(name: str) -> PortraitCandidate | None:
    exact, _stems = _name_match_keys(name)
    people_dir = Path(layout().people_dir)
    mid = _known_person_mid(name)
    manifest = REPO_ROOT / "assets/manual_lane/person_assets.v1.json"
    if manifest.is_file():
        try:
            for row in json.loads(manifest.read_text(encoding="utf-8")).get("people") or []:
                if text_overlap.key(row.get("name")) not in exact:
                    continue
                for asset in row.get("assets") or []:
                    if asset.get("kind") == "emote":
                        continue
                    rel = str(asset.get("file") or "")
                    cand = people_dir / rel if rel else None
                    if cand is not None and cand.is_file():
                        face = asset.get("face")
                        return {"data": cand.read_bytes(), "source_url": str(asset.get("source_url") or cand),
                                "face": [int(v) for v in face] if isinstance(face, list) and len(face) == 4 else None, "hint_bands": []}
        except (OSError, ValueError, TypeError):
            pass
    if mid is not None and (people_dir / str(mid)).is_dir():
        for stem in ("psplive-body", "psplive-avatar", "bilibili-face"):
            for ext in (".webp", ".png", ".jpg", ".jpeg"):
                if (p := people_dir / str(mid) / f"{stem}{ext}").is_file():
                    return {"data": p.read_bytes(), "source_url": str(p), "face": None, "hint_bands": []}
    return None


def _load_psplive_roster(fetch_bytes: FetchBytes, *, use_cache: bool = True) -> list[PortraitMember]:
    global _PSPLIVE_CACHE
    now = time.monotonic()
    if use_cache and _PSPLIVE_CACHE is not None and now - _PSPLIVE_CACHE[0] < _ROSTER_TTL_S:
        return _PSPLIVE_CACHE[1]
    home = fetch_bytes(PSPLIVE_HOME).decode("utf-8", "replace")
    if not (match := re.search(r"static/js/homepage-config-[0-9a-zA-Z]+\.js", home)):
        return []
    cfg = fetch_bytes(PSPLIVE_HOME + match.group(0)).decode("utf-8", "replace")
    out: list[PortraitMember] = []
    for block in cfg.split("{key:")[1:]:
        if not (n_m := re.search(r'name:"([^"]+)"', block)):
            continue
        ne_m = re.search(r'name_en:"([^"]*)"', block)
        mid_m = re.search(r"buid:(0x[0-9a-fA-F]+|\d+)", block)
        body_m = re.search(r'body_image:"([^"]+)"', block)
        av_m = re.search(r'avatar_image:"([^"]+)"', block)
        intro_m = re.search(r'introduction:"([^"]*)"', block)
        out.append({
            "name": n_m.group(1), "name_en": ne_m.group(1) if ne_m else "",
            "mid": int(mid_m.group(1), 0) if mid_m else None,
            "body_url": PSPLIVE_MEDIA_BASE + body_m.group(1) if body_m else "",
            "avatar_url": PSPLIVE_MEDIA_BASE + av_m.group(1) if av_m else "",
            "hint_text": intro_m.group(1) if intro_m else "",
        })
    if use_cache:
        _PSPLIVE_CACHE = (now, out)
    return out


def _load_vrp_roster(fetch_bytes: FetchBytes, *, use_cache: bool = True) -> list[PortraitMember]:
    global _VRP_CACHE
    now = time.monotonic()
    if use_cache and _VRP_CACHE is not None and now - _VRP_CACHE[0] < _ROSTER_TTL_S:
        return _VRP_CACHE[1]
    raw = json.loads(fetch_bytes(VRP_MEMBERS_URL).decode("utf-8", "replace"))
    rows = (raw.get("_embedded") or {}).get("members") or raw.get("content") or []
    out: list[PortraitMember] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        uid = row.get("bilibiliUID")
        mid = int(uid) if isinstance(uid, int) or (isinstance(uid, str) and uid.isdigit()) else None
        av, tachie = str(row.get("avatarUrl") or ""), str(row.get("tachie") or "")
        out.append({
            "name": str(row.get("nameCn") or ""), "name_en": str(row.get("nameEn") or ""), "mid": mid,
            "body_url": (tachie if tachie.startswith("http") else VRP_BASE + tachie) if tachie else "",
            "avatar_url": (av if av.startswith("http") else VRP_BASE + av) if av else "",
            "hint_text": str(row.get("introText") or ""),
        })
    if use_cache:
        _VRP_CACHE = (now, out)
    return out


def _match_member(members: Sequence[PortraitMember], name: str, mid: int | None) -> PortraitMember | None:
    exact, stems = _name_match_keys(name)
    if mid is not None:
        for m in members:
            if m["mid"] == mid:
                return m
    for m in members:
        if text_overlap.key(m["name"]) in exact or (m["name_en"] and text_overlap.key(m["name_en"]) in exact):
            return m
    for m in members:
        if _matches_person(m["name"], exact, stems) or (m["name_en"] and _matches_person(m["name_en"], exact, stems)):
            return m
    return None


def _fetch_official_portrait(name: str, fetch_bytes: FetchBytes) -> PortraitCandidate | None:
    if (local := _local_portrait(name)) is not None:
        return local
    mid, use_cache = _known_person_mid(name), fetch_bytes is _default_fetch
    for loader in (_load_psplive_roster, _load_vrp_roster):
        try:
            members = loader(fetch_bytes, use_cache=use_cache)
        except Exception as exc:  # noqa: BLE001
            _LOG.info("拉取公开成员列表失败: %s", exc)
            continue
        if (member := _match_member(members, name, mid)) is None:
            continue
        hint_bands = _extract_colour_bands(member["hint_text"])
        for img_url in (member["body_url"], member["avatar_url"]):
            if not img_url:
                continue
            try:
                if data := fetch_bytes(img_url):
                    return {"data": data, "source_url": img_url, "face": None, "hint_bands": hint_bands}
            except Exception as exc:  # noqa: BLE001
                _LOG.info("拉取立绘失败 (%s): %s", img_url, exc)
    return None


def _open_rgba_pixels(data: bytes, face: Sequence[int] | None) -> tuple[int, int, list[tuple[int, int, int, int, int, int]], tuple[int, int, int, int] | None]:
    pil_image = importlib.import_module("PIL.Image")
    with pil_image.open(io.BytesIO(data)) as raw_im:
        im = cast(Any, raw_im).convert("RGBA")
        w0, h0 = im.size
        bbox = im.getchannel("A").point(lambda a: 255 if a > 128 else 0).getbbox()
        scaled_face: tuple[int, int, int, int] | None = None
        if bbox:
            im = im.crop(bbox)
            if face is not None:
                scaled_face = (face[0] - bbox[0], face[1] - bbox[1], face[2] - bbox[0], face[3] - bbox[1])
        elif face is not None:
            scaled_face = (face[0], face[1], face[2], face[3])
        cw, ch = im.size
        im.thumbnail((280, 280))
        nw, nh = im.size
        if scaled_face is not None and cw > 0 and ch > 0:
            sx, sy = nw / cw, nh / ch
            scaled_face = (max(0, int(scaled_face[0] * sx)), max(0, int(scaled_face[1] * sy)), min(nw, int(scaled_face[2] * sx)), min(nh, int(scaled_face[3] * sy)))
        elif w0 <= 0 or h0 <= 0:
            scaled_face = None
        px = im.load()
        pixels = [(x, y, int(r), int(g), int(b), int(a)) for y in range(nh) for x in range(nw) for r, g, b, a in (px[x, y],)]
        return nw, nh, pixels, scaled_face


def _is_usable_pixel(
    r: int, g: int, b: int, a: int, *, min_sat: float = 0.24, min_chroma: float = 0.14
) -> tuple[bool, float, float]:
    if a < 200:
        return False, 0.0, 0.0
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    hh, ss, vv = colorsys.rgb_to_hsv(rf, gf, bf)
    h_deg = hh * 360.0
    chroma = max(rf, gf, bf) - min(rf, gf, bf)
    if ss < min_sat or chroma < min_chroma or vv < MIN_OUTLINE_VALUE or vv > 0.96:
        return False, h_deg, ss
    if 8.0 <= h_deg <= 38.0 and ss < 0.46 and vv > 0.66:  # skip pale anime skin tones
        return False, h_deg, ss
    if _lab(_rgb_to_hex(r, g, b))[0] < MIN_OUTLINE_L_STAR:
        return False, h_deg, ss
    return True, h_deg, ss


def _head_roi(w: int, h: int, face: tuple[int, int, int, int] | None) -> tuple[int, int, int, int]:
    """Return the calibrated face box or an aspect-ratio-gated head ROI (never extending into outfits)."""
    if face is not None:
        return face
    ratio = h / max(1, w)
    if ratio >= 1.45:
        return (math.floor(0.18 * w), math.floor(0.04 * h), math.ceil(0.82 * w), math.ceil(0.34 * h))
    if ratio >= 1.15:
        return (math.floor(0.15 * w), math.floor(0.06 * h), math.ceil(0.85 * w), math.ceil(0.46 * h))
    return (math.floor(0.12 * w), math.floor(0.12 * h), math.ceil(0.88 * w), math.ceil(0.72 * h))


def _median_rgb_hex(samples: Sequence[tuple[int, int, int, float]], *, keep_frac: float = 0.5) -> str | None:
    if not samples:
        return None
    top = sorted(samples, key=lambda item: item[3], reverse=True)[: max(12, int(len(samples) * keep_frac))]
    mid = len(top) // 2
    return _rgb_to_hex(sorted(t[0] for t in top)[mid], sorted(t[1] for t in top)[mid], sorted(t[2] for t in top)[mid])


def _sample_band_from_portrait(w: int, h: int, pixels: Sequence[tuple[int, int, int, int, int, int]], band: str, *, region: tuple[int, int, int, int] | None) -> tuple[str, int] | None:
    ranges = _HUE_BANDS.get(band, ())
    if not ranges:
        return None
    x0, y0, x1, y1 = region if region is not None else (0, 0, w, h)
    matched = [
        (r, g, b, ss) for x, y, r, g, b, a in pixels
        if x0 <= x < x1 and y0 <= y < y1
        for ok, h_deg, ss in (_is_usable_pixel(r, g, b, a),)
        if ok and any(lo <= h_deg <= hi for lo, hi in ranges)
    ]
    if len(matched) < 12 or (hx := _median_rgb_hex(matched, keep_frac=0.5)) is None:
        return None
    return hx, len(matched)


def _sample_dominant_accents(h: int, pixels: Sequence[tuple[int, int, int, int, int, int]]) -> list[tuple[str, int, int]]:
    """Rank 15-deg hue bins weighting squared saturation and upper-figure bias so hair/eyes beat dark outfits."""
    for min_sat, min_chroma in ((0.28, 0.16), (0.24, 0.14)):
        bins: list[list[tuple[int, int, int, float, float]]] = [[] for _ in range(24)]
        for _x, y, r, g, b, a in pixels:
            ok, h_deg, ss = _is_usable_pixel(r, g, b, a, min_sat=min_sat, min_chroma=min_chroma)
            if ok:
                bins[int(h_deg // 15.0) % 24].append((r, g, b, ss, (ss ** 2) * (2.0 if y < h * 0.45 else 1.0)))
        ranked = sorted(enumerate(bins), key=lambda kv: sum(item[4] for item in kv[1]), reverse=True)
        out = [
            (hx, len(items), idx * 15) for idx, items in ranked if len(items) >= 20
            if (hx := _median_rgb_hex([(r, g, b, ss) for r, g, b, ss, _ in items], keep_frac=0.6)) is not None
        ]
        if out:
            return out
    return []


def _extract_from_portrait(portrait: PortraitCandidate, wiki: WikiFacts | None, *, avoid_hard: Sequence[str], avoid_soft: Sequence[str]) -> tuple[str, str, str] | None:
    try:
        w, h, pixels, face = _open_rgba_pixels(portrait["data"], portrait["face"])
    except Exception as exc:  # noqa: BLE001
        _LOG.info("读取立绘像素失败 (%s): %s", portrait["source_url"], exc)
        return None
    head_box = _head_roi(w, h, face)

    for band in (wiki["eye_bands"] if wiki else []):
        reg_name = "面部框" if face is not None else "面部/头部框"
        if (sampled := _sample_band_from_portrait(w, h, pixels, band, region=head_box)) is None:
            continue
        raw_hex, count = sampled
        if (picked := _pick_distinct([raw_hex], allow_darken=True, avoid_hard=avoid_hard, avoid_soft=avoid_soft)) is not None:
            chosen, darkened = picked
            note = f"官方立绘{reg_name} {band} 瞳色区间像素中位数 {raw_hex}（{count} 像素" + (f"，加深至 {chosen}" if darkened else "") + f"，白字对比 {contrast_with_white(chosen):.2f}）"
            return chosen, "形象色·瞳色（自动取自官方立绘）", note

    hair_or_official: list[tuple[str, str]] = (
        ([(b, "代表色描述") for b in wiki["official_bands"]] + [(b, "发色") for b in wiki["hair_bands"]] if wiki else [])
        + [(b, "简介发色/形象词") for b in portrait["hint_bands"]]
    )
    seen_bands: set[str] = set()
    for band, origin in hair_or_official:
        if band in seen_bands:
            continue
        seen_bands.add(band)
        upper_reg = (0, 0, w, int(h * 0.55)) if "发色" in origin else None
        for reg_name, reg in (("上半身" if upper_reg else "全图", upper_reg), ("全图", None)):
            if (sampled := _sample_band_from_portrait(w, h, pixels, band, region=reg)) is None:
                continue
            raw_hex, count = sampled
            if (picked := _pick_distinct([raw_hex], allow_darken=True, avoid_hard=avoid_hard, avoid_soft=avoid_soft)) is not None:
                chosen, darkened = picked
                note = f"官方立绘{reg_name}按{origin}({band})取样中位数 {raw_hex}（{count} 像素" + (f"，加深至 {chosen}" if darkened else "") + f"，白字对比 {contrast_with_white(chosen):.2f}）"
                return chosen, "形象色·发色/代表色（自动取自官方立绘）", note

    accents = _sample_dominant_accents(h, pixels)
    for avoid in (avoid_soft, avoid_hard):
        for raw_hex, count, deg in accents:
            if (picked := _pick_distinct([raw_hex], allow_darken=True, avoid_hard=avoid, avoid_soft=avoid)) is not None:
                chosen, darkened = picked
                note = f"官方立绘高饱和主色区（色相 {deg}°–{deg + 15}°，{count} 像素）中位数 {raw_hex}" + (f"，加深至 {chosen}" if darkened else "") + f"（白字对比 {contrast_with_white(chosen):.2f}）"
                return chosen, "形象色·立绘主色（自动取自官方立绘）", note
    return None


@ensure(
    lambda name, result: result is None
    or (
        result.get("name") == name
        and bool(re.fullmatch(r"#[0-9A-F]{6}", str(result.get("outline") or "")))
        and contrast_with_white(str(result["outline"])) >= MIN_CONTRAST
    ),
    "Resolved guest colour must match requested name with a valid #RRGGBB outline meeting MIN_CONTRAST.",
)
def resolve_missing_guest(
    name: str,
    *,
    known: Mapping[str, PersonColourEntry],
    lookup: object,
    avoid_hard: Sequence[str],
    avoid_soft: Sequence[str],
    fetch_bytes: FetchBytes | None = None,
    today: str | None = None,
) -> PersonColourEntry | None:
    """Resolve one uncoloured guest name cleanly, or return None if no grounded source yields a legible distinct colour."""
    day = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    pid = make_person_id(name, {str(v.get("id") or "") for v in known.values()})

    if (sibling := _match_sibling_profile(name, avoid_hard=avoid_hard, avoid_soft=avoid_soft)) is not None:
        outline, how, sources = sibling
        return {"name": name, "id": pid, "outline": outline, "kind": "形象色·同仓频道主播样式", "how": how, "sources": sources, "fetched_at": day}

    if fetch_bytes is None and not _lookup_configured(lookup):
        return None
    fetcher = fetch_bytes or _default_fetch

    wiki = _lookup_wiki_facts(name, lookup)
    if (
        wiki
        and wiki["official_hexes"]
        and (picked_raw := _pick_distinct_with_raw(wiki["official_hexes"], allow_darken=True, avoid_hard=avoid_hard, avoid_soft=avoid_soft)) is not None
    ):
        raw_chosen, chosen, darkened = picked_raw
        how = f"公开词条标明的代表色/应援色 {raw_chosen}" + (f"（原色较浅，按同色相加深至 {chosen}）" if darkened else "") + f"；白字对比 {contrast_with_white(chosen):.2f}"
        return {"name": name, "id": pid, "outline": chosen, "kind": "官方代表色/应援色（自动检索）", "how": how, "sources": [wiki["page_url"]], "fetched_at": day}

    if (
        (portrait := _fetch_official_portrait(name, fetcher)) is not None
        and (extracted := _extract_from_portrait(portrait, wiki, avoid_hard=avoid_hard, avoid_soft=avoid_soft)) is not None
    ):
        chosen, kind, how = extracted
        sources = [portrait["source_url"], *([wiki["page_url"]] if wiki and wiki["page_url"] else [])]
        return {"name": name, "id": pid, "outline": chosen, "kind": kind, "how": how, "sources": sources, "fetched_at": day}

    if wiki is not None:
        word_cands = [(_BAND_FALLBACK_HEX.get(b, ""), b) for b in (*wiki["official_bands"], *wiki["eye_bands"], *wiki["hair_bands"])]
        if (picked := _pick_distinct([hx for hx, _ in word_cands if hx], allow_darken=False, avoid_hard=avoid_hard, avoid_soft=avoid_soft)) is not None:
            chosen, _ = picked
            band = next((b for hx, b in word_cands if hx == chosen), "")
            return {
                "name": name, "id": pid, "outline": chosen, "kind": "形象色·词条设定色（自动检索，未取到官图）",
                "how": f"依据词条记载的{band}色系选用 {chosen}（白字对比 {contrast_with_white(chosen):.2f}）",
                "sources": [wiki["page_url"]], "fetched_at": day,
            }
    return None


def ensure_guest_colours(
    names: Sequence[str],
    *,
    known: Mapping[str, PersonColourEntry],
    lookup: object,
    host_outline: str,
    guest_outline: str,
    clip_people: Sequence[str],
    cache_path: Path | None = None,
    fetch_bytes: FetchBytes | None = None,
) -> tuple[dict[str, PersonColourEntry], list[str]]:
    """Discover and cache outline colours for named clip guests missing from `known`."""
    mutable_known: dict[str, PersonColourEntry] = dict(known)
    created: dict[str, PersonColourEntry] = {}
    notes: list[str] = []
    other_clip_outlines = [str(mutable_known[p]["outline"]) for p in clip_people if p in mutable_known and mutable_known[p].get("outline")]
    avoid_hard = list(dict.fromkeys([host_outline.upper(), guest_outline.upper(), *(c.upper() for c in other_clip_outlines)]))
    avoid_soft = list(dict.fromkeys([*avoid_hard, *(str(row["outline"]).upper() for row in mutable_known.values() if row.get("outline"))]))

    for name in dict.fromkeys(n.strip() for n in names if n and n.strip()):
        if name in mutable_known:
            continue
        if (entry := resolve_missing_guest(name, known=mutable_known, lookup=lookup, avoid_hard=avoid_hard, avoid_soft=avoid_soft, fetch_bytes=fetch_bytes)) is None:
            continue
        created[name] = entry
        mutable_known[name] = entry
        avoid_hard.append(entry["outline"])
        avoid_soft.append(entry["outline"])
        notes.append(f"{name} {entry['outline']}（{entry.get('kind', '自动补色')}）")

    if created:
        try:
            person_colours.save_auto_entries(list(created.values()), path=cache_path)
        except Exception as exc:  # noqa: BLE001 - cache write failure must not abort burning
            _LOG.warning("写入自动补色缓存失败（本次仍使用已取到的颜色）: %s", exc)
    return created, notes
