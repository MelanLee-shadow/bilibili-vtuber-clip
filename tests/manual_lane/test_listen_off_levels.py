"""A listening level lane_rules switches off is unavailable without a request (REQUIREMENTS §8 "额度尽或明说无服务即记窗口不再试").

The argon level is off by two stand-in model names (no-carbon-level-off-1/-2).  Each 1800 s window still sent one CPA
request per name, got HTTP 400 model_not_found and wrote the `.unavailable` memory: 16 requests per name in three days.
Which levels are off is said once, in lane_rules listening.off_levels."""
import json
import re
import threading
from pathlib import Path

from assets.manual_lane.remote import listen_windows
from src.autoslice.manual_lane import step3_evidence
from src.autoslice.manual_lane.lane_rules import rules

ROOT = Path(__file__).resolve().parents[2]
WINDOW = {"win": "AG0001", "audio": [0.0, 2.0], "core": [0.0, 2.0], "tempo": 1.0, "mp3": "unused"}


def test_the_rules_name_the_off_level_once_and_the_level_carries_it():
    assert rules("listening")["off_levels"] == ["argon"]
    assert step3_evidence.ARGON["off"] is True and step3_evidence.ARGON["slug"] == "argon"
    assert step3_evidence.ARGON["name"] == "no-carbon-level-off-1" and step3_evidence.ARGON["then"] == ["no-carbon-level-off-2"]
    assert "off" not in step3_evidence.M38, "the first-hearing level is on"


def test_the_stand_in_names_and_the_off_list_are_defined_nowhere_else():
    """No second definition of which levels are off: the code reads lane_rules, it does not repeat the names or the slug list."""
    for path in [*(ROOT / "src").rglob("*.py"), *(ROOT / "assets/manual_lane/remote").glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        assert "no-carbon-level-off" not in text, path
        assert not re.search(r"off_levels\s*=\s*[\[({]", text), path


def test_an_off_level_is_unavailable_with_no_request_and_no_memory(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(listen_windows, "_ask", lambda *a, **k: asked.append("_ask"))
    monkeypatch.setattr(listen_windows, "_cpa_generate", lambda *a, **k: asked.append("cpa"))
    monkeypatch.setattr(listen_windows, "_load_agy_cli", lambda: asked.append("agy"))
    state = {"exhausted": {}, "lock": threading.Lock()}
    level = {**step3_evidence.ARGON}
    assert listen_windows.one((dict(WINDOW), level), outdir=tmp_path, prompt_tpl="test", state=state)[1] == "UNAVAILABLE"
    record = json.loads((tmp_path / "AG0001.argon.json").read_text(encoding="utf-8"))
    assert record["status"] == "UNAVAILABLE" and record["lines"] == [] and record["slug"] == "argon"
    assert record["error"] == "level switched off" and [t["model"] for t in record["tried"]] == level["then"][:0] + [
        level["name"], *level["then"]]
    assert asked == [] and not (tmp_path / ".unavailable").exists(), "no request of any channel, no memory file"
    assert listen_windows.one((dict(WINDOW, win="AG0002"), level), outdir=tmp_path, prompt_tpl="test", state=state)[1] == "UNAVAILABLE"
    assert asked == []


def test_a_level_that_is_on_is_asked_as_before(tmp_path):
    state = {"exhausted": {}, "lock": threading.Lock()}
    asked = []

    def generate(_prompt, name, _mp3):
        asked.append(name)
        return '{"lines": []}'

    level = {**step3_evidence.M38}
    assert listen_windows.one((dict(WINDOW), level), outdir=tmp_path, prompt_tpl="test", state=state, generate=generate,
                              max_attempts=3)[1] == "OK" and asked == [level["name"]]
