#!/usr/bin/env python3
"""聚合免费 ASR 客户端：必剪(bcut) / 海外版剪映 CapCut(jianying) / 快手(kuaishou).

三家都是官方剪辑产品内置的免费转写接口（社区逆向，参考 SocialSisterYi/bcut-asr
与 notepower2k1/CapCap），无需账号。统一输出句级(+词级，如有)毫秒时间戳。

- bcut     B站必剪，B站 AI 字幕同源，中文首选，句级+逐字毫秒时间戳。
- jianying 海外版 CapCut 桌面端通用字幕转写接口（editor-api-sg.capcutapi.com，
           纯标准库本地 MD5 请求签名 + BytePlus VOD SigV4 上传 + cc_audio_subtitle_asr v3），
           句级+逐字毫秒时间戳，无第三方签名服务器单点。保留 jianying 通道名以兼容既有产物。
- kuaishou 快手快影，**已下线**（服务端 501 效果禁用）；不在 auto
           链上，仅保留实现供 --provider kuaishou 显式探测它是否复活。

Zero third-party deps (stdlib + ffmpeg on PATH)，可直接丢到 free 主机跑。

Usage:
  python3 free_asr_client.py input.(mp4|flv|flac|...) --srt out.srt --json out.json
  python3 free_asr_client.py input.mp4 --provider jianying --srt out.srt
  python3 free_asr_client.py --check-upstream
  # --provider auto (default): bcut -> jianying 依次 failover（kuaishou 已下线不在链上）
"""

from __future__ import annotations

import argparse
import binascii
from collections.abc import Callable
import contextvars
import datetime
import email.utils
import fcntl
import gzip
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

UA_BILI = "Bilibili/1.0.0"
RETRYABLE_HTTP = {412, 429, 500, 502, 503, 504}
THROTTLE_HTTP = {412, 429}
MAX_TRIES = 4

# A free recogniser's rate limit is waited out, not turned into a failed clip (并发不设人为上限，按真实限流自适应；免费接口不要太猛，遇到限流就等待或换接口; 11-23: 11 clips at once got bcut's 412 at task/result and 「bcut task
# failed」, and 7 of them stopped at step 8).  There is no cap on how many calls run; when bcut says too many, every
# caller on the host backs off together: the waiting time is kept in a shared cooldown file (written by atomic
# replace, never locked), each throttled answer doubles it up to COOLDOWN_MAX_S, and every bcut request first sleeps
# until it has passed.  A call gives up only after RATE_LIMIT_BUDGET_S of such waiting.
RATE_LIMIT_BUDGET_S = float(os.environ.get("FREE_ASR_RATE_LIMIT_BUDGET_S", "1500"))
COOLDOWN_FIRST_S = 15.0
COOLDOWN_MAX_S = 300.0
BCUT_TASK_TRIES = 4             # a task that bcut itself reports failed (state 3) is submitted again
_DEFAULT_COOLDOWN_FILE = Path(os.environ.get("FREE_ASR_COOLDOWN_DIR") or tempfile.gettempdir()) / "free-asr-bcut-cooldown.json"
COOLDOWN_FILE = _DEFAULT_COOLDOWN_FILE
_HELD_LOCKS: set[str] = set()
RETRY_AFTER_MAX_S = 900.0       # a provider's own Retry-After is believed up to this long (the profile's rate_limit_cooldown_s)
ROUNDS_MAX = 3                  # a time-limited call goes through the chain at most this often (see `transcribe`)

_sleep = time.sleep
_now = time.time


class AsrError(RuntimeError):
    pass


class AsrThrottled(AsrError):
    """The provider kept saying "too many" for the whole waiting budget."""


class AsrBudgetExhausted(AsrError):
    """A call that was given a time limit (`transcribe(budget_s=...)`) used it up: requests, polling and the waiting out of
    a throttle all count.  It says nothing about the audio; the same call may succeed later."""


# The end (in `_now` seconds) of the time limit the running provider call was given; None = no limit, the default: a clip of
# the lane waits a rate limit out.  A context variable, so a call without a limit in another thread is not cut short.
_until: contextvars.ContextVar[float | None] = contextvars.ContextVar("free_asr_until", default=None)


def _left(wait: float = 0.0) -> float | None:
    """Seconds still left in this call's time limit after `wait` more seconds (None: no limit); raises when none are left."""
    until = _until.get()
    if until is None:
        return None
    left = until - _now() - wait
    if left <= 0:
        raise AsrBudgetExhausted(f"time limit of this call used up (a wait of {wait:.0f}s did not fit)")
    return left


def _pause(seconds: float) -> None:
    _left(seconds)
    _sleep(seconds)


def _cooldown_file(provider: str = "bcut") -> Path:
    """The host's shared cooldown record of one provider (bcut's is COOLDOWN_FILE; the others sit beside it)."""
    env_dir = os.environ.get("FREE_ASR_COOLDOWN_DIR")
    base = Path(env_dir) / "free-asr-bcut-cooldown.json" if COOLDOWN_FILE == _DEFAULT_COOLDOWN_FILE and env_dir else COOLDOWN_FILE
    return base if provider == "bcut" else base.with_name(f"free-asr-{provider}-cooldown.json")


