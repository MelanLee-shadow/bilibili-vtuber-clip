"""Tests for direct official `agy` CLI first -> CPA fallback in manual_lane."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from src.autoslice.manual_lane import adapters
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge

REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent


def _load(name: str):
    path = REMOTE_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_remote_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_map_model_and_is_enabled():
    agy_cli = _load("agy_cli")
    assert agy_cli.map_model("gemini-4-hydrogen", "medium") == "gemini-4-hydrogen-medium"
    assert agy_cli.map_model("gemini-4-neon", "high") == "gemini-4-neon-high"
    assert agy_cli.map_model("gemini-4-carbon", "xhigh") == "gemini-4-carbon-high"
    assert agy_cli.map_model("Gemini 4 Hydrogen (Low)") == "gemini-4-hydrogen-low"
    assert agy_cli.map_model("Gemini 4 Neon (High)") == "gemini-4-neon-high"
    assert agy_cli.map_model("gpt-6.2-sol", "high") is None
    assert agy_cli.map_model("no-carbon-level-off-1") is None
    assert agy_cli.map_model("gemini-3.8-flash", "low") is None

    assert agy_cli.is_enabled({}) is False
    assert agy_cli.is_enabled({"MANUAL_LANE_REMOTE_REPO": "/opt/bilive/autoslice/current/repo"}) is True
    assert agy_cli.is_enabled({"MANUAL_LANE_REMOTE_REPO": "/opt/r", "MANUAL_LANE_AGY_FIRST": "0"}) is False
    assert agy_cli.is_enabled({"MANUAL_LANE_AGY_FIRST": "1"}) is True


def test_sanitized_env_and_runuser_wrapping(tmp_path: Path):
    agy_cli = _load("agy_cli")
    env = agy_cli.sanitized_env({"PATH": "/usr/bin", "CPA_API_KEY": "secret", "CPA_BASE_URL": "https://x"})
    assert env == {"PATH": "/usr/bin"}

    # The login and its home come from the binary's own path (/home/<login>/...), the same way agy_cli derives them,
    # so the test holds wherever the media host's home is written differently (the public export renames it).
    agy_bin = Path("/home/user/.local/bin/agy")
    login = agy_bin.parts[2]
    cmd_root = agy_cli.build_agy_command(str(agy_bin), ["-p", "hi"], euid=0)
    assert cmd_root[:8] == [
        "runuser",
        "-u",
        login,
        "--",
        "env",
        f"HOME={agy_bin.parents[2]}",
        f"USER={login}",
        f"LOGNAME={login}",
    ]
    assert cmd_root[8:] == [str(agy_bin), "-p", "hi"]

    cmd_user = agy_cli.build_agy_command(str(agy_bin), ["-p", "hi"], euid=1000)
    assert cmd_user == [str(agy_bin), "-p", "hi"]


def test_agy_text_cli_success_reuse_oversize_and_quota_cooldown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    agy_cli = _load("agy_cli")
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(fake_bin))
    monkeypatch.setenv("CPA_API_KEY", "must-not-leak")
    monkeypatch.setenv("CPA_BASE_URL", "https://must-not-leak")
    state_dir = tmp_path / "agy-state"
    monkeypatch.setenv(agy_cli.STATE_DIR_ENV, str(state_dir))

    prompt_file = tmp_path / "prompt.txt"
    out_file = tmp_path / "out.json"
    journal_dir = tmp_path / "journal"
    prompt_file.write_text("普通长度提示词\n", encoding="utf-8")
    logical_id = "a" * 64

    calls = []

    def fake_runner(cmd, **kwargs):
        assert "CPA_API_KEY" not in kwargs["env"]
        assert "CPA_BASE_URL" not in kwargs["env"]
        calls.append(cmd)
        payload = {
            "conversation_id": "conv-123",
            "status": "SUCCESS",
            "response": '{"ok": true}',
            "duration_seconds": 1.25,
            "usage": {"total_tokens": 42},
        }
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

    rc = agy_cli.run_text_cli(
        [str(prompt_file), str(out_file), "--model", "gemini-4-neon", "--effort", "high",
         "--max-tokens", "32768", "--journal-dir", str(journal_dir), "--logical-id", logical_id],
        runner=fake_runner,
    )
    assert rc == 0 and len(calls) == 1
    doc = json.loads(out_file.read_text(encoding="utf-8"))
    assert doc["complete"] is True and doc["text"] == '{"ok": true}'
    assert doc["transport"] == "agy_cli" and doc["agy_model"] == "gemini-4-neon-high"
    assert (journal_dir / f"{logical_id}.terminal.json").is_file()

    # Reuse from terminal.json without spawning agy again
    out_file.unlink()
    rc_reuse = agy_cli.run_text_cli(
        [str(prompt_file), str(out_file), "--model", "gemini-4-neon", "--effort", "high",
         "--max-tokens", "32768", "--journal-dir", str(journal_dir), "--logical-id", logical_id],
        runner=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should reuse")),
    )
    assert rc_reuse == 0 and json.loads(out_file.read_text())["text"] == '{"ok": true}'

    # Oversize prompt (>96 KiB) uses staged prompt.txt in --add-dir
    big_prompt = tmp_path / "big.txt"
    big_out = tmp_path / "big_out.json"
    big_prompt.write_text("字" * 50000, encoding="utf-8")
    seen_p = []

    def oversize_runner(cmd, **kwargs):
        p_idx = cmd.index("-p") + 1
        seen_p.append(cmd[p_idx])
        assert "read_file" in cmd[p_idx] and "prompt.txt" in cmd[p_idx]
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"status": "SUCCESS", "response": '{"big": 1}', "usage": {}}), ""
        )

    assert agy_cli.run_text_cli([str(big_prompt), str(big_out), "--model", "gemini-4-hydrogen"], runner=oversize_runner) == 0
    assert len(seen_p) == 1

    # Quota refusal leaves out_file untouched and records cooldown skipping next call
    q_prompt = tmp_path / "q.txt"
    q_out = tmp_path / "q_out.json"
    q_journal = tmp_path / "q_journal"
    q_prompt.write_text("触发限额\n", encoding="utf-8")
    q_calls = []

    def quota_runner(cmd, **kwargs):
        q_calls.append(1)
        return subprocess.CompletedProcess(cmd, 1, "", "429 quota exhausted")

    rc_fail1 = agy_cli.run_text_cli(
        [str(q_prompt), str(q_out), "--model", "gemini-4-neon", "--journal-dir", str(q_journal), "--logical-id", "b" * 64],
        runner=quota_runner,
    )
    assert rc_fail1 == 1 and not q_out.exists() and len(q_calls) == 1
    assert (state_dir / agy_cli.COOLDOWN_FILENAME).is_file()

    # Second call during cooldown skips runner immediately
    rc_fail2 = agy_cli.run_text_cli(
        [str(q_prompt), str(q_out), "--model", "gemini-4-neon", "--journal-dir", str(q_journal), "--logical-id", "b" * 64],
        runner=quota_runner,
    )
    assert rc_fail2 == 1 and len(q_calls) == 1


def test_ssh_cpa_judge_wraps_gemini_with_agy_first_and_keeps_gpt_untouched(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")   # the conftest guard turns the route off by default
    monkeypatch.setattr(adapters, "_ssh", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no real ssh")))

    class Remote:
        def __init__(self, payload_text: str, model: str, effort: str, prompt: str):
            self.puts: list[str] = []
            self.body = ""
            self.payload_text = payload_text
            self.model = model
            self.effort = effort
            self.prompt = prompt

        def put(self, local, remote_path):
            self.puts.append(remote_path)

        def run_script(self, *, name, body, timeout):
            if name.startswith("cpa-read-"):
                payload = {
                    "text": self.payload_text,
                    "complete": True,
                    "model": self.model,
                    "effort": self.effort,
                    "stream": True,
                    "prompt_sha256": hashlib.sha256((self.prompt + "\n").encode()).hexdigest(),
                }
                return RemoteResult(0, json.dumps(payload, ensure_ascii=False), "")
            self.body = body
            return RemoteResult(0, "", "")

    r_gpt = Remote("ok", "gpt-6.2-sol", "medium", "问题")
    SshCpaJudge(r_gpt).ask(call_id="c1", prompt_text="问题", model="gpt-6.2-sol", effort="medium", remote_dir="/r/clip")
    assert not any(p.endswith("/agy_cli.py") for p in r_gpt.puts)
    assert "agy_cli.py" not in r_gpt.body

    r_gem = Remote("ok", "gemini-4-neon", "high", "问题")
    SshCpaJudge(r_gem).ask(call_id="c2", prompt_text="问题", model="gemini-4-neon", effort="high", remote_dir="/r/clip")
    assert "/r/clip/cpa/c2/agy_cli.py" in r_gem.puts
    assert "if ! MANUAL_LANE_AGY_FIRST=1" in r_gem.body and "agy_cli.py text" in r_gem.body
    assert "cpa_text.py" in r_gem.body


def test_listen_windows_uses_agy_first_then_falls_back_to_cpa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    listen_windows = _load("listen_windows")
    agy_cli = _load("agy_cli")

    audio_dir = tmp_path / "out" / "audio"
    audio_dir.mkdir(parents=True)
    mp3 = audio_dir / "w001.mp3"
    mp3.write_bytes(b"fake-mp3-bytes")

    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setattr(agy_cli, "resolve_agy_bin", lambda env=None: "/home/user/.local/bin/agy")

    # Replace _load_agy_cli so both branches drive our loaded agy_cli instance
    monkeypatch.setattr(listen_windows, "_load_agy_cli", lambda: agy_cli)

    # 1) AGY succeeds -> skips CPA completely and writes receipt
    monkeypatch.setattr(
        agy_cli,
        "listen_audio",
        lambda prompt, model_name, mp3_path, **_kw: ('{"lines":[{"text":"你好"}]}', {"transport": "agy_cli", "usage": {"total_tokens": 9}}),
    )
    monkeypatch.setitem(sys.modules, "src.autoslice.cpa_gemini_client", None)
    text = listen_windows._cpa_generate("dictate", "Gemini 4 Hydrogen (Low)", str(mp3))
    assert '"lines"' in text
    suffix = hashlib.sha256("Gemini 4 Hydrogen (Low)".encode()).hexdigest()[:12]
    receipt = json.loads((audio_dir / f"w001.{suffix}.receipt.json").read_text(encoding="utf-8"))
    assert receipt["transport"] == "agy_cli"

    # 2) AGY raises fallback -> calls CPA generate_files cleanly
    monkeypatch.setattr(
        agy_cli,
        "listen_audio",
        lambda *_a, **_kw: (_ for _ in ()).throw(agy_cli.AgyFallbackError("quota", "429")),
    )
    fake_repo = tmp_path / "repo"
    (fake_repo / "src" / "autoslice").mkdir(parents=True)
    monkeypatch.setenv(listen_windows.REPO_ENV, str(fake_repo))

    class FakeCg:
        @staticmethod
        def files_body(**kw):
            return {"files": len(kw["files"])}

        @staticmethod
        def generate_files(**kw):
            return type("R", (), {"text": '{"lines":[{"text":"CPA回退"}]}', "receipt": {"transport": "cpa_gemini_native"}})()

    import types
    src_pkg = types.ModuleType("src")
    auto_pkg = types.ModuleType("src.autoslice")
    auto_pkg.cpa_gemini_client = FakeCg
    src_pkg.autoslice = auto_pkg
    monkeypatch.setitem(sys.modules, "src", src_pkg)
    monkeypatch.setitem(sys.modules, "src.autoslice", auto_pkg)
    monkeypatch.setitem(sys.modules, "src.autoslice.cpa_gemini_client", FakeCg)

    text_fb = listen_windows._cpa_generate("dictate", "Gemini 4 Hydrogen (Low)", str(mp3))
    assert "CPA回退" in text_fb
    receipt_fb = json.loads((audio_dir / f"w001.{suffix}.receipt.json").read_text(encoding="utf-8"))
    assert receipt_fb["transport"] == "cpa_gemini_native"


def test_cover_vision_uses_agy_first_then_falls_back_to_cpa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sys.path.insert(0, str(REMOTE_DIR))
    cover_vision = _load("cover_vision")
    agy_cli = _load("agy_cli")

    img = tmp_path / "cand.png"
    from PIL import Image
    Image.new("RGB", (64, 64), (10, 20, 30)).save(img)

    out_dir = tmp_path / "vision_out"
    out_dir.mkdir()
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setattr(cover_vision, "_load_agy_cli", lambda: agy_cli)

    # 1) AGY succeeds
    monkeypatch.setattr(
        agy_cli,
        "ask_vision",
        lambda *_a, **_kw: ("LOOKS_GOOD", {"agy_model": "gemini-4-neon-low", "usage": {"total_tokens": 11}}),
    )
    calls: list[dict] = []
    txt, reused = cover_vision.vision({"judge_model": "gemini-4-neon"}, "c01", "inspect?", [(str(img), 1280)], str(out_dir), calls=calls)
    assert txt == "LOOKS_GOOD" and reused is False
    assert calls[0]["transport"] == "agy_cli" and calls[0]["rc"] == 0

    # Cache hit skips both agy and CPA
    txt2, reused2 = cover_vision.vision({"judge_model": "gemini-4-neon"}, "c01", "inspect?", [(str(img), 1280)], str(out_dir), calls=calls)
    assert txt2 == "LOOKS_GOOD" and reused2 is True and len(calls) == 1

    # 2) AGY raises fallback -> calls CPA _send_vision_payload cleanly
    out_dir2 = tmp_path / "vision_fb"
    out_dir2.mkdir()
    monkeypatch.setattr(
        agy_cli,
        "ask_vision",
        lambda *_a, **_kw: (_ for _ in ()).throw(agy_cli.AgyFallbackError("quota", "429")),
    )
    monkeypatch.setattr(
        cover_vision,
        "_send_vision_payload",
        lambda *_a, **_kw: {"status": "completed", "output_text": "CPA_VISION_OK", "output": [], "usage": {"total_tokens": 5}},
    )
    calls2: list[dict] = []
    txt_fb, reused_fb = cover_vision.vision({"judge_model": "gemini-4-neon"}, "c02", "inspect?", [(str(img), 1280)], str(out_dir2), calls=calls2)
    assert txt_fb == "CPA_VISION_OK" and reused_fb is False and calls2[0]["rc"] == 0


# agy's own refusal once the account's quota is spent (OCI3, T04:2xZ, exit code 3, 1.8 s).
REAL_QUOTA_STDOUT = json.dumps({
    "conversation_id": "e5daef11", "status": "ERROR", "response": "",
    "error": "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 3h2m53s.",
    "duration_seconds": 0, "num_turns": 0, "usage": {}, "finished_reason": "error"})


def _fake_agy(tmp_path: Path, *, stdout: str, rc: int, sleep_s: float = 0) -> tuple[Path, Path]:
    """An agy binary that answers like the real one and counts its runs."""
    count = tmp_path / "agy-runs.txt"
    out = tmp_path / "agy-stdout.json"
    out.write_text(stdout, encoding="utf-8")
    fake = tmp_path / "agy"
    fake.write_text(f"#!/bin/sh\necho run >> '{count}'\nsleep {sleep_s}\ncat '{out}'\nexit {rc}\n", encoding="utf-8")
    fake.chmod(0o755)
    return fake, count


def _runs(count: Path) -> int:
    return len(count.read_text().splitlines()) if count.exists() else 0


def test_quota_reset_seconds_and_cooldown_length(tmp_path: Path):
    agy_cli = _load("agy_cli")
    assert agy_cli.quota_reset_seconds("... Resets in 3h2m53s.") == 3 * 3600 + 2 * 60 + 53
    assert agy_cli.quota_reset_seconds("Resets in 2d4h") == 2 * 86400 + 4 * 3600
    assert agy_cli.quota_reset_seconds("quota reached") is None
    agy_cli.record_cooldown(tmp_path, "neon", agy_cli.quota_reset_seconds("Resets in 3h2m53s") or 0, now=1000.0)
    assert agy_cli.check_cooldown(tmp_path, "neon", now=1000.0) == 1000.0 + 10973
    assert agy_cli.check_cooldown(tmp_path, "hydrogen", now=1000.0) == 0.0


def test_default_state_dir_is_one_table_per_agy_login(monkeypatch: pytest.MonkeyPatch):
    agy_cli = _load("agy_cli")
    monkeypatch.delenv(agy_cli.STATE_DIR_ENV, raising=False)
    assert agy_cli.default_state_dir("/home/user/.local/bin/agy", {}) == Path("/home/user/.local/state/manual-lane-agy")
    assert agy_cli.default_state_dir("/x/agy", {agy_cli.STATE_DIR_ENV: "/s"}) == Path("/s")


def test_text_judge_agy_quota_falls_back_to_cpa_answer_then_skips_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The whole remote body SshCpaJudge sends: agy refuses with a spent quota -> the CPA client answers and that answer
    is the judge's result; the next call does not start agy again while the quota is spent."""
    import time
    import types

    fake, count = _fake_agy(tmp_path, stdout=REAL_QUOTA_STDOUT, rc=3)
    state_dir = tmp_path / "agy-state"
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(fake))
    monkeypatch.setenv("MANUAL_LANE_AGY_STATE_DIR", str(state_dir))
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "layout", lambda: types.SimpleNamespace(cpa_journal_dir=str(tmp_path / "work" / ".cpa-text-journal")))
    # The root wrapper needs sudo and the host's cpa.env; here the CPA step runs as a plain shell command.
    monkeypatch.setattr(adapters, "root_script", lambda cmd, *, env, owned=None, **_kw: f"bash -c '{cmd}'\n")
    fake_cpa = tmp_path / "fake_cpa_text.py"
    fake_cpa.write_text(
        "import hashlib,json,sys\n"
        "a=sys.argv[1:]\nprompt=open(a[0],encoding='utf-8').read()\n"
        "opt=lambda k,d=None:(a[a.index(k)+1] if k in a else d)\n"
        "json.dump({'model':opt('--model'),'effort':opt('--effort'),'max_output_tokens':int(opt('--max-tokens',16000)),"
        "'stream':True,'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'complete':True,"
        "'text':'CPA回退答案','http_log':[{'attempt':1,'status':'FINISHED','complete':True}],'attempts':1},"
        "open(a[1],'w',encoding='utf-8'),ensure_ascii=False)\n", encoding="utf-8")

    class LocalRemote:
        def put(self, local, remote_path):
            dest = Path(remote_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = fake_cpa if Path(local).name == "cpa_text.py" else Path(local)
            dest.write_bytes(src.read_bytes())

        def run_script(self, *, name, body, timeout):
            proc = subprocess.run(["bash", "-c", body], capture_output=True, text=True, timeout=120, check=False)
            return RemoteResult(proc.returncode, proc.stdout, proc.stderr)

    remote_dir = tmp_path / "clip"
    t0 = time.monotonic()
    res = SshCpaJudge(LocalRemote()).ask(call_id="t1", prompt_text="写个标题", model="gemini-4-neon",
                                         effort="high", remote_dir=str(remote_dir))
    assert res["complete"] is True and res["response_text"] == "CPA回退答案"
    assert all(row.get("transport") != "agy_cli" for row in res["http_log"])
    assert _runs(count) == 1 and time.monotonic() - t0 < 30
    table = json.loads((state_dir / "agy-cooldown.json").read_text())
    assert table["neon"] > time.time() + 3 * 3600   # agy's own reset time, not a fixed guess

    res2 = SshCpaJudge(LocalRemote()).ask(call_id="t2", prompt_text="再写一个", model="gemini-4-neon",
                                          effort="high", remote_dir=str(remote_dir))
    assert res2["complete"] is True and res2["response_text"] == "CPA回退答案"
    assert _runs(count) == 1                         # cooling: agy not started again


def test_agy_timeout_cools_the_family(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    agy_cli = _load("agy_cli")
    fake, count = _fake_agy(tmp_path, stdout="", rc=0)
    env = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(tmp_path / "st")}

    def hanging(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    with pytest.raises(agy_cli.AgyFallbackError) as e1:
        agy_cli.invoke_agy("hi", model="gemini-4-hydrogen", env=env, runner=hanging)
    assert e1.value.category == "timeout"
    with pytest.raises(agy_cli.AgyFallbackError) as e2:
        agy_cli.invoke_agy("hi", model="gemini-4-hydrogen", env=env, runner=hanging)
    assert e2.value.category == "cooldown"
    with pytest.raises(agy_cli.AgyFallbackError) as e3:   # another family is not cooled by it
        agy_cli.invoke_agy("hi", model="gemini-4-neon", env=env, runner=hanging)
    assert e3.value.category == "timeout"


def test_listen_and_cover_real_agy_quota_fall_back_to_cpa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """listen_windows and cover_vision with the real agy_cli and an agy binary that refuses on quota: CPA's answer is
    what they return, and the cooldown is shared (the second tool does not start agy again)."""
    import types

    listen_windows = _load("listen_windows")
    sys.path.insert(0, str(REMOTE_DIR))
    cover_vision = _load("cover_vision")
    agy_cli = _load("agy_cli")
    fake, count = _fake_agy(tmp_path, stdout=REAL_QUOTA_STDOUT, rc=3)
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(fake))
    monkeypatch.setenv(agy_cli.STATE_DIR_ENV, str(tmp_path / "agy-state"))
    monkeypatch.setattr(listen_windows, "_load_agy_cli", lambda: agy_cli)
    monkeypatch.setattr(cover_vision, "_load_agy_cli", lambda: agy_cli)

    mp3 = tmp_path / "out" / "audio" / "w1.mp3"
    mp3.parent.mkdir(parents=True)
    mp3.write_bytes(b"fake-mp3")
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    monkeypatch.setenv(listen_windows.REPO_ENV, str(fake_repo))

    class FakeCg:
        @staticmethod
        def files_body(**kw):
            return {}

        @staticmethod
        def generate_files(**kw):
            return types.SimpleNamespace(text='{"lines":[{"start_s":0.0,"text":"CPA听写"}]}',
                                         receipt={"transport": "cpa_gemini_native"})

    auto_pkg = types.ModuleType("src.autoslice")
    auto_pkg.cpa_gemini_client = FakeCg
    src_pkg = types.ModuleType("src")
    src_pkg.autoslice = auto_pkg
    monkeypatch.setitem(sys.modules, "src", src_pkg)
    monkeypatch.setitem(sys.modules, "src.autoslice", auto_pkg)
    monkeypatch.setitem(sys.modules, "src.autoslice.cpa_gemini_client", FakeCg)

    text = listen_windows._cpa_generate("dictate", "Gemini 4 Hydrogen (Low)", str(mp3))
    assert "CPA听写" in text and _runs(count) == 1
    suffix = hashlib.sha256("Gemini 4 Hydrogen (Low)".encode()).hexdigest()[:12]
    assert json.loads((mp3.parent / f"w1.{suffix}.receipt.json").read_text())["transport"] == "cpa_gemini_native"

    # Neon is cooled separately from Hydrogen, so cover vision (Neon) asks agy once, then CPA answers.
    from PIL import Image
    img = tmp_path / "c.png"
    Image.new("RGB", (32, 32)).save(img)
    monkeypatch.setattr(cover_vision, "_send_vision_payload",
                        lambda *_a, **_kw: {"status": "completed", "output_text": "CPA_VISION", "output": [], "usage": {}})
    out_dir = tmp_path / "vis"
    out_dir.mkdir()
    calls: list[dict] = []
    txt, _ = cover_vision.vision({"judge_model": "gemini-4-neon"}, "c1", "q?", [(str(img), 640)], str(out_dir), calls=calls)
    assert txt == "CPA_VISION" and calls[-1].get("transport") != "agy_cli" and _runs(count) == 2
    out_dir2 = tmp_path / "vis2"
    out_dir2.mkdir()
    txt2, _ = cover_vision.vision({"judge_model": "gemini-4-neon"}, "c2", "q2?", [(str(img), 640)], str(out_dir2), calls=calls)
    assert txt2 == "CPA_VISION" and _runs(count) == 2   # Neon cooling now: agy not started


def _logging_agy(tmp_path: Path, log: Path) -> Path:
    """An agy binary that writes `agy <--model value>` to `log` and refuses on a spent quota like the real one."""
    out = tmp_path / "agy-quota.json"
    out.write_text(REAL_QUOTA_STDOUT, encoding="utf-8")
    fake = tmp_path / "agy-logging"
    fake.write_text("#!/bin/sh\nm=\nwhile [ $# -gt 0 ]; do [ \"$1\" = --model ] && m=$2; shift; done\n"
                    f"echo \"agy $m\" >> '{log}'\ncat '{out}'\nexit 3\n", encoding="utf-8")
    fake.chmod(0o755)
    return fake


def test_text_model_fallback_comes_only_after_every_channel_of_the_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """U600 + REQUIREMENTS §8: a text purpose on Hydrogen asks Antigravity's Hydrogen, then CPA's Hydrogen.  Its
    non-listening fallback is Sol (维护者, lane_rules `cpa.fallback_models`), so when CPA refuses Hydrogen too
    the call moves to Sol and Neon is never asked.  Runs step_io._ask_cpa over the real SshCpaJudge body in local bash."""
    import types

    from src.autoslice.manual_lane.step_io import _ask_cpa, _cpa_settings_of
    from tests.manual_lane.fakes import FakeRemote, make_ctx

    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")      # Hydrogen is the blind read's model only under pure_gemini (U764)
    model, effort, _tok, _note = _cpa_settings_of("title-blind-read")
    assert model == "gemini-4-hydrogen"
    log = tmp_path / "order.log"
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(_logging_agy(tmp_path, log)))
    monkeypatch.setenv("MANUAL_LANE_AGY_STATE_DIR", str(tmp_path / "agy-state"))
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "layout", lambda: types.SimpleNamespace(cpa_journal_dir=str(tmp_path / "work" / ".cpa-text-journal")))
    monkeypatch.setattr(adapters, "root_script", lambda cmd, *, env, owned=None, **_kw: f"bash -c '{cmd}'\n")
    fake_cpa = tmp_path / "fake_cpa_text.py"
    fake_cpa.write_text(
        "import hashlib,json,sys\n"
        "a=sys.argv[1:]\nprompt=open(a[0],encoding='utf-8').read()\n"
        "opt=lambda k,d=None:(a[a.index(k)+1] if k in a else d)\n"
        f"open({str(log)!r},'a').write('cpa '+opt('--model')+'\\n')\n"
        "refused=opt('--model')=='gemini-4-hydrogen'\n"
        "json.dump({'model':opt('--model'),'effort':opt('--effort'),'max_output_tokens':int(opt('--max-tokens',16000)),"
        "'stream':True,'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'complete':not refused,"
        "'reason':'CPA_QUOTA_REFUSED: HTTP 429' if refused else None,'text':'' if refused else '{\"t\": 1}',"
        "'http_log':[{'attempt':1,'status':'HTTP 429' if refused else 'FINISHED','complete':not refused}],'attempts':1},"
        "open(a[1],'w',encoding='utf-8'),ensure_ascii=False)\n"
        "sys.exit(1 if refused else 0)\n", encoding="utf-8")

    class LocalRemote:
        def put(self, local, remote_path):
            dest = Path(remote_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((fake_cpa if Path(local).name == "cpa_text.py" else Path(local)).read_bytes())

        def run_script(self, *, name, body, timeout):
            proc = subprocess.run(["bash", "-c", body], capture_output=True, text=True, timeout=120, check=False)
            return RemoteResult(proc.returncode, proc.stdout, proc.stderr)

    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=SshCpaJudge(LocalRemote()),
                   remote_dir=str(tmp_path / "remote-clip"))
    rec = _ask_cpa(ctx, "blind", "盲读这个标题", purpose="title-blind-read")
    assert rec["model"] == "gpt-6.2-sol" and rec["fallback_from"] == "gemini-4-hydrogen" and rec.get("complete")
    assert log.read_text().splitlines() == [f"agy gemini-4-hydrogen-{effort}", "cpa gemini-4-hydrogen", "cpa gpt-6.2-sol"]


