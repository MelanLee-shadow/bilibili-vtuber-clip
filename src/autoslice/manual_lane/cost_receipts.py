"""Read identity and billing fields from the lane's original text-call receipts."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonMap, JsonObject, JsonValue
    from .adapters import Remote


_FILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}\Z")
_REPLY_SUFFIX = re.compile(r"--reply-[0-9]+\Z")
_ATTRIBUTION = ("agy_model", "agy_conversation_id", "request_id", "billing_tier", "key_tier",
                "recorded_at", "timestamp_utc", "at", "timestamp", "completed_at")


def usd(value: JsonValue) -> Decimal | None:
    if type(value) not in (int, float, str) or value in ("", "UNKNOWN"):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def receipt_attribution(payload: JsonMap) -> JsonObject:
    result: JsonObject = {k: v for k in _ATTRIBUTION if isinstance(v := payload.get(k), str) and v not in ("", "UNKNOWN")}
    transport = payload.get("transport")
    if transport in ("agy_cli", "cpa_responses", "cpa_gemini_native", "openai_chat", "openai_chat_completions", "cpa_chat_completions", "chat_completions"):
        result["transport"] = transport
    elif transport in (None, "", "UNKNOWN"):
        # Older Responses receipts have no marker. The AGY variant has no HTTP 200 attempt.
        log = payload.get("http_log")
        completion = payload.get("completion")
        if (isinstance(completion, dict) and completion.get("complete") is True and isinstance(log, list)
                and any(isinstance(row, dict) and row.get("http") == 200 and row.get("status") == "FINISHED"
                        and row.get("complete") is True for row in log)):
            result["transport"] = "cpa_responses"
    if usd(amount := payload.get("cost_usd")) is not None:
        result["cost_usd"] = cast("int | float | str", amount)
    result.update(_answering_route(payload.get("http_log")))
    return result


def _answering_route(log: JsonValue) -> JsonObject:
    """The salted route tag and reported model the answering attempt recorded
    (cpa_text.py): the last whole 200 reply.  Left out when absent or UNKNOWN; no channel or price is derived from them."""
    rows = [row for row in log if isinstance(row, dict) and row.get("http") == 200 and row.get("status") == "FINISHED"
            and row.get("complete") is True] if isinstance(log, list) else []
    return {k: v for k in ("route_tag", "reported_model") if rows and isinstance(v := rows[-1].get(k), str) and v not in ("", "UNKNOWN")}


def clip_key(state: JsonMap, clip_dir: Path, work_root: Path) -> str | None:
    clip, session = state.get("clip"), state.get("session")
    if not isinstance(clip, dict):
        return None
    cid = clip.get("cid")
    day = clip.get("recording_date") or (session.get("recording_date") if isinstance(session, dict) else None)
    if not isinstance(cid, str) or cid != clip_dir.name or not _FILE_ID.fullmatch(cid) or not isinstance(day, str):
        return None
    if isinstance(session, dict) and session.get("recording_date") not in (None, "", day):
        return None
    try:
        if date.fromisoformat(day).isoformat() != day:
            return None
    except ValueError:
        return None
    key = f"{day}/{cid}"
    return key if clip.get("remote_dir") in (None, "", str(work_root / key)) else None


def receipt_call(row: JsonMap) -> str:
    call = row.get("call_id")
    if (not isinstance(call, str) or not _FILE_ID.fullmatch(call) or not row.get("prompt_sha256")
            or not row.get("response_sha256") or not row.get("model")):
        return ""
    return f"{call}--fallback" if row.get("fallback_from") else call


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _projection(path: Path) -> JsonObject:
    prompt = path.with_name(path.name.removesuffix(".out.json") + ".prompt.txt")
    try:
        if path.resolve() != path or prompt.resolve() != prompt:
            return {}
        payload = json.loads(path.read_bytes())
        if not isinstance(payload, dict) or payload.get("complete") is not True:
            return {}
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            return {}
        wire = prompt.read_bytes()
        if (not wire.endswith(b"\n") or payload.get("prompt_sha256") !=
                _sha(wire.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))):
            return {}
    except (OSError, ValueError, RuntimeError):
        return {}
    return {**receipt_attribution(payload), "prompt_sha256": _sha(wire[:-1]),
            "response_sha256": _sha(text.encode()), "model": payload.get("model"), "effort": payload.get("effort"),
            "max_output_tokens": payload.get("max_output_tokens", 16000), "usage": payload.get("usage"),
            "attempts": payload.get("attempts"), "budget_attempts": payload.get("budget_attempts")}


def _collect(root: Path, wanted: dict[str, list[str]]) -> dict[str, dict[str, list[JsonObject]]]:
    root = root.resolve()
    found: dict[str, dict[str, list[JsonObject]]] = {}
    for key, calls in wanted.items():
        day, _, cid = key.partition("/")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not _FILE_ID.fullmatch(cid):
            continue
        folder = root / day / cid / "cpa"
        if folder.resolve() != folder:
            continue
        by_call: dict[str, list[JsonObject]] = {}
        requested = set(calls)
        for path in sorted(folder.glob("*.out.json")):
            stem = path.name.removesuffix(".out.json")
            call = stem if stem in requested else _REPLY_SUFFIX.sub("", stem)
            if call in requested and (row := _projection(path)):
                by_call.setdefault(call, []).append(row)
        if by_call:
            found[key] = by_call
    return found


def read_receipts(root: Path, wanted: dict[str, list[str]],
                  remote: Remote | None = None) -> dict[str, dict[str, list[JsonObject]]]:
    from .adapters import REMOTE_SYSTEM_PY, SshRemote, _ssh

    if not wanted:
        return {}
    if not isinstance(remote, SshRemote):
        return _collect(root, wanted)
    import shlex

    # The same pure reader runs on the media host. Only metadata leaves it and no remote script is written.
    command = shlex.join((REMOTE_SYSTEM_PY, "-B", "-c", Path(__file__).read_text(encoding="utf-8"), str(root)))
    response = _ssh(remote.host, command, timeout=40, input_bytes=json.dumps(wanted).encode())
    if response.rc != 0:
        raise OSError(f"media billing receipt read failed (rc={response.rc})")
    return cast("dict[str, dict[str, list[JsonObject]]]", json.loads(response.stdout))


def match_receipt(row: JsonObject, receipts: dict[str, list[JsonObject]]) -> JsonObject:
    matching = []
    for candidate in receipts.get(receipt_call(row), ()):
        if not all(row.get(k) == candidate.get(k) for k in ("model", "prompt_sha256", "response_sha256")):
            continue
        if any(row.get(k) not in (None, "", "UNKNOWN", {}) and candidate.get(k) not in (None, "", "UNKNOWN", {})
               and row[k] != candidate[k]
               for k in ("effort", "max_output_tokens", "usage", "transport", "request_id", "agy_conversation_id",
                         "attempts", "budget_attempts")):
            continue
        matching.append(candidate)
    if len(matching) != 1:
        return row
    return {**row, **{k: v for k, v in matching[0].items() if v is not None}}


if __name__ == "__main__":
    print(json.dumps(_collect(Path(sys.argv[1]), json.load(sys.stdin))))