def _serial_paced_call(provider: str, fn: Callable[[], dict]) -> dict:
    """Serialize direct callers (FMR A4, step0 dedupe) with free_asr_paced when FREE_ASR_SERIAL_LOCK_DIR is set."""
    lock_root = os.environ.get("FREE_ASR_SERIAL_LOCK_DIR")
    if not lock_root or (lock_key := f"{Path(lock_root).resolve()}:{provider}") in _HELD_LOCKS:
        return fn()
    (root := Path(lock_root)).mkdir(parents=True, exist_ok=True)
    state_path = root / f"{provider}.json"
    with open(root / f"{provider}.lock", "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        _HELD_LOCKS.add(lock_key)
        try:
            doc = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        except (OSError, ValueError):
            doc = {}
        try:
            if (wait := float(doc.get("not_before") or 0.0) - _now()) > 0:
                _pause(wait)
            res = fn()
            state_path.write_text(json.dumps({**doc, "not_before": _now() + 10.0, "last": "OK"}), encoding="utf-8")
            return res
        finally:
            _HELD_LOCKS.discard(lock_key)
            fcntl.flock(fh, fcntl.LOCK_UN)


def _retry_after(headers: dict | object) -> float | None:
    """Seconds a throttled answer's Retry-After asks for (delta-seconds or an HTTP date), None when it has none."""
    getter = getattr(headers, "get", None)
    value = (getter("Retry-After") if callable(getter) else None) or ""
    try:
        return max(0.0, float(str(value)))
    except ValueError:
        pass
    try:
        return max(0.0, email.utils.parsedate_to_datetime(str(value)).timestamp() - _now())
    except (TypeError, ValueError):
        return None


def _read_cooldown(provider: str = "bcut") -> dict:
    try:
        doc = json.loads(_cooldown_file(provider).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _cooldown_left(provider: str = "bcut") -> float:
    return float(_read_cooldown(provider).get("until") or 0.0) - _now()


def _wait_cooldown(provider: str = "bcut") -> None:
    """Sleep until the host's shared cooldown for the provider has passed (nothing to wait when none is set).  A call with a
    time limit does not sleep on a throttle: it moves on to the next provider and `transcribe` waits once for the earliest."""
    left = _cooldown_left(provider)
    if left > 0:
        if _until.get() is not None:
            raise AsrThrottled(f"{provider} is cooling down for {left:.0f}s more")
        _pause(left)


def _note_throttled(reason: str, provider: str = "bcut", retry_after: float | None = None) -> float:
    """Lengthen the host's shared cooldown after a throttled answer and return how long it now lasts.  The provider's own
    Retry-After, when it gave one, is the cooldown (up to RETRY_AFTER_MAX_S); otherwise the doubling table."""
    doc, path = _read_cooldown(provider), _cooldown_file(provider)
    now = _now()
    last = float(doc.get("seconds") or 0.0) if float(doc.get("until") or 0.0) + COOLDOWN_MAX_S > now else 0.0
    if retry_after is not None:
        seconds = min(RETRY_AFTER_MAX_S, retry_after)
    else:
        seconds = min(COOLDOWN_MAX_S, max(COOLDOWN_FIRST_S, last * 2))
        seconds *= 1 + random.uniform(0, 0.2)   # callers that were throttled together do not all come back at once
    until = max(float(doc.get("until") or 0.0), now + seconds)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"until": until, "seconds": seconds, "reason": reason[:200]}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass                    # an unwritable cooldown only loses the sharing; this caller still waits below
    return max(0.0, until - now)


def _note_answered(provider: str = "bcut") -> None:
    """An answer that was not throttled ends the doubling (the cooldown file is left for its own time to pass)."""
    doc, path = _read_cooldown(provider), _cooldown_file(provider)
    if doc.get("seconds") and float(doc.get("until") or 0.0) <= _now():
        try:
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"until": 0.0, "seconds": 0.0}), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass


def _request(url: str, *, data: bytes | None = None, method: str = "GET",
             headers: dict | None = None, timeout: float = 120.0) -> tuple[bytes, dict]:
    left = _left()
    if left is not None:
        timeout = min(timeout, left)
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw, resp_headers = resp.read(), dict(resp.headers)
        enc = str(resp_headers.get("Content-Encoding") or resp_headers.get("content-encoding") or "").lower()
        if "gzip" in enc and raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw, resp_headers


def _request_json(url: str, *, data: bytes | None = None, method: str = "GET",
                  headers: dict | None = None, timeout: float = 120.0) -> dict:
    body, _ = _request(url, data=data, method=method, headers=headers, timeout=timeout)
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as e:
        raise AsrError(f"non-JSON response from {url}: {body[:200]!r}") from e
    if not isinstance(parsed, dict):
        raise AsrError(f"expected JSON object from {url}: {body[:200]!r}")
    return parsed


def extract_audio_mp3(media: Path) -> bytes:
    """统一转 16k 单声道 mp3（各家接口都收）。"""
    if media.suffix.lower() == ".mp3":
        return media.read_bytes()
    with tempfile.NamedTemporaryFile(suffix=".mp3") as tmp:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media),
                        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k", tmp.name], check=True)
        return Path(tmp.name).read_bytes()


# ---------------------------------------------------------------- bcut (必剪)

BCUT_BASE = "https://member.bilibili.com/x/bcut/rubick-interface"
BCUT_MODEL_ID = "7"


def _bcut_api(url: str, *, form: dict | None = None, js: dict | None = None, params: dict | None = None) -> dict:
    headers, data, method = {"User-Agent": UA_BILI, "Cache-Control": "no-cache"}, None, "GET"
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"], method = "application/x-www-form-urlencoded", "POST"
    elif js is not None:
        data = json.dumps(js).encode()
        headers["Content-Type"], method = "application/json", "POST"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    deadline, failures = _now() + RATE_LIMIT_BUDGET_S, 0
    while True:
        _wait_cooldown()
        try:
            payload = _request_json(url, data=data, method=method, headers=headers)
        except urllib.error.HTTPError as e:
            last_err = AsrError(f"HTTP {e.code} at {url}: {e.read()[:200]!r}")
            if e.code in THROTTLE_HTTP:
                _throttled(str(last_err), deadline, last_err, _retry_after(e.headers))
                continue
            if e.code in RETRYABLE_HTTP and failures + 1 < MAX_TRIES:
                failures += 1
                _pause(2 ** failures)
                continue
            raise last_err from e
        code = payload.get("code")
        if code:
            last_err = AsrError(f"bcut API code {code}: {payload.get('message')}")
            if code == -509:  # 请求过于频繁
                _throttled(str(last_err), deadline, last_err)
                continue
            raise last_err
        _note_answered()
        return payload["data"]


