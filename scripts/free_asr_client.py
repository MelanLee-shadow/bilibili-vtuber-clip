#!/usr/bin/env python3
"""聚合免费 ASR 客户端：必剪(bcut) / 海外版剪映 CapCut(jianying) / 快手(kuaishou).

- bcut     B站必剪，中文首选，句级+逐字毫秒时间戳。
- jianying 海外版 CapCut 桌面端通用字幕转写接口（本地 MD5 签名 + BytePlus VOD SigV4 + v3），句级+逐字毫秒时间戳。
- kuaishou 快手快影（服务端 501 已下线，不在 auto 链上，仅保留显式探测）。

Zero third-party deps (stdlib + ffmpeg on PATH)，与同目录 _free_asr_state.py 一起可直接丢到 free 主机跑。
Usage: python3 free_asr_client.py input.mp4 [--provider auto|bcut|jianying] [--srt out.srt] [--json out.json] [--check-upstream]
"""

from __future__ import annotations

import argparse
import binascii
from collections.abc import Callable
import contextvars
import datetime
import gzip
import hashlib
import hmac
import json
import math
import os
import random
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

try:
    from scripts import _free_asr_state as _fas
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _free_asr_state as _fas  # type: ignore[no-redef]

ASR_FAILURE_CLASSES, CAPCUT_QUERY_RL_MAX, RETRY_AFTER_MAX_S = _fas.ASR_FAILURE_CLASSES, _fas.CAPCUT_QUERY_RL_MAX, _fas.RETRY_AFTER_MAX_S
THROTTLE_HTTP = _fas.THROTTLE_HTTP
AsrError, AsrThrottled, AsrBudgetExhausted = _fas.AsrError, _fas.AsrThrottled, _fas.AsrBudgetExhausted
AsrThrottledBudgetExhausted, _CapCutQueryRateLimited = _fas.AsrThrottledBudgetExhausted, _fas._CapCutQueryRateLimited
classify_asr_failure, ensure, require = _fas.classify_asr_failure, _fas.ensure, _fas.require
_is_throttle_signal, _nonneg_float = _fas.is_throttle_signal, _fas.nonneg_float
_normalize_serial_state, _read_serial_state = _fas.normalize_provider_state, _fas.read_provider_state
_transition_serial_state, _extract_upstream_constants = _fas.transition_provider_state, _fas.extract_upstream_constants

UA_BILI = "Bilibili/1.0.0"
RETRYABLE_HTTP = {412, 429, 500, 502, 503, 504}
MAX_TRIES = 4
CAPCUT_QUERY_BACKOFF_BASE_S = 2.0
CAPCUT_QUERY_BACKOFF_MAX_S = 8.0

# Host-wide adaptive cooldown (U152/U304): throttled answers share cooldown files (atomic replace, no lock),
# doubling up to COOLDOWN_MAX_S; callers give up after RATE_LIMIT_BUDGET_S.
RATE_LIMIT_BUDGET_S = float(os.environ.get("FREE_ASR_RATE_LIMIT_BUDGET_S", "1500"))
COOLDOWN_FIRST_S, COOLDOWN_MAX_S, BCUT_TASK_TRIES, ROUNDS_MAX = 15.0, 300.0, 4, 3
_DEFAULT_COOLDOWN_FILE = Path(os.environ.get("FREE_ASR_COOLDOWN_DIR") or tempfile.gettempdir()) / "free-asr-bcut-cooldown.json"
COOLDOWN_FILE = _DEFAULT_COOLDOWN_FILE
_HELD_LOCKS = threading.local()
_sleep, _now = time.sleep, time.time


@require(lambda streak: streak >= 1)
@ensure(lambda streak, result: 2.0 <= result <= 8.0 and (streak > 1 or result == 2.0))
def _capcut_query_backoff_s(streak: int) -> float:
    return min(CAPCUT_QUERY_BACKOFF_MAX_S, CAPCUT_QUERY_BACKOFF_BASE_S * (2 ** (streak - 1)))


