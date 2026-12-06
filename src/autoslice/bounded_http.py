"""Bounded, credential-free HTTP for the project's public crawlers (moved out of timely_term_crawler so that the
manual lane can use the Bilibili search without importing the old pipeline: tests/manual_lane/import_boundary.json).

timely_term_crawler re-exports every name here; nothing about the client changed."""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import base64

# Anonymous visitor identity (buvid3/buvid4) that Bilibili web APIs require; no
# login cookie or credential file is ever read.
BILIBILI_VISITOR_SPI_ENDPOINT = "https://api.bilibili.com/x/frontend/finger/spi"
_VISITOR_TOKEN_RX = re.compile(r"[A-Za-z0-9_+/=.\-]{1,512}")
_VISITOR_RESPONSE_MAX_BYTES = 64 * 1024
_MAX_VISITOR_BOOTSTRAPS = 2
DEFAULT_ALLOWED_HOSTS = frozenset(
    {
        "graphql.anilist.co",
        "anilist.co",
        "api.bgm.tv",
        "api.bilibili.com",
        "animenewsnetwork.com",
        "bilibili.com",
        "bgm.tv",
        "tv-tokyo.co.jp",
    }
)
USER_AGENT = "vtuber-slice-timely-terms/1.0 (+local bounded crawler)"
BILIBILI_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/138.0.0.0 Safari/537.36"
)


class CrawlError(RuntimeError):
    """A bounded crawler operation could not produce safe structured data."""


class FetchLimitError(CrawlError):
    """A request exceeded the configured request or response budget."""


@dataclass(frozen=True)
class CachedResponse:
    body: bytes
    content_type: str
    fetched_at: dt.datetime
    stale: bool = False