def _throttled(reason: str, deadline: float, err: AsrError,
               retry_after: float | None = None, provider: str = "bcut") -> None:
    """Back off after a throttled answer, or give up when the call's waiting budget is spent.  A call with a time limit does
    not wait here: the cooldown is noted and this provider is left at once (see `transcribe`)."""
    wait = _note_throttled(reason, provider, retry_after)
    if _until.get() is not None:
        raise AsrThrottled(f"{provider} throttled (cooldown {wait:.0f}s noted): {reason}") from err
    if _now() + wait > deadline:
        raise AsrThrottled(f"{provider} still throttled after {RATE_LIMIT_BUDGET_S:.0f}s of waiting: {reason}") from err
    _pause(wait)


class _TaskFailed(AsrError):
    """bcut accepted the audio and then reported the task failed (state 3, so far always with an empty remark)."""


def transcribe_bcut(sound: bytes, *, poll_interval: float = 3.0,
                    poll_timeout: float = 900.0, log: Callable[..., object] = print) -> dict:
    """bcut's transcript of `sound`.  A task bcut reports failed is submitted again after the host's shared cooldown
    (11-23: it came back failed while 11 clips ran at once; those clips passed when run again); it raises after
    BCUT_TASK_TRIES failed tasks or when throttling outlasts the waiting budget."""
    for attempt in range(1, BCUT_TASK_TRIES + 1):
        try:
            return _serial_paced_call("bcut", lambda: _bcut_job(sound, poll_interval=poll_interval, poll_timeout=poll_timeout, log=log))
        except _TaskFailed as e:
            if attempt == BCUT_TASK_TRIES:
                raise
            wait = _note_throttled(str(e))
            if _until.get() is not None:
                raise AsrThrottled(f"bcut throttled after task failure (cooldown {wait:.0f}s noted): {e}") from e
            log(f"[bcut] {e}; submitting again in {wait:.0f}s ({attempt}/{BCUT_TASK_TRIES})")
            _pause(wait)
    raise AssertionError("unreachable")


def _bcut_job(sound: bytes, *, poll_interval: float, poll_timeout: float, log: Callable[..., object]) -> dict:
    created = _bcut_api(f"{BCUT_BASE}/resource/create", form={
        "type": 2, "name": f"{int(time.time())}.mp3", "size": len(sound),
        "resource_file_type": "mp3", "model_id": BCUT_MODEL_ID,
    })
    per_size, urls = created["per_size"], created["upload_urls"]
    log(f"[bcut] upload granted: {len(sound)//1024}KB in {len(urls)} part(s)")
    etags = []
    for i, part_url in enumerate(urls):
        _, headers = _request(part_url, data=sound[i * per_size:(i + 1) * per_size], method="PUT", timeout=300.0)
        etags.append((headers.get("Etag") or headers.get("ETag") or "").strip('"'))
    committed = _bcut_api(f"{BCUT_BASE}/resource/create/complete", form={
        "in_boss_key": created["in_boss_key"], "resource_id": created["resource_id"],
        "etags": ",".join(etags), "upload_id": created["upload_id"], "model_id": BCUT_MODEL_ID,
    })
    task = _bcut_api(f"{BCUT_BASE}/task", js={"resource": committed["download_url"], "model_id": BCUT_MODEL_ID})
    task_id = task["task_id"]
    log(f"[bcut] task created: {task_id}")
    deadline = time.monotonic() + poll_timeout
    while time.monotonic() < deadline:
        asked = _now()
        rsp = _bcut_api(f"{BCUT_BASE}/task/result", params={"model_id": BCUT_MODEL_ID, "task_id": task_id})
        deadline += max(0.0, _now() - asked - 30.0)     # time spent waiting out throttling is not the task's time
        if rsp.get("state") == 4:
            parsed = json.loads(rsp["result"])
            return {"utterances": [{"start_time": u["start_time"], "end_time": u["end_time"],
                                    "transcript": u["transcript"], "words": u.get("words", [])}
                                   for u in parsed.get("utterances", [])]}
        if rsp.get("state") == 3:
            raise _TaskFailed(f"bcut task failed: {rsp.get('remark')}")
        _pause(poll_interval)
    raise AsrError(f"bcut poll timeout after {poll_timeout}s (task {task_id})")


# -------------------------------------------- jianying (海外版 CapCut 通用转写)

CAPCUT_API_BASE = "https://editor-api-sg.capcutapi.com"
CAPCUT_AID, CAPCUT_APP_NAME, CAPCUT_APPVR = "359289", "CapCut", "8.7.0"
CAPCUT_CHANNEL, CAPCUT_PF, CAPCUT_SIGN_VER = "capcutpc_google", "3", "1"
CAPCUT_SIGN_PREFIX, CAPCUT_SIGN_SUFFIX = "9e2c", "11ac"
CAPCUT_UA = "Cronet/TTNetVersion:1d7cc3b1 2025-07-16 QuicVersion:52c2b40d 2025-04-03"
CAPCUT_VOD_REGION, CAPCUT_VOD_SERVICE, CAPCUT_VOD_VERSION = "sdwdmwlll", "vod", "2020-11-19"
CAPCUT_UPLOAD_BIZ, CAPCUT_UPLOAD_KEY_VER = "cc_pc_text_recognize", "v5"
CAPCUT_REQ_KEY, CAPCUT_TASK_VER = "cc_audio_subtitle_asr", "v3"
CAPCUT_SUCCEEDED = frozenset({"success", "succeed", "succeeded", "completed", "done"})
CAPCUT_FAILED = frozenset({"fail", "failed", "failure", "error", "cancelled", "canceled", "rejected", "expired"})