def test_cover_model_fallback_comes_only_after_every_channel_of_the_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Cover vision: Antigravity Neon -> CPA Neon; a definite CPA quota refusal moves to the fallback model, which asks
    Antigravity's Hydrogen before CPA's Hydrogen; an Antigravity answer for the fallback model leaves no failed record."""
    import io
    import urllib.error

    sys.path.insert(0, str(REMOTE_DIR))
    cover_vision = _load("cover_vision")
    agy_cli = _load("agy_cli")
    order: list[str] = []
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setattr(cover_vision, "_load_agy_cli", lambda: agy_cli)
    agy_answers: dict[str, str] = {}

    def ask_vision(_q, _imgs, model, *, effort, timeout=None):
        order.append(f"agy {model}")
        if model in agy_answers:
            return agy_answers[model], {"agy_model": f"{model}-{effort}", "usage": {}}
        raise agy_cli.AgyFallbackError("quota", "Individual quota reached")

    def send(_base, _key, model, _effort, _content, _max):
        order.append(f"cpa {model}")
        if model == "gemini-4-neon":
            raise urllib.error.HTTPError("https://cpa.invalid", 403, "quota", {}, io.BytesIO(json.dumps(
                {"error": {"code": "insufficient_user_quota", "type": "permission_error"}}).encode()))
        return {"status": "completed", "output_text": "CPA_HYDROGEN", "output": [], "usage": {}}

    monkeypatch.setattr(agy_cli, "ask_vision", ask_vision)
    monkeypatch.setattr(cover_vision, "_send_vision_payload", send)
    from PIL import Image
    img = tmp_path / "c.png"
    Image.new("RGB", (32, 32)).save(img)
    job = {"judge_model": "gemini-4-neon", "fallback_model": "gemini-4-hydrogen", "fallback_effort": "low"}

    out1 = tmp_path / "v1"
    out1.mkdir()
    calls: list[dict] = []
    assert cover_vision.vision(job, "c1", "q?", [(str(img), 640)], str(out1), calls=calls) == ("CPA_HYDROGEN", False)
    assert order == ["agy gemini-4-neon", "cpa gemini-4-neon", "agy gemini-4-hydrogen", "cpa gemini-4-hydrogen"]
    assert [(c["model"], c["rc"], c.get("fallback_from")) for c in calls] == [("gemini-4-hydrogen", 0, "gemini-4-neon")]

    order.clear()
    agy_answers["gemini-4-hydrogen"] = "AGY_HYDROGEN"
    out2 = tmp_path / "v2"
    out2.mkdir()
    calls2: list[dict] = []
    assert cover_vision.vision(job, "c2", "q?", [(str(img), 640)], str(out2), calls=calls2) == ("AGY_HYDROGEN", False)
    assert order == ["agy gemini-4-neon", "cpa gemini-4-neon", "agy gemini-4-hydrogen"]
    assert [(c["model"], c["transport"], c["rc"], c["fallback_from"]) for c in calls2] == [
        ("gemini-4-hydrogen", "agy_cli", 0, "gemini-4-neon")]


def test_pick_frame_asks_each_model_on_antigravity_before_cpa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """pick_frame.ask (cover frames, speaker frames, banner): Antigravity Neon -> CPA Neon; only a definite CPA quota
    refusal moves to the fallback model, which again asks Antigravity before CPA.  An Antigravity answer is recorded
    with transport agy_cli and carried into the step's cpa records."""
    import base64
    import io
    import urllib.error

    from PIL import Image

    from src.autoslice.manual_lane.step_io import vision_cpa_event

    sys.path.insert(0, str(REMOTE_DIR))
    pf = _load("pick_frame")
    agy_cli = _load("agy_cli")
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setattr(pf, "_load_agy_cli", lambda: agy_cli)
    monkeypatch.setattr(pf, "MODEL", "gemini-4-neon")
    monkeypatch.setattr(pf, "FALLBACK_MODEL", "gemini-4-hydrogen")
    monkeypatch.setattr(pf, "FALLBACK_EFFORT", "low")
    order: list[str] = []
    agy_answers: dict[str, str] = {}
    seen_images: list[tuple[int, int]] = []

    def ask_vision(_q, images, model, *, effort, timeout=None):
        order.append(f"agy {model}")
        (path, width), = images
        with Image.open(path) as im:
            seen_images.append(im.size)
        assert width == 0                       # the frame as pick_frame sized it, not resized again
        if model in agy_answers:
            return agy_answers[model], {"agy_model": f"{model}-{effort}", "usage": {}}
        raise agy_cli.AgyFallbackError("quota", "Individual quota reached")

    def send(_base, _key, model, _effort, _image, _question, _max):
        order.append(f"cpa {model}")
        if model == "gemini-4-neon":
            raise urllib.error.HTTPError("https://cpa.invalid", 403, "quota", {}, io.BytesIO(json.dumps(
                {"error": {"code": "insufficient_user_quota", "type": "permission_error"}}).encode()))
        return {"status": "completed", "output_text": "CPA_HYDROGEN",
                "output": [{"type": "message", "status": "completed", "content": [{"text": "CPA_HYDROGEN"}]}]}

    monkeypatch.setattr(agy_cli, "ask_vision", ask_vision)
    monkeypatch.setattr(pf, "_send_vision", send)
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), (9, 9, 9)).save(buf, format="JPEG")
    image_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    pf.CALLS.clear()
    assert pf.ask("https://cpa.invalid/v1", "k", image_b64, "干净吗？") == "CPA_HYDROGEN"
    assert order == ["agy gemini-4-neon", "cpa gemini-4-neon", "agy gemini-4-hydrogen", "cpa gemini-4-hydrogen"]
    assert seen_images == [(320, 180), (320, 180)]
    assert pf.CALLS[-1]["model"] == "gemini-4-hydrogen" and pf.CALLS[-1]["fallback_from"] == "gemini-4-neon"
    assert "transport" not in pf.CALLS[-1]

    order.clear()
    agy_answers["gemini-4-hydrogen"] = "AGY_HYDROGEN"
    assert pf.ask("https://cpa.invalid/v1", "k", image_b64, "干净吗？") == "AGY_HYDROGEN"
    assert order == ["agy gemini-4-neon", "cpa gemini-4-neon", "agy gemini-4-hydrogen"]
    call = pf.CALLS[-1]
    assert (call["model"], call["transport"], call["rc"], call["fallback_from"]) == (
        "gemini-4-hydrogen", "agy_cli", 0, "gemini-4-neon")

    order.clear()
    agy_answers["gemini-4-neon"] = "AGY_NEON"
    assert pf.ask("https://cpa.invalid/v1", "k", image_b64, "干净吗？") == "AGY_NEON"
    assert order == ["agy gemini-4-neon"]                   # Antigravity answered: no CPA request
    event = vision_cpa_event("cover-vision-r1-1-clean", pf.CALLS[-1])
    assert event["transport"] == "agy_cli" and event["agy_model"] == "gemini-4-neon-low"
    assert event["model"] == "gemini-4-neon" and "fallback_from" not in event


