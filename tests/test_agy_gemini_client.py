"""统一 AGY->Gemini 客户端的金丝雀。

“需要调用 AGY→Gemini 这条链的，都复用同一种接口”，
外加长期指示频道的要求——所以 **AGY 缺席是一种正常部署形态**，
每条腿都必须能在没有 AGY 的机器上靠 Gemini 走通。

四组金丝雀，每组都写明「摘掉什么会让它变红」：
①  AGY 缺席 + mock Gemini：各入口拿到结果、回执标 AGY_BINARY_ABSENT。
②  AGY 在场：仍优先 AGY，不碰 Gemini。
③  key 顺序：免费 3 key 轮换 → policy 门控付费，且每次调用记账。
④  路径解析：不得出现写死的 /root/...（本机腿）。
"""

from __future__ import annotations

import json
import urllib.error

import pytest

from src.autoslice import agy_gemini_client

pytestmark = pytest.mark.usefixtures("legacy_gemini_transport")


# --------------------------------------------------------------------------
# ④ 路径解析
# --------------------------------------------------------------------------


def test_local_binary_resolution_never_hardcodes_root(monkeypatch, tmp_path):
    """本机腿不许写死 /root/...；解析不到 = 正常降级，不是异常。"""

    monkeypatch.delenv("AGY_BIN", raising=False)
    monkeypatch.delenv("AUTOSLICE_AGY_BIN", raising=False)
    monkeypatch.setattr(agy_gemini_client.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(agy_gemini_client.shutil, "which", lambda _name: None)

    resolved = agy_gemini_client.resolve_local_agy_binary()

    assert not resolved.startswith("/root/")
    assert agy_gemini_client.local_agy_available() is False


def test_both_env_aliases_are_accepted(monkeypatch, tmp_path):
    """AGY_BIN 与 AUTOSLICE_AGY_BIN 两个历史名都要继续认。"""

    monkeypatch.delenv("AGY_BIN", raising=False)
    monkeypatch.setenv("AUTOSLICE_AGY_BIN", str(tmp_path / "vs-agy"))
    assert agy_gemini_client.resolve_local_agy_binary(
        env_names=("AUTOSLICE_AGY_BIN", "AGY_BIN")
    ) == str(tmp_path / "vs-agy")

    monkeypatch.setenv("AGY_BIN", str(tmp_path / "plain-agy"))
    assert agy_gemini_client.resolve_local_agy_binary() == str(tmp_path / "plain-agy")


def test_remote_binary_is_env_overridable_with_free_host_default(monkeypatch):
    """SSH 腿的 /root/... 是**远端 free 主机**的真实路径，保留为默认值，
    但必须收在一个可覆盖的名字后面，而不是散在四处字符串字面量里。"""

    monkeypatch.delenv(agy_gemini_client.REMOTE_AGY_ENV, raising=False)
    assert agy_gemini_client.resolve_remote_agy_binary() == "agy"
    monkeypatch.setenv(agy_gemini_client.REMOTE_AGY_ENV, "/usr/local/bin/agy")
    assert agy_gemini_client.resolve_remote_agy_binary() == "/usr/local/bin/agy"


# --------------------------------------------------------------------------
# ① AGY 缺席 → Gemini 接管，回执标 AGY_BINARY_ABSENT
# --------------------------------------------------------------------------


def test_remote_rc_127_means_absent_not_generic_failure():
    """SSH 腿上 rc=127 = 那台机器没装 agy，等价于本机的 BINARY_ABSENT。"""

    assert agy_gemini_client.parse_remote_rc_line("rc=127") == 127
    assert (
        agy_gemini_client.classify_remote_agy_rc(127)
        == agy_gemini_client.AGY_BINARY_ABSENT
    )
    assert agy_gemini_client.classify_remote_agy_rc(1) == "AGY_FAILED_RC_1"
    assert (
        agy_gemini_client.classify_remote_agy_rc(None)
        == agy_gemini_client.AGY_TIMEOUT
    )
    assert agy_gemini_client.parse_remote_rc_line("") is None


# --------------------------------------------------------------------------
# ③ key 顺序：免费 3 key → policy 门控付费，且每次调用记账
# --------------------------------------------------------------------------


@pytest.fixture
def paid_ledger(monkeypatch, tmp_path):
    """付费闸门要求账本可写；conftest 会清掉 ambient AUTOSLICE_BASE。"""

    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "base"))
    return tmp_path / "base" / "state" / "gemini-paid-backup"