CAPCUT_TRACKED_FILES: dict[str, str] = {
    "app/capcut/device.py": "f4775afbcaff7072ab690800179a358300be50faf8cde26e1bddf0be42f5452e",
    "app/capcut/signing.py": "f6fb7037bb4e1ce154e4401fbf9fc67207eb06021f45d2cce45fa9eb387eb159",
    "app/capcut/api.py": "bf5b9724615f735c0c25e30785980a9d5c16765588cd730b79886dd10028273d",
    "app/capcut/stt.py": "660d2361b9e8d3c0bc6d16b4bb0d5ae130e0c920fdbab1268ec8bf5179c840b7",
    "app/capcut/stt_common.py": "4be43080b9063f0902941c9851837e2978d8eb469817372bd6772091956577f7",
}
CAPCUT_PROTOCOL: dict[str, str] = {
    "base_url": CAPCUT_API_BASE, "aid": CAPCUT_AID, "appvr": CAPCUT_APPVR, "pf": CAPCUT_PF,
    "sign_prefix": CAPCUT_SIGN_PREFIX, "sign_suffix": CAPCUT_SIGN_SUFFIX, "vod_region": CAPCUT_VOD_REGION,
    "upload_biz": CAPCUT_UPLOAD_BIZ, "upload_key_version": CAPCUT_UPLOAD_KEY_VER,
    "req_key": CAPCUT_REQ_KEY, "task_version": CAPCUT_TASK_VER,
}
CAPCUT_UPSTREAM = {
    "repo": "notepower2k1/CapCap", "branch": "main",
    "pinned_commit": "0c671ca6c6cfe10f7981267b45d2f44336a3c04d",
    "tracked_files": CAPCUT_TRACKED_FILES, "protocol": CAPCUT_PROTOCOL,
}


def _compact_json(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _new_capcut_device() -> dict[str, str]:
    """Fresh per-call 20-digit device identity so concurrent jobs do not collide."""
    rand20 = lambda: str(secrets.randbelow(10**20)).zfill(20)
    return {
        "aid": CAPCUT_AID, "app_name": CAPCUT_APP_NAME, "appvr": CAPCUT_APPVR,
        "version_name": CAPCUT_APPVR, "version_code": CAPCUT_APPVR, "channel": CAPCUT_CHANNEL,
        "device_platform": "mac", "device_type": "MacBookPro17,4", "device_brand": "MacBookPro17,4",
        "os_version": "15.7.4", "region": "VN", "loc": "VN", "lan": "vi-VN", "pf": CAPCUT_PF,
        "device_id": rand20(), "iid": rand20(), "tdid": rand20(),
    }


def _capcut_sign(url: str, appvr: str, device_time: str, tdid: str, pf: str = CAPCUT_PF) -> str:
    path = url.split("?", 1)[0]
    return hashlib.md5(f"{CAPCUT_SIGN_PREFIX}|{path[-7:]}|{pf}|{appvr}|{device_time}|{tdid}|{CAPCUT_SIGN_SUFFIX}".encode()).hexdigest()


def _capcut_query(device: dict[str, str], *, include_region: bool = True, babi: dict | None = None) -> dict[str, str]:
    keys = ("app_name", "device_type", "os_version", "channel", "version_name",
            "device_brand", "device_id", "iid", "version_code", "device_platform", "aid")
    query = {k: device[k] for k in keys}
    if include_region:
        query["region"] = device["region"]
    if babi is not None:
        query["babi_param"] = _compact_json(babi)
    return query


def _capcut_headers(device: dict[str, str], url: str, body_text: str, *, appid: bool = True) -> dict[str, str]:
    now_str, seed = str(int(_now())), uuid.uuid4().hex
    headers = {
        "content-type": "application/json", "appvr": device["appvr"], "ch": device["channel"],
        "device-time": now_str, "lan": device["lan"], "loc": device["loc"], "pf": device["pf"],
        "sign-ver": CAPCUT_SIGN_VER, "tdid": device["tdid"],
        "x-ss-stub": hashlib.md5(body_text.encode("utf-8")).hexdigest(),
        "x-ss-dp": device["aid"], "x-khronos": now_str, "x-tt-trace-id": f"00-{seed}-{seed[:16]}-01",
        "user-agent": CAPCUT_UA, "accept-encoding": "identity",
        "sign": _capcut_sign(url, device["appvr"], now_str, device["tdid"], device["pf"]),
    }
    if appid:
        headers.update({"app-sdk-version": device["appvr"], "appid": device["aid"]})
    return headers


def _capcut_vod_headers(method: str, url: str, body: bytes, ak: str, sk: str, session_token: str) -> dict[str, str]:
    now_dt = datetime.datetime.fromtimestamp(_now(), tz=datetime.timezone.utc)
    amz_date, http_date = now_dt.strftime("%Y%m%dT%H%M%SZ"), now_dt.strftime("%a, %d %b %Y %H:%M:%S GMT")
    scope = f"{amz_date[:8]}/{CAPCUT_VOD_REGION}/{CAPCUT_VOD_SERVICE}/aws4_request"
    parsed = urllib.parse.urlsplit(url)
    c_query = "&".join(urllib.parse.quote(str(k), safe="-_.~") + "=" + urllib.parse.quote(str(v), safe="-_.~")
                       for k, v in sorted(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)))
    signed = "x-amz-date;x-amz-security-token"
    c_headers = f"x-amz-date:{amz_date}\nx-amz-security-token:{session_token}\n"
    c_req = "\n".join([method, parsed.path, c_query, c_headers, signed, hashlib.sha256(body).hexdigest()])
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(c_req.encode("utf-8")).hexdigest()])
    hm = lambda k, m: hmac.new(k, m.encode("utf-8"), hashlib.sha256).digest()
    skey = hm(hm(hm(hm(("AWS4" + sk).encode("utf-8"), amz_date[:8]), CAPCUT_VOD_REGION), CAPCUT_VOD_SERVICE), "aws4_request")
    sig = hmac.new(skey, sts.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "Authorization": f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={signed}, Signature={sig}",
        "Date": http_date, "User-Agent": f"BDFileUpload({int(_now() * 1000)})",
        "X-Amz-Date": amz_date, "X-Amz-Expires": "31536000",
        "X-Amz-Security-Token": session_token, "accept-encoding": "identity",
    }