class HttpCache:
    def __init__(
        self,
        root: Path,
        *,
        max_body_bytes: int,
        max_entries: int = 64,
        max_total_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        if max_entries < 1 or max_total_bytes < max_body_bytes:
            raise ValueError("invalid cache budget")
        self.root = root
        self.max_body_bytes = max_body_bytes
        self.max_entries = max_entries
        self.max_total_bytes = max_total_bytes

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    def load(self, key: str) -> CachedResponse | None:
        path = self._path(key)
        try:
            if path.is_symlink():
                return None
            if path.stat().st_size > self.max_body_bytes * 2 + 4096:
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
            body = base64.b64decode(payload["body_b64"], validate=True)
            fetched_at = dt.datetime.fromisoformat(payload["fetched_at"])
            if fetched_at.tzinfo is None or len(body) > self.max_body_bytes:
                return None
            if hashlib.sha256(body).hexdigest() != payload["sha256"]:
                return None
            return CachedResponse(body, str(payload["content_type"]), fetched_at)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return None

    def store(self, key: str, response: CachedResponse) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "fetched_at": response.fetched_at.isoformat(),
            "content_type": response.content_type,
            "sha256": hashlib.sha256(response.body).hexdigest(),
            "body_b64": base64.b64encode(response.body).decode("ascii"),
        }
        text = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
        fd, temporary_name = tempfile.mkstemp(prefix=".fetch-", dir=path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        self.prune()

    def prune(self) -> None:
        try:
            files = [
                item
                for item in self.root.glob("*/*.json")
                if item.is_file() and not item.is_symlink()
            ]
            files.sort(key=lambda item: item.stat().st_mtime_ns, reverse=True)
        except OSError:
            return
        total = 0
        for index, path in enumerate(files):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            total += size
            if index >= self.max_entries or total > self.max_total_bytes:
                try:
                    path.unlink()
                except OSError:
                    pass


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        parsed = urllib.parse.urlsplit(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not any(
            host == item or host.endswith("." + item) for item in self.allowed_hosts
        ):
            raise CrawlError("redirect left the HTTPS source allowlist")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _is_bilibili_host(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host == "bilibili.com" or host.endswith(".bilibili.com")


def _validate_referer(referer: str) -> None:
    parsed = urllib.parse.urlsplit(referer)
    if (
        len(referer) > 512
        or re.search(r"[\x00-\x20\x7f]", referer)
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise CrawlError("unsafe Referer header")


WHOLE_RANGE = "bytes=0-"


class BoundedHttpClient:
    def __init__(
        self,
        *,
        allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
        max_requests: int = 8,
        max_response_bytes: int = 2 * 1024 * 1024,
        timeout_seconds: float = 15.0,
        cache: HttpCache | None = None,
        cache_ttl: dt.timedelta = dt.timedelta(hours=18),
        stale_if_error: dt.timedelta = dt.timedelta(days=7),
        offline: bool = False,
        now: dt.datetime | None = None,
    ) -> None:
        if max_requests < 1 or max_response_bytes < 1024 or timeout_seconds <= 0:
            raise ValueError("invalid HTTP budget")
        self.allowed_hosts = allowed_hosts
        self.max_requests = max_requests
        self.max_response_bytes = max_response_bytes
        self.timeout_seconds = timeout_seconds
        self.cache = cache
        self.cache_ttl = cache_ttl
        self.stale_if_error = stale_if_error
        self.offline = offline
        self.now = now or dt.datetime.now(dt.timezone.utc)
        self.requests_made = 0
        self.cache_hits = 0
        self.stale_hits = 0
        # Visitor-cookie bootstrap requests are deliberately not charged to
        # max_requests; they are capped by _MAX_VISITOR_BOOTSTRAPS instead.
        self.bootstrap_requests = 0
        self._visitor_cookie: str | None = None
        self._visitor_bootstraps = 0
        self._opener = urllib.request.build_opener(_SafeRedirectHandler(allowed_hosts))

    def _validate_endpoint(self, url: str) -> None:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host or parsed.username or parsed.password or parsed.port:
            raise CrawlError("fetch endpoint must be credential-free HTTPS")
        if not any(host == item or host.endswith("." + item) for item in self.allowed_hosts):
            raise CrawlError(f"fetch host is not allowlisted: {host}")

    @staticmethod
    def _cache_key(method: str, url: str, body: bytes | None, content_type: str) -> str:
        material = b"\0".join(
            [method.encode("ascii"), url.encode("utf-8"), content_type.encode("ascii"), body or b""]
        )
        return hashlib.sha256(material).hexdigest()

    def _validated_extra_headers(self, headers: dict[str, str] | None) -> dict[str, str]:
        if not headers:
            return {}
        if set(headers) - {"User-Agent", "Referer", "Range"}:
            raise CrawlError("unsupported request header")
        result: dict[str, str] = {}
        if "Range" in headers:
            # Only the whole resource from its start: Bilibili's media CDN answers a download without a Range header with
            # HTTP 567 (every public audio fallback of the duplicate check); the byte budget still applies.
            if headers["Range"] != WHOLE_RANGE:
                raise CrawlError("unsupported Range header")
            result["Range"] = WHOLE_RANGE
        user_agent = headers.get("User-Agent")
        if user_agent:
            if "\n" in user_agent or "\r" in user_agent or len(user_agent) > 256:
                raise CrawlError("unsafe User-Agent header")
            result["User-Agent"] = user_agent
        referer = headers.get("Referer")
        if referer:
            # A Referer is a header, not a fetch target: it is checked for
            # safety only and never matched against the host allowlist.
            _validate_referer(referer)
            result["Referer"] = referer
        return result

    def _visitor_cookie_for(self, url: str) -> str | None:
        if not _is_bilibili_host(url):
            return None
        if self._visitor_cookie is None and self._visitor_bootstraps < _MAX_VISITOR_BOOTSTRAPS:
            self._bootstrap_visitor_cookie()
        return self._visitor_cookie

    def _bootstrap_visitor_cookie(self) -> None:
        self._visitor_bootstraps += 1
        self._visitor_cookie = None
        try:
            self._validate_endpoint(BILIBILI_VISITOR_SPI_ENDPOINT)
        except CrawlError:
            return
        self.bootstrap_requests += 1
        request = urllib.request.Request(
            BILIBILI_VISITOR_SPI_ENDPOINT,
            headers={"User-Agent": BILIBILI_USER_AGENT, "Accept": "application/json, text/plain, */*"},
        )
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                raw = response.read(_VISITOR_RESPONSE_MAX_BYTES + 1)
            if len(raw) > _VISITOR_RESPONSE_MAX_BYTES:
                return
            payload = json.loads(raw)
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                return
            buvid3 = str(data.get("b_3") or "")
            buvid4 = str(data.get("b_4") or "")
            if _VISITOR_TOKEN_RX.fullmatch(buvid3) and _VISITOR_TOKEN_RX.fullmatch(buvid4):
                self._visitor_cookie = f"buvid3={buvid3}; buvid4={buvid4}"
        except (OSError, ValueError, TypeError):
            return

    def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        content_type: str = "",
        headers: dict[str, str] | None = None,
    ) -> CachedResponse:
        method = method.upper()
        if method not in {"GET", "POST"}:
            raise CrawlError("only GET and POST are allowed")
        self._validate_endpoint(url)
        extra_headers = self._validated_extra_headers(headers)
        header_material = "\n".join(
            f"{key}:{value}" for key, value in sorted(extra_headers.items())
        )
        key = self._cache_key(method, url, body, content_type + "\n" + header_material)
        cached = self.cache.load(key) if self.cache else None
        if cached and self.now - cached.fetched_at <= self.cache_ttl:
            self.cache_hits += 1
            return cached
        if self.offline:
            if cached and self.now - cached.fetched_at <= self.stale_if_error:
                self.stale_hits += 1
                return CachedResponse(cached.body, cached.content_type, cached.fetched_at, stale=True)
            raise CrawlError(f"offline cache miss for {url}")
        if self.requests_made >= self.max_requests:
            raise FetchLimitError("network request budget exhausted")
        self.requests_made += 1
        request_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, application/rss+xml, text/xml",
            **extra_headers,
        }
        if content_type:
            request_headers["Content-Type"] = content_type
        refreshed = False
        while True:
            cookie = self._visitor_cookie_for(url)
            attempt_headers = dict(request_headers)
            if cookie:
                attempt_headers["Cookie"] = cookie
            request = urllib.request.Request(url, data=body, method=method, headers=attempt_headers)
            try:
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    length = response.headers.get("Content-Length")
                    if length and int(length) > self.max_response_bytes:
                        raise FetchLimitError("response Content-Length exceeds budget")
                    response_body = response.read(self.max_response_bytes + 1)
                    if len(response_body) > self.max_response_bytes:
                        raise FetchLimitError("response body exceeds budget")
                    result = CachedResponse(
                        response_body,
                        response.headers.get_content_type(),
                        self.now,
                    )
                    if self.cache:
                        self.cache.store(key, result)
                    return result
            except urllib.error.HTTPError as exc:
                # One refresh of the visitor identity per request, then give up.
                if exc.code == 412 and cookie and not refreshed and _is_bilibili_host(url):
                    if self.requests_made >= self.max_requests:
                        raise FetchLimitError("network request budget exhausted") from exc
                    refreshed = True
                    self.requests_made += 1
                    self._visitor_cookie = None
                    continue
                if cached and self.now - cached.fetched_at <= self.stale_if_error:
                    self.stale_hits += 1
                    return CachedResponse(cached.body, cached.content_type, cached.fetched_at, stale=True)
                raise
            except (OSError, ValueError, urllib.error.URLError):
                if cached and self.now - cached.fetched_at <= self.stale_if_error:
                    self.stale_hits += 1
                    return CachedResponse(cached.body, cached.content_type, cached.fetched_at, stale=True)
                raise
