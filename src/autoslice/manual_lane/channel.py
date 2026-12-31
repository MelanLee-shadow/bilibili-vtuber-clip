"""The channel the lane runs for: the one place the lane reads who the host is.

Everything about one channel lives in its profile (profiles/<id>/): the host's names and speaker label, the title
prefix, the cover identity and the asset directory are the channel profile's (src/autoslice/channel_profile.py);
the few sentences the lane's prompts say about the channel are in `manual_lane_channel.json` beside it.  The lane's
code, prompts (assets/manual_lane/prompts) and rule numbers (lane_rules.json) name no channel: a prompt says `{host}`,
`{fans_name}`, `{channel_entities}`, `{listen_name_examples}`, `{cover_expression_rule}`, and `prompt()` fills them in.
Switching channel is switching profile (AUTOSLICE_PROFILE, read when the process starts).

tests/manual_lane/test_channel_neutral.py fails when a profile's names appear in the lane again.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .. import provider_failure_class as pfc
from src.autoslice.profile.channel_profile import (
    PROFILE_BINDING_ENV,
    PROFILE_ENV,
    PROFILE_MANIFEST_ENV,
    PROFILE_SNAPSHOT_ENV,
    ChannelProfile,
    load_channel_profile,
)

if TYPE_CHECKING:
    from .compliance_types import ChannelComplianceConfig, ChannelComplianceRaw

REPO_ROOT = Path(__file__).resolve().parents[3]
PROMPTS = REPO_ROOT / "assets" / "manual_lane" / "prompts"
TEXT_FILE = "manual_lane_channel.json"
TEXT_KEYS = ("fans_name", "channel_entities", "listen_name_examples", "cover_expression_rule", "title_name_forms",
             "title_name_note", "fans_emote_id", "picture_body_hint", "picture_face_hint", "editor_nicknames")


class ChannelTextError(ValueError):
    """manual_lane_channel.json is missing, malformed, or lacks a key."""


_ORIG_LOAD_CHANNEL_PROFILE = load_channel_profile
_PROFILE_LOCK = threading.RLock()
_PROFILE_MANIFEST_SIGS: dict[tuple[str | None, str | None, str | None, str | None], tuple[str, int, int]] = {}


def profile_cache_key(
    environ: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Canonical cache key covering every environment selector read by `load_channel_profile`."""
    env = os.environ if environ is None else environ
    return (
        env.get(PROFILE_ENV),
        env.get(PROFILE_MANIFEST_ENV),
        env.get(PROFILE_BINDING_ENV),
        env.get(PROFILE_SNAPSHOT_ENV),
    )


def file_cache_key(path: Path) -> tuple[str, int, int]:
    """Canonical `(path, mtime_ns, size)` cache key for an asset file (`(-1, -1)` when missing)."""
    try:
        st = path.stat()
        return str(path), st.st_mtime_ns, st.st_size
    except OSError:
        return str(path), -1, -1


def lru_cache_parameters(cached_fn: Any) -> dict[str, int | bool | None]:
    """Typed view of `functools._lru_cache_wrapper.cache_parameters()` without `dict[str, Any]`."""
    params = cached_fn.cache_parameters()
    return {
        "maxsize": cast("int | None", params.get("maxsize")),
        "typed": bool(params.get("typed", False)),
    }


def _load_profile_uncached() -> ChannelProfile:
    return load_channel_profile(REPO_ROOT)


@lru_cache(maxsize=8)
def _cached_profile(
    _profile_env: str | None,
    _manifest_env: str | None,
    _binding_env: str | None,
    _snapshot_env: str | None,
) -> ChannelProfile:
    prof = _load_profile_uncached()
    sig = file_cache_key(prof.manifest_path)
    with _PROFILE_LOCK:
        _PROFILE_MANIFEST_SIGS[(_profile_env, _manifest_env, _binding_env, _snapshot_env)] = sig
    return prof