def _capcut_call(url: str, *, make_headers: Callable[[], dict[str, str]], data: bytes | None = None,
                 method: str = "GET", timeout: float = 120.0, stage: str = "api", want_json: bool = True) -> dict:
    deadline, failures = _now() + RATE_LIMIT_BUDGET_S, 0
    while True:
        _wait_cooldown("jianying")
        try:
            if want_json:
                payload = _request_json(url, data=data, method=method, headers=make_headers(), timeout=timeout)
            else:
                _request(url, data=data, method=method, headers=make_headers(), timeout=timeout)
                _note_answered("jianying")
                return {}
        except urllib.error.HTTPError as e:
            err = AsrError(f"CapCut {stage} HTTP {e.code} at {url}: {e.read()[:200]!r}")
            if e.code in THROTTLE_HTTP:
                _throttled(str(err), deadline, err, _retry_after(e.headers), provider="jianying")
                continue
            if e.code in RETRYABLE_HTTP and failures + 1 < MAX_TRIES:
                failures += 1
                _pause(2 ** failures)
                continue
            raise err from e
        ret = payload.get("ret")
        if ret not in (None, 0, "0", ""):
            raise AsrError(f"CapCut {stage} failed (ret={ret}): {str(payload.get('errmsg') or payload.get('message') or ret)[:200]}")
        _note_answered("jianying")
        return payload


