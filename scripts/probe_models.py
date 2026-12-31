#!/usr/bin/env python3
"""Probe available gateway models and verify text, vision, and audio-listening slots for config/models.json.

Never prints API keys or raw credentials. Intended for the configuring AI agent during `profiles/SETUP.md` §2.5:
1) discover which models the user's gateway exposes (`--list` / `--probe`),
2) test text, vision, and audio consumption across Gemini native, OpenAI chat-completions, and CPA responses protocols
   via `provider_failure_class.resolve_slot_endpoint`,
3) show the user the verified candidates, ask how they want to assign the 3 slots, and write `config/models.json` (`--write`).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
from pathlib import Path
import re
import shlex
import struct
import sys
import urllib.error
import urllib.request
import wave
from collections.abc import Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.autoslice import cpa_gemini_client as cg
from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import lane_rules

MODELS_REL = Path("config/models.json")
_MAX_HTTP_ERROR_BYTES = 262_144
# A 64x64 RGB colour swatch. The question does not give away the answer.
_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAATElEQVR42u3PQQ0AAAgEoNP+nTWCbzdoQE1+6wgICAg"
    "ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIHBZShQF/CY4YrwAAAABJRU5ErkJggg=="
)


def _mask(text: str, secret: str = "", environ: Mapping[str, str] | None = None) -> str:
    out = pfc.redact_secrets(text, secret, environ=environ)
    out = re.sub(r"[A-Za-z0-9_\-+/=]{24,}", "***", out)
    return re.sub(r"\s+", " ", out).strip()[:240]


def _parse_simple_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, sep, val = line.partition("=")
        if not sep:
            continue
        parts = shlex.split(val, comments=False, posix=True)
        out[k.strip()] = parts[0] if len(parts) == 1 else val.strip().strip("'\"")
    return out


def _merge_env_file(base_env: Mapping[str, str], vals: Mapping[str, str]) -> dict[str, str]:
    """Overlay an explicit env file onto `base_env` after stripping stale ambient provider credentials."""
    merged = {k: v for k, v in base_env.items() if k not in pfc.AMBIENT_CREDENTIAL_KEYS}
    merged.update(vals)
    return merged


def _resolve_probe_env(
    env_file: Path | None = None, environ: Mapping[str, str] | None = None
) -> tuple[str, str, str, dict[str, str]]:
    """Return (base_url, api_key, source_label, merged_env) with CE-B15 fail-closed and ambient credential isolation."""
    base_env = dict(os.environ if environ is None else environ)
    if env_file is not None:
        vals = _parse_simple_env(env_file)
        merged = _merge_env_file(base_env, vals)
        base, key, _src = pfc.resolve_api_credentials(vals)
        return base, key, str(env_file), merged
    if pfc.is_cpa_key_missing(base_env):
        return "", "", "missing", base_env
    base, key, _src = pfc.resolve_api_credentials(base_env)
    if base and key:
        return base, key, "environment", base_env
    try:
        from src.autoslice.manual_lane.layout import layout

        cand = Path(layout().env_file("cpa"))
        if cand.is_file() and os.access(cand, os.R_OK):
            vals = _parse_simple_env(cand)
            c_base, c_key, _c_src = pfc.resolve_api_credentials(vals)
            if c_base and c_key:
                return c_base, c_key, str(cand), _merge_env_file(base_env, vals)
    except Exception:
        pass
    return "", "", "missing", base_env


def resolve_cpa_credentials(env_file: Path | None = None, environ: Mapping[str, str] | None = None) -> tuple[str, str, str]:
    """Return (base_url, api_key, source_label) without exposing the key."""
    base, key, source, _merged = _resolve_probe_env(env_file, environ)
    return base, key, source


def list_gateway_models(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 20.0,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Query OpenAI-style `/models` and Gemini-style `/v1beta/models` on the configured gateway."""
    env = os.environ if environ is None else environ
    ua = "Mozilla/5.0 autoslice-model-probe"
    cpa_base_env = str(env.get("CPA_BASE_URL") or "").strip().rstrip("/")
    cpa_key_env = str(env.get("CPA_API_KEY") or "").strip()
    cpa_incomplete = bool(cpa_base_env and not cpa_key_env and not api_key)
    gem_base_env = "" if cpa_incomplete else str(env.get("GEMINI_BASE_URL") or "").strip().rstrip("/")
    gem_key_env = "" if cpa_incomplete else str(env.get("GEMINI_API_KEY") or "").strip()
    oai_base_env = "" if cpa_incomplete else str(env.get("OPENAI_BASE_URL") or "").strip().rstrip("/")
    oai_key_env = "" if cpa_incomplete else str(env.get("OPENAI_API_KEY") or "").strip()

    gem_base = gem_base_env or (pfc.OFFICIAL_GOOGLE_GEMINI_BASE if gem_key_env else base_url)
    gem_key = gem_key_env or api_key
    if (
        not cpa_base_env
        and (oai_base_env or oai_key_env)
        and (pfc.is_official_google_host(base_url) or base_url == gem_base or api_key == gem_key_env)
    ):
        oai_base = oai_base_env or pfc.OFFICIAL_OPENAI_BASE
        oai_key = oai_key_env or api_key
    else:
        oai_base = base_url
        oai_key = api_key

    openai_headers = {"Authorization": f"Bearer {oai_key}", "User-Agent": ua}
    gemini_headers = pfc.gemini_auth_headers(
        gem_base,
        gem_key,
        user_agent=ua,
        include_goog_key_on_relay=bool(gem_base_env or gem_key_env),
    )
    openai_url = f"{oai_base}/models" if oai_base.endswith("/v1") else f"{oai_base}/v1/models"
    root = gem_base[:-3] if gem_base.endswith("/v1") else gem_base
    gemini_url = root if root.endswith("/v1beta") else f"{root}/v1beta"
    gemini_url = f"{gemini_url}/models"
    endpoints: list[tuple[str, str, dict[str, str], str]] = []
    if oai_base and oai_key and not pfc.is_official_google_host(oai_base):
        endpoints.append(("openai_v1", openai_url, openai_headers, oai_key))
    if gem_base and gem_key:
        endpoints.append(("gemini_v1beta", gemini_url, gemini_headers, gem_key))
    found: list[str] = []
    errors: dict[str, str] = {}
    for kind, url, headers, secret_key in endpoints:
        req = urllib.request.Request(url, headers=headers)
        try:
            with cg._open(req, timeout=timeout) as resp:  # never forward the bearer token on a redirect
                if resp.status != 200:
                    errors[kind] = f"HTTP {resp.status}"
                    continue
                doc = json.loads(resp.read(2_000_000).decode("utf-8", "replace"))
            if not isinstance(doc, dict) or doc.get("error"):
                errors[kind] = "invalid model listing"
                continue
            rows = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), list) else (
                doc.get("models") if isinstance(doc, dict) and isinstance(doc.get("models"), list) else []
            )
            for r in rows:
                if isinstance(r, dict):
                    mid = str(r.get("id") or r.get("name") or "").strip().removeprefix("models/")
                    if mid and mid not in found:
                        found.append(mid)
        except urllib.error.HTTPError as exc:
            errors[kind] = f"HTTP {exc.code}: {_mask(exc.read(_MAX_HTTP_ERROR_BYTES).decode('utf-8', 'replace'), secret_key, environ=env)}"
        except Exception as exc:
            errors[kind] = _mask(f"{type(exc).__name__}: {exc}", secret_key, environ=env)
    text_candidates = [m for m in found if any(p in m.lower() for p in ("gpt-", "claude-", "gemini-", "o3", "o4", "deepseek", "qwen"))]
    audio_candidates = [m for m in found if (("astra" in m.lower() or "audio" in m.lower() or "gemini" in m.lower()) and "image" not in m.lower() and "embedding" not in m.lower() and "tts" not in m.lower())]
    return {
        "models": found,
        "count": len(found),
        "recommended_candidates": {
            "text_and_vision": text_candidates[:15],
            "audio_listening": audio_candidates[:10],
        },
        "endpoint_notes": errors,
    }