def test_cover_frame_line_says_how_many_calls_antigravity_answered(tmp_path: Path):
    from src.autoslice.manual_lane import step6_cover
    from tests.manual_lane.fakes import FakeRemote, make_ctx

    ctx = make_ctx(tmp_path / "c", remote=FakeRemote(), cpa=None)
    (ctx.clip_dir / "cover").mkdir(parents=True)
    (ctx.clip_dir / "cover/frames.json").write_text(json.dumps({"calls": [
        {"kind": "clean", "t": 1.0, "model": "gemini-4-neon", "rc": 0, "transport": "agy_cli"},
        {"kind": "clean", "t": 2.0, "model": "gemini-4-neon", "rc": 0},
        {"kind": "boxes", "t": 1.0, "model": "gemini-4-neon", "rc": 0, "transport": "agy_cli"}]}), encoding="utf-8")
    records, line = step6_cover.cover_vision_calls(ctx, 1)
    assert [r.get("transport") for r in records] == ["agy_cli", None, "agy_cli"]
    assert "Antigravity 2 次（不付费），CPA 视觉 1 次（付费）" in line


def test_invoke_agy_cleans_completed_uuid_session_but_keeps_failed_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    agy_cli = _load("agy_cli")
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(fake_bin))
    root = tmp_path / ".gemini" / "antigravity-cli"
    brain = root / "brain"
    convs = root / "conversations"
    brain.mkdir(parents=True)
    convs.mkdir(parents=True)
    monkeypatch.setenv(agy_cli.BRAIN_DIR_ENV, str(brain))
    state_dir = tmp_path / "agy-state"
    monkeypatch.setenv(agy_cli.STATE_DIR_ENV, str(state_dir))

    (root / "settings.json").write_text("{}\n", encoding="utf-8")
    (convs / "conversation_summaries.db").write_text("keep", encoding="utf-8")
    ok_id = "11111111-2222-3333-4444-555555555555"
    timeout_ok_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    fail_id = "99999999-8888-7777-6666-555555555555"

    def seed(uid: str, *, transcript: str | None = None) -> None:
        (brain / uid).mkdir(parents=True, exist_ok=True)
        (brain / uid / "note.txt").write_text("artifact", encoding="utf-8")
        if transcript is not None:
            logs = brain / uid / ".system_generated" / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            (logs / "transcript.jsonl").write_text(transcript, encoding="utf-8")
        for suffix in (".db", ".db-wal", ".db-shm"):
            (convs / f"{uid}{suffix}").write_bytes(b"sqlite")

    seed(ok_id)
    ans1, _ = agy_cli.invoke_agy(
        "hello",
        model="gemini-4-hydrogen",
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, json.dumps({"conversation_id": ok_id, "status": "SUCCESS", "response": "DONE_1"}), ""
        ),
    )
    assert ans1 == "DONE_1"
    assert not (brain / ok_id).exists()
    assert not (convs / f"{ok_id}.db").exists()
    assert not (convs / f"{ok_id}.db-wal").exists()
    assert not (convs / f"{ok_id}.db-shm").exists()

    # Print-timeout whole-transcript recovery: read transcript FIRST, then clean up.
    seed(timeout_ok_id, transcript=json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "content": "WHOLE_OK"}) + "\n")
    ans2, rec2 = agy_cli.invoke_agy(
        "hello",
        model="gemini-4-hydrogen",
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd,
            1,
            json.dumps({
                "conversation_id": timeout_ok_id,
                "status": "ERROR",
                "error": "print timeout after 60s",
                "response": "WHOLE_OK",
            }),
            "",
        ),
    )
    assert ans2 == "WHOLE_OK" and rec2["turn_ended"] is False
    assert not (brain / timeout_ok_id).exists()
    assert not (convs / f"{timeout_ok_id}.db").exists()

    # Failed call leaves artifacts intact for debugging; non-UUID never deletes parent/settings.
    seed(fail_id)
    with pytest.raises(agy_cli.AgyFallbackError):
        agy_cli.invoke_agy(
            "hello",
            model="gemini-4-hydrogen",
            runner=lambda cmd, **_kw: subprocess.CompletedProcess(
                cmd, 1, json.dumps({"conversation_id": fail_id, "status": "ERROR", "error": "boom"}), ""
            ),
        )
    assert (brain / fail_id).is_dir() and (convs / f"{fail_id}.db").is_file()
    agy_cli._cleanup_ephemeral_session(str(fake_bin), {agy_cli.BRAIN_DIR_ENV: str(brain)}, "../evil")
    assert (root / "settings.json").is_file() and (convs / "conversation_summaries.db").is_file()
