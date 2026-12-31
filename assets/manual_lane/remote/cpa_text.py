#!/usr/bin/env python3
"""cpa_text.py PROMPT_FILE OUT_JSON [--model gpt-6.2-sol] [--effort medium] [--max-tokens 16000] [--stream]

The manual-lane CPA text client.  Same request shape and streaming aggregation as the title judge's
cpa_text.py (lidousha-title-cover judge-prompt.md): /responses, gpt-6.2-sol, effort medium, stream on.
Non-streaming long outputs hit the ~100-125 s Cloudflare/sudocode limit and come back as 524.

Deviation from the title judge's copy, per the 10-31 CPA diagnosis (cpa-503-20261031/RESULT.md):
after a 524 or a 503 auth_unavailable the client waits 150 s before any retry.  Re-sending at once only
gets a local 503 and keeps the credential cooling.

TASK-26: an answer counts only when the provider says it is whole.  The 11-02 probe (sudocode-chat route, gpt-6.1-sol,
medium, stream) showed response.created, response.in_progress, response.output_item.added, response.content_part.added,
response.output_text.delta x N, response.output_text.done, response.content_part.done, response.output_item.done,
response.completed; the terminal response had status "completed", no incomplete_details, and its message item status
"completed".  CPA (CLIProxyAPI) ends an answer the provider cut with response.incomplete (status "incomplete",
incomplete_details.reason max_output_tokens or content_filter, item status "incomplete") and an upstream failure after
the stream started with `event: error` or response.failed; a stream that just stops has no terminal event.  Each of
those is incomplete: the attempt is retried like an empty answer, and when the tries run out no text is written
(exit 1, `reason` says why).  Half an answer never reaches a parser.

Run on OCI3 by the root wrapper that loads cpa.env (CPA_BASE_URL / CPA_API_KEY); the key is never printed.
Writes OUT_JSON = {model, effort, stream, prompt_sha256, complete, reason, completion, text, partial_chars, usage,
attempts, budget_attempts, elapsed_seconds, http_log}; attempts counts every recorded request, while
budget_attempts excludes only definite, text-free quota refusals.  FILTER_STREAK answers held back in a row
(content_filter or empty) end the tries early and write `filtered_streak`: the caller asks the fallback model instead.
"""
import argparse
import base64
import contextlib
import fcntl
import hashlib
import http.client
import importlib.util
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

COOLDOWN_SECONDS = 150.0
# A model whose answers to this request were held back this many times in a row is not asked again: the caller moves
# to the fallback model (step_io._ask_cpa, REQUIREMENTS §8).  Filtering is random (2026-12-03 1493180: Hydrogen gave an
# empty answer, a content_filter, then the answer), so a few tries stay; Neon's ten held-back answers took 498 s.
FILTER_STREAK = 3
IDLE_TIMEOUT_SECONDS = 600
TERMINAL_EVENTS = ("response.completed", "response.incomplete", "response.failed", "error")


def _failure_class():
    """provider_failure_class, the one definition of a call outcome: the copy uploaded next to the tool, else the deployed
    repo's (the lane sets MANUAL_LANE_REMOTE_REPO; a checkout runs it in place)."""
    try:
        import provider_failure_class      # uploaded next to the tool (adapters.SshCpaJudge.ask): the same version as this file
        return provider_failure_class
    except ImportError:
        pass
    repo = os.environ.get("MANUAL_LANE_REMOTE_REPO") or str(Path(__file__).resolve().parents[3])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from src.autoslice import provider_failure_class
    return provider_failure_class


pfc = _failure_class()


