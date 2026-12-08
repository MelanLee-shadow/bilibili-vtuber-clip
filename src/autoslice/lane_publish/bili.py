"""Everything that talks to Bilibili: biliup for the media, the creator-centre calls (bilibili_member_api) for edits and the
collection, and the public pages for reading back.  Three seams a test replaces: FETCH (one public GET), RUN (one biliup
process), SESSION (the creator-centre session)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from src.autoslice.authorized_upload_recovery_cli import _complete_response_payload
from src.autoslice.net.bilibili_member_api import BiliSession

from .common import Config, Refused, REFUSED, archive_policy_problem

VIEW = "https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
TAGS = "https://api.bilibili.com/x/tag/archive/tags?bvid={bvid}"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
BVID = re.compile(r'"?bvid"?: String\("(BV[0-9A-Za-z]{10})"\)')     # biliup's debug print of the submit answer
_FRAME = r"(ResponseData[ \t]*\{[ \t]*code:[ \t]*(-?\d+)(?=[ \t,}])[^\r\n]*\})"
_PREFIX = (r"(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?[ \t]+)?"
           r"(?:(?:TRACE|DEBUG|INFO|WARN|ERROR)[ \t]+)?biliup::uploader::bilibili:[ \t]*"
           r"(?:crates/[\w./-]+\.rs:\d+:[ \t]*)?")
RESPONSE = re.compile(r"^[ \t]*(?:" + _PREFIX + r")?" + _FRAME + r"[ \t]*$", re.MULTILINE)
RESPONSE_ECHO = re.compile(r"^[ \t]*Error:[ \t]*" + _FRAME + r"[ \t]*$", re.MULTILINE)
# a line that sets out to be a response, complete or not; the word inside a file name or title on another line is not one
RESPONSE_LINE = re.compile(r"^[ \t]*(?:(?:" + _PREFIX + r")?|Error:[ \t]*)ResponseData\b", re.MULTILINE)


def _fetch(url: str) -> dict[str, Any]:
    """One public read, with the upload account's login cookie: from a server, Bilibili answers an anonymous read with HTTP
    412 (2010-05-15, the first real run: the BV was posted, the read-back was refused).  The cookie goes in the header only."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com/"})
    request.add_unredirected_header("Cookie", BiliSession(cookie_path=Config.load().cookies).cookie_header)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def _run(argv: list[str], *, cwd: Path, log: Path, timeout: float) -> int:
    with log.open("ab") as out:
        return subprocess.run(argv, cwd=str(cwd), stdout=out, stderr=subprocess.STDOUT, timeout=timeout, check=False).returncode


FETCH: Callable[[str], dict[str, Any]] = _fetch
RUN: Callable[..., int] = _run


def session(config: Config) -> BiliSession:
    return BiliSession(cookie_path=config.cookies, biliup_cookie_path=config.cookies, biliup_bin=config.biliup_bin)


SESSION: Callable[[Config], BiliSession] = session


NAV = "https://api.bilibili.com/x/web-interface/nav"


def account_mid(config: Config) -> int:
    """The upload account's own uid, as the login answers it: our own earlier uploads are not other people's clips."""
    data = SESSION(config).get(NAV).get("data") or {}
    mid = data.get("mid")
    if not data.get("isLogin") or type(mid) is not int or mid <= 0:
        raise Refused(REFUSED, "上传账号的登录态读不出 uid（nav 没有登录）：先 biliup login")
    return mid


def public_view(bvid: str) -> dict[str, Any] | None:
    """The public page's data (title, aid, cid, pages, ...), or None while it is not public (under review, or gone)."""
    payload = FETCH(VIEW.format(bvid=bvid))
    return payload.get("data") if payload.get("code") == 0 and isinstance(payload.get("data"), dict) else None


def public_tags(bvid: str) -> list[str]:
    payload = FETCH(TAGS.format(bvid=bvid))
    return [str(t.get("tag_name") or "") for t in payload.get("data") or [] if isinstance(t, dict) and t.get("tag_name")]


def _part_name_problem(title: str) -> str | None:
    """biliup names the single part after the file it is given, so the title has to be a file name."""
    if "/" in title or title.startswith(("-", ".")) or any(ord(c) < 32 for c in title):
        return "标题里有 / 、以 - 或 . 开头、或有控制字符"
    if len((title + ".mp4").encode("utf-8")) > 255:
        return "标题加 .mp4 超过 255 字节"
    return None


def upload(config: Config, *, video: Path, cover: Path, title: str, tags: list[str], desc: str, policy: Mapping[str, Any],
           log: Path, timeout: float = 1700) -> tuple[int | None, str | None, int | None]:
    """(biliup's return code, its BV, an explicit nonzero rejection code), posted with `policy`
    (the manifest's `publish_policy`: tid, copyright, source).  The part is a hard link `<title>.mp4` to the sealed video
    beside it (never a copy), removed afterwards."""
    if problem := _part_name_problem(title):
        raise Refused(REFUSED, f"标题当不了分 P 文件名：{problem}")
    if problem := archive_policy_problem(policy):
        raise Refused(REFUSED, f"投稿类型不成立：{problem}")
    holder = Path(tempfile.mkdtemp(prefix=".upload-", dir=video.parent))
    try:
        part = holder / f"{title}.mp4"
        part.hardlink_to(video)
        # --copyright is always given: biliup's own default is 1 (自制).  An archive without a declared type has no
        # source, and biliup sends an absent --source as the same empty string.
        argv = [str(config.biliup_bin), "-u", config.cookies.name, "upload", str(part), "--cover", str(cover),
                "--copyright", str(policy["copyright"]), *(["--source", policy["source"]] if policy["source"] else []),
                "--tid", str(policy["tid"]), "--title", title, "--tag", ",".join(tags), "--desc", desc, "--submit", "app"]
        try:
            offset = log.stat().st_size
        except FileNotFoundError:
            offset = 0
        except OSError:
            return None, None, None
        try:
            rc = RUN(argv, cwd=config.cookies.parent, log=log, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None, None, None
    finally:
        shutil.rmtree(holder, ignore_errors=True)
    try:
        with log.open("rb") as handle:
            handle.seek(offset)
            words = handle.read().decode("utf-8", errors="replace")
    except OSError:
        words = ""
    found = BVID.search(words)
    output = re.sub(r"\x1b\[[0-9;]*m", "", words)
    responses = list(RESPONSE.finditer(output))
    echoes = list(RESPONSE_ECHO.finditer(output))
    rejection = None
    if (responses and len(responses) + len(echoes) == len(RESPONSE_LINE.findall(output))
            and _complete_response_payload(responses[0].group(1))
            and all(item.group(1) == responses[0].group(1) for item in responses + echoes)):
        rejection = int(responses[0].group(2)) or None
    return rc, found.group(1) if found else None, rejection
