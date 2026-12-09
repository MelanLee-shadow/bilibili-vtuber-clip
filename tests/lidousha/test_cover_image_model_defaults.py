"""Model-upgrade regressions; all provider responses here are synthetic."""

from __future__ import annotations

import base64
from contextlib import nullcontext
import io
import json
import socket
import urllib.error
import urllib.request

from PIL import Image
import pytest

from src.autoslice import cover_generation
from src.autoslice import cpa_image_edit, provider_slots


@pytest.fixture(autouse=True)
def no_provider_or_network(monkeypatch):
    monkeypatch.delenv("CPA_IMAGE_MODEL", raising=False)
    monkeypatch.setattr(provider_slots, "runtime_provider_slot", lambda **_: nullcontext())

    def denied(*_args, **_kwargs):
        raise AssertionError("model-default regression must not contact a provider")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(urllib.request, "urlopen", denied)


class Response:
    status = 200
    headers = {}

    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


@pytest.fixture
def edit_inputs(tmp_path):
    reference = tmp_path / "reference.png"
    Image.new("RGB", (160, 90), (100, 130, 180)).save(reference)
    return {
        "base_url": "https://synthetic.invalid/v1",
        "api_key": "synthetic-test-key",
        "reference_path": reference,
        "output_path": tmp_path / "output.png",
        "prompt": "synthetic cover model regression",
        "request_path": tmp_path / "request.json",
        "response_path": tmp_path / "response.json",
    }


def image_response():
    stream = io.BytesIO()
    Image.new("RGB", (160, 90), (90, 120, 170)).save(stream, format="PNG")
    return Response({"model": "", "data": [{"b64_json": base64.b64encode(stream.getvalue()).decode()}]})


@pytest.mark.parametrize(
    "failure",
    [400, 401, 403, 404, 429, 500, 503, "timeout", "empty", "bad_pixels"],
)
def test_default_never_falls_back_for_ordinary_failure(monkeypatch, edit_inputs, failure):
    calls = []

    def reply(request, **_kwargs):
        calls.append(request)
        if isinstance(failure, int):
            body = json.dumps({"error": {"code": "ordinary_error"}}).encode()
            raise urllib.error.HTTPError(request.full_url, failure, "failed", None, io.BytesIO(body))
        if failure == "timeout":
            raise TimeoutError("synthetic timeout")
        if failure == "empty":
            return Response({"data": []})
        return Response({"data": [{"b64_json": base64.b64encode(b"invalid image").decode()}]})

    monkeypatch.setattr(urllib.request, "urlopen", reply)
    result = cover_generation._call_cpa_image_edit(**edit_inputs)
    assert result["status"] == "FAILED"
    assert result["attempted_models"] == ["gpt-image-2.6-sunburst"]
    assert result["model_fallback_used"] is False
    assert len(calls) == 1


@pytest.mark.parametrize("status,message", [
    (400, "Model x is not supported on /v1/chat/completions."),
    (400, "Model x is not supported on /v1/images/edits."),
    (400, "not supported on /v1/images/generations or /v1/images/edits."),
    (401, "Model x is not supported on /v1/images/generations or /v1/images/edits."),
    (429, "Model x is not supported on /v1/images/generations or /v1/images/edits."),
    (500, "Model x is not supported on /v1/images/generations or /v1/images/edits."),
])
def test_unsupported_phrase_does_not_expand_other_error_classes(status, message):
    body = json.dumps({"error": {"message": message}})
    assert not cover_generation._explicit_cpa_model_unavailable(status, body)


@pytest.mark.parametrize(
    ("payload", "reported", "present"),
    [({}, None, False), ({"model": None}, None, True), ({"model": ""}, "", True),
     ({"model": "gpt-image-2.5"}, "gpt-image-2.5", True),
     ({"model": "gpt-image-2.6-sunburst"}, "gpt-image-2.6-sunburst", True)],
)
def test_service_report_keeps_blank_and_missing_distinct(payload, reported, present):
    observation = cpa_image_edit.service_observation(
        payload, requested_model="gpt-image-2.6-sunburst", requested_size="1920x1088",
        headers={}, request_elapsed_seconds=1,
    )
    assert observation["reported_model"] == reported
    assert observation["reported_model_present"] is present
    assert observation["upstream_identity_verified"] is False


def test_the_fallback_after_the_primary_model_is_2_5_and_is_defined_once():
    """REQUIREMENTS §8 (U171): sunburst or 2.5.  The second candidate is gpt-image-2.5, taken from the one chain in
    cover_image_models; cover_generation names no image model of its own.  Before, the chain ended in gpt-image-2."""
    import inspect

    from src.autoslice import cover_image_models as models

    assert cover_generation._cpa_image_model_candidates() == (models.PRIMARY_MODEL, "gpt-image-2.5")
    assert cover_generation._cpa_image_model_candidates() is models.DEFAULT_CANDIDATES
    assert "gpt-image" not in inspect.getsource(cover_generation._cpa_image_model_candidates)
    assert models.DEFAULT_CANDIDATES in models.FALLBACK_CHAINS                       # a receipt of this chain is accepted
    assert (models.PRIMARY_MODEL, "gpt-image-2") in models.FALLBACK_CHAINS            # and one made while 2 was the fallback
    assert "gpt-image-2" in models.REDRAW_MODELS and "gpt-image-2" not in models.DEFAULT_CANDIDATES
