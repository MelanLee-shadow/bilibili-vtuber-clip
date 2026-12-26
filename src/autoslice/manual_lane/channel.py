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
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.autoslice.profile.channel_profile import ChannelProfile, load_channel_profile

REPO_ROOT = Path(__file__).resolve().parents[3]
PROMPTS = REPO_ROOT / "assets" / "manual_lane" / "prompts"
TEXT_FILE = "manual_lane_channel.json"
TEXT_KEYS = ("fans_name", "channel_entities", "listen_name_examples", "cover_expression_rule", "title_name_forms",
             "title_name_note", "fans_emote_id", "picture_body_hint", "picture_face_hint", "editor_nicknames")


class ChannelTextError(ValueError):
    """manual_lane_channel.json is missing, malformed, or lacks a key."""


@lru_cache(maxsize=1)
def profile() -> ChannelProfile:
    return load_channel_profile(REPO_ROOT)


@lru_cache(maxsize=1)
def text() -> dict[str, Any]:
    """The channel's own sentences for the lane's prompts (profiles/<id>/manual_lane_channel.json)."""
    path = profile().manifest_path.parent / TEXT_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ChannelTextError(f"{path}: {type(exc).__name__}: {exc}") from exc
    missing = [k for k in TEXT_KEYS if k not in doc]
    if missing:
        raise ChannelTextError(f"{path}: missing {missing}")
    return doc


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


PROFILE_ID = profile().profile_id             # the active channel; tools on the media host are started with it
HOST = profile().display_name                 # how the host is named in prompts and process notes
HOST_LABEL = profile().host_speaker_label     # the speaker label of the host's lines
ASSETS = profile().asset_root                 # the channel's asset directory (persona, glossary, title style, fonts ...)
ASSETS_REL = ASSETS.relative_to(REPO_ROOT).as_posix()


def asset(name: str) -> Path:
    return ASSETS / name


def name_table(name: str) -> Path:
    """The channel's name tables (proper_nouns.json, mishearing_pairs.json): beside the channel's spelling table when its
    profile has one (the default channel's predate the profile split and sit in assets/manual_lane), else in the
    channel's own asset directory.  Never another channel's: a clip of one channel must not be written with another
    channel's names (owner)."""
    table = profile().spelling_table_path
    return (table.parent if table is not None else ASSETS) / name


def prompt_fields() -> dict[str, str]:
    doc = text()
    fans = str(doc["fans_name"]).strip()
    glossary = str(doc.get("blind_read_glossary") or "").strip()
    return {"host": HOST, "fans_name": str(doc["fans_name"]),
            "fans_blind_note": f"，也知道 {fans} 是{HOST}粉丝名" if fans else "",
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