def _one_second_wav_bytes(rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        # Quiet 440 Hz tone so audio tokenizers never drop an all-zero buffer.
        samples = [int(1200 * ((i % 36) / 18.0 - 1.0)) for i in range(rate)]
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def _parse_json_object(text: str) -> dict[str, object]:
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("reply is not a JSON object")
    return obj


def _build_probe_slot_body(ep: pfc.ResolvedEndpoint, prompt: str, *, with_image: bool) -> dict[str, object]:
    if ep.protocol == "gemini_native":
        return dict(pfc.build_gemini_generate_body(
            prompt=prompt,
            max_tokens=64,
            inline_parts=((_TINY_PNG_B64, "image/png"),) if with_image else (),
            response_mime_type="application/json",
        ))
    if ep.protocol == "openai_chat":
        return dict(pfc.build_openai_chat_body(
            model=ep.wire_model,
            prompt=prompt,
            max_tokens=64,
            images=(("", f"data:image/png;base64,{_TINY_PNG_B64}"),) if with_image else (),
        ))
    if with_image:
        input_val: object = [{
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": "data:image/png;base64," + _TINY_PNG_B64},
            ],
        }]
    else:
        input_val = prompt
    return {"model": ep.wire_model, "input": input_val, "max_output_tokens": 64}