# The end (in `_now` seconds) of the time limit the running provider call was given; None = no limit.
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
    return _fas.serial_paced_call(provider, fn, now_fn=_now, pause_fn=_pause, until_var=_until,
                                  held_locks=_HELD_LOCKS, cooldown_file_fn=_cooldown_file)


def _retry_after(headers: dict | object) -> float | None:
    return _fas.retry_after_seconds(headers, _now)


def _read_cooldown(provider: str = "bcut") -> dict:
    try:
        doc = json.loads(_cooldown_file(provider).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


@ensure(lambda result: math.isfinite(result) and result >= 0.0)
def _cooldown_left(provider: str = "bcut") -> float:
    now = _now()
    best = max(0.0, _nonneg_float(_read_cooldown(provider).get("until")) - now)
    for d in _fas.pacer_state_dirs(_cooldown_file("bcut").parent):
        sp = d / f"{provider}.json"
        if sp.is_file():
            st = _read_serial_state(sp)
            if st["last"] == "RATE_LIMITED":
                best = max(best, st["not_before"] - now)
    return best


def _down_left(provider: str = "bcut") -> float:
    return _fas.provider_down_left(provider, _cooldown_file("bcut").parent, _now())


def provider_unavailable_left(provider: str = "bcut") -> float:
    return max(_cooldown_left(provider), _down_left(provider))


def _wait_cooldown(provider: str = "bcut") -> None:
    left = _cooldown_left(provider)
    if left > 0:
        if _until.get() is not None:
            raise AsrThrottled(f"{provider} is cooling down for {left:.0f}s more",
                               retry_after=left, from_local_cooldown=True)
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
            cls = classify_asr_failure(stage="CREATE", http_code=e.code, msg=str(last_err),
                                       http_attempt=failures + 1, http_max_tries=MAX_TRIES)
            if cls == "PROVIDER_THROTTLED":
                _throttled(str(last_err), deadline, last_err, _retry_after(e.headers))
                continue
            if cls == "TASK_RETRYABLE":
                failures += 1
                _pause(2 ** failures)
                continue
            raise last_err from e
        code = payload.get("code")
        if code:
            last_err = AsrError(f"bcut API code {code}: {payload.get('message')}")
            if classify_asr_failure(stage="CREATE", api_code=code, msg=str(payload.get("message") or "")) == "PROVIDER_THROTTLED":
                _throttled(str(last_err), deadline, last_err)
                continue
            raise last_err
        _note_answered()
        return payload["data"]


def _throttled(reason: str, deadline: float, err: AsrError,
               retry_after: float | None = None, provider: str = "bcut") -> None:
    wait = _note_throttled(reason, provider, retry_after)
    if _until.get() is not None:
        raise AsrThrottled(f"{provider} throttled (cooldown {wait:.0f}s noted): {reason}",
                           retry_after=retry_after) from err
    if _now() + wait > deadline:
        raise AsrThrottled(f"{provider} still throttled after {RATE_LIMIT_BUDGET_S:.0f}s of waiting: {reason}",
                           retry_after=retry_after) from err
    _pause(wait)


class _TaskFailed(AsrError):
    """bcut accepted the audio and then reported the task failed (state 3)."""


def transcribe_bcut(sound: bytes, *, poll_interval: float = 3.0,
                    poll_timeout: float = 900.0, log: Callable[..., object] = print) -> dict:
    def _run() -> dict:
        for attempt in range(1, BCUT_TASK_TRIES + 1):
            try:
                return _bcut_job(sound, poll_interval=poll_interval, poll_timeout=poll_timeout, log=log)
            except _TaskFailed as e:
                if classify_asr_failure(task_state3=True, task_attempt=attempt, task_max_tries=BCUT_TASK_TRIES) != "TASK_RETRYABLE":
                    raise
                wait = float(2 ** attempt)
                until = _until.get()
                if until is not None and until - _now() - wait <= 0:
                    raise
                log(f"[bcut] {e}; submitting again in {wait:.0f}s ({attempt}/{BCUT_TASK_TRIES})")
                _pause(wait)
        raise AssertionError("unreachable")
    return _serial_paced_call("bcut", _run)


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
    stage_cls = "POLL" if stage == "common_task/query" else "CREATE"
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
            cls = classify_asr_failure(stage=stage_cls, http_code=e.code, msg=str(err),
                                       poll_rl_streak=1, http_attempt=failures + 1, http_max_tries=MAX_TRIES)
            if cls == "POLL_THROTTLED_INPLACE":
                raise _CapCutQueryRateLimited(f"CapCut {stage} HTTP {e.code} rate-limited",
                                              ret=e.code, errmsg=str(err)) from e
            if cls == "PROVIDER_THROTTLED":
                _throttled(str(err), deadline, err, _retry_after(e.headers), provider="jianying")
                continue
            if cls == "TASK_RETRYABLE":
                failures += 1
                _pause(2 ** failures)
                continue
            raise err from e
        ret = payload.get("ret")
        if ret not in (None, 0, "0", ""):
            errmsg = str(payload.get("errmsg") or payload.get("message") or ret)[:200]
            cls = classify_asr_failure(stage=stage_cls, api_code=ret, msg=errmsg, poll_rl_streak=1)
            if cls == "POLL_THROTTLED_INPLACE":
                raise _CapCutQueryRateLimited(f"CapCut {stage} rate-limited (ret={ret}): {errmsg}",
                                              ret=ret, errmsg=errmsg)
            if cls == "PROVIDER_THROTTLED":
                err = AsrThrottled(f"CapCut {stage} rate-limited (ret={ret}): {errmsg}")
                _throttled(str(err), deadline, err, provider="jianying")
                continue
            raise AsrError(f"CapCut {stage} failed (ret={ret}): {errmsg}")
        _note_answered("jianying")
        return payload


_probe_media_duration_ms = _fas.probe_media_duration_ms
_clamp_span_ms = _fas.clamp_span_ms


def _probe_audio_duration_ms(sound: bytes) -> int:
    return _probe_media_duration_ms(sound) or max(1000, int(len(sound) * 1000 // 7500) + 1000)


def transcribe_jianying(sound: bytes, *, poll_interval: float = 3.0, poll_timeout: float = 900.0,
                        log: Callable[..., object] = print, language: str = "zh-CN",
                        initial_poll_delay: float | None = None) -> dict:
    """Transcribe `sound` via CapCut's common_task speech endpoint (`cc_audio_subtitle_asr` v3)."""
    return _serial_paced_call("jianying", lambda: _jianying_job(
        sound, poll_interval=poll_interval, poll_timeout=poll_timeout, log=log, language=language, initial_poll_delay=initial_poll_delay))


def _jianying_job(sound: bytes, *, poll_interval: float, poll_timeout: float,
                  log: Callable[..., object], language: str, initial_poll_delay: float | None) -> dict:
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
    d0 = (min(poll_interval, 2.0) if poll_interval >= 1.0 else 0.0) if initial_poll_delay is None else max(0.0, float(initial_poll_delay))
    if d0 > 0:
        _pause(d0)
    deadline, poll_rl_streak = time.monotonic() + poll_timeout, 0
    while time.monotonic() < deadline:
        asked = _now()
        query_url = f"{CAPCUT_API_BASE}/lv/v1/common_task/query?{urllib.parse.urlencode(_capcut_query(device, include_region=False))}"
        try:
            rsp = _capcut_call(query_url, make_headers=lambda u=query_url: _capcut_headers(device, u, query_body, appid=False),
                               data=query_body.encode("utf-8"), method="POST", timeout=60.0, stage="common_task/query")
        except _CapCutQueryRateLimited as rl_err:
            poll_rl_streak += 1
            if poll_rl_streak <= CAPCUT_QUERY_RL_MAX:
                backoff = _capcut_query_backoff_s(poll_rl_streak)
                if time.monotonic() + backoff < deadline:
                    log(f"[jianying/capcut] query rate-limited ({poll_rl_streak}/{CAPCUT_QUERY_RL_MAX}), backing off {backoff:.0f}s on job {job_id}")
                    _pause(backoff)
                    continue
            reason = f"jianying query rate-limited {poll_rl_streak} times in a row on job {job_id}: {rl_err}"
            _note_throttled(reason, provider="jianying")
            raise AsrThrottled(reason) from rl_err
        poll_rl_streak = 0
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
    return _serial_paced_call("kuaishou", lambda: _kuaishou_job(sound, log=log))


def _kuaishou_job(sound: bytes, *, log: Callable[..., object]) -> dict:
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


def _transcribe_local_xasr(sound: bytes, **kw: object) -> dict:
    mod = __import__("scripts._local_xasr", fromlist=["transcribe_local_xasr"]) if "scripts" in sys.modules else __import__("_local_xasr")
    return mod.transcribe_local_xasr(sound, **kw)  # type: ignore[no-any-return]
PROVIDERS: dict[str, Callable[..., dict]] = {"bcut": transcribe_bcut, "jianying": transcribe_jianying, "kuaishou": transcribe_kuaishou, "local_xasr": _transcribe_local_xasr}
AUTO_CHAIN = ["bcut", "jianying"]  # kuaishou is server-side dead (501); excluded from auto failover.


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
    """First provider in chain that answers; time-limited calls skip cooling providers and wait up to `wait_budget_s`."""
    if not isinstance(sound, (bytes, bytearray)):
        raise TypeError("sound must be bytes")
    if budget_s is not None and (isinstance(budget_s, bool) or not isinstance(budget_s, (int, float))
                                 or not math.isfinite(budget_s) or budget_s < 0):
        raise ValueError(f"invalid budget_s: {budget_s!r}")
    chain = _fas.resolve_provider_chain(provider, AUTO_CHAIN)
    errors: list[str] = []
    out_of_time, waited = False, 0.0
    all_throttled, all_local_cd, max_retry_after = True, True, None
    for round_ in range(ROUNDS_MAX):
        retry: list[str] = []
        for name in chain:
            token = _until.set(None if budget_s is None else _now() + budget_s)
            try:
                fn = PROVIDERS[name]
                if (down_left := _down_left(name)) > 0:
                    raise AsrError(f"{name} is marked down for {down_left:.0f}s", failure_class="PROVIDER_ERROR")
                _wait_cooldown(name)
                t0 = time.monotonic()
                result = _serial_paced_call(
                    name, lambda f=fn: f(sound, poll_interval=poll_interval, poll_timeout=poll_timeout, log=log)
                )
                _note_answered(name)
                result.update(provider=name, elapsed_s=round(time.monotonic() - t0, 1),
                              waited_s=round(waited, 1), failed_over=errors)
                return result
            except Exception as e:  # noqa: BLE001 - failover 后统一上报
                ev_cls = classify_asr_failure(error=e)
                if ev_cls == "LOCAL_HANDOFF":
                    raise
                again = _throttle_wait(name, e)
                if ev_cls == "PROVIDER_THROTTLED":
                    ra = getattr(e, "retry_after", None)
                    if ra is not None:
                        max_retry_after = ra if max_retry_after is None else max(max_retry_after, ra)
                    if not getattr(e, "from_local_cooldown", False):
                        all_local_cd = False
                else:
                    all_throttled, all_local_cd = False, False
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
    if errors and all_throttled:
        if out_of_time:
            raise AsrThrottledBudgetExhausted(message, retry_after=max_retry_after, from_local_cooldown=all_local_cd)
        raise AsrThrottled(message, retry_after=max_retry_after, from_local_cooldown=all_local_cd)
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