def _probe_media_duration_ms(sound: bytes) -> int | None:
    if not (len(sound) >= 64 and (sound.startswith((b"ID3", b"RIFF", b"fLaC", b"OggS"))
                                  or (sound[0] == 0xFF and (sound[1] & 0xE0) == 0xE0) or sound[4:8] == b"ftyp")):
        return None
    try:
        proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                               "-of", "default=noprint_wrappers=1:nokey=1", "-"],
                              input=sound, capture_output=True, timeout=15.0, check=False)
        val = float(proc.stdout.decode("utf-8", errors="replace").strip())
        return max(500, int(round(val * 1000.0))) if val > 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _probe_audio_duration_ms(sound: bytes) -> int:
    return _probe_media_duration_ms(sound) or max(1000, int(len(sound) * 1000 // 7500) + 1000)


def _clamp_span_ms(start_ms: int, end_ms: int, ceiling_ms: int | None) -> tuple[int, int]:
    end_c = end_ms if ceiling_ms is None else max(0, min(end_ms, ceiling_ms))
    return (start_ms if ceiling_ms is None else max(0, min(start_ms, end_c))), end_c


def transcribe_jianying(sound: bytes, *, poll_interval: float = 3.0, poll_timeout: float = 900.0,
                        log: Callable[..., object] = print, language: str = "zh-CN") -> dict:
    """Transcribe `sound` via CapCut's common_task speech endpoint (`cc_audio_subtitle_asr` v3)."""
    probed_ms = _probe_media_duration_ms(sound)
    duration_ms = probed_ms if probed_ms is not None else max(1000, int(len(sound) * 1000 // 7500) + 1000)
    device, crc = _new_capcut_device(), f"{binascii.crc32(sound) & 0xFFFFFFFF:08x}"
    sign_body = _compact_json({"biz": CAPCUT_UPLOAD_BIZ, "key_version": CAPCUT_UPLOAD_KEY_VER})
    sign_url = f"{CAPCUT_API_BASE}/lv/v1/upload_sign?{urllib.parse.urlencode(_capcut_query(device, include_region=False))}"
    creds = (_capcut_call(sign_url, make_headers=lambda: _capcut_headers(device, sign_url, sign_body, appid=True),
                          data=sign_body.encode("utf-8"), method="POST", timeout=60.0, stage="upload_sign").get("data") or {})
    ak, sk = str(creds.get("access_key_id") or ""), str(creds.get("secret_access_key") or "")
    tok, domain, space = str(creds.get("session_token") or ""), str(creds.get("domain") or ""), str(creds.get("space_name") or "")
    if not (ak and sk and tok and domain and space):
        raise AsrError(f"CapCut upload_sign missing credentials: {creds}")

    apply_url = f"https://{domain}/top/v1?" + urllib.parse.urlencode(
        {"Action": "ApplyUploadInner", "SpaceName": space, "UseQuic": "false", "Version": CAPCUT_VOD_VERSION, "device_platform": "win"})
    apply_data = _capcut_call(apply_url, make_headers=lambda: _capcut_vod_headers("GET", apply_url, b"", ak, sk, tok),
                              timeout=60.0, stage="ApplyUploadInner")
    try:
        node = apply_data["Result"]["InnerUploadAddress"]["UploadNodes"][0]
        store = node["StoreInfos"][0]
        store_uri, upload_auth, upload_id = str(store["StoreUri"]), str(store["Auth"]), str(store["UploadID"])
        upload_host, session_key = str(node["UploadHost"]), str(node["SessionKey"])
    except (KeyError, IndexError, TypeError) as e:
        raise AsrError(f"CapCut ApplyUploadInner malformed response: {apply_data}") from e

    transfer_url = f"https://{upload_host}/upload/v1/{store_uri}?" + urllib.parse.urlencode(
        {"uploadid": upload_id, "part_number": "0", "phase": "transfer"})
    _capcut_call(transfer_url, make_headers=lambda: {"Authorization": upload_auth, "User-Agent": f"BDFileUpload({int(_now() * 1000)})",
                 "X-Upload-Content-CRC32": crc, "accept-encoding": "identity"}, data=sound, method="POST", timeout=300.0, stage="upload_transfer", want_json=False)

    finish_url = f"https://{upload_host}/upload/v1/{store_uri}?" + urllib.parse.urlencode(
        {"uploadmode": "part", "phase": "finish", "uploadid": upload_id})
    _capcut_call(finish_url, make_headers=lambda: {"Authorization": upload_auth, "User-Agent": f"BDFileUpload({int(_now() * 1000)})",
                 "accept-encoding": "identity"}, data=f"0:{crc}".encode("ascii"), method="POST", timeout=60.0, stage="upload_finish", want_json=False)

    commit_url = f"https://{domain}/top/v1?" + urllib.parse.urlencode(
        {"Action": "CommitUploadInner", "SpaceName": space, "Version": CAPCUT_VOD_VERSION, "device_platform": "win"})
    commit_body = _compact_json({"Functions": [{"Input": {"SnapshotTime": 0.0}, "Name": "Snapshot"}],
                                 "SessionKey": session_key}).encode("utf-8")
    commit_rsp = _capcut_call(commit_url, make_headers=lambda: _capcut_vod_headers("POST", commit_url, commit_body, ak, sk, tok),
                              data=commit_body, method="POST", timeout=120.0, stage="CommitUploadInner")
    rows = (commit_rsp.get("Result") or {}).get("Results") or []
    if not isinstance(rows, list) or not rows or not rows[0].get("Vid"):
        raise AsrError(f"CapCut CommitUploadInner returned no Vid: {commit_rsp}")
    vid = str(rows[0]["Vid"])
    md5_hex = str((rows[0].get("VideoMeta") or {}).get("Md5") or hashlib.md5(sound).hexdigest())
    log(f"[jianying/capcut] uploaded: vid={vid} ({len(sound)//1024}KB, ~{duration_ms/1000:.1f}s)")

    babi = {"feature_entrance": "editor", "feature_entrance_detail": "editor-elements-captions-subtitle_recognition",
            "feature_key": "subtitle_recognition", "scenario": "video_editor"}
    caption = {
        "adjust_endtime": 200, "audio": vid, "audio_type": "vid", "caption_type": 0,
        "client_request_id": str(uuid.uuid4()), "duration": duration_ms, "enable_cache": True,
        "enter_from": "asr", "language": language, "max_lines": 1, "md5": md5_hex,
        "pack_options": {"need_attribute": True}, "words_per_line": 16,
        "songs_info": [{"end_time": max(0, duration_ms - 10), "id": "", "start_time": 0}], "use_translation": False,
    }
    create_body = _compact_json({"bind_id": str(uuid.uuid4()).upper(), "can_queue": True, "enter_from": "asr",
                                 "tasks": [{"context": str(uuid.uuid4()), "payload": _compact_json({"cap_json": caption}), "req_key": CAPCUT_REQ_KEY, "task_version": CAPCUT_TASK_VER}]})
    create_url = f"{CAPCUT_API_BASE}/lv/v1/common_task/new?{urllib.parse.urlencode(_capcut_query(device, include_region=True, babi=babi))}"
    created = _capcut_call(create_url, make_headers=lambda: _capcut_headers(device, create_url, create_body, appid=False),
                           data=create_body.encode("utf-8"), method="POST", timeout=60.0, stage="common_task/new")
    tasks = (created.get("data") or {}).get("tasks") or []
    if not isinstance(tasks, list) or not tasks or not isinstance(tasks[0], dict):
        raise AsrError(f"CapCut common_task/new returned no tasks: {created}")
    job_id, job_token = str(tasks[0].get("id") or ""), str(tasks[0].get("token") or "")
    bind_id = str(tasks[0].get("bind_id") or (created.get("data") or {}).get("bind_id") or "")
    if not (job_id and job_token):
        raise AsrError(f"CapCut common_task/new missing id/token: {created}")
    log(f"[jianying/capcut] task created: {job_id}")

    query_body = _compact_json({"tasks": [{"bind_id": bind_id, "id": job_id, "token": job_token,
                                           "req_key": CAPCUT_REQ_KEY, "task_version": CAPCUT_TASK_VER}]})
    deadline = time.monotonic() + poll_timeout
    while time.monotonic() < deadline:
        asked = _now()
        query_url = f"{CAPCUT_API_BASE}/lv/v1/common_task/query?{urllib.parse.urlencode(_capcut_query(device, include_region=False))}"
        rsp = _capcut_call(query_url, make_headers=lambda: _capcut_headers(device, query_url, query_body, appid=False),
                           data=query_body.encode("utf-8"), method="POST", timeout=60.0, stage="common_task/query")
        deadline += max(0.0, _now() - asked - 30.0)
        q_tasks = (rsp.get("data") or {}).get("tasks") or []
        task = next((t for t in q_tasks if isinstance(t, dict) and str(t.get("id") or "") == job_id), None)
        task = task or (q_tasks[0] if len(q_tasks) == 1 and isinstance(q_tasks[0], dict) else {})
        status = str(task.get("status") or task.get("task_status") or "").strip().lower()
        if status in CAPCUT_FAILED:
            code = task.get("err_code", task.get("error_code"))
            msg = str(task.get("err_msg") or task.get("errmsg") or task.get("detail_info") or status)[:200]
            raise AsrError(f"CapCut STT task failed: {msg} (code={code}, job={job_id})")
        if status in CAPCUT_SUCCEEDED:
            raw_pl = task.get("payload")
            payload = json.loads(raw_pl) if isinstance(raw_pl, str) else raw_pl
            utterances = payload.get("utterances") if isinstance(payload, dict) else None
            if not isinstance(utterances, list):
                raise AsrError(f"CapCut STT task missing utterances (job={job_id})")
            return {"utterances": [{
                "start_time": s_ms, "end_time": e_ms,
                "transcript": str(u.get("text") or ""),
                "words": [{"label": str(w.get("text") or w.get("word") or "").strip(),
                           "start_time": ws_ms, "end_time": we_ms}
                          for w in (u.get("words") or [])
                          if isinstance(w, dict) and str(w.get("text") or w.get("word") or "").strip()
                          for ws_ms, we_ms in (_clamp_span_ms(int(w["start_time"]), int(w["end_time"]), probed_ms),)],
            } for u in utterances if isinstance(u, dict)
              for s_ms, e_ms in (_clamp_span_ms(int(u["start_time"]), int(u["end_time"]), probed_ms),)]}
        _pause(poll_interval)
    raise AsrError(f"CapCut poll timeout after {poll_timeout}s (id {job_id})")


transcribe_capcut = transcribe_jianying


def _extract_upstream_constants(sources: dict[str, str]) -> dict[str, str]:
    patterns = {
        "base_url": ("app/capcut/stt_common.py", r'BASE_URL\s*=\s*"([^"]+)"'),
        "aid": ("app/capcut/device.py", r'"aid"\s*:\s*"([^"]+)"'),
        "appvr": ("app/capcut/device.py", r'"appvr"\s*:\s*"([^"]+)"'),
        "pf": ("app/capcut/device.py", r'"pf"\s*:\s*"([^"]+)"'),
        "vod_region": ("app/capcut/signing.py", r'VOD_REGION\s*=\s*"([^"]+)"'),
        "upload_biz": ("app/capcut/stt.py", r'"biz"\s*:\s*"(cc_[^"]+)"'),
        "upload_key_version": ("app/capcut/stt.py", r'"key_version"\s*:\s*"([^"]+)"'),
        "req_key": ("app/capcut/stt_common.py", r'"req_key"\s*:\s*"([^"]+)"'),
        "task_version": ("app/capcut/stt_common.py", r'"task_version"\s*:\s*"([^"]+)"'),
    }
    found = {k: m.group(1) for k, (rel, pat) in patterns.items() if (m := re.search(pat, sources.get(rel, "")))}
    if (sm := re.search(r'f"([0-9a-fA-F]+)\|\{path\[-7:\]\}\|.*\|([0-9a-fA-F]+)"', sources.get("app/capcut/signing.py", ""))):
        found["sign_prefix"], found["sign_suffix"] = sm.group(1), sm.group(2)
    return found


def check_capcut_upstream(*, fetch: Callable[[str], bytes] | None = None) -> dict:
    """Compare local CapCut ASR protocol parameters against upstream `notepower2k1/CapCap` HEAD."""
    reader = fetch or (lambda u: _request(u, headers={"User-Agent": "autoslice-upstream-check/1.0", "accept-encoding": "identity"}, timeout=20.0)[0])
    repo, branch = str(CAPCUT_UPSTREAM["repo"]), str(CAPCUT_UPSTREAM["branch"])
    commits = json.loads(reader(f"https://api.github.com/repos/{repo}/commits?sha={branch}&path=app/capcut&per_page=1").decode("utf-8"))
    latest_sha = str(commits[0]["sha"]) if isinstance(commits, list) and commits else branch
    changed_files, sources = [], {}
    for rel, pinned_hash in CAPCUT_TRACKED_FILES.items():
        raw = reader(f"https://raw.githubusercontent.com/{repo}/{latest_sha}/{rel}")
        sources[rel] = raw.decode("utf-8", errors="replace")
        if hashlib.sha256(raw).hexdigest() != pinned_hash:
            changed_files.append(rel)
    up_proto = _extract_upstream_constants(sources)
    diffs = {k: {"local": v, "upstream": up_proto.get(k)} for k, v in CAPCUT_PROTOCOL.items() if up_proto.get(k) != v}
    status = "UP_TO_DATE" if not changed_files and not diffs else ("PROTOCOL_CHANGED" if diffs else "FILES_CHANGED_PROTOCOL_SAME")
    return {"repo": repo, "pinned_commit": CAPCUT_UPSTREAM["pinned_commit"], "latest_capcut_commit": latest_sha,
            "status": status, "changed_files": changed_files, "protocol_diffs": diffs}


# ------------------------------------------------------------ kuaishou (快手)

KS_URL = "https://ai.kuaishou.com/api/effects/subtitle_generate"


def transcribe_kuaishou(sound: bytes, *, poll_interval: float = 0.0,
                        poll_timeout: float = 0.0, log: Callable[..., object] = print) -> dict:
    boundary = uuid.uuid4().hex
    parts = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"typeId\"\r\n\r\n1\r\n--{boundary}\r\n"
             'Content-Disposition: form-data; name="file"; filename="audio.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n').encode() + sound + f"\r\n--{boundary}--\r\n".encode()
    log(f"[kuaishou] uploading {len(sound)//1024}KB")
    rsp = _request_json(KS_URL, data=parts, method="POST",
                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": "Mozilla/5.0"},
                        timeout=600.0)
    data = rsp.get("data")
    if not isinstance(data, dict) or "text" not in data:
        raise AsrError(f"kuaishou unexpected response: {str(rsp)[:300]}")
    return {"utterances": [{"start_time": u["start_time"], "end_time": u["end_time"], "transcript": u["text"], "words": []}
                           for u in data["text"]]}


# ----------------------------------------------------------------- 聚合与输出

PROVIDERS: dict[str, Callable[..., dict]] = {"bcut": transcribe_bcut, "jianying": transcribe_jianying, "kuaishou": transcribe_kuaishou}
# kuaishou is server-side dead (501 效果禁用) — kept in PROVIDERS for explicit
# revival probes, but excluded from auto failover so error output stays clean.
AUTO_CHAIN = ["bcut", "jianying"]


def _throttle_wait(name: str, error: Exception) -> float | None:
    """How long until provider `name` can be asked again when `error` (its failure) was a throttle or the time limit running out
    while it was cooling down; None for any other failure, and for a throttle whose cooldown has already passed."""
    if isinstance(error, urllib.error.HTTPError) and error.code in THROTTLE_HTTP:
        _note_throttled(f"{name} HTTP {error.code}", name, _retry_after(error.headers))
    elif not isinstance(error, (AsrThrottled, AsrBudgetExhausted)):
        return None
    left = _cooldown_left(name)
    return left if left > 0 else None


def transcribe(sound: bytes, provider: str = "auto", *, poll_interval: float = 3.0, poll_timeout: float = 900.0,
               log: Callable[..., object] = print, budget_s: float | None = None, wait_budget_s: float = 0.0) -> dict:
    """The first provider of the chain that answers.  `budget_s` gives each provider that many seconds in all (default none:
    the lane's own clips wait a rate limit out); a call with a limit never sleeps on a throttle, it records the provider's
    cooldown (its Retry-After, else the host's doubling table) and goes on to the next provider at once.  When no provider
    answered and every failure was a throttle, the call waits for the earliest cooldown to end (up to `wait_budget_s` seconds
    of waiting in all, at most ROUNDS_MAX passes through the chain) and asks the providers that were throttled again; only
    when that does not fit is the error raised: `AsrBudgetExhausted` if any provider was throttled or ran out of time."""
    chain = AUTO_CHAIN if provider == "auto" else [p.strip() for p in provider.split(",") if p.strip()]
    errors: list[str] = []
    out_of_time, waited = False, 0.0
    for round_ in range(ROUNDS_MAX):
        retry: list[str] = []
        for name in chain:
            token = _until.set(None if budget_s is None else _now() + budget_s)
            try:
                _wait_cooldown(name)
                t0 = time.monotonic()
                result = PROVIDERS[name](sound, poll_interval=poll_interval, poll_timeout=poll_timeout, log=log)
                _note_answered(name)
                result.update(provider=name, elapsed_s=round(time.monotonic() - t0, 1),
                              waited_s=round(waited, 1), failed_over=errors)
                return result
            except Exception as e:  # noqa: BLE001 - failover 后统一上报
                again = _throttle_wait(name, e)
                if again is not None and budget_s is not None:
                    retry.append(name)
                out_of_time = out_of_time or isinstance(e, AsrBudgetExhausted) or (budget_s is not None and again is not None)
                errors.append(f"{name}: {type(e).__name__}: {e}")
                log(f"[{name}] failed, trying next provider: {e}")
            finally:
                _until.reset(token)
        pause = max(0.0, min((_cooldown_left(name) for name in retry), default=-1.0))
        if not retry or round_ == ROUNDS_MAX - 1 or waited + pause > wait_budget_s:
            break
        _sleep(pause)
        waited += pause
        chain = [name for name in retry if _cooldown_left(name) <= 0]
    message = "all providers failed:\n  " + "\n  ".join(errors)
    raise (AsrBudgetExhausted if out_of_time else AsrError)(message)


def _srt_ts(ms: int) -> str:
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(result: dict, offset_ms: int = 0) -> str:
    return "\n".join(
        f"{n}\n{_srt_ts(seg['start_time'] + offset_ms)} --> {_srt_ts(seg['end_time'] + offset_ms)}\n{seg['transcript']}\n"
        for n, seg in enumerate(result.get("utterances", []), 1)
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "free_asr_client").splitlines()[0])
    ap.add_argument("input", type=Path, nargs="?", help="media file (any ffmpeg-readable)")
    ap.add_argument("--provider", default="auto", choices=["auto", *PROVIDERS], help="default: auto failover")
    ap.add_argument("--srt", type=Path, help="write sentence-level SRT here")
    ap.add_argument("--json", type=Path, dest="json_out", help="write raw result JSON (keeps word timings if any)")
    ap.add_argument("--offset-ms", type=int, default=0, help="shift all timestamps (for chunked transcription)")
    ap.add_argument("--poll-interval", type=float, default=3.0)
    ap.add_argument("--poll-timeout", type=float, default=900.0)
    ap.add_argument("--check-upstream", action="store_true",
                    help="check upstream notepower2k1/CapCap for CapCut protocol updates and exit")
    args = ap.parse_args()
    if args.check_upstream:
        report = check_capcut_upstream()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["status"] != "PROTOCOL_CHANGED" else 2
    if args.input is None:
        ap.error("the following arguments are required: input")
    sound = extract_audio_mp3(args.input)
    result = transcribe(sound, args.provider, poll_interval=args.poll_interval, poll_timeout=args.poll_timeout)
    n = len(result["utterances"])
    print(f"[{result['provider']}] done in {result['elapsed_s']}s: {n} utterances")
    if not n:
        print("WARNING: empty recognition result", file=sys.stderr)
    if args.json_out:
        args.json_out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.srt:
        args.srt.write_text(to_srt(result, args.offset_ms), encoding="utf-8")
    if not args.srt and not args.json_out:
        print(to_srt(result, args.offset_ms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
