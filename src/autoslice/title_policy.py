"""Profile-owned deterministic title gates and selection-hook binding."""
# 对应要求编号 U64（整条标题 ≤80 字；正文 ≤49 字这一半目前没有代码门），文字见 docs/pipeline/60-title.md 本步要求。

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Mapping, Sequence

from src.autoslice.channel_envelope import (
    accepted_talk_title_prefix,
    ensure_talk_title,
    talk_title_body,
)
from src.autoslice.channel_profile import load_channel_profile


TITLE_POLICY_SCHEMA = "vtuber-slice.title-policy.v1"
REPO_ROOT = Path(__file__).resolve().parents[2]
CHANNEL_PROFILE = load_channel_profile(REPO_ROOT)


class TitlePolicyError(ValueError):
    pass


def _load_title_policy() -> Mapping[str, object]:
    path = CHANNEL_PROFILE.asset_file("title_policy")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TitlePolicyError(f"cannot read title policy {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise TitlePolicyError("title policy must be an object")
    expected = {
        "schema_version",
        "banned_hype_words",
        "suffix_only_hype_words",
        "banned_filler_words",
        "banned_regexes",
        "min_length",
        "max_length",
        "platform_max_length",
        "max_attempts",
        "generic_hook_words",
        "meaningless_particles",
    }
    if set(payload) != expected:
        raise TitlePolicyError(
            "title policy keys mismatch: "
            f"missing={sorted(expected - set(payload))}, "
            f"unknown={sorted(set(payload) - expected)}"
        )
    if payload.get("schema_version") != TITLE_POLICY_SCHEMA:
        raise TitlePolicyError(f"unsupported title policy schema {payload.get('schema_version')!r}")
    return payload


def _strings(payload: Mapping[str, object], key: str) -> tuple[str, ...]:
    values = payload.get(key)
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not value for value in values
    ):
        raise TitlePolicyError(f"title policy {key} must be a non-empty string list")
    if len(values) != len(set(values)):
        raise TitlePolicyError(f"title policy {key} must not contain duplicates")
    return tuple(values)


