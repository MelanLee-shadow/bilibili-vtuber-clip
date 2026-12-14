"""Local OCR interpreter selection and installer paths work without OCR packages."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "scripts/setup_local_ocr.py"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    worker = ROOT / "assets/manual_lane/remote/ocr_frames.py"
    spec = importlib.util.spec_from_file_location("ocr_frames_fallback_target", worker)
    ocr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ocr)
    prefix = tmp_path / ".venv"
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "runtime"))
    monkeypatch.delenv("AUTOSLICE_OCR_PYTHON", raising=False)
    dedicated = tmp_path / "runtime/venv-ocr/bin/python"
    model = prefix / "models/PP-OCRv6_det_tiny.onnx"
    return ocr, dedicated, model


def test_default_path_with_no_dedicated_python_or_local_model(runtime, monkeypatch):
    ocr, dedicated, model = runtime
    assert ocr.ocr_python() == str(dedicated)
    assert not ocr.ocr_available()
    monkeypatch.delenv("AUTOSLICE_BASE")
    assert ocr.ocr_python() == str(model.parents[2] / "venv-ocr/bin/python")


def test_current_python_is_used_when_the_local_model_exists(runtime):
    ocr, _, model = runtime
    model.parent.mkdir(parents=True)
    model.touch()
    assert ocr.ocr_python() == sys.executable
    assert ocr.ocr_available()


def test_executable_dedicated_python_wins_over_the_fallback(runtime):
    ocr, dedicated, model = runtime
    model.parent.mkdir(parents=True)
    model.touch()
    dedicated.parent.mkdir(parents=True)
    dedicated.touch(mode=0o644)
    assert ocr.ocr_python() == sys.executable
    dedicated.chmod(0o755)
    assert ocr.ocr_python() == str(dedicated)


@pytest.mark.parametrize("override", ["/missing/explicit/ocr-python", ""])
def test_explicit_override_has_priority_even_if_unavailable(runtime, monkeypatch, override):
    ocr, dedicated, model = runtime
    model.parent.mkdir(parents=True)
    model.touch()
    dedicated.parent.mkdir(parents=True)
    dedicated.touch(mode=0o755)
    monkeypatch.setenv("AUTOSLICE_OCR_PYTHON", override)
    assert ocr.ocr_python() == override
    assert not ocr.ocr_available()


def run_setup(*args):
    return subprocess.run([sys.executable, "-I", "-B", SETUP, *args], capture_output=True, text=True, check=True).stdout


def test_setup_help_lists_the_supported_options():
    help_text = run_setup("--help")
    for flag in ("--venv", "--autoslice-base", "--skip-pip", "--dry-run"):
        assert flag in help_text


@pytest.mark.parametrize("flag", [None, "--venv", "--autoslice-base"])
def test_setup_dry_run_resolves_the_destination_without_creating_it(tmp_path, flag):
    path = tmp_path / "runtime with spaces"
    args = [flag, str(path)] if flag else []
    output = run_setup("--dry-run", *args)
    if flag:
        target = path / "venv-ocr" if flag == "--autoslice-base" else path
        assert f"Create environment: {target}" in output
        assert f"OCR Python: {target / 'bin/python'}" in output
    else:
        target = Path(sys.prefix).resolve()
        assert f"OCR Python: {sys.executable}" in output
    assert f"Models: {target / 'models'}" in output
    assert "pip --isolated install -r" in output
    assert "pip --isolated install -r" not in run_setup("--dry-run", "--skip-pip", *args)
    assert not path.exists()
