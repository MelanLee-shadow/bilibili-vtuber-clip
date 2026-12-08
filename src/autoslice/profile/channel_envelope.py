"""搬自旧模块 autoslice.channel_envelope：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/profile.json)。"""

from __future__ import annotations
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from .channel_profile import load_channel_profile


REPO_ROOT = Path(__file__).resolve().parents[3]


CHANNEL_PROFILE = load_channel_profile(REPO_ROOT)


ENVELOPE_OPENER = "【"


ENVELOPE_CLOSER = "】"


PAIR_SEPARATOR = "×"


_TALK_PREFIX = CHANNEL_PROFILE.talk_title_prefix


_BRACKETED = (
    len(_TALK_PREFIX) >= len(ENVELOPE_OPENER) + len(ENVELOPE_CLOSER) + 1
    and _TALK_PREFIX.startswith(ENVELOPE_OPENER)
    and _TALK_PREFIX.endswith(ENVELOPE_CLOSER)
)


HOST_NAME = (
    _TALK_PREFIX[len(ENVELOPE_OPENER) : -len(ENVELOPE_CLOSER)] if _BRACKETED else _TALK_PREFIX
)


# Every name the host goes by (the prefix name, the display and short names): none of them is ever a partner
# (sumi 2010-05-15: prefix 礼墨Sumi, prompts 礼墨 -> the model listed 礼墨 on stage and got 【礼墨Sumi×礼墨】).
HOST_NAMES = frozenset({HOST_NAME, CHANNEL_PROFILE.display_name, CHANNEL_PROFILE.short_name} - {""})


_BANNED = re.escape(ENVELOPE_OPENER + ENVELOPE_CLOSER + PAIR_SEPARATOR)


_PARTNER_PATTERN = rf"[^{_BANNED}\s](?:[^{_BANNED}]*[^{_BANNED}\s])?"


_PARTNER_RX = re.compile(_PARTNER_PATTERN)


_TALK_PREFIX_RX = (
    re.compile(
        re.escape(_TALK_PREFIX[: -len(ENVELOPE_CLOSER)])
        + "(?:"
        + re.escape(PAIR_SEPARATOR)
        + _PARTNER_PATTERN
        + ")*"
        + re.escape(ENVELOPE_CLOSER)
    )
    if _BRACKETED
    else re.compile(re.escape(_TALK_PREFIX))
)


_HOMEPAGE_RX = re.compile(r"https://space\.bilibili\.com/[1-9][0-9]{0,31}")


class EnvelopeError(ValueError):
    """A value outside the envelope definition's domain."""


@dataclass(frozen=True)
class TalkTitleEnvelope:
    prefix: str
    partners: tuple[str, ...]
    body: str


@dataclass(frozen=True)
class RelatedStreamer:
    canonical: str
    homepage: str


def _partner_tuple_problem(partners: Sequence[str]) -> str | None:
    values = tuple(partners)
    if values and not _BRACKETED:
        return "TALK_PARTNER_UNSUPPORTED_BY_PROFILE_PREFIX"
    for value in values:
        if not isinstance(value, str) or _PARTNER_RX.fullmatch(value) is None:
            return "TALK_PARTNER_INVALID"
        if value in HOST_NAMES:
            return "TALK_PARTNER_IS_HOST"
    if len(set(values)) != len(values):
        return "TALK_PARTNER_DUPLICATE"
    return None


def render_talk_title_prefix(partners: Sequence[str] = ()) -> str:
    """Render the talk prefix for an ordered partner tuple (host always first)."""

    values = tuple(partners)
    problem = _partner_tuple_problem(values)
    if problem is not None:
        raise EnvelopeError(problem)
    if not values:
        return _TALK_PREFIX
    return (
        _TALK_PREFIX[: -len(ENVELOPE_CLOSER)]
        + "".join(PAIR_SEPARATOR + value for value in values)
        + ENVELOPE_CLOSER
    )


def parse_talk_title(title: object) -> TalkTitleEnvelope | None:
    """Invert ``render_talk_title_prefix``; None when ``title`` has no prefix in its range."""

    text = str(title or "")
    match = _TALK_PREFIX_RX.match(text)
    if match is None:
        return None
    prefix = match.group(0)
    inner = prefix[len(_TALK_PREFIX) - len(ENVELOPE_CLOSER) : -len(ENVELOPE_CLOSER)] if _BRACKETED else ""
    partners = tuple(inner.split(PAIR_SEPARATOR)[1:]) if inner else ()
    if _partner_tuple_problem(partners) is not None or render_talk_title_prefix(partners) != prefix:
        return None
    return TalkTitleEnvelope(prefix=prefix, partners=partners, body=text[len(prefix) :])


def render_talk_title(body: str, partners: Sequence[str] = ()) -> str:
    return render_talk_title_prefix(partners) + str(body)


def load_related_streamers(path: Path | None = None) -> dict[str, RelatedStreamer]:
    """Structured partner registry: reviewed accounts with an official homepage."""

    from .streamer_registry_crawler import load_source_config, reviewed_account_records

    config = load_source_config(path or CHANNEL_PROFILE.asset_file("streamer_registry_sources"))
    registry: dict[str, RelatedStreamer] = {}
    for row in reviewed_account_records(config):
        canonical = str(row["canonical"])
        homepage = str(row["homepage"])
        if _PARTNER_RX.fullmatch(canonical) is None or _HOMEPAGE_RX.fullmatch(homepage) is None:
            continue
        registry.setdefault(canonical, RelatedStreamer(canonical=canonical, homepage=homepage))
    return registry


def resolve_partners(
    partners: Sequence[str], *, registry: Mapping[str, RelatedStreamer] | None = None
) -> tuple[RelatedStreamer, ...]:
    values = tuple(partners)
    problem = _partner_tuple_problem(values)
    if problem is not None:
        raise EnvelopeError(problem)
    if not values:
        return ()
    known = load_related_streamers() if registry is None else registry
    missing = [value for value in values if value not in known]
    if missing:
        raise EnvelopeError("TALK_PARTNER_UNRESOLVED:" + ",".join(missing))
    return tuple(known[value] for value in values)


def talk_envelope_violations(
    title: object,
    *,
    expected_partners: Sequence[str] | None = None,
    registry: Mapping[str, RelatedStreamer] | None = None,
) -> list[str]:
    """Check one talk title against the structured partner list.

    ``expected_partners`` is the generator's structured list (automatic clips);
    ``None`` means the title's own accepted prefix is the deliverer's explicit
    declaration (manual/reaction entries).  Every partner must resolve to the
    structured registry so the description can render its homepage link.
    The title gate reports a missing/malformed prefix separately.
    """

    envelope = parse_talk_title(str(title or "").strip())
    if envelope is None:
        return []
    violations: list[str] = []
    if expected_partners is not None and envelope.partners != tuple(expected_partners):
        violations.append("talk_title_partners_mismatch")
    try:
        resolve_partners(envelope.partners, registry=registry)
    except EnvelopeError:
        violations.append("talk_partner_unresolved")
    return violations