def _positive_int(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise TitlePolicyError(f"title policy {key} must be a positive integer")
    return value


_POLICY = _load_title_policy()
_TITLE_BANNED_HYPE_WORDS = _strings(_POLICY, "banned_hype_words")
_TITLE_SUFFIX_ONLY_HYPE_WORDS = _strings(_POLICY, "suffix_only_hype_words")
_TITLE_BANNED_FILLER_WORDS = _strings(_POLICY, "banned_filler_words")
_TITLE_BANNED_REGEXES = tuple(
    re.compile(pattern) for pattern in _strings(_POLICY, "banned_regexes")
)
_TITLE_BANNED_SUFFIX_RE = re.compile(
    "到(?:" + "|".join(_TITLE_BANNED_HYPE_WORDS + _TITLE_SUFFIX_ONLY_HYPE_WORDS) + ")"
)


_TITLE_MIN_LEN = _positive_int(_POLICY, "min_length")
_TITLE_MAX_LEN = _positive_int(_POLICY, "max_length")
_TITLE_PLATFORM_MAX_LEN = _positive_int(_POLICY, "platform_max_length")
if _TITLE_MIN_LEN > _TITLE_MAX_LEN:
    raise TitlePolicyError("title policy min_length exceeds max_length")
if _TITLE_MAX_LEN > _TITLE_PLATFORM_MAX_LEN:
    raise TitlePolicyError("title policy max_length exceeds platform_max_length")

_TITLE_MARK_PAIRS = {
    "（": "）",
    "(": ")",
    "【": "】",
    "[": "]",
    "《": "》",
    "“": "”",
    "‘": "’",
}
_TITLE_MARK_OPENERS = frozenset(_TITLE_MARK_PAIRS)
_TITLE_MARK_CLOSERS = frozenset(_TITLE_MARK_PAIRS.values())


_TITLE_WORK_NAME_RE = re.compile(r"《[^《》]*》")


def _title_wording(title: str) -> str:
    """The title with the names of works in 《》 emptied.  The vocabulary bans are about the editor's wording; a
    work's name (《秒速5厘米》) is not the editor's wording, so every consumer checks the bans on this text."""
    return _TITLE_WORK_NAME_RE.sub("《》", title)


def _title_policy_violations(title: str) -> list[str]:
    """Return deterministic policy codes tripped by an automatic title."""

    violations: list[str] = []
    wording = _title_wording(title)
    if _TITLE_BANNED_SUFFIX_RE.search(wording):
        violations.append("banned_universal_suffix")
    if any(word in wording for word in _TITLE_BANNED_HYPE_WORDS):
        violations.append("banned_hype_word")
    if any(word in wording for word in _TITLE_BANNED_FILLER_WORDS):
        violations.append("banned_filler_word")
    if any(pattern.search(wording) for pattern in _TITLE_BANNED_REGEXES):
        violations.append("banned_filler_word")
    stack: list[str] = []
    for char in title:
        if char in _TITLE_MARK_OPENERS:
            stack.append(char)
            continue
        if char not in _TITLE_MARK_CLOSERS:
            continue
        if not stack or _TITLE_MARK_PAIRS[stack[-1]] != char:
            violations.append("unbalanced_title_marks")
            break
        stack.pop()
    else:
        if stack:
            violations.append("unbalanced_title_marks")
    return violations


GATE_HEADING = "## 发布前代码会查的几条"
_ONE_LETTER_AFTER = re.compile(r"^(.)\[一-鿿\]$")     # a banned pattern written as 「X」加一个字


def gate_section() -> str:
    """The hard gates the publish path runs on a talk title, rendered for the writer from this policy (the numbers and
    words are the profile's; the writer's prompt carries this section right after the writing method)."""
    def pattern_text(pattern: re.Pattern[str]) -> str:
        found = _ONE_LETTER_AFTER.match(pattern.pattern)
        if found is None:
            raise TitlePolicyError(f"title policy banned_regexes {pattern.pattern!r} has no wording for the writer")
        return f"「{found.group(1)}」加一个字"

    words = "、".join([*_TITLE_BANNED_HYPE_WORDS, *_TITLE_BANNED_FILLER_WORDS, *map(pattern_text, _TITLE_BANNED_REGEXES)])
    suffixes = "".join(f"「X到{word}」" for word in _TITLE_SUFFIX_ONLY_HYPE_WORDS)
    return "\n".join([
        GATE_HEADING,
        f"- 标题正文（不含前缀）不超过 {_TITLE_MAX_LEN} 个字，连前缀不少于 {_TITLE_MIN_LEN} 个字。前缀由脚本加，正文里不写。",
        f"- 不用这些词：{words}；不用{suffixes}这类万能后缀。",
        "- 引号、书名号要成对。",
    ])


def publish_title_lane(title: str, *, explicit_lane: str | None = None) -> str:
    """Return the deterministic talk/song lane for one publish title."""

    if explicit_lane not in (None, "talk", "song"):
        raise TitlePolicyError(f"unsupported publish title lane {explicit_lane!r}")
    if explicit_lane is not None:
        return explicit_lane
    return (
        "song" if str(title or "").strip().startswith(CHANNEL_PROFILE.song_title_prefix) else "talk"
    )


_SONG_NAME_IN_TITLE_RX = re.compile(r"《([^《》]{1,80})》")


def _ensure_title_prefix(title: str, partners: Sequence[str] | None = None) -> str:
    """Script-rendered talk prefix; see ``channel_envelope.ensure_talk_title``."""

    return ensure_talk_title(title, partners)


def canonicalize_publish_title(
    title: str, *, lane: str | None = None, partners: Sequence[str] | None = None
) -> str:
    """Apply only the channel-owned archive envelope.

    A human title owns its body, not the Bilibili archive envelope. Talk titles
    always carry an accepted talk prefix (``【李豆沙】`` or ``【李豆沙×对方】``):
    a declared prefix is kept and the plain prefix added only when none is
    present, unless the generator passes its structured ``partners``; then the
    prefix is re-rendered from them. Song titles always collapse to the catalog
    form ``【李豆沙】豆沙歌，《歌名》``. The function never rewrites a body.
    """

    stripped = str(title or "").strip()
    from src.autoslice.text.audience_text import assert_audience_text
    assert_audience_text(stripped, surface='title')
    resolved_lane = publish_title_lane(stripped, explicit_lane=lane)
    if resolved_lane == "talk":
        return _ensure_title_prefix(stripped, partners)
    match = _SONG_NAME_IN_TITLE_RX.search(stripped)
    if match is None:
        return stripped
    return f"{CHANNEL_PROFILE.song_title_prefix}《{match.group(1)}》"


def publish_title_length_violations(title: str, *, lane: str) -> list[str]:
    """The single length gate (维护者: the prefix is not in the body cap).

    Talk: ``max_length`` bounds only the text after the accepted talk prefix
    (``accepted_talk_title_prefix``; the whole text when none).  ``min_length``
    keeps bounding the whole title: 维护者's decision concerned the cap only.  Song
    titles are the fixed catalog form, so they keep the whole-title bounds.  The
    whole title, prefix included, must also fit the platform cap.
    """

    stripped = str(title or "").strip()
    capped = talk_title_body(stripped) if lane == "talk" else stripped
    codes: list[str] = []
    if len(stripped) < _TITLE_MIN_LEN or len(capped) > _TITLE_MAX_LEN:
        codes.append("publish_title_length_out_of_bounds")
    if len(stripped) > _TITLE_PLATFORM_MAX_LEN:
        codes.append("publish_title_platform_length_exceeded")
    return codes


def publish_title_policy_violations(
    title: str,
    *,
    lane: str | None = None,
    enforce_automatic_style: bool = False,
) -> list[str]:
    """Validate the final archive title shared by every producer/uploader path."""

    raw = str(title or "")
    stripped = raw.strip()
    resolved_lane = publish_title_lane(stripped, explicit_lane=lane)
    violations: list[str] = []
    if not stripped:
        return ["publish_title_empty"]
    if raw != stripped:
        violations.append("publish_title_outer_whitespace")
    violations.extend(publish_title_length_violations(stripped, lane=resolved_lane))
    if resolved_lane == "talk":
        if accepted_talk_title_prefix(stripped) is None:
            violations.append("talk_title_prefix_missing")
        if stripped.startswith(CHANNEL_PROFILE.song_title_prefix):
            violations.append("talk_title_uses_song_prefix")
    else:
        expected = canonicalize_publish_title(stripped, lane="song")
        song_body = stripped[len(CHANNEL_PROFILE.song_title_prefix) :]
        if (
            not stripped.startswith(CHANNEL_PROFILE.song_title_prefix)
            or _SONG_NAME_IN_TITLE_RX.fullmatch(song_body) is None
            or stripped != expected
        ):
            violations.append("song_catalog_title_not_exact")
    structural = [
        code
        for code in _title_policy_violations(stripped)
        if code == "unbalanced_title_marks" or enforce_automatic_style
    ]
    violations.extend(code for code in structural if code not in violations)
    return violations
