"""One order of a call's channels, written once (REQUIREMENTS §8 and §12, 2010-06-09 audit).

Antigravity first, CPA after it with the same model, then the same-price or cheaper fallback model, which asks Antigravity
first again.  The remote shell of the text judge (adapters), the listening client, the frame client (pick_frame) and the cover
client (cover_vision) each wrote that order in their own way; they call provider_failure_class.agy_first / ask_with_fallback /
agy_then_cpa_shell now.  A second written order fails here: the first four tests read the four files, the last two run the whole
chain with fakes and write down the order in which the channels were asked."""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import sys
import types
import urllib.error
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters

REMOTE = Path(adapters.CPA_TEXT_SCRIPT).parent
CLIENTS = {"adapters": Path(adapters.__file__), "listen_windows": REMOTE / "listen_windows.py",
           "pick_frame": REMOTE / "pick_frame.py", "cover_vision": REMOTE / "cover_vision.py"}
AGY_CALLS = {"ask_vision", "listen_audio", "invoke_agy", "run_text_cli"}
ONE_ORDER = {"adapters": {"agy_then_cpa_shell"}, "listen_windows": {"agy_first"},
             "pick_frame": {"agy_first", "ask_with_fallback"}, "cover_vision": {"agy_first", "ask_with_fallback"}}


def _tree(name: str) -> ast.AST:
    return ast.parse(CLIENTS[name].read_text(encoding="utf-8"))


def _pfc_calls(tree: ast.AST) -> set[str]:
    return {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "pfc"}


@pytest.mark.parametrize("name", CLIENTS)
def test_every_client_takes_its_channel_order_from_the_one_definition(name):
    assert ONE_ORDER[name] <= _pfc_calls(_tree(name)), f"{name} writes the order of its channels itself"


@pytest.mark.parametrize("name", CLIENTS)
def test_no_client_wraps_an_antigravity_call_in_its_own_fallback(name):
    """An agy call under try/except that goes on to CPA is the order written a second time."""
    for node in ast.walk(_tree(name)):
        if isinstance(node, ast.Try):
            called = {n.func.attr for stmt in node.body for n in ast.walk(stmt)
                      if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
            assert not called & AGY_CALLS, f"{name} line {node.lineno}: an Antigravity call inside its own try"


@pytest.mark.parametrize("name", CLIENTS)
def test_no_client_decides_by_itself_whether_antigravity_applies_or_loads_it(name):
    tree = _tree(name)
    asked = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not asked & {"is_enabled", "map_model"}, f"{name} asks agy_cli itself whether it applies (pfc.agy_usable does)"
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.Import) and any(a.name == "agy_cli" for a in n.names)]
    assert not imports, f"{name} loads agy_cli itself (pfc.load_agy_cli does)"


def test_the_shell_order_is_written_only_in_the_one_definition():
    assert "if ! " not in CLIENTS["adapters"].read_text(encoding="utf-8")
    assert pfc.agy_then_cpa_shell("AGY", "CPA\n") == "if ! AGY; then\nCPA\nfi\n" and pfc.agy_then_cpa_shell(None, "CPA\n") == "CPA\n"


# ----- the whole chain, with fakes ----------------------------------------------------------------------------------------
class Order:
    """What was asked, in order: ('agy'|'cpa', model)."""

    def __init__(self):
        self.seen: list[tuple[str, str]] = []


def _agy(order: Order, fails: set[str]):
    def ask_vision(question, images, model, effort=None, timeout=0):
        order.seen.append(("agy", model))
        if model in fails:
            raise RuntimeError("agy refused")
        return "AGY_ANSWER", {"agy_model": model + "-low", "usage": {}}

    return types.SimpleNamespace(is_enabled=lambda: True, map_model=lambda model, effort=None: model, ask_vision=ask_vision)


def _load(name: str):
    sys.path.insert(0, str(REMOTE))
    spec = importlib.util.spec_from_file_location(f"chain_{name}", REMOTE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refused_403() -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://cpa.invalid/v1/responses", 403, "no", {}, io.BytesIO(
        json.dumps({"error": {"code": "insufficient_user_quota", "type": "permission_error"}}).encode()))


def test_a_frame_question_goes_agy_cpa_then_the_fallback_model_agy_first(monkeypatch):
    pick_frame = _load("pick_frame")
    order = Order()
    monkeypatch.setattr(pick_frame, "MODEL", "gemini-4-neon")
    monkeypatch.setattr(pick_frame, "FALLBACK_MODEL", "gemini-4-hydrogen")
    monkeypatch.setattr(pick_frame, "FALLBACK_EFFORT", "low")
    monkeypatch.setattr(pick_frame, "_load_agy_cli", lambda: _agy(order, {"gemini-4-neon", "gemini-4-hydrogen"}))

    def send(base, key, model, effort, image_b64, question, max_tokens, **_kw):
        order.seen.append(("cpa", model))
        if model == "gemini-4-neon":
            raise _refused_403()
        return {"status": "completed", "output_text": "CPA_ANSWER", "output": [], "usage": {}}

    monkeypatch.setattr(pick_frame, "_send_vision", send)
    assert pick_frame.ask("https://cpa.invalid/v1", "k", "aGk=", "q") == "CPA_ANSWER"
    assert order.seen == [("agy", "gemini-4-neon"), ("cpa", "gemini-4-neon"), ("agy", "gemini-4-hydrogen"), ("cpa", "gemini-4-hydrogen")]
    call = pick_frame.CALLS[-1]
    assert call["fallback_from"] == "gemini-4-neon" and "改用 gemini-4-hydrogen" in call["fallback_note"] and call["rc"] == 0


def test_a_cover_question_goes_agy_cpa_then_the_fallback_model_agy_first(monkeypatch, tmp_path):
    cover_vision = _load("cover_vision")
    from PIL import Image
    image = tmp_path / "c.png"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(image)
    order = Order()
    monkeypatch.setattr(cover_vision, "_load_agy_cli", lambda: _agy(order, {"gemini-4-neon"}))

    def send(base, key, model, effort, content, max_tokens=1600):
        order.seen.append(("cpa", model))
        raise _refused_403()

    monkeypatch.setattr(cover_vision, "_send_vision_payload", send)
    calls: list[dict] = []
    job = {"judge_model": "gemini-4-neon", "fallback_model": "gemini-4-hydrogen", "fallback_effort": "low"}
    text, reused = cover_vision.vision(job, "c1", "q", [(str(image), 64)], str(tmp_path), calls=calls)
    assert (text, reused) == ("AGY_ANSWER", False)
    assert order.seen == [("agy", "gemini-4-neon"), ("cpa", "gemini-4-neon"), ("agy", "gemini-4-hydrogen")]
    assert calls[-1]["transport"] == "agy_cli" and calls[-1]["fallback_from"] == "gemini-4-neon"
    assert "改用 gemini-4-hydrogen" in calls[-1]["fallback_note"] and len(calls) == 1