def _extract_probe_slot_reply(protocol: str, payload: dict[str, object]) -> tuple[str, object, bool]:
    if protocol == "gemini_native":
        text, _usage, _finish, reported = pfc.extract_gemini_generate_reply(payload)  # type: ignore[arg-type]
        return text, reported, not payload.get("error")
    if protocol == "openai_chat":
        text, _usage, _finish, reported = pfc.extract_openai_chat_reply(payload)  # type: ignore[arg-type]
        return text, reported, not payload.get("error")
    text = str(payload.get("output_text") or "")
    if not text:
        out_items = payload.get("output")
        if isinstance(out_items, list):
            for item in out_items:
                if isinstance(item, dict) and item.get("type") == "message":
                    text += "".join(str(c.get("text") or "") for c in (item.get("content") or []) if isinstance(c, dict))
    return text, payload.get("model"), payload.get("status") in (None, "completed") and not payload.get("error")


def probe_responses_slot(
    base_url: str,
    api_key: str,
    model: str,
    *,
    with_image: bool = False,
    timeout: float = 45.0,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Verify text or vision compatibility on `model` via the protocol resolved by `resolve_slot_endpoint`."""
    env = os.environ if environ is None else environ
    slot = "vision" if with_image else "text"
    prompt = (
        'Name the solid image color in English. Reply only as JSON {"color":"..."}.'
        if with_image
        else 'Reply with ONLY the JSON object {"ok": true}.'
    )
    ep = pfc.resolve_slot_endpoint(
        model,
        slot,
        base_url=base_url,
        api_key=api_key,
        environ=env,
        user_agent="Mozilla/5.0 autoslice-model-probe",
    )
    resp_ep = pfc.should_probe_responses_before_chat(ep, base_url=base_url, environ=env)
    attempts = (resp_ep, ep) if resp_ep is not None else (ep,)
    for idx, cur_ep in enumerate(attempts):
        body_obj = _build_probe_slot_body(cur_ep, prompt, with_image=with_image)
        req = urllib.request.Request(
            cur_ep.url,
            data=json.dumps(body_obj).encode("utf-8"),
            method="POST",
            headers=cur_ep.headers,
        )
        try:
            with cg._open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return {"ok": False, "model": model, "protocol": cur_ep.protocol, "http_status": resp.status}
                payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
            text, reported, status_ok = _extract_probe_slot_reply(cur_ep.protocol, payload)
            reply = _parse_json_object(text)
            matched = (str(reply.get("color", "")).strip().lower() == "red" if with_image else reply.get("ok") is True)
            return {
                "ok": bool(status_ok and matched),
                "model": model,
                "protocol": cur_ep.protocol,
                "reported_model": reported,
                "reply_preview": _mask(text, api_key, environ=env)[:60],
            }
        except urllib.error.HTTPError as exc:
            err_bytes = exc.read(_MAX_HTTP_ERROR_BYTES)
            if (
                exc.code in pfc.RESPONSES_FALLBACK_STATUSES
                and idx + 1 < len(attempts)
                and pfc.is_endpoint_unsupported_status(exc.code, err_bytes)
            ):
                continue
            return {
                "ok": False,
                "model": model,
                "protocol": cur_ep.protocol,
                "http_status": exc.code,
                "error": _mask(err_bytes.decode("utf-8", "replace"), api_key, environ=env),
            }
        except Exception as exc:
            return {"ok": False, "model": model, "protocol": cur_ep.protocol, "error": _mask(f"{type(exc).__name__}: {exc}", api_key, environ=env)}
    return {"ok": False, "model": model, "protocol": ep.protocol, "error": "no probe attempt executed"}


def probe_listening_slot(
    base_url: str,
    api_key: str,
    model: str,
    *,
    timeout: float = 60.0,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Verify inline audio consumption on `model` across Gemini native, OpenAI chat, and CPA responses protocols."""
    import tempfile

    env_src = os.environ if environ is None else environ
    prompt = 'Reply with ONLY {"lines": []}.'
    wav = _one_second_wav_bytes()
    ep = pfc.resolve_slot_endpoint(
        model,
        "listening",
        base_url=base_url,
        api_key=api_key,
        environ=env_src,
        user_agent="Mozilla/5.0 autoslice-model-probe",
    )
    if ep.protocol == "openai_chat":
        b64 = base64.b64encode(wav).decode("ascii")
        body_obj = pfc.build_openai_chat_body(
            model=ep.wire_model,
            prompt=prompt,
            max_tokens=256,
            instructions="Follow the user's audio task and reply strictly in JSON.",
            audio_parts=((b64, "wav"),),
        )
        req = urllib.request.Request(
            ep.url,
            data=json.dumps(body_obj).encode("utf-8"),
            method="POST",
            headers=ep.headers,
        )
        try:
            with cg._open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return {"ok": False, "model": model, "protocol": ep.protocol, "http_status": resp.status}
                payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
            text, usage, _finish, reported = pfc.extract_openai_chat_reply(payload)
            check = pfc.chat_completions_audio_check(usage, seconds=1.0, prompt_text=prompt)
            ok = (not payload.get("error") and check.get("verdict") == pfc.CONSUMED and _parse_json_object(text) == {"lines": []})
            return {"ok": ok, "model": model, "protocol": ep.protocol, "wire_model": ep.wire_model, "response_model": reported, "audio_check": check}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "model": model, "protocol": ep.protocol, "http_status": exc.code, "error": _mask(exc.read(_MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace"), api_key, environ=env_src)}
        except Exception as exc:
            return {"ok": False, "model": model, "protocol": ep.protocol, "error": _mask(f"{type(exc).__name__}: {exc}", api_key, environ=env_src)}

    if ep.protocol == "cpa_responses":
        b64 = base64.b64encode(wav).decode("ascii")
        body = json.dumps({
            "model": ep.wire_model,
            "instructions": "Follow the user's audio task and reply strictly in JSON.",
            "reasoning": {"effort": "low"},
            "max_output_tokens": 256,
            "store": False,
            "input": [{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_audio", "audio_url": "data:audio/wav;base64," + b64},
                ],
            }],
        }).encode("utf-8")
        req = urllib.request.Request(ep.url, data=body, method="POST", headers=ep.headers)
        try:
            with cg._open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return {"ok": False, "model": model, "protocol": ep.protocol, "http_status": resp.status}
                payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
            text = str(payload.get("output_text") or "")
            if not text:
                for item in payload.get("output") or []:
                    if isinstance(item, dict) and item.get("type") == "message":
                        text += "".join(str(c.get("text") or "") for c in (item.get("content") or []) if isinstance(c, dict))
            usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
            check = pfc.responses_audio_check(usage, seconds=1.0, prompt_text=prompt)
            ok = (payload.get("status") in (None, "completed") and not payload.get("error")
                  and check.get("verdict") == pfc.CONSUMED and _parse_json_object(text) == {"lines": []})
            return {"ok": ok, "model": model, "protocol": ep.protocol, "wire_model": ep.wire_model, "response_model": payload.get("model"), "audio_check": check}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "model": model, "protocol": ep.protocol, "http_status": exc.code, "error": _mask(exc.read(_MAX_HTTP_ERROR_BYTES).decode("utf-8", "replace"), api_key, environ=env_src)}
        except Exception as exc:
            return {"ok": False, "model": model, "protocol": ep.protocol, "error": _mask(f"{type(exc).__name__}: {exc}", api_key, environ=env_src)}

    with tempfile.TemporaryDirectory(prefix="probe-listen-") as tmpd:
        ledger = Path(tmpd) / "ledger.jsonl"
        env = {"CPA_BASE_URL": base_url, "CPA_API_KEY": api_key, "AUTOSLICE_CPA_GEMINI_LEDGER": str(ledger)}
        for k in ("GEMINI_BASE_URL", "GEMINI_API_KEY", "CPA_PROTOCOL"):
            if env_src.get(k):
                env[k] = str(env_src[k])
        try:
            comp = cg.generate(
                prompt=prompt,
                model=model,
                purpose="model_setup_probe",
                inline_parts=[(wav, "audio/wav")],
                generation_config={"maxOutputTokens": 64},
                timeout_seconds=timeout,
                environment=env,
                audio_seconds=1.0,
            )
            check = comp.receipt.get("audio_check")
            ok = (comp.receipt.get("http_status") == 200 and comp.receipt.get("status") == "RESPONDED"
                  and isinstance(check, dict) and check.get("verdict") == pfc.CONSUMED
                  and _parse_json_object(comp.text) == {"lines": []})
            return {
                "ok": ok,
                "model": model,
                "protocol": ep.protocol,
                "wire_model": cg.wire_model(model),
                "response_model": comp.receipt.get("response_model"),
                "audio_check": check,
            }
        except Exception as exc:
            return {"ok": False, "model": model, "protocol": ep.protocol, "error": _mask(f"{type(exc).__name__}: {exc}", api_key, environ=env_src)}


def build_models_config(
    *,
    text_model: str,
    vision_model: str,
    listening_model: str,
    listening_probe_model: str = "",
    fallback_model: str = "",
    fallback_models: Mapping[str, str] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema": pfc.MODELS_SCHEMA,
        "_doc": "由 scripts/probe_models.py 生成的本地模型配置（已加入 .gitignore，不含密钥；单机本地模式直接就地读取，双机部署时随仓库同步到媒体主机）。",
        "text_model": text_model.strip(),
        "vision_model": (vision_model or text_model).strip(),
        "listening_model": listening_model.strip(),
        "listening_probe_model": listening_probe_model.strip(),
        "fallback_model": fallback_model.strip(),
        "fallback_models": dict(fallback_models or {}),
    }
    return payload


def write_models_config(dest: Path, payload: Mapping[str, object]) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        pfc.load_models_override(tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--env-file", type=Path, help="path to cpa.env (defaults to active profile's <autoslice_base>/cpa.env or env)")
    ap.add_argument("--list", action="store_true", help="list models exposed by the gateway")
    ap.add_argument("--probe", action="store_true", help="list gateway models and test active/selected text, vision, and listening slots")
    ap.add_argument("--text-model", help="text model to probe or write")
    ap.add_argument("--vision-model", help="vision model to probe or write (defaults to --text-model when writing)")
    ap.add_argument("--listening-model", help="audio-listening model to probe or write")
    ap.add_argument("--listening-probe-model", default=None, help="cheap probe model for listening health checks ('' to disable)")
    ap.add_argument("--fallback-model", default="", help="optional fallback model on primary refusal (default: '')")
    ap.add_argument("--output", type=Path, default=REPO_ROOT / MODELS_REL, help="destination config/models.json path")
    ap.add_argument("--write", action="store_true", help="write config/models.json with the chosen models")
    args = ap.parse_args(argv)

    cpa_cfg = lane_rules.rules("cpa")
    listen_cfg = lane_rules.rules("listening")
    cur_listen = ((listen_cfg.get("models") or {}).get("38m") or [""])[0]
    text_m = args.text_model or str(cpa_cfg.get("model") or "")
    vision_m = args.vision_model or (args.text_model if args.write and args.text_model else str(cpa_cfg.get("vision_model") or text_m))
    listen_m = args.listening_model or str(cur_listen)
    probe_m = str(listen_cfg.get("probe_model") or "") if args.listening_probe_model is None else args.listening_probe_model

    report: dict[str, object] = {
        "models_config_path": str(args.output),
        "models_config_exists": args.output.is_file(),
        "selected": {
            "text_model": text_m,
            "vision_model": vision_m,
            "listening_model": listen_m,
            "listening_probe_model": probe_m,
            "fallback_model": args.fallback_model,
        },
    }

    if args.list or args.probe or not args.write:
        base_url, api_key, source, probe_env = _resolve_probe_env(args.env_file)
        report["credential_source"] = source
        if not base_url or not api_key:
            report["ok"] = False
            report["error"] = "API 凭据未就绪：请配置 GEMINI_API_KEY / OPENAI_API_KEY，或在 <autoslice_base>/cpa.env 配置 CPA_BASE_URL 与 CPA_API_KEY（或传入 --env-file）"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2
        gateway = list_gateway_models(base_url, api_key, environ=probe_env)
        report["gateway"] = gateway
        report["ok"] = bool(gateway["models"])
        if args.probe:
            t_res = probe_responses_slot(base_url, api_key, text_m, with_image=False, environ=probe_env)
            v_res = probe_responses_slot(base_url, api_key, vision_m, with_image=True, environ=probe_env)
            l_res = probe_listening_slot(base_url, api_key, listen_m, environ=probe_env)
            report["probes"] = {"text": t_res, "vision": v_res, "listening": l_res}
            report["ok"] = bool(t_res.get("ok") and v_res.get("ok") and l_res.get("ok"))
        if not report["ok"]:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1

    if args.write:
        payload = build_models_config(
            text_model=text_m,
            vision_model=vision_m,
            listening_model=listen_m,
            listening_probe_model=probe_m,
            fallback_model=args.fallback_model,
        )
        write_models_config(args.output, payload)
        report["written"] = str(args.output)

    report.setdefault("ok", True)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