class _ProfileLookup:
    """Profile accessor keyed by all profile env selectors + manifest stat, preserving lru_cache surface."""

    __name__ = "profile"
    __qualname__ = "profile"
    __wrapped__ = staticmethod(_load_profile_uncached)

    def __call__(self) -> ChannelProfile:
        if load_channel_profile is not _ORIG_LOAD_CHANNEL_PROFILE:
            return load_channel_profile(REPO_ROOT)
        key = profile_cache_key()
        prof = _cached_profile(*key)
        with _PROFILE_LOCK:
            recorded = _PROFILE_MANIFEST_SIGS.get(key)
        if recorded is not None and file_cache_key(prof.manifest_path) != recorded:
            self.cache_clear()
            prof = _cached_profile(*key)
        return prof

    def cache_clear(self) -> None:
        with _PROFILE_LOCK:
            _PROFILE_MANIFEST_SIGS.clear()
        _cached_profile.cache_clear()

    def cache_info(self) -> Any:
        return _cached_profile.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return lru_cache_parameters(_cached_profile)


profile = _ProfileLookup()


_ChannelTextDoc = dict[str, Any]


def _load_text_from_path(path: Path) -> _ChannelTextDoc:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ChannelTextError(f"{path}: {type(exc).__name__}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ChannelTextError(f"{path}: expected JSON object")
    missing = [k for k in TEXT_KEYS if k not in doc]
    if missing:
        raise ChannelTextError(f"{path}: missing {missing}")
    return doc


def _load_text_uncached() -> _ChannelTextDoc:
    return _load_text_from_path(profile().manifest_path.parent / TEXT_FILE)


def text_cache_key() -> tuple[str, int, int]:
    """Canonical `(path, mtime_ns, size)` cache key for the active channel's `manual_lane_channel.json`."""
    return file_cache_key(profile().manifest_path.parent / TEXT_FILE)


@lru_cache(maxsize=8)
def _cached_text(path_str: str, _mtime_ns: int, _size: int) -> _ChannelTextDoc:
    return _load_text_from_path(Path(path_str))


class _TextLookup:
    """The channel's own sentences for the lane's prompts (profiles/<id>/manual_lane_channel.json)."""

    __name__ = "text"
    __qualname__ = "text"
    __wrapped__ = staticmethod(_load_text_uncached)

    def __call__(self) -> _ChannelTextDoc:
        return _cached_text(*text_cache_key())

    def cache_clear(self) -> None:
        _cached_text.cache_clear()

    def cache_info(self) -> Any:
        return _cached_text.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return lru_cache_parameters(_cached_text)


text = _TextLookup()


MIN_CAUSAL_DELAY_S = 0.8
DEFAULT_READ_ALOUD_DELAY_S = 2.0


def read_aloud_min_delay_s() -> float:
    """Per-channel sender-clock causal delay X (seconds) for native `.xml` danmaku; physical lower bound 0.8 s."""
    raw = os.environ.get("MANUAL_LANE_READ_ALOUD_MIN_DELAY_S", "").strip()
    if raw:
        try:
            return max(MIN_CAUSAL_DELAY_S, float(raw))
        except ValueError:
            pass
    val = text().get("read_aloud_min_delay_s", DEFAULT_READ_ALOUD_DELAY_S)
    try:
        return max(MIN_CAUSAL_DELAY_S, float(val))
    except (TypeError, ValueError):
        return DEFAULT_READ_ALOUD_DELAY_S


def heavy_curse() -> dict[str, Any]:
    """The channel's heavy-curse data (curse_rule.py): {"words": [{"word", "pattern"}], "softened": [{"curse", "forms"}]}.  A
    channel that lists none has nothing for the rule to match (the key is optional)."""
    doc = text().get("heavy_curse") or {}
    return {"isolated": list(doc.get("isolated") or []), "words": list(doc.get("words") or []), "softened": list(doc.get("softened") or [])}


def compliance_config() -> ChannelComplianceConfig:
    """Optional per-channel compliance overrides from ``manual_lane_channel.json``."""
    from .compliance_kernel import parse_channel_compliance_config

    raw = text().get("compliance")
    return parse_channel_compliance_config(cast("ChannelComplianceRaw", raw) if isinstance(raw, dict) else None)


if TYPE_CHECKING:
    PROFILE_ID: str
    HOST: str
    HOST_LABEL: str
    ASSETS: Path
    ASSETS_REL: str


_DYN_SLOTS: dict[str, pfc.DynamicAttrSlot] = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {
            "PROFILE_ID": lambda: profile().profile_id,
            "HOST": lambda: profile().display_name,
            "HOST_LABEL": lambda: profile().host_speaker_label,
            "ASSETS": lambda: profile().asset_root,
            "ASSETS_REL": lambda: profile().asset_root.relative_to(REPO_ROOT).as_posix(),
        }
    )
)