def _configure_free_keys(monkeypatch, *keys: str) -> None:
    for name in agy_gemini_client.FREE_KEY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in zip(agy_gemini_client.FREE_KEY_ENV_NAMES, keys):
        monkeypatch.setenv(name, value)


class _Quota(urllib.error.HTTPError):
    def __init__(self) -> None:
        super().__init__("https://x", 429, "quota", {}, None)


# --------------------------------------------------------------------------
# generate_content 形态（音频/视觉同一条通道，只有 mime 不同）
# --------------------------------------------------------------------------


def test_generate_content_sends_key_only_in_header_and_supports_both_modalities(
    monkeypatch,
):
    seen: list[dict] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return json.dumps(
                {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
            ).encode("utf-8")

    def fake_urlopen(request, timeout=None):
        seen.append(
            {
                "url": request.full_url,
                "headers": dict(request.headers),
                "body": json.loads(request.data.decode("utf-8")),
            }
        )
        return _Resp()

    monkeypatch.setattr(agy_gemini_client.urllib.request, "urlopen", fake_urlopen)

    assert (
        agy_gemini_client.generate_content(
            prompt="listen", key="secret-key", model="m", inline_data=b"audio",
            mime_type="audio/mpeg",
        )
        == "ok"
    )
    assert (
        agy_gemini_client.generate_content(
            prompt="look",
            key="secret-key",
            model="m",
            inline_parts=[(b"jpg-a", "image/jpeg"), (b"jpg-b", "image/jpeg")],
        )
        == "ok"
    )

    audio_call, vision_call = seen
    # 密钥只在 header，绝不进 URL / query。
    assert "secret-key" not in audio_call["url"]
    assert audio_call["headers"]["X-goog-api-key"] == "secret-key"
    assert "temperature" not in audio_call["body"]["generationConfig"]
    assert "thinkingConfig" not in audio_call["body"]["generationConfig"]
    assert (
        audio_call["body"]["contents"][0]["parts"][1]["inline_data"]["mime_type"]
        == "audio/mpeg"
    )
    vision_parts = vision_call["body"]["contents"][0]["parts"]
    assert [part["inline_data"]["mime_type"] for part in vision_parts[1:]] == [
        "image/jpeg",
        "image/jpeg",
    ]


@pytest.mark.parametrize("model", ["gemini-3.7-flash", "gemini-3.8-flash"])
def test_generate_content_rejects_unsupported_level_before_network(monkeypatch, model):
    calls = 0

    def explode(*_args, **_kwargs):  # pragma: no cover - must never run
        nonlocal calls
        calls += 1
        raise AssertionError("invalid thinking level reached the network")

    monkeypatch.setattr(agy_gemini_client.urllib.request, "urlopen", explode)
    with pytest.raises(agy_gemini_client.GeminiRequestConfigError, match="thinkingLevel"):
        agy_gemini_client.generate_content(
            prompt="x",
            key="k",
            model=model,
            thinking={"thinkingLevel": "minimal"},
        )
    assert calls == 0


def test_generate_content_rejects_mixed_thinking_fields_before_network(monkeypatch):
    monkeypatch.setattr(
        agy_gemini_client.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("mixed thinking config reached the network")
        ),
    )
    with pytest.raises(agy_gemini_client.GeminiRequestConfigError, match="mutually exclusive"):
        agy_gemini_client.generate_content(
            prompt="x",
            key="k",
            model="gemini-3.6-flash",
            thinking={"thinkingBudget": 512, "thinkingLevel": "high"},
        )


