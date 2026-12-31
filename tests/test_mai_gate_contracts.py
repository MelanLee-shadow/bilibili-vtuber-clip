"""Contract, property, and Haskell differential oracle tests for Azure MAI 2.5 circuit breaker (`mai_gate.py`)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

try:
    from hypothesis import given, settings, strategies as st
    _HAS_HYPOTHESIS = True
except ImportError:  # pragma: no cover - .venv without hypothesis
    _HAS_HYPOTHESIS = False

    def given(*_a: Any, **_k: Any):  # type: ignore[misc]
        def _dec(fn: Any) -> Any:
            return pytest.mark.skip(reason="hypothesis not installed")(fn)
        return _dec

    def settings(*_a: Any, **_k: Any):  # type: ignore[misc]
        def _dec(fn: Any) -> Any:
            return fn
        return _dec

    class _DummySt:
        def __getattr__(self, _name: str) -> Any:
            return lambda *_a, **_k: None

    st = _DummySt()  # type: ignore[assignment]

from src.autoslice.base import mai_gate as mg
from src.autoslice import mai_transcription as mt

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "specs" / "MaiGateSpec.hs"


@given(
    secret=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_+/=", min_size=10, max_size=24),
    prefix_len=st.integers(min_value=0, max_value=520),
    max_len=st.integers(min_value=32, max_value=512),
)
@settings(max_examples=80, deadline=None)
def test_redact_mai_text_zero_secret_leak_before_truncation(secret: str, prefix_len: int, max_len: int) -> None:
    raw = ("x" * prefix_len) + secret + " trailing"
    out = mg.redact_mai_text(raw, secrets=(secret,), max_len=max_len)
    assert len(out) <= max_len
    assert secret.lower() not in out.lower()
    assert "\n" not in out and "\r" not in out


@given(
    http_status=st.one_of(st.none(), st.sampled_from([200, 400, 401, 402, 403, 408, 429, 500, 502, 503])),
    retry_after_s=st.one_of(st.none(), st.floats(min_value=0.0, max_value=20000.0, allow_nan=False, allow_infinity=False)),
    has_quota=st.booleans(),
)
@settings(max_examples=100, deadline=None)
def test_classify_mai_failure_contract_and_boundaries(
    http_status: int | None, retry_after_s: float | None, has_quota: bool,
) -> None:
    msg = "Daily audio duration quota exceeded" if has_quota else "rate limit"
    kind = mg.classify_mai_failure(http_status, retry_after_s, "TooManyRequests", None, msg)
    assert kind in ("QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "AUTH_CONFIG_ERROR", "TRANSIENT_5XX", "HTTP_OTHER")
    if http_status == 402:
        assert kind == "QUOTA_EXHAUSTED"
    elif http_status == 429 and not has_quota and (retry_after_s is None or retry_after_s <= 300.0):
        assert kind == "TRANSIENT_THROTTLE"


@given(
    code=st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_", min_size=1, max_size=24),
    msg=st.text(alphabet="abcdefghijklmnopqrstuvwxyz 0123456789.:/-", min_size=1, max_size=80),
    ra=st.integers(min_value=0, max_value=20000),
)
@settings(max_examples=80, deadline=None)
def test_parse_mai_http_error_top_level_and_nested(code: str, msg: str, ra: int) -> None:
    secret = "SecretKey_ABCDEFGHIJ1234"
    body = json.dumps({"code": code, "message": f"{msg} key={secret}"}).encode("utf-8")
    diag = mg.parse_mai_http_error(
        429,
        {"Retry-After": str(ra), "Ocp-Apim-Subscription-Key": secret, "x-ms-region": "East US"},
        body,
        secrets=(secret,),
    )
    assert diag["http_status"] == 429
    assert diag["retry_after_s"] == pytest.approx(float(ra))
    assert diag["provider_error_code"] == code
    assert secret not in json.dumps(diag)
    assert "Ocp-Apim-Subscription-Key" not in diag["response_headers"]


@given(
    now_utc=st.floats(min_value=1_700_000_000.0, max_value=1_900_000_000.0, allow_nan=False, allow_infinity=False),
    retry_after_s=st.one_of(st.none(), st.floats(min_value=0.0, max_value=86400.0, allow_nan=False, allow_infinity=False)),
    midnight=st.booleans(),
    prior_backoff_s=st.floats(min_value=0.0, max_value=20000.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=100, deadline=None)
def test_compute_mai_quota_reset_utc_monotonic_lower_bound(
    now_utc: float, retry_after_s: float | None, midnight: bool, prior_backoff_s: float,
) -> None:
    msg = "Quota resets at 00:00 UTC." if midnight else "quota reached"
    out = mg.compute_mai_quota_reset_utc(now_utc, retry_after_s, msg, prior_backoff_s=prior_backoff_s)
    assert math.isfinite(out) and out >= now_utc + 5.0
    if retry_after_s is not None and retry_after_s > 0.0:
        assert out >= now_utc + retry_after_s - 1e-6


@given(raw=st.text(min_size=0, max_size=120))
@settings(max_examples=80, deadline=None)
def test_normalize_mai_gate_json_idempotent(raw: str) -> None:
    once = mg.normalize_mai_gate_json(raw)
    twice = mg.normalize_mai_gate_json(once)
    assert once == twice


@given(
    mai_in_others=st.booleans(),
    whole_status=st.sampled_from(["NOT_USED", "OK", "UNAVAILABLE"]),
    whole_http=st.sampled_from([None, 200, 402, 403, 429, 503]),
    gate_state=st.sampled_from(["HEALTHY", "TRANSIENT_THROTTLE", "QUOTA_EXHAUSTED"]),
    delta=st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=100, deadline=None)
def test_should_short_circuit_window_mai_properties(
    mai_in_others: bool, whole_status: str, whole_http: int | None, gate_state: str, delta: float,
) -> None:
    now = 1_766_800_000.0
    others = {"mai": []} if mai_in_others else {}
    whole = {"status": whole_status, "http_status": whole_http}
    snap = {"state": gate_state, "until_utc": now + delta}
    res = mg.should_short_circuit_window_mai(others, whole, snap, now_utc=now)
    if mai_in_others:
        assert res is True
    if gate_state == "QUOTA_EXHAUSTED" and (now + delta) > now:
        assert res is True
    if not mai_in_others and whole_status == "NOT_USED" and gate_state != "QUOTA_EXHAUSTED":
        assert res is False


@given(
    local_fault=st.booleans(),
    status=st.sampled_from(["OK", "NO_SPEECH", "AUDIO_NOT_CONSUMED", "MISSING", "ERROR"]),
    http_status=st.sampled_from([None, 200, 204, 429, 503]),
    reason_code=st.sampled_from([None, "MAI_QUOTA_EXHAUSTED", "AUDIO_NOT_CONSUMED", "MAI_RESPONSE_NOT_JSON"]),
)
@settings(max_examples=100, deadline=None)
def test_is_terminal_window_asr_record_properties(
    local_fault: bool, status: str, http_status: int | None, reason_code: str | None,
) -> None:
    rec = {"local_fault": local_fault, "status": status, "http_status": http_status, "reason_code": reason_code}
    res = mg.is_terminal_window_asr_record(rec)
    if local_fault or status in ("AUDIO_NOT_CONSUMED", "MISSING") or reason_code in ("AUDIO_NOT_CONSUMED", "MAI_RESPONSE_NOT_JSON"):
        assert res is False
    elif status in ("OK", "NO_SPEECH"):
        assert res is True


@given(
    offset_s=st.floats(min_value=0.0, max_value=300.0, allow_nan=False, allow_infinity=False),
    outcome=st.sampled_from(["OK_CONSUMED", "AUDIO_NOT_CONSUMED", "QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "TRANSIENT_5XX", "OTHER_ERROR"]),
)
@settings(max_examples=30, deadline=None)
def test_mai_gate_acquire_complete_property(offset_s: float, outcome: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        t0 = 1_766_781_481.0 + offset_s
        tk = mg.mai_gate_acquire(Path(td), "eastus.cognitiveservices.azure.com", now_utc=t0)
        assert tk.decision == "ADMIT_NORMAL" and tk.wait_s == 0.0
        st_out = mg.mai_gate_complete(
            tk,
            outcome,  # type: ignore[arg-type]
            diagnostics={"http_status": 429, "retry_after_s": 10.0, "provider_error_code": "TooManyRequests", "provider_error_message": "quota"},
            now_utc=t0,
        )
        assert st_out["schema_version"] == 1 and st_out["provider"] == "mai"


def test_mai_gate_acquire_complete_roundtrip_and_reexports(tmp_path: Path) -> None:
    assert mt.parse_mai_http_error is mg.parse_mai_http_error
    assert mt.compute_mai_quota_reset_utc is mg.compute_mai_quota_reset_utc
    assert mt.mai_gate_acquire is mg.mai_gate_acquire
    assert mt.mai_gate_complete is mg.mai_gate_complete

    t0 = 1_766_781_481.0
    tk = mg.mai_gate_acquire(tmp_path, "eastus.cognitiveservices.azure.com", now_utc=t0)
    assert tk.decision == "ADMIT_NORMAL" and tk.wait_s == 0.0
    st1 = mg.mai_gate_complete(
        tk,
        "QUOTA_EXHAUSTED",
        diagnostics={"http_status": 429, "retry_after_s": 120.0, "provider_error_code": "TooManyRequests", "provider_error_message": "quota"},
        now_utc=t0,
    )
    assert st1["state"] == "QUOTA_EXHAUSTED" and st1["until_utc"] >= t0 + 120.0
    tk2 = mg.mai_gate_acquire(tmp_path, "eastus.cognitiveservices.azure.com", now_utc=t0 + 10.0)
    assert tk2.decision == "SHORT_CIRCUIT_QUOTA" and tk2.wait_s == 0.0
    tk3 = mg.mai_gate_acquire(tmp_path, "eastus.cognitiveservices.azure.com", now_utc=st1["until_utc"] + 1.0)
    assert tk3.decision == "ADMIT_PROBE"
    st2 = mg.mai_gate_complete(tk3, "OK_CONSUMED", now_utc=st1["until_utc"] + 2.0)
    assert st2["state"] == "HEALTHY"


def test_differential_against_haskell_mai_gate_spec() -> None:
    ghc = shutil.which("ghc")
    if ghc is None:
        pytest.skip("ghc not installed")
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "mai_gate_spec"
        subprocess.run(
            [ghc, "-O0", "-Wall", "-Werror", "-outputdir", td, "-o", str(exe), str(SPEC_PATH)],
            check=True,
            capture_output=True,
            text=True,
        )
        queries: list[tuple[str, str]] = []
        # 1. CLASSIFY cases
        for http_s in (None, 200, 400, 401, 402, 403, 408, 429, 500, 503):
            for ra_s in (None, 0.0, 3.0, 300.0, 301.0, 12118.0):
                for qsem in (False, True):
                    ra_ms = "None" if ra_s is None else str(int(ra_s * 1000))
                    h_str = "None" if http_s is None else str(http_s)
                    line = f"CLASSIFY\t{h_str}\t{ra_ms}\t{'1' if qsem else '0'}"
                    msg = "daily audio duration quota reached" if qsem else "ordinary error"
                    expected = mg.classify_mai_failure(http_s, ra_s, None, None, msg)
                    queries.append((line, expected))
        # 2. RESET_MS cases (including full [00:00:00Z, 00:00:05Z) UTC midnight boundary)
        for now_s in (0, 1, 4, 5, 86400, 86401, 86404, 86405, 1_798_317_481, 1_798_329_600, 1_798_329_601, 1_798_329_604, 1_798_329_605, 1_798_350_000):
            for ra_s in (None, 0, 2, 10, 60, 61, 300, 12118):
                for mid in (False, True):
                    for pb_s in (0, 900, 7200):
                        ra_ms = "None" if ra_s is None else str(ra_s * 1000)
                        line = f"RESET_MS\t{now_s * 1000}\t{ra_ms}\t{'1' if mid else '0'}\t{pb_s * 1000}"
                        msg = "resets at 00:00 UTC" if mid else "quota"
                        py_val = int(round(mg.compute_mai_quota_reset_utc(float(now_s), float(ra_s) if ra_s is not None else None, msg, prior_backoff_s=float(pb_s)) * 1000))
                        queries.append((line, str(py_val)))
        # 3. TERMINAL_ASR cases
        for lf in (False, True):
            for st_name in ("OK", "NO_SPEECH", "AUDIO_NOT_CONSUMED", "MISSING", "ERROR"):
                for nt2xx in (False, True):
                    for http_s in (None, 200, 204, 429, 503):
                        h_str = "None" if http_s is None else str(http_s)
                        line = f"TERMINAL_ASR\t{'1' if lf else '0'}\t{st_name}\t{'1' if nt2xx else '0'}\t{h_str}"
                        rec = {
                            "local_fault": lf,
                            "status": st_name,
                            "reason_code": "MAI_RESPONSE_NOT_JSON" if nt2xx else None,
                            "http_status": http_s,
                        }
                        queries.append((line, "1" if mg.is_terminal_window_asr_record(rec) else "0"))

        proc = subprocess.run(
            [str(exe), "--oracle"],
            input="\n".join(q for q, _ in queries) + "\n",
            check=True,
            capture_output=True,
            text=True,
        )
        hs_outputs = proc.stdout.strip().splitlines()
        assert len(hs_outputs) == len(queries)
        for (q, py_out), hs_out in zip(queries, hs_outputs, strict=True):
            assert py_out == hs_out, f"Mismatch on {q}: python={py_out!r}, haskell={hs_out!r}"