def _busy_window_module():
    """cpa_busy_window, the shared retry budget and busy window of a model: uploaded next to this tool, else the file beside it."""
    try:
        import cpa_busy_window
        return cpa_busy_window
    except ImportError:
        spec = importlib.util.spec_from_file_location("cpa_busy_window", Path(__file__).with_name("cpa_busy_window.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


busy_window = _busy_window_module()


def _quality_feedback_module():
    try:
        import cpa_quality_feedback
        return cpa_quality_feedback
    except ImportError:
        pass
    for cand in (
        Path(__file__).with_name("cpa_quality_feedback.py"),
        Path(os.environ.get("MANUAL_LANE_REMOTE_REPO") or Path(__file__).resolve().parents[3]) / "assets/manual_lane/remote/cpa_quality_feedback.py",
    ):
        if cand.is_file():
            try:
                spec = importlib.util.spec_from_file_location("cpa_quality_feedback", cand)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception:
                return None
    return None


quality_feedback = _quality_feedback_module()


def build_body(prompt, model="gpt-6.2-sol", effort="medium", max_tokens=16000, stream=True, cache_key=None,
               response_format=None, images=()):
    """`response_format` is the Responses `text.format` object; `images` is an optional sequence of `(label, b64_jpeg)`."""
    if images:
        content = [{"type": "input_text", "text": prompt}]
        for label, b64 in images:
            if label:
                content.append({"type": "input_text", "text": f"[附图：{label}]"})
            content.append({"type": "input_image", "image_url": "data:image/jpeg;base64," + b64})
        input_val = [{"role": "user", "content": content}]
    else:
        input_val = prompt
    body = {"model": model, "input": input_val, "reasoning": {"effort": effort}, "max_output_tokens": max_tokens}
    if response_format:
        body["text"] = {"format": response_format}
    if cache_key and model.startswith("gpt-"):
        body["prompt_cache_key"] = cache_key
    if stream:
        body["stream"] = True
    return body


def _iter_sse_events(lines):
    for raw in lines:
        line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else str(raw).strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            yield json.loads(data)
        except ValueError:
            continue


def collect_stream_text(lines, *, include_model=False):
    """Aggregate a /responses SSE stream.  Returns (text, usage, completion); `completion` is the provider's word on
    the end of the answer (completion_of).  The text is the deltas, or the terminal response's text when no delta came."""
    buf, done_text, terminal, items = "", None, None, []
    for event in _iter_sse_events(lines):
        kind = event.get("type")
        if kind == "response.output_text.delta":
            buf += event.get("delta", "")
        elif kind == "response.output_text.done":
            done_text = (done_text or "") + (event.get("text") or "")
        elif kind == "response.output_item.done":
            items.append(event.get("item") or {})
        elif kind in TERMINAL_EVENTS:
            terminal = event
    response = (terminal or {}).get("response") or {}
    if terminal and terminal.get("type") == "error" and not response:
        response = {"error": terminal.get("error") or {k: v for k, v in terminal.items() if k != "type"}}
    text = buf or text_from_payload(response)
    completion = completion_of(response, terminal=(terminal or {}).get("type"), text=text, done_text=done_text,
                               items=items)
    if include_model:
        completion['reported_model'] = reported_model(response)
    return text, response.get("usage"), completion


def reported_model(payload):
    model = payload.get('model') if isinstance(payload, dict) else None
    return model if isinstance(model, str) and re.fullmatch(r'[A-Za-z0-9_.:/-]{1,128}', model) else 'UNKNOWN'


def route_fields(a, headers):
    """What one http-log row records of the route: the salted tag with --route-salt (pfc.route_tag), nothing else of the account."""
    return {'route_tag': pfc.route_tag(a.route_salt, headers)} if a.route_salt is not None else {}


def completion_of(response, *, terminal="response.completed", text=None, done_text=None, items=()):
    """Whether `response` is a whole answer, by the provider's own signals: {complete, reason, terminal, status,
    incomplete_details, error, item_statuses}.  Whole only when the terminal event is response.completed, the status
    is "completed" with no incomplete_details or error, every message item is "completed", the streamed text equals
    the final text the provider sent (output_text.done, the terminal response), and the text is not empty.
    A non-streamed payload passes its own object with the default terminal."""
    text = text_from_payload(response) if text is None else text
    message_items = [i for i in [*items, *(response.get("output") or [])]
                     if isinstance(i, dict) and i.get("type") == "message"]
    item_statuses = [i.get("status") for i in message_items]
    final_text = text_from_payload(response)
    info = {"terminal": terminal, "status": response.get("status"),
            "incomplete_details": response.get("incomplete_details"), "error": response.get("error"),
            "item_statuses": item_statuses}
    detail = json.dumps(info["incomplete_details"] or info["error"], ensure_ascii=False)
    if terminal is None:
        reason = "NO_TERMINAL_EVENT: the stream ended without response.completed"
    elif terminal != "response.completed":
        reason = f"TERMINAL {terminal}: {detail}"
    elif info["status"] != "completed":
        reason = f"STATUS {info['status']}: {detail}"
    elif info["incomplete_details"] or info["error"]:
        reason = f"INCOMPLETE_DETAILS: {detail}"
    elif any(s != "completed" for s in item_statuses):
        reason = f"ITEM_STATUS: {item_statuses}"
    elif (done_text is not None and done_text != text) or (final_text and final_text != text):
        reason = f"TEXT_MISMATCH: streamed {len(text)} chars, provider final {len(done_text or final_text)}"
    elif not text.strip():
        reason = "EMPTY_ANSWER"
    else:
        reason = None
    return {"complete": reason is None, "reason": reason, **info}


def text_from_payload(payload):
    text = payload.get("output_text") or ""
    if not text:
        for item in payload.get("output") or []:
            if item.get("type") == "message":
                text += "".join(c.get("text", "") for c in item.get("content") or [])
    return text


def wait_seconds(attempt, status=None, retry_after=None):
    # A missing reply is retried immediately once; a server's Retry-After is a lower bound.
    delay = 0.0 if attempt == 1 else min(60, 2 ** min(attempt - 1, 6)) + random.random()
    if status in (524, 503):
        delay = max(delay, COOLDOWN_SECONDS + random.random())
    if retry_after:
        try:
            requested = float(retry_after)
        except ValueError:
            try:
                requested = parsedate_to_datetime(retry_after).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                requested = 0.0
        delay = max(delay, requested)
    return delay


def write_json(path, value):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(value, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def previous_output(path, prompt, a):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    if not text.strip():        # an empty file is no earlier answer and no earlier attempt
        return None
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("CPA_PREVIOUS_OUTPUT_INVALID")
    if (value.get("prompt_sha256") != hashlib.sha256(prompt.encode()).hexdigest()
            or value.get("model") != a.model or value.get("effort") != a.effort
            or value.get("max_output_tokens", 16000) != a.max_tokens
            or value.get("stream") is not a.stream):
        return None
    return value


def row_codes(row):
    """The upstream error-code strings a log row carries: its provider_error, else the error object of its body or of its
    terminal-event reason."""
    error = row.get("provider_error")
    if not isinstance(error, dict):
        raw = row.get("reason", "")
        prefixes = ("TERMINAL error: ", "TERMINAL response.failed: ")
        if not isinstance(raw, str) or not raw.startswith(prefixes):
            raw = row.get("body", "")
        else:
            raw = raw.split(": ", 1)[1]
        try:
            error = json.loads(raw)
            if isinstance(error, dict) and isinstance(error.get("error"), dict):
                error = error["error"]
        except (TypeError, ValueError):
            return []
    return [error[k] for k in ("code", "type") if isinstance(error, dict) and isinstance(error.get(k), str)]


def row_kind(row):
    """The kind (provider_failure_class) of one finished attempt of the log."""
    http = row.get("http")
    reason = row.get("reason") if isinstance(row.get("reason"), str) else ""
    whole = row.get("complete") is True and row.get("chars", 0) > 0
    return pfc.classify_failure(http if type(http) is int else None, row.get("seconds"), whole, row_codes(row),
                                f"{reason} {row.get('error', '')} {row.get('body', '')}", cut=not whole and row.get("chars", 0) > 0)


def definite_quota_failure(row):
    """A finished incomplete attempt whose provider/terminal error carries a definite quota or balance code: the refusal is
    final, it is not asked again (a window) and costs no try."""
    if row.get("status") != "FINISHED" or row.get("complete") is True:
        return False
    http = row.get("http")
    if type(http) is not int or not (http == 200 or 400 <= http <= 599):
        return False
    if http == 200 and row.get("complete") is not False:
        return False
    return pfc.definite_refusal_code(row_codes(row)) is not None


def held_back(row):
    """A finished HTTP 200 answer the provider held back (pfc.FILTERED): an explicit content_filter, or no text at all
    (EMPTY_ANSWER -- Gemini's safety block often comes back empty: 8 of the 10 1493180 answers)."""
    return row.get("status") == "FINISHED" and row.get("http") == 200 and row_kind(row) == pfc.FILTERED


def open_channel_window(model, row):
    """Close this model's CPA channel for a window (pfc.open_window): what a refusal that will not lift costs every later
    call on the host is then no request at all."""
    return pfc.open_window(pfc.channel_key("cpa", model), row_kind(row),
                           code=pfc.definite_refusal_code(row_codes(row)) or "")


def held_back_streak(log):
    """How many of the last answers in a row (this model, this request, journal included) were held back."""
    n = 0
    for row in reversed(log):
        if not held_back(row):
            break
        n += 1
    return n


def _fast_break_quota(log, ledger, journal_path, model):
    """A refusal that will not lift by asking again (pfc.BALANCE, or a definite quota code): no further try, and the model's
    CPA channel is closed for a window every later call on the host reads."""
    if not (row_kind(log[-1]) == pfc.BALANCE or definite_quota_failure(log[-1])):
        return False
    log[-1]["quota_refusal"] = quota_refusal(log[-1])
    open_channel_window(model, log[-1])
    ledger["next_not_before"] = 0
    if journal_path:
        write_json(journal_path, ledger)
    return True


def quota_refusal(row):
    """Only a finished, text-free provider error with a definite quota code/type is exempt."""
    return row.get("chars", 0) == 0 and definite_quota_failure(row)


def initial_journal(path, previous, request_key):
    if path.exists():
        ledger = json.loads(path.read_text(encoding="utf-8"))
        if ledger.get("request_key") != request_key or not isinstance(ledger.get("http_log"), list):
            raise ValueError("CPA_RETRY_JOURNAL_INVALID")
    else:
        history = [] if previous is None else previous.get("http_log")
        count = 0 if previous is None else previous.get("attempts")
        if not isinstance(history, list) or type(count) is not int or len(history) != count:
            raise ValueError("CPA_LEGACY_ATTEMPTS_UNKNOWN")
        ledger = {"request_key": request_key, "http_log": history, "next_not_before": 0}
        write_json(path, ledger)
    log = ledger["http_log"]
    if any(not isinstance(row, dict) or row.get("attempt") != i for i, row in enumerate(log, 1)):
        raise ValueError("CPA_RETRY_JOURNAL_INVALID")
    for row in log:
        row["quota_refusal"] = quota_refusal(row)
    return ledger


def archive_output(path, journal_dir):
    out_path = Path(path)
    if journal_dir and out_path.exists():
        old = out_path.read_bytes()
        archived = Path(journal_dir) / (hashlib.sha256(old).hexdigest() + ".legacy-output.json")
        if not archived.exists():
            archived.write_bytes(old)


def _collect_openai_chat_stream(lines, *, include_model=False):
    """Aggregate an OpenAI chat-completions SSE stream into (text, usage, completion)."""
    buf, usage, finish, reported = "", None, None, "UNKNOWN"
    for event in _iter_sse_events(lines):
        if isinstance(event.get("model"), str) and event["model"].strip():
            reported = event["model"].strip()
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        choices = event.get("choices") or []
        if choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta") or {}
            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                buf += delta["content"]
            if choices[0].get("finish_reason"):
                finish = str(choices[0]["finish_reason"])
    ok = finish in ("stop", None) and bool(buf.strip()) and finish == "stop"
    reason = None if ok else (f"FINISH_REASON {finish}" if finish and finish != "stop" else ("EMPTY_ANSWER" if not buf.strip() else "NO_TERMINAL_EVENT"))
    completion = {"complete": ok, "reason": reason, "terminal": finish, "status": "completed" if ok else "incomplete",
                  "incomplete_details": {"reason": finish} if not ok and finish else None, "error": None, "item_statuses": []}
    if include_model:
        completion["reported_model"] = reported
    return buf, usage, completion


def _completion_from_protocol_reply(payload, extractor, ok_finish, *, include_model=False):
    text, usage, finish, reported = extractor(payload)
    err = payload.get("error") if isinstance(payload, dict) else None
    ok = not err and finish in ("", ok_finish) and bool(text.strip())
    reason = None if ok else (
        f"ERROR {err}" if err else (f"FINISH_REASON {finish}" if finish and finish != ok_finish else "EMPTY_ANSWER")
    )
    completion = {
        "complete": ok,
        "reason": reason,
        "terminal": finish or ok_finish,
        "status": "completed" if ok else "incomplete",
        "incomplete_details": {"reason": finish} if not ok and finish else None,
        "error": err,
        "item_statuses": [],
    }
    if include_model:
        completion["reported_model"] = reported
    return text, usage or None, completion


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt_file")
    ap.add_argument("out_json")
    ap.add_argument("--model", default="gpt-6.2-sol")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--max-tokens", type=int, default=16000)
    ap.add_argument("--tries", type=int, default=10)
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--cache-key")
    ap.add_argument("--response-format", type=json.loads, help="the Responses text.format object, as JSON")
    ap.add_argument("--journal-dir")
    ap.add_argument("--logical-id")
    ap.add_argument("--source", help="JSON: where this request came from (task, call, cid); relayed into the records, never read")
    ap.add_argument("--route-salt", help="record route_tag (salted hash of the answering account) and the reported model")
    ap.add_argument("--images-json", help="optional JSON file of [{label, path, sha256}] multimodal image attachments")
    a = ap.parse_args(argv)
    if a.route_salt == "":
        raise SystemExit("--route-salt must not be empty")
    if not 1 <= a.tries <= 10:
        raise SystemExit("tries must be between 1 and 10")
    base, key, _cred_src = pfc.resolve_api_credentials()
    if not base or not key:
        raise SystemExit("CPA_BASE_URL / CPA_API_KEY (or GEMINI_API_KEY / OPENAI_API_KEY) not set (load cpa.env first)")
    if a.response_format is not None and not (isinstance(a.response_format, dict) and a.response_format.get("type")):
        raise SystemExit("--response-format must be a JSON object with a type")
    prompt = Path(a.prompt_file).read_text(encoding="utf-8")
    loaded_images = []
    if a.images_json:
        for item in json.loads(Path(a.images_json).read_text(encoding="utf-8")):
            b64 = base64.b64encode(Path(item["path"]).read_bytes()).decode("ascii")
            loaded_images.append((str(item.get("label") or ""), b64))
    ep = pfc.resolve_slot_endpoint(
        a.model,
        "vision" if loaded_images else "text",
        base_url=base,
        api_key=key,
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    )
    fallback_chat = None
    if ep.protocol == "gemini_native":
        inline_parts = [(b64, "image/jpeg") for _label, b64 in loaded_images]
        resp_mime = "application/json" if a.response_format else ""
        payload = pfc.build_gemini_generate_body(prompt=prompt, max_tokens=a.max_tokens, inline_parts=inline_parts, response_mime_type=resp_mime)
    elif ep.protocol == "openai_chat":
        chat_payload = pfc.build_openai_chat_body(
            model=ep.wire_model,
            prompt=prompt,
            max_tokens=a.max_tokens,
            images=loaded_images,
            response_format=a.response_format,
            stream=a.stream,
        )
        resp_ep = pfc.should_probe_responses_before_chat(ep, base_url=base)
        if resp_ep is not None:
            fallback_chat = (ep, json.dumps(chat_payload).encode())
            ep = resp_ep
            payload = build_body(prompt, a.model, a.effort, a.max_tokens, a.stream, a.cache_key, a.response_format, images=loaded_images)
        else:
            payload = chat_payload
    else:
        payload = build_body(prompt, a.model, a.effort, a.max_tokens, a.stream, a.cache_key, a.response_format, images=loaded_images)
    body = json.dumps(payload).encode()
    request_key = a.logical_id
    if not request_key:
        # The route may change while the same answer and retry journal remain valid.
        key_payload = dict(payload)
        key_payload.pop("prompt_cache_key", None)
        request_key = hashlib.sha256(Path(a.out_json).name.encode() + b"\0" + json.dumps(key_payload).encode()).hexdigest()
    if len(request_key) != 64 or any(c not in "0123456789abcdef" for c in request_key):
        raise SystemExit("invalid logical request id")
    if a.journal_dir:
        Path(a.journal_dir).mkdir(parents=True, exist_ok=True)
        lock = open(Path(a.journal_dir) / (request_key + ".lock"), "a", encoding="utf-8")
    else:
        lock = contextlib.nullcontext()
    with lock:
        if a.journal_dir:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("CPA_REQUEST_IN_FLIGHT")
        return dispatch(a, prompt, body, request_key, base, key, endpoint=ep, fallback_chat=fallback_chat)


def _read_protocol_response(ep, resp, *, stream, record_route):
    if ep.protocol == "gemini_native":
        payload = json.loads(resp.read().decode("utf-8"))
        return _completion_from_protocol_reply(payload, pfc.extract_gemini_generate_reply, "STOP", include_model=record_route)
    if ep.protocol == "openai_chat":
        if stream:
            return _collect_openai_chat_stream(resp, include_model=record_route)
        payload = json.loads(resp.read().decode("utf-8"))
        return _completion_from_protocol_reply(payload, pfc.extract_openai_chat_reply, "stop", include_model=record_route)
    if stream:
        return collect_stream_text(resp, include_model=record_route)
    payload = json.loads(resp.read().decode("utf-8"))
    completion = completion_of(payload)
    if record_route:
        completion["reported_model"] = reported_model(payload)
    return text_from_payload(payload), payload.get("usage"), completion


def _emit_dispatch_feedback(a, prompt, source, *, headers, http_status, complete, error_code, elapsed_s, usage, attempt):
    if quality_feedback is None:
        return
    quality_feedback.emit_text_event(
        headers=headers, model=a.model, effort=a.effort, http_status=http_status,
        complete=complete, error_code=error_code,
        latency_ms=round(elapsed_s * 1000), sent_chars=len(prompt), has_images=bool(a.images_json),
        usage=usage, attempt_index=attempt, stage=str((source.get("source") or {}).get("task") or "cpa_text"),
        work_ref=a.route_salt,
    )


def _handle_http_error(exc, *, a, prompt, source, log, ledger, journal_path, began, attempt, secret="", body_bytes=None):
    log[-1].update(route_fields(a, exc.headers or {}))
    raw_bytes = exc.read() if body_bytes is None else body_bytes
    body_text = raw_bytes.decode("utf-8", "replace")
    safe_body = pfc.redact_secrets(body_text, secret)
    elapsed_s = round(time.time() - began, 1)
    log[-1].update(status="FINISHED", http=exc.code, body=safe_body[:300], seconds=elapsed_s)
    _emit_dispatch_feedback(
        a, prompt, source, headers=exc.headers or {}, http_status=exc.code,
        complete=False, error_code=f"http_{exc.code}", elapsed_s=elapsed_s, usage=None, attempt=attempt,
    )
    with contextlib.suppress(ValueError):
        error = json.loads(body_text)
        error = error.get("error", error) if isinstance(error, dict) else None
        if isinstance(error, dict):
            log[-1]["provider_error"] = {k: error.get(k) for k in ("code", "type")}
    completion = {"complete": False, "reason": f"HTTP {exc.code}"}
    kind = row_kind(log[-1])
    retry = kind in (pfc.UPSTREAM_BUSY, pfc.STALL) or (kind == pfc.QUOTA and not definite_quota_failure(log[-1]))
    if _fast_break_quota(log, ledger, journal_path, a.model) or not retry:
        return completion, None, True
    return completion, wait_seconds(attempt, exc.code, exc.headers.get("Retry-After")), False


def _run_dispatch_attempt(ep, body, fallback_chat, *, a, prompt, request_key, source, log, ledger, journal_path, began, attempt, record_route, busy, secret=""):
    text, usage, completion, wait = "", None, None, None
    while True:
        req_headers = dict(ep.headers)
        if ep.protocol == "cpa_responses":
            req_headers.update({
                "Idempotency-Key": request_key,
                "X-Client-Request-Id": request_key[:32],
                **({"Session-Id": a.cache_key} if a.cache_key else {}),
            })
        req = urllib.request.Request(ep.url, data=body, method="POST", headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=IDLE_TIMEOUT_SECONDS) as resp:
                resp_headers = getattr(resp, "headers", {})
                log[-1].update(route_fields(a, resp_headers))
                text, usage, completion = _read_protocol_response(ep, resp, stream=a.stream, record_route=record_route)
            if record_route:
                log[-1]["reported_model"] = completion.get("reported_model", "UNKNOWN")
            elapsed_s = round(time.time() - began, 1)
            log[-1].update(status="FINISHED", http=200, chars=len(text), complete=completion["complete"],
                           reason=completion["reason"], seconds=elapsed_s)
            _emit_dispatch_feedback(
                a, prompt, source, headers=resp_headers, http_status=200,
                complete=bool(completion["complete"]),
                error_code=None if completion["complete"] else str(completion.get("reason") or "incomplete")[:48],
                elapsed_s=elapsed_s, usage=usage, attempt=attempt,
            )
            if isinstance(completion.get("error"), dict):
                log[-1]["provider_error"] = {k: completion["error"].get(k) for k in ("code", "type")}
            if completion["complete"]:
                busy.answered()
            if completion["complete"] or _fast_break_quota(log, ledger, journal_path, a.model):
                return ep, body, fallback_chat, text, usage, completion, None, True
            if held_back_streak(log) >= FILTER_STREAK:
                ledger["next_not_before"] = 0
                return ep, body, fallback_chat, text, usage, completion, None, True
            return ep, body, fallback_chat, text, usage, completion, wait_seconds(attempt), False
        except urllib.error.HTTPError as exc:
            err_bytes = None
            if exc.code in pfc.RESPONSES_FALLBACK_STATUSES and fallback_chat is not None:
                err_bytes = exc.read()
                if pfc.is_endpoint_unsupported_status(exc.code, err_bytes):
                    ep, body = fallback_chat
                    fallback_chat = None
                    log[-1]["wire_sha256"] = hashlib.sha256(body).hexdigest()
                    continue
            completion, wait, break_outer = _handle_http_error(
                exc, a=a, prompt=prompt, source=source, log=log, ledger=ledger,
                journal_path=journal_path, began=began, attempt=attempt, secret=secret, body_bytes=err_bytes,
            )
            return ep, body, fallback_chat, text, usage, completion, wait, break_outer
        except (OSError, http.client.HTTPException, ValueError) as exc:  # network, timeout, cut or garbled stream
            log[-1].update(status="OUTCOME_UNKNOWN", error=pfc.redact_secrets(repr(exc), secret)[:200], seconds=round(time.time() - began, 1))
            completion = {"complete": False, "reason": f"ERROR {type(exc).__name__}"}
            return ep, body, fallback_chat, text, usage, completion, wait_seconds(attempt), False


def _protocol_transport(protocol: str) -> str:
    if protocol == "gemini_native":
        return "cpa_gemini_native"
    if protocol == "openai_chat":
        return "openai_chat"
    return "cpa_responses"


def _finalize_dispatch(a, prompt, t0, log, ledger, journal_path, terminal_path, source, text, usage, completion, busy, *, transport="cpa_responses"):
    complete = bool(completion and completion["complete"])
    for row in log:
        row["quota_refusal"] = quota_refusal(row)
    budget_attempts = sum(not quota_refusal(row) for row in log)
    reason = (completion or {}).get("reason") or "CPA_TEXT_RETRY_EXHAUSTED"
    if not complete and log and definite_quota_failure(log[-1]) and not reason.startswith("CPA_QUOTA_REFUSED"):
        reason = "CPA_QUOTA_REFUSED: " + reason
    out = {"model": a.model, "effort": a.effort, "max_output_tokens": a.max_tokens, "stream": a.stream,
           "transport": transport,
           "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "complete": complete,
           "reason": None if complete else reason,
           "completion": completion, "text": text if complete else "", "partial_chars": 0 if complete else len(text),
           "usage": usage, "attempts": len(log), "budget_attempts": budget_attempts,
           "elapsed_seconds": round(time.time() - t0, 1), "http_log": log, **source}
    if not complete and (streak := held_back_streak(log)) >= FILTER_STREAK:
        out["filtered_streak"] = streak
    if record := busy.record():
        out["busy_window"] = record
    with contextlib.suppress(OSError, ValueError):
        out["agy_failure"] = json.loads(Path(f"{a.out_json}.agy-failure.json").read_text(encoding="utf-8"))
    if terminal_path and complete:
        write_json(terminal_path, out)
    archive_output(a.out_json, a.journal_dir)
    write_json(a.out_json, out)
    if journal_path:
        write_json(journal_path, ledger)
    print(f"{a.out_json}: {'OK' if complete else 'FAILED ' + str(out['reason'])} attempts={len(log)} "
          f"{out['elapsed_seconds']}s")
    return 0 if complete else 1


def dispatch(a, prompt, body, request_key, base, key, endpoint=None, fallback_chat=None):
    ep = endpoint or pfc.resolve_slot_endpoint(
        a.model,
        "vision" if getattr(a, "images_json", None) else "text",
        base_url=base,
        api_key=key,
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    )
    record_route = a.route_salt is not None      # the reported model is not credential-derived
    t0 = time.time()
    previous = previous_output(a.out_json, prompt, a) if a.journal_dir else None
    if previous and previous.get("complete") is True and str(previous.get("text") or "").strip():
        print(f"{a.out_json}: REUSED terminal answer")
        return 0
    journal_path = Path(a.journal_dir) / (request_key + ".json") if a.journal_dir else None
    terminal_path = Path(a.journal_dir) / (request_key + ".terminal.json") if a.journal_dir else None
    if terminal_path and terminal_path.exists():
        terminal = previous_output(terminal_path, prompt, a)
        if not terminal or terminal.get("complete") is not True or not str(terminal.get("text") or "").strip():
            raise SystemExit("CPA_TERMINAL_IDENTITY_MISMATCH")
        archive_output(a.out_json, a.journal_dir)
        write_json(a.out_json, terminal)
        print(f"{a.out_json}: REUSED terminal answer")
        return 0
    ledger = initial_journal(journal_path, previous, request_key) if journal_path else {"http_log": [], "next_not_before": 0}
    source = {"source": json.loads(a.source)} if a.source else {}
    ledger.update(source)
    log, text, usage, completion = ledger["http_log"], "", None, None
    if any(row.get("complete") is True for row in log):
        raise SystemExit("CPA_TERMINAL_ANSWER_MISSING")
    window = pfc.window_until(pfc.channel_key("cpa", a.model))
    if window:        # a refusal of this model's channel is still in force: nothing is asked (2026-12-05: 444 repeats in an hour)
        completion = {"complete": False, "reason": (
            f"CPA_QUOTA_REFUSED: channel window open ({window.get('kind')} {window.get('code') or '-'}) until "
            f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(window['until'])))}, not asked")}
    busy, last_busy = busy_window.BusyWindow(pfc, a.model, clock=lambda: time.time()), False
    for run_attempt in range(1, (0 if window else a.tries) + 1):
        if sum(not quota_refusal(row) for row in log) >= a.tries:
            break
        if stop := busy.refusal(run_attempt, last_busy):    # the model is busy for every call (REQUIREMENTS §8): no more asking
            completion = completion if run_attempt > 1 else {"complete": False, "reason": stop}
            ledger["next_not_before"] = 0
            break
        attempt = len(log) + 1
        began = time.time()
        delay = max(0, ledger.get("next_not_before", 0) - time.time())
        if delay:
            time.sleep(delay)
        log.append({"attempt": attempt, "status": "STARTED", "billing": "UNKNOWN",
                    "wire_sha256": hashlib.sha256(body).hexdigest()})
        if journal_path:
            write_json(journal_path, ledger)
        ep, body, fallback_chat, text, usage, completion, wait, break_outer = _run_dispatch_attempt(
            ep, body, fallback_chat, a=a, prompt=prompt, request_key=request_key, source=source,
            log=log, ledger=ledger, journal_path=journal_path, began=began, attempt=attempt,
            record_route=record_route, busy=busy, secret=key,
        )
        if break_outer:
            break
        log[-1]["quota_refusal"] = quota_refusal(log[-1])
        last_busy = busy_window.is_busy_result(log[-1], row_kind(log[-1]), pfc)
        if last_busy:        # CPA has retried it inside already: remembered for the model, not for this call alone
            log[-1]["busy"] = True
            busy.busy()
        ledger["next_not_before"] = time.time() + (wait or 0) if run_attempt < a.tries else 0
        if journal_path:
            write_json(journal_path, ledger)
    return _finalize_dispatch(a, prompt, t0, log, ledger, journal_path, terminal_path, source, text, usage, completion, busy,
                              transport=_protocol_transport(ep.protocol))


if __name__ == "__main__":
    sys.exit(main())
