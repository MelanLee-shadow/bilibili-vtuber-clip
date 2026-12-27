"""The archive description the uploader submits, and the one a package must carry to match it.

Split out of scripts/authorized_upload so the manual lane renders the same bytes without importing the whole
uploader; authorized_upload re-exports every name for its existing callers."""
from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from src.autoslice.text.audience_text import assert_audience_text
from src.autoslice.channel_envelope import append_description_extra, publish_description_for_title

# 所有频道共用的默认项目出处行（自愿致谢，非许可条件，详见 profiles/SETUP.md）。
# 频道自己的简介由 _channel_lines() 提供；ATTRIBUTION_HEAD 用于识别历史封包与已发布稿件的出处行。
ATTRIBUTION_HEAD = "本切片由 bilibili-vtuber-clip 项目提供"
PROJECT_ATTRIBUTION_LINE = ATTRIBUTION_HEAD + "：https://github.com/MelanLee-shadow/bilibili-vtuber-clip"
ATTRIBUTION_POSITION = "tail"
SUBMISSION_DESCRIPTION = (
    "李豆沙个人主页：https://space.bilibili.com/1703797642\n"
    "李豆沙直播间：https://live.bilibili.com/22966160\n\n"
    + PROJECT_ATTRIBUTION_LINE
)
# The repost source of the archives the pipeline posted before (as reposts, copyright 2).  Bilibili's
# public/member archive surfaces show a reposted archive's source as the first line of its description; biliup's
# APP submission sends only the lines above.  That deterministic server-side projection is not metadata drift.
# An archive posted since (copyright 3, no declared type: docs/pipeline/90-publish.md) has no source and no such
# line; the published reposts keep theirs.
EXPECTED_SOURCE = "https://live.bilibili.com/"


def _channel_lines() -> list[str] | None:
    """The active channel's own description lines alongside the attribution line (its ``upload_description`` asset,
    ``{"lines": [...]}``).  None for the default channel without that asset (the lines above are its own); any other
    channel without it gets no lines, never another channel's homepage and room."""
    import json
    import os
    from pathlib import Path

    from src.autoslice.channel_profile import DEFAULT_CHANNEL_PROFILE_ID, load_channel_profile

    channel = load_channel_profile(Path(__file__).resolve().parents[2])
    if "upload_description" in channel.asset_files:
        raw = json.loads(channel.asset_file("upload_description").read_text(encoding="utf-8"))
        return [str(line) for line in raw["lines"]]
    if channel.profile_id == DEFAULT_CHANNEL_PROFILE_ID:
        return None
    given = os.environ.get("AUTOSLICE_UPLOAD_DESC", "").strip()   # a deployer's own lines, as the public tree reads them
    return [given] if given else []


def is_attribution_line(line: str) -> bool:
    return line.startswith(ATTRIBUTION_HEAD)


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _join_attribution(body: str, line: str | None, position: str, separator: str | None = None) -> str:
    clean_body = _normalize_newlines(body).strip("\n")
    if line is None:
        return clean_body
    if not clean_body:
        return line
    sep = separator if separator else ("\n\n" if position == "tail" else "\n")
    if position == "tail":
        return f"{clean_body}{sep}{line}"
    return f"{line}{sep}{clean_body}"


_LINES = _channel_lines()
if _LINES is not None:
    _body_lines = [line for line in _LINES if not is_attribution_line(line.strip())]
    SUBMISSION_DESCRIPTION = _join_attribution("\n".join(_body_lines), PROJECT_ATTRIBUTION_LINE, ATTRIBUTION_POSITION)
DEFAULT_DESCRIPTION = SUBMISSION_DESCRIPTION     # a new archive's description as its public page shows it
assert_audience_text(DEFAULT_DESCRIPTION, surface="description")




SITE_DOMAINS = ("bilibili.com", "b23.tv")
ALLOWED_ATTRIBUTION_URLS: tuple[str, ...] = ("https://github.com/MelanLee-shadow/bilibili-vtuber-clip",)
_URL = re.compile(r"(?i)(?:https?://|www\.)[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+"
                  r"|(?<![A-Za-z0-9.-])(?:[a-z0-9-]+\.)+[a-z]{2,}/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]*")
_SCHEME_RE = re.compile(r"(?i)^[a-z][a-z0-9+.-]*://")


def _split_url(url: str):
    return urlsplit(url if _SCHEME_RE.match(url) else "//" + url)


def _is_allowed_attribution_url(raw_url: str, parsed) -> bool:
    if not ALLOWED_ATTRIBUTION_URLS:
        return False
    if "?" in raw_url or "#" in raw_url:
        return False
    if parsed.scheme.lower() not in ("", "http", "https"):
        return False
    if ":" in (parsed.netloc or "") or parsed.username is not None or parsed.password is not None:
        return False
    if parsed.query or parsed.fragment:
        return False
    host = (parsed.hostname or "").lower()
    path = parsed.path.removesuffix("/").lower()
    for allowed in ALLOWED_ATTRIBUTION_URLS:
        ref = _split_url(allowed)
        if host == (ref.hostname or "").lower() and path == ref.path.removesuffix("/").lower():
            return True
    return False