def test_generate_content_preserves_legacy_budget_and_sampling(monkeypatch):
    seen: list[dict] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return json.dumps(
                {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
            ).encode("utf-8")

    def fake_urlopen(request, timeout=None):
        seen.append(json.loads(request.data.decode("utf-8")))
        return _Resp()

    monkeypatch.setattr(agy_gemini_client.urllib.request, "urlopen", fake_urlopen)
    assert (
        agy_gemini_client.generate_content(
            prompt="x",
            key="k",
            model="gemini-2.5-flash",
            temperature=0.2,
            thinking={"thinkingBudget": 512},
        )
        == "ok"
    )
    config = seen[0]["generationConfig"]
    assert config["temperature"] == 0.2
    assert config["thinkingConfig"] == {"thinkingBudget": 512}


@pytest.mark.parametrize(
    ("model", "kwargs"),
    [
        ("unknown-model", {"temperature": 0.2}),
        ("unknown-model", {"thinking": {"thinkingLevel": "high"}}),
        ("gemini-3.6-flash", {"temperature": 0.2}),
    ],
)
def test_generate_content_rejects_unknown_or_gemini3_optional_sampling_before_network(
    monkeypatch, model, kwargs
):
    calls = 0

    def explode(*_args, **_kwargs):  # pragma: no cover - must never run
        nonlocal calls
        calls += 1
        raise AssertionError("incompatible generation config reached the network")

    monkeypatch.setattr(agy_gemini_client.urllib.request, "urlopen", explode)
    with pytest.raises(agy_gemini_client.GeminiRequestConfigError):
        agy_gemini_client.generate_content(prompt="x", key="k", model=model, **kwargs)
    assert calls == 0


def test_generate_content_does_not_retry_http_400_when_degrade_flag_is_true(monkeypatch):
    calls: list[bytes] = []

    def reject(request, timeout=None):
        calls.append(request.data)
        raise urllib.error.HTTPError(request.full_url, 400, "bad request", {}, None)

    monkeypatch.setattr(agy_gemini_client.urllib.request, "urlopen", reject)
    with pytest.raises(urllib.error.HTTPError):
        agy_gemini_client.generate_content(
            prompt="x",
            key="k",
            model="gemini-3.6-flash",
            thinking={"thinkingLevel": "high"},
            degrade_on_400=True,
        )
    assert len(calls) == 1
    body = json.loads(calls[0].decode("utf-8"))
    assert body["generationConfig"] == {
            "maxOutputTokens": 65_536,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingLevel": "HIGH"},
        }


def test_request_config_error_has_distinct_failure_category():
    error = agy_gemini_client.GeminiRequestConfigError("invalid request config")
    assert agy_gemini_client.classify_gemini_failure(error) == (
        "GEMINI_API_REQUEST_CONFIG_ERROR"
    )


def test_oversized_request_is_refused_before_any_network_call(monkeypatch):
    def explode(*_a, **_kw):  # pragma: no cover - must never run
        raise AssertionError("oversized request reached the network")

    monkeypatch.setattr(agy_gemini_client.urllib.request, "urlopen", explode)
    with pytest.raises(RuntimeError, match="GEMINI_API_REQUEST_TOO_LARGE"):
        agy_gemini_client.generate_content(
            prompt="x", key="k", model="m", inline_data=b"y" * 1000,
            max_request_bytes=10,
        )


# --------------------------------------------------------------------------
# ①/② 逐入口：agy_frame_witness 首次获得兜底
# --------------------------------------------------------------------------


def _stub_jpeg(monkeypatch, module) -> None:
    monkeypatch.setattr(module, "_extract_frame_jpeg", lambda *_a, **_kw: b"jpeg-bytes")
    monkeypatch.setattr(
        module, "_image_jpeg", lambda *_a, **_kw: (b"source-bytes", b"jpeg-bytes")
    )


# --------------------------------------------------------------------------
# ① SSH 转录腿：远端 rc=127 才换腿，其它失败保持老语义
# --------------------------------------------------------------------------


_SRT = "1\n00:00:00,000 --> 00:00:02,000\n你好\n"


class _Unavailable(urllib.error.HTTPError):
    def __init__(self, status: int = 503) -> None:
        super().__init__("https://example.invalid", status, "unavailable", {}, None)
