"""CPA vision dispatch and model-isolated cache for cover candidates and thumbnails."""

import base64
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request

from PIL import Image

from pick_frame import _definite_quota_error, _normalize_vision_reply, fallback_failed, pfc, primary_failure


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def output_text(payload):
    text = payload.get("output_text") or ""
    if not text:
        for item in payload.get("output") or []:
            if item.get("type") == "message":
                text += "".join(c.get("text", "") for c in item.get("content") or [])
    return text.strip()


def b64_jpeg(path, width=1280):
    with Image.open(path) as im:
        im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _read_cached_vision(raw_path, key_path, expected_key):
    if os.path.exists(raw_path) and os.path.exists(key_path):
        try:
            with open(key_path, encoding="utf-8") as fh:
                saved = json.load(fh)
            if saved == expected_key:
                with open(raw_path, encoding="utf-8") as fh2:
                    return output_text(json.load(fh2))
        except (OSError, ValueError):
            return None
    return None


def _build_cover_vision_body(ep, model, effort, content, max_tokens):
    if ep.protocol == "gemini_native":
        texts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "input_text"]
        inline_parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "input_image":
                url = str(p.get("image_url") or "")
                if url.startswith("data:") and ";base64," in url:
                    header, b64 = url.split(";base64,", 1)
                    inline_parts.append((b64, header[5:] or "image/jpeg"))
        return pfc.build_gemini_generate_body(prompt="\n".join(texts), max_tokens=max_tokens, inline_parts=inline_parts)
    if ep.protocol == "openai_chat":
        texts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "input_text"]
        images = [
            ("", str(p.get("image_url") or ""))
            for p in content
            if isinstance(p, dict) and p.get("type") == "input_image" and p.get("image_url")
        ]
        return pfc.build_openai_chat_body(model=ep.wire_model, prompt="\n".join(texts), max_tokens=max_tokens, images=images)
    return {"model": model, "reasoning": {"effort": effort}, "max_output_tokens": max_tokens,
            "input": [{"role": "user", "content": content}]}


def _send_vision_payload(base, api_key, model, effort, content, max_tokens=1600):
    ep = pfc.resolve_slot_endpoint(
        model,
        "vision",
        base_url=base,
        api_key=api_key,
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    )
    resp_ep = pfc.should_probe_responses_before_chat(ep, base_url=base)
    attempts = (resp_ep, ep) if resp_ep is not None else (ep,)
    raw_payload = None
    active_proto = ep.protocol
    for idx, cur_ep in enumerate(attempts):
        body = _build_cover_vision_body(cur_ep, model, effort, content, max_tokens)
        req = urllib.request.Request(cur_ep.url, data=json.dumps(body).encode(), method="POST", headers=cur_ep.headers)
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                raw_payload = json.loads(resp.read().decode("utf-8"))
                active_proto = cur_ep.protocol
            break
        except urllib.error.HTTPError as exc:
            if exc.code in pfc.RESPONSES_FALLBACK_STATUSES and idx + 1 < len(attempts):
                err_bytes = exc.read()
                if pfc.is_endpoint_unsupported_status(exc.code, err_bytes):
                    continue
                err_exc = urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.hdrs, io.BytesIO(err_bytes))
                err_exc._transport = pfc.protocol_transport(cur_ep.protocol)  # type: ignore[attr-defined]
                raise err_exc from exc
            exc._transport = pfc.protocol_transport(cur_ep.protocol)  # type: ignore[attr-defined]
            raise
        except Exception as exc:
            exc._transport = pfc.protocol_transport(cur_ep.protocol)  # type: ignore[attr-defined]
            raise
    if (
        isinstance(raw_payload, dict)
        and "choices" not in raw_payload
        and "candidates" not in raw_payload
        and ("output_text" in raw_payload or "output" in raw_payload)
    ):
        result = dict(raw_payload)
    else:
        result = _normalize_vision_reply(active_proto, raw_payload)
    if isinstance(result, dict):
        result["_transport"] = pfc.protocol_transport(active_proto)
    return result


def _validate_vision_payload(payload, call):
    call["usage"] = payload.get("usage") or {}
    statuses = [i.get("status") for i in payload.get("output") or [] if i.get("type") == "message"]
    if (payload.get("status") != "completed" or payload.get("incomplete_details") or payload.get("error")
            or any(s != "completed" for s in statuses) or not output_text(payload)):
        call["incomplete"] = {"status": payload.get("status"), "incomplete_details": payload.get("incomplete_details")}
        raise ValueError(f"CPA vision answer not complete: status={payload.get('status')}")


def _load_agy_cli():
    return pfc.load_agy_cli()


def _agy_vision(question, images, model, effort, raw_path, key_path, key, calls, call_extra, also_cache=()):
    """Ask `model` through the official `agy` CLI; on success cache and record it and return the text.  None when
    Antigravity does not apply, an exception when it failed: pfc.agy_first, the one order of the channels, goes on to CPA
    on both.  Every model is asked on Antigravity before CPA (U600): the primary model, and the fallback model again
    after CPA refused the primary."""
    agy = _load_agy_cli()
    if not pfc.agy_usable(agy, model, effort):
        return None
    started = time.monotonic()
    agy_text, agy_receipt = agy.ask_vision(question, images, model, effort=effort)
    agy_payload = {"status": "completed", "output_text": agy_text, "usage": agy_receipt.get("usage") or {},
                   "transport": "agy_cli", "agy_model": agy_receipt.get("agy_model")}
    for p_raw, p_key in ((raw_path, key_path), *also_cache):
        with open(p_raw, "w", encoding="utf-8") as fh:
            json.dump(agy_payload, fh, ensure_ascii=False)
        with open(p_key, "w", encoding="utf-8") as fh:
            json.dump(key, fh)
    calls.append({"kind": "vision", "model": model, "effort": effort, "rc": 0, "transport": "agy_cli",
                  "agy_model": agy_receipt.get("agy_model"), "usage": agy_receipt.get("usage") or {},
                  "elapsed_s": round(time.monotonic() - started, 1), **call_extra})
    return agy_text