def foreign_urls(text: str) -> list[str]:
    """The URLs in `text` that are not on Bilibili's own domains (bilibili.com, b23.tv and their subdomains)
    or in `ALLOWED_ATTRIBUTION_URLS`."""
    found = []
    for match in _URL.finditer(text):
        raw_url = match.group(0)
        url = raw_url.rstrip(".,;:!?)'")
        try:
            parsed = _split_url(url)
            _ = parsed.port
        except ValueError:
            found.append(url)
            continue
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if (
            scheme in ("", "http", "https")
            and parsed.username is None
            and parsed.password is None
            and any(host == domain or host.endswith("." + domain) for domain in SITE_DOMAINS)
        ):
            continue
        if _is_allowed_attribution_url(raw_url, parsed):
            continue
        found.append(url)
    return found


def _split_attribution(text: str) -> tuple[str | None, str | None, str, str]:
    """Return ``(position, attribution_line, separator, body)`` for a description without repost source line."""
    rest = _normalize_newlines(text).strip("\n")
    if not rest:
        return None, None, "", ""
    primary_pos: str | None = None
    primary_line: str | None = None
    primary_sep = ""

    while rest:
        head, nl, after = rest.partition("\n")
        if not is_attribution_line(head.strip()):
            break
        clean_head = head.strip()
        if not nl:
            if primary_pos is None:
                default_sep = "\n\n" if ATTRIBUTION_POSITION == "tail" else "\n"
                return ATTRIBUTION_POSITION, clean_head, default_sep, ""
            return primary_pos, primary_line, primary_sep, ""
        if primary_pos is None:
            sep_len = 1 + (len(after) - len(after.lstrip("\n")))
            primary_pos, primary_line, primary_sep = "head", clean_head, "\n" * sep_len
        rest = after.lstrip("\n")

    while rest:
        before, nl, tail = rest.rpartition("\n")
        if not nl or not is_attribution_line(tail.strip()):
            break
        clean_tail = tail.strip()
        if primary_pos is None:
            sep_len = 1 + (len(before) - len(before.rstrip("\n")))
            primary_pos, primary_line, primary_sep = "tail", clean_tail, "\n" * sep_len
        rest = before.rstrip("\n")

    return primary_pos, primary_line, primary_sep, rest.strip("\n")


def with_current_attribution(description: str) -> str:
    """`description` for a NEW archive: its attribution line, whichever wording or position it was written with,
    is updated to the current line and position.  Nothing else is touched."""
    pos, _line, _sep, body = _split_attribution(description)
    return _join_attribution(body, PROJECT_ATTRIBUTION_LINE, ATTRIBUTION_POSITION) if pos is not None else description


def with_live_attribution(description: str, live: str) -> str:
    """`description` for an edit of a PUBLISHED archive whose description is `live`: the archive keeps the attribution line,
    position, and separator it was published with (what is online stays as it was); the rest is the package's.  An archive
    with no attribution line online has none: the package's is dropped, the online text stays without one."""
    pkg_pos, _pkg_line, _pkg_sep, pkg_body = _split_attribution(description)
    if pkg_pos is None:
        return description
    live_pos, live_line, live_sep, _live_body = _split_attribution(without_source_line(live))
    if live_pos is None:
        return pkg_body
    return _join_attribution(pkg_body, live_line, live_pos, live_sep)


def with_source_line(description: str, source: str) -> str:
    """`description` as Bilibili's surfaces show it for an archive whose repost source is `source` ("": the archive
    declared none, nothing is put ahead)."""
    return f"{source}\n{description}" if source else description


def without_source_line(description: str) -> str:
    """`description` as it is submitted: without the leading source line a description written for a reposted
    archive carries (sent along on a first submission, it showed twice: 11-15 to 11-18)."""
    norm = _normalize_newlines(description)
    head = EXPECTED_SOURCE + "\n"
    return norm[len(head):] if norm.startswith(head) else description


def description_for_title(
    title: str, *, submission: bool = False, extra: str | Sequence[str] | None = None, source: str = ""
) -> str:
    """Archive description = channel lines + the title partners' related lines.

    ``source`` is the repost source of the archive the description is for: "" for a new archive (posted without a
    declared type) and for one published that way; a same-BV repair of an archive published as a repost passes that
    archive's own source, whose line stays ahead of the description as the public page shows it.  ``submission``
    gives what is sent on a first submission, which never carries that line.

    ``extra`` (finished-media review lane ``description_extra``: a string, or a
    list of strings that each take one line) is appended after the
    related-streamer lines; ``None`` leaves the description byte-identical.
    """
    if ATTRIBUTION_POSITION == "tail":
        _, attr_line, _sep, body = _split_attribution(SUBMISSION_DESCRIPTION if submission else DEFAULT_DESCRIPTION)
        body = publish_description_for_title(body, title).lstrip("\n") if not body else publish_description_for_title(body, title)
        body = append_description_extra(body, extra).lstrip("\n") if not body else append_description_extra(body, extra)
        description = _join_attribution(body, attr_line, "tail")
        return description if submission else with_source_line(description, source)
    description = publish_description_for_title(
        SUBMISSION_DESCRIPTION if submission else with_source_line(DEFAULT_DESCRIPTION, source), title
    )
    return append_description_extra(description, extra)
