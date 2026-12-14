"""Channel-owned mechanical publish envelope: one definition, two outputs.

Authority: the channel's request; the title/cover skill's 「CP 名或 【李豆沙×对方】，简介附对方空间链接」.

Every mechanical envelope field is produced and checked here only:

* talk-title prefix — ``render_talk_title_prefix(partners)`` builds
  ``【host】`` or ``【host×p1×p2】`` from the selected profile's talk prefix;
  ``parse_talk_title(title)`` returns the partners again and accepts only that
  render's range (host first, U+00D7, partner non-empty without ``【】×`` or edge
  whitespace, no duplicate, never the host itself);
* description related-streamer lines — ``render_publish_description(base,
  partners)`` appends one ``相关主播：<canonical> <homepage>`` line per partner,
  resolved from the profile's structured streamer registry
  (``streamer_registry_sources`` ``reviewed_accounts``); ``parse_publish_description``
  inverts it and accepts only that render's range.

Both outputs take the same structured partner tuple, so ``parse(render(p)) == p``
holds for each, and title and description agree by construction.  Models and
people write only the free body; the envelope is rendered by this script.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


from .profile.channel_envelope import CHANNEL_PROFILE as CHANNEL_PROFILE, ENVELOPE_OPENER as ENVELOPE_OPENER, _TALK_PREFIX as _TALK_PREFIX, HOST_NAME as HOST_NAME, HOST_NAMES as HOST_NAMES, EnvelopeError as EnvelopeError, RelatedStreamer as RelatedStreamer, render_talk_title_prefix as render_talk_title_prefix, parse_talk_title as parse_talk_title, render_talk_title as render_talk_title, load_related_streamers as load_related_streamers, resolve_partners as resolve_partners, talk_envelope_violations as talk_envelope_violations  # noqa: F401


RELATED_STREAMER_LABEL = "相关主播："


def accepted_talk_title_prefix(title: object) -> str | None:
    envelope = parse_talk_title(title)
    return envelope.prefix if envelope is not None else None


def talk_title_partners(title: object) -> tuple[str, ...]:
    envelope = parse_talk_title(title)
    return envelope.partners if envelope is not None else ()


def talk_title_body(title: object) -> str:
    """The free body after an accepted talk prefix (the whole text when none)."""

    text = str(title or "")
    envelope = parse_talk_title(text)
    return envelope.body if envelope is not None else text


def ensure_talk_title(title: object, partners: Sequence[str] | None = None) -> str:
    """Generator entry: put the script-rendered prefix on a model/human title.

    ``partners=None`` keeps a declared (already accepted) prefix and only adds
    the plain prefix when none is present — the manual path, where the prefix a
    deliverer wrote is the declaration checked by ``talk_envelope_violations``.
    A partner tuple re-renders the prefix from that structured list, discarding
    any prefix the model wrote.  An invalid tuple falls back to the plain prefix,
    which the checker then reports as ``talk_title_partners_mismatch``.
    """

    stripped = str(title or "").strip()
    envelope = parse_talk_title(stripped)
    if partners is None:
        return stripped if envelope is not None else _TALK_PREFIX + stripped
    body = envelope.body if envelope is not None else stripped
    try:
        return render_talk_title(body, partners)
    except EnvelopeError:
        return _TALK_PREFIX + body


def render_related_streamer_lines(
    partners: Sequence[str], *, registry: Mapping[str, RelatedStreamer] | None = None
) -> tuple[str, ...]:
    return tuple(
        f"{RELATED_STREAMER_LABEL}{row.canonical} {row.homepage}"
        for row in resolve_partners(partners, registry=registry)
    )


def render_publish_description(
    base: str,
    partners: Sequence[str] = (),
    *,
    registry: Mapping[str, RelatedStreamer] | None = None,
) -> str:
    """Channel description plus one related-streamer line per partner."""

    lines = render_related_streamer_lines(partners, registry=registry)
    return "\n".join((base, *lines)) if lines else base


def publish_description_for_title(
    base: str, title: object, *, registry: Mapping[str, RelatedStreamer] | None = None
) -> str:
    """The description whose related-streamer lines come from the title's partners."""

    return render_publish_description(base, talk_title_partners(str(title or "").strip()), registry=registry)








DESCRIPTION_EXTRA_MAX_CHARS = 300


def description_extra_lines(extra: object) -> tuple[str, ...] | None:
    """The lines ``extra`` declares, or None when it is not a string / list of strings.

    The one definition of the shape, shared by render, validation and parse: a
    string is one line, a list/tuple is one line per item.  Item validity is
    not checked here.
    """

    if isinstance(extra, str):
        return (extra,)
    if isinstance(extra, (list, tuple)) and all(isinstance(item, str) for item in extra):
        return tuple(extra)
    return None


def description_extra_problems(extra: object) -> list[str]:
    """Problems with an extra description block; an empty list means valid.

    Every line gets the same audience-text prohibitions as the fixed description
    lines: non-empty, one line only, no control characters, no outer whitespace.
    A list must be non-empty and hold only strings, and the joined block must
    fit ``DESCRIPTION_EXTRA_MAX_CHARS``.
    """

    import unicodedata

    lines = description_extra_lines(extra)
    if lines is None:
        return ["DESCRIPTION_EXTRA_NOT_TEXT"]
    if not lines:
        return ["DESCRIPTION_EXTRA_EMPTY"]
    problems: list[str] = []
    for line in lines:
        if not line.strip():
            problems.append("DESCRIPTION_EXTRA_EMPTY")
        if line != line.strip():
            problems.append("DESCRIPTION_EXTRA_OUTER_WHITESPACE")
        if any(unicodedata.category(ch) in {"Cc", "Zl", "Zp"} for ch in line):
            problems.append("DESCRIPTION_EXTRA_CONTROL_OR_LINE_BREAK")
        try:
            from src.autoslice.text.audience_text import assert_audience_text

            assert_audience_text(line, surface="description")
        except Exception as exc:  # ContractRejection: internal disclosure forbidden
            problems.append(str(exc) or "DESCRIPTION_EXTRA_AUDIENCE_TEXT_REJECTED")
    if len("\n".join(lines)) > DESCRIPTION_EXTRA_MAX_CHARS:
        problems.append("DESCRIPTION_EXTRA_TOO_LONG")
    return list(dict.fromkeys(problems))


def append_description_extra(description: str, extra: object) -> str:
    """``description`` unchanged when ``extra`` is None; otherwise validated and appended."""

    if extra is None:
        return description
    problems = description_extra_problems(extra)
    if problems:
        raise EnvelopeError("DESCRIPTION_EXTRA_INVALID:" + ",".join(problems))
    return description + "\n" + "\n".join(description_extra_lines(extra) or ())
