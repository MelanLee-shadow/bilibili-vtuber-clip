"""The archive description the uploader submits, and the one a package must carry to match it.

Split out of scripts/authorized_upload so the manual lane renders the same bytes without importing the whole
uploader; authorized_upload re-exports every name for its existing callers."""
from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from src.autoslice.text.audience_text import assert_audience_text
from src.autoslice.channel_envelope import append_description_extra, publish_description_for_title


ATTRIBUTION_HEAD = "本切片由 bilibili-vtuber-clip 项目提供"
PROJECT_ATTRIBUTION_LINE = ATTRIBUTION_HEAD + "，介绍视频：BV1gomoz7EcC（av117800450398239）"
SUBMISSION_DESCRIPTION = (
    PROJECT_ATTRIBUTION_LINE + "\n"
    "李豆沙个人主页：https://space.bilibili.com/1703797642\n"
    "李豆沙直播间：https://live.bilibili.com/22966160"
)
# The repost source of the archives the pipeline posted before (as reposts, copyright 2).  Bilibili's
# public/member archive surfaces show a reposted archive's source as the first line of its description; biliup's
# APP submission sends only the lines above.  That deterministic server-side projection is not metadata drift.
# An archive posted since (copyright 3, no declared type: docs/pipeline/90-publish.md) has no source and no such
# line; the published reposts keep theirs.
EXPECTED_SOURCE = "https://live.bilibili.com/"


def _channel_lines() -> list[str] | None:
    """The active channel's own description lines after the attribution line (its ``upload_description`` asset,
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


_LINES = _channel_lines()
if _LINES is not None:
    SUBMISSION_DESCRIPTION = "\n".join([PROJECT_ATTRIBUTION_LINE, *_LINES])
DEFAULT_DESCRIPTION = SUBMISSION_DESCRIPTION     # a new archive's description as its public page shows it
assert_audience_text(DEFAULT_DESCRIPTION, surface="description")


SITE_DOMAINS = ("bilibili.com", "b23.tv")
_URL = re.compile(r"(?i)(?:https?://|www\.)[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+"
                  r"|(?<![A-Za-z0-9.-])(?:[a-z0-9-]+\.)+[a-z]{2,}/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]*")


def foreign_urls(text: str) -> list[str]:
    """The URLs in `text` that are not on Bilibili's own domains (bilibili.com, b23.tv and their subdomains)."""
    found = []
    for match in _URL.finditer(text):
        url = match.group(0).rstrip(".,;:!?)'")
        host = (urlsplit(url if "//" in url else "//" + url).hostname or "").lower()
        if not any(host == domain or host.endswith("." + domain) for domain in SITE_DOMAINS):
            found.append(url)
    return found


def is_attribution_line(line: str) -> bool:
    return line.startswith(ATTRIBUTION_HEAD)


def with_current_attribution(description: str) -> str:
    """`description` for a NEW archive: its leading attribution line, whichever wording it was written with (a package sealed
    before carries the older one, with a GitHub address), is the current line.  Nothing else is touched."""
    head, newline, rest = description.partition("\n")
    return PROJECT_ATTRIBUTION_LINE + newline + rest if is_attribution_line(head) else description


def with_live_attribution(description: str, live: str) -> str:
    """`description` for an edit of a PUBLISHED archive whose description is `live`: the archive keeps the attribution line it
    was published with (what is online stays as it was); the rest is the package's.  An archive with no attribution line
    online has none: the package's is dropped, the first line online stays what it was."""
    live_head = without_source_line(live).partition("\n")[0]
    head, newline, rest = description.partition("\n")
    if not is_attribution_line(head):
        return description
    return live_head + newline + rest if is_attribution_line(live_head) else rest


def with_source_line(description: str, source: str) -> str:
    """`description` as Bilibili's surfaces show it for an archive whose repost source is `source` ("": the archive
    declared none, nothing is put ahead)."""
    return f"{source}\n{description}" if source else description


def without_source_line(description: str) -> str:
    """`description` as it is submitted: without the leading source line a description written for a reposted
    archive carries (sent along on a first submission, it showed twice: 11-15 to 11-18)."""
    head = EXPECTED_SOURCE + "\n"
    return description[len(head):] if description.startswith(head) else description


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
    description = publish_description_for_title(
        SUBMISSION_DESCRIPTION if submission else with_source_line(DEFAULT_DESCRIPTION, source), title
    )
    return append_description_extra(description, extra)