def _assets_root() -> Path:
    return cast(Path, _DYN_SLOTS["ASSETS"].get())


def _host_name() -> str:
    return str(_DYN_SLOTS["HOST"].get())


def asset(name: str) -> Path:
    return _assets_root() / name


def name_table(name: str) -> Path:
    """The channel's name tables (proper_nouns.json, mishearing_pairs.json): beside the channel's spelling table when its
    profile has one (the default channel's predate the profile split and sit in assets/manual_lane), else in the
    channel's own asset directory.  Never another channel's: a clip of one channel must not be written with another
    channel's names (owner)."""
    table = profile().spelling_table_path
    return (table.parent if table is not None else _assets_root()) / name


def prompt_fields() -> dict[str, str]:
    doc = text()
    host = _host_name()
    fans = str(doc["fans_name"]).strip()
    glossary = str(doc.get("blind_read_glossary") or "").strip()
    return {"host": host, "fans_name": str(doc["fans_name"]),
            "fans_blind_note": f"，也知道 {fans} 是{host}粉丝名" if fans else "",
            "fans_quote_example": f"「{fans}」" if fans else "",
            "channel_entities": str(doc["channel_entities"]).rstrip("\n"),
            "listen_name_examples": str(doc["listen_name_examples"]),
            "cover_expression_rule": str(doc["cover_expression_rule"]),
            "blind_read_glossary": f"；本频道固定谐音/梗词：{glossary}" if glossary else ""}


SHARED_FRAGMENTS = {"mixed_language_rule": "writing_mixed_language.md",   # one definition, read by every prompt that writes speech
                    "answered_line_rule": "writing_answered_line.md"}


def fill(template: str) -> str:
    """The channel's fields, then the shared prompt fragments (same text in every channel)."""
    for key, value in prompt_fields().items():
        template = template.replace("{" + key + "}", value)
    for key, name in SHARED_FRAGMENTS.items():
        template = template.replace("{" + key + "}", (PROMPTS / name).read_text(encoding="utf-8"))
    return template


def prompt(name: str) -> str:
    """prompts/<name> with the channel's fields filled in; every other `{field}` is the caller's."""
    return fill((PROMPTS / name).read_text(encoding="utf-8"))


def prompt_section(name: str, start: str, end: str) -> str:
    """The part of `prompt(name)` from the line `start` up to (not including) `end`, stripped: one prompt's rules that
    another prompt carries as they are.  A prompt that lost either
    marker is an error, not an empty section."""
    text = prompt(name)
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) > text.index(end):
        raise ValueError(f"prompts/{name}: needs {start!r} once, before {end!r} once")
    return text[text.index(start):text.index(end)].strip()


def prompt_file(name: str) -> Path:
    """`prompt(name)` as a file, for the tools that read their prompt from disk on the media host."""
    out = Path(tempfile.gettempdir()) / f"manual-lane-prompts-{profile().profile_id}-{os.getuid()}" / name
    body = prompt(name)
    if not out.is_file() or out.read_text(encoding="utf-8") != body:
        out.parent.mkdir(parents=True, exist_ok=True)
        # the clips of one run are threads of one process: the temporary name carries the thread too, or two of them
        # write one file and the second rename finds it gone
        tmp = out.with_name(f".{out.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
    return out
