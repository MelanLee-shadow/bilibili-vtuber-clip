"""MAI's model is named once (`mai_transcription.MAI_MODEL`); every ASR cache is keyed by it."""

import importlib.util
import json
import re
from pathlib import Path

from src.autoslice import mai_transcription

ROOT = Path(__file__).resolve().parents[1]
_MODEL_LITERAL = re.compile(r"MAI-Transcribe-\d")


def _load(name):
    path = ROOT / "assets/manual_lane/remote" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"mai_single_def_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_second_spelling_of_the_mai_model_in_code_or_remote_tools():
    defining = ROOT / "src/autoslice/mai_transcription.py"
    offenders = []
    for base in (ROOT / "src", ROOT / "assets/manual_lane"):
        for path in base.rglob("*.py"):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _MODEL_LITERAL.search(line) and path != defining:
                    offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert not offenders, f"MAI model spelled outside MAI_MODEL: {offenders}"
    assignments = [line for line in defining.read_text(encoding="utf-8").splitlines() if _MODEL_LITERAL.search(line)]
    assert [line.split(" = ")[0] for line in assignments] == ["MAI_MODEL", "MAI_PREVIOUS_MODELS"], assignments


def test_whole_clip_witness_never_reuses_another_models_answer(tmp_path):
    witness = _load("witness_asr")
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"x")
    calls = []

    def call(_audio, _duration):
        calls.append(1)
        return {"segments": [{"start_ms": 0, "end_ms": 10, "text": "a", "speaker": None}], "http_status": 200}

    old = {"status": "OK", "segments": [], "segment_count": 1, "input_sha256": "s", "model": "MAI-Transcribe-" + "2"}  # the previous model
    (tmp_path / "mai.json").write_text(json.dumps(old))
    witness.record("mai", call, audio, tmp_path, 1000, "s", ())
    assert calls == [1], "an answer from another model was reused"
    witness.record("mai", call, audio, tmp_path, 1000, "s", ())
    assert calls == [1], "the same model's answer was not reused"
    assert json.loads((tmp_path / "mai.json").read_text())["model"] == mai_transcription.MAI_MODEL


def test_window_witness_cache_is_keyed_by_the_model(tmp_path, monkeypatch):
    windows = _load("witness_windows")
    monkeypatch.setenv(windows.REPO_ENV, str(ROOT))
    audio = tmp_path / "w.mp3"
    audio.write_bytes(b"abc")
    monkeypatch.setattr(windows, "excerpt", lambda win, cut, audio_dir: audio)
    (tmp_path / "cache").mkdir()
    digest = windows._sha(audio)
    (tmp_path / "cache" / f"mai-{digest}.json").write_text(json.dumps({"status": "OK", "segments": []}))
    win = {"win": "w1", "audio": [0.0, 1.0]}
    record = windows.run_one(win, "mai", Path("cut.mp4"), tmp_path, reuse_only=True, hotwords=())
    assert record["status"] == "MISSING" and record["model"] == mai_transcription.MAI_MODEL
    (tmp_path / "cache" / f"mai-{mai_transcription.MAI_MODEL}-{digest}.json").write_text(
        json.dumps({"status": "OK", "segments": []}))
    assert windows.run_one(win, "mai", Path("cut.mp4"), tmp_path, reuse_only=True, hotwords=())["reused"] is True


# --- one definition, two questions: "which model do we call now" vs "is this stored receipt real MAI output" ---

import hashlib


PREVIOUS = sorted(mai_transcription.MAI_PREVIOUS_MODELS)[0]


def _metadata(model, provider="mai", audio=b"audio"):
    return {"provider": provider, "model": model, "input_audio_sha256": hashlib.sha256(audio).hexdigest(),
            "response_sha256": "b" * 64, "native_segments": [{"start_ms": 100, "end_ms": 800, "text": "原话"}]}
