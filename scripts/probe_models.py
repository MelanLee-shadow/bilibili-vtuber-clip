#!/usr/bin/env python3
"""Probe available gateway models and verify text, vision, and audio-listening slots for config/models.json.

Never prints API keys or raw credentials. Intended for the configuring AI agent during `profiles/SETUP.md` §2.5:
1) discover which models the user's gateway exposes (`--list` / `--probe`),
2) test text and vision via `/v1/responses` and check audio consumption on the selected listening model
   (`/v1/responses` with `input_audio` by default, `/v1beta/...:generateContent` for Gemini/Gemma),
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
# A 64x64 RGB colour swatch. The question does not give away the answer.
_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAATElEQVR42u3PQQ0AAAgEoNP+nTWCbzdoQE1+6wgICAg"
    "ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIHBZShQF/CY4YrwAAAABJRU5ErkJggg=="
)


def _mask(text: str, secret: str = "") -> str:
    out = text.replace(secret, "***") if secret else text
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


def resolve_cpa_credentials(env_file: Path | None = None, environ: Mapping[str, str] | None = None) -> tuple[str, str, str]:
    """Return (base_url, api_key, source_label) without exposing the key."""
    env = os.environ if environ is None else environ
    if env_file is not None:
        vals = _parse_simple_env(env_file)
        return vals.get("CPA_BASE_URL", "").rstrip("/"), vals.get("CPA_API_KEY", ""), str(env_file)
    if env.get("CPA_BASE_URL") and env.get("CPA_API_KEY"):
        return str(env["CPA_BASE_URL"]).rstrip("/"), str(env["CPA_API_KEY"]), "environment"
    try:
        from src.autoslice.manual_lane.layout import layout

        cand = Path(layout().env_file("cpa"))
        if cand.is_file() and os.access(cand, os.R_OK):
            vals = _parse_simple_env(cand)
            return vals.get("CPA_BASE_URL", "").rstrip("/"), vals.get("CPA_API_KEY", ""), str(cand)
    except Exception:
        pass
    return "", "", "missing"


def list_gateway_models(base_url: str, api_key: str, *, timeout: float = 20.0) -> dict[str, object]:
    """Query OpenAI-style `/models` and Gemini-style `/v1beta/models` on the configured gateway."""
    headers = {"Authorization": f"Bearer {api_key}", "User-Agent": "Mozilla/5.0 autoslice-model-probe"}
    openai_url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
    root = base_url[:-3] if base_url.endswith("/v1") else base_url
    gemini_url = root if root.endswith("/v1beta") else f"{root}/v1beta"
    gemini_url = f"{gemini_url}/models"
    found: list[str] = []
    errors: dict[str, str] = {}
    for kind, url in (("openai_v1", openai_url), ("gemini_v1beta", gemini_url)):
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
            errors[kind] = f"HTTP {exc.code}: {_mask(exc.read(512).decode('utf-8', 'replace'), api_key)}"
        except Exception as exc:
            errors[kind] = _mask(f"{type(exc).__name__}: {exc}", api_key)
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


def probe_responses_slot(base_url: str, api_key: str, model: str, *, with_image: bool = False, timeout: float = 45.0) -> dict[str, object]:
    """Verify `/responses` compatibility for text or vision on `model`."""
    endpoint = f"{base_url}/responses" if base_url.endswith("/v1") else f"{base_url}/v1/responses"
    if with_image:
        input_val: object = [{
            "role": "user",
            "content": [
                {"type": "input_text", "text": 'Name the solid image color in English. Reply only as JSON {"color":"..."}.'},
                {"type": "input_image", "image_url": "data:image/png;base64," + _TINY_PNG_B64},
            ],
        }]
    else:
        input_val = 'Reply with ONLY the JSON object {"ok": true}.'
    body = json.dumps({"model": model, "input": input_val, "max_output_tokens": 64}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 autoslice-model-probe"},
    )
    try:
        with cg._open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return {"ok": False, "model": model, "http_status": resp.status}
            payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
        text = str(payload.get("output_text") or "")
        if not text:
            for item in payload.get("output") or []:
                if isinstance(item, dict) and item.get("type") == "message":
                    text += "".join(str(c.get("text") or "") for c in (item.get("content") or []) if isinstance(c, dict))
        reply = json.loads(text)
        matched = (str(reply.get("color", "")).strip().lower() == "red" if with_image else reply.get("ok") is True)
        ok = payload.get("status") in (None, "completed") and not payload.get("error") and matched
        return {"ok": ok, "model": model, "reported_model": payload.get("model"), "reply_preview": _mask(text, api_key)[:60]}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "model": model, "http_status": exc.code, "error": _mask(exc.read(512).decode("utf-8", "replace"), api_key)}
    except Exception as exc:
        return {"ok": False, "model": model, "error": _mask(f"{type(exc).__name__}: {exc}", api_key)}


def probe_listening_slot(base_url: str, api_key: str, model: str, *, timeout: float = 60.0) -> dict[str, object]:
    """Verify inline audio consumption on `model` (`/v1/responses` for GPT/Astra; `/v1beta/...:generateContent` for Gemini)."""
    import tempfile

    prompt = 'Reply with ONLY {"lines": []}.'
    wav = _one_second_wav_bytes()
    low = model.strip().lower()
    if not low.startswith(("gemini-", "gemma-", "gemini ")):
        endpoint = f"{base_url}/responses" if base_url.endswith("/v1") else f"{base_url}/v1/responses"
        b64 = base64.b64encode(wav).decode("ascii")
        body = json.dumps({
            "model": model.strip(),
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
        req = urllib.request.Request(
            endpoint, data=body, method="POST",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 autoslice-model-probe"},
        )
        try:
            with cg._open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return {"ok": False, "model": model, "http_status": resp.status}
                payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
            text = str(payload.get("output_text") or "")
            if not text:
                for item in payload.get("output") or []:
                    if isinstance(item, dict) and item.get("type") == "message":
                        text += "".join(str(c.get("text") or "") for c in (item.get("content") or []) if isinstance(c, dict))
            usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
            check = pfc.responses_audio_check(usage, seconds=1.0, prompt_text=prompt)
            ok = (payload.get("status") in (None, "completed") and not payload.get("error")
                  and check.get("verdict") == pfc.CONSUMED and json.loads(text) == {"lines": []})
            return {"ok": ok, "model": model, "wire_model": model.strip(), "response_model": payload.get("model"), "audio_check": check}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "model": model, "http_status": exc.code, "error": _mask(exc.read(512).decode("utf-8", "replace"), api_key)}
        except Exception as exc:
            return {"ok": False, "model": model, "error": _mask(f"{type(exc).__name__}: {exc}", api_key)}

    with tempfile.TemporaryDirectory(prefix="probe-listen-") as tmpd:
        ledger = Path(tmpd) / "ledger.jsonl"
        env = {"CPA_BASE_URL": base_url, "CPA_API_KEY": api_key, "AUTOSLICE_CPA_GEMINI_LEDGER": str(ledger)}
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
                  and json.loads(comp.text) == {"lines": []})
            return {
                "ok": ok,
                "model": model,
                "wire_model": cg.wire_model(model),
                "response_model": comp.receipt.get("response_model"),
                "audio_check": check,
            }
        except Exception as exc:
            return {"ok": False, "model": model, "error": _mask(f"{type(exc).__name__}: {exc}", api_key)}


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
        "_doc": "由 scripts/probe_models.py 生成的本地模型配置（已加入 .gitignore，不含密钥；rsync 同步仓库时一并带到媒体主机）。",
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
        base_url, api_key, source = resolve_cpa_credentials(args.env_file)
        report["credential_source"] = source
        if not base_url or not api_key:
            report["ok"] = False
            report["error"] = "CPA_BASE_URL / CPA_API_KEY 未就绪：请先配好 <autoslice_base>/cpa.env 或传入 --env-file"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2
        gateway = list_gateway_models(base_url, api_key)
        report["gateway"] = gateway
        report["ok"] = bool(gateway["models"])
        if args.probe:
            t_res = probe_responses_slot(base_url, api_key, text_m, with_image=False)
            v_res = probe_responses_slot(base_url, api_key, vision_m, with_image=True)
            l_res = probe_listening_slot(base_url, api_key, listen_m)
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