def _dispatch_cpa_vision(api_base, api_key, model, effort, content, max_tokens, call):
    """Run `_send_vision_payload` and attach wire transport to `call` on both success and failure."""
    try:
        payload = _send_vision_payload(api_base, api_key, model, effort, content, max_tokens)
    except Exception as exc:
        err_transport = getattr(exc, "_transport", None)
        if err_transport:
            call["transport"] = err_transport
        raise
    if isinstance(payload, dict):
        transport = payload.pop("_transport", None)
        if transport:
            call["transport"] = transport
    return payload


def vision(job, name, question, images, out_dir, *, calls):
    """Per model, official `agy` CLI first -> CPA; any failure of the primary model there (quota, error, incomplete or
    empty answer, timeout: pick_frame.primary_failure) moves to the fallback model, which again goes agy first -> CPA
    (model-isolated cache).  The order is pfc.ask_with_fallback / pfc.agy_first, the same as every other client's.
    Returns (answer text, reused)."""
    primary_model = job["judge_model"]
    fb_model = str((job["fallback_model"] if "fallback_model" in job else pfc.configured_fallback_model(primary_model)) or "").strip()
    fb_effort = str(job.get("fallback_effort") or "low")
    raw_path = os.path.join(out_dir, f"{name}.response.json")
    key_path = raw_path + ".key.json"
    q_sha = hashlib.sha256(question.encode()).hexdigest()
    img_shas = [sha(p) for p, _ in images]
    key = {"question": q_sha, "images": img_shas, "model": primary_model}
    cached_text = _read_cached_vision(raw_path, key_path, key)
    if cached_text is not None:
        return cached_text, True
    fb_key = {"question": q_sha, "images": img_shas, "model": fb_model}
    fb_raw_path = os.path.join(out_dir, f"{name}.{fb_model}.response.json")
    fb_key_path = fb_raw_path + ".key.json"
    if job.get("_recrop_cache_only"):
        cached_text = (_read_cached_vision(fb_raw_path, fb_key_path, fb_key)
                       or _read_cached_vision(raw_path, key_path, fb_key)) if fb_model else None
        if cached_text is not None:
            return cached_text, True
        raise ValueError("COVER_RECROP_LOCATE_CACHE_MISS")
    call = {"kind": "vision", "candidate": name, "model": primary_model, "effort": "low", "rc": 1}
    said = {}          # what the primary's failure said, for the fallback's record
    started = time.monotonic()

    def ask_model(model, effort, is_fallback):
        """One model's channels in the one order (pfc.agy_first): Antigravity, then CPA with the same model."""
        def agy_leg():
            if not is_fallback:
                return _agy_vision(question, images, model, effort, raw_path, key_path, key, calls, {"candidate": name})
            return _agy_vision(question, images, model, effort, fb_raw_path, fb_key_path, fb_key, calls,
                               {"candidate": name, "fallback_from": primary_model, "fallback_reason": said["reason"],
                                "fallback_note": f"{said['first']}，改用 {model}"}, also_cache=((raw_path, key_path),))

        def cpa_leg():
            calls.append(call)
            if is_fallback:
                call.update(model=model, effort=effort, fallback_from=primary_model)
            content = [{"type": "input_text", "text": question}] + [
                {"type": "input_image", "image_url": "data:image/jpeg;base64," + b64_jpeg(p, w)} for p, w in images]
            min_tokens = int(job.get("fallback_min_output_tokens") or 32768) if "gemini" in model.lower() else (0 if is_fallback else 1600)
            api_base, api_key, _ = pfc.resolve_api_credentials()
            payload = _dispatch_cpa_vision(api_base, api_key, model, effort, content, max(1600, min_tokens), call)
            quota = None if is_fallback else _definite_quota_error(payload.get("error")) if isinstance(payload, dict) else None
            if quota:
                raise RuntimeError(f"CPA_QUOTA_REFUSED: 200 {quota}")
            _validate_vision_payload(payload, call)
            call["rc"] = 0
            for p_raw, p_key in ((fb_raw_path, fb_key_path), (raw_path, key_path)) if is_fallback else ((raw_path, key_path),):
                with open(p_raw, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False)
                with open(p_key, "w", encoding="utf-8") as fh:
                    json.dump(fb_key if is_fallback else key, fh)
            return output_text(payload)

        return pfc.agy_first(agy_leg, cpa_leg, label=model, tag="AGY_VISION_FALLBACK_TO_CPA"), False

    def before_fallback(reason, first):
        said.update(reason=reason, first=first)
        call["fallback_reason"] = reason
        calls.remove(call)   # the answer below, agy's or a stored one, stands for this call
        cached = _read_cached_vision(fb_raw_path, fb_key_path, fb_key) or _read_cached_vision(raw_path, key_path, fb_key)
        return None if cached is None else (cached, True)

    try:
        result, first = pfc.ask_with_fallback(
            primary_model, fb_model, lambda model, fb: ask_model(model, fb_effort if fb else "low", fb),
            primary_failure=primary_failure, before_fallback=before_fallback,
            fallback_failure=lambda first, exc: fallback_failed(call, first, fb_model, exc))
        if first and call in calls:
            call["fallback_note"] = f"{first}，改用 {fb_model}"
        return result
    finally:
        if call in calls:
            call["elapsed_s"] = round(time.monotonic() - started, 1)
