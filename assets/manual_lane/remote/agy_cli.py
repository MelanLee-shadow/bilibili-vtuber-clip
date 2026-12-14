#!/usr/bin/env python3
"""agy_cli.py — Direct official `agy` CLI first -> CPA fallback helper for manual_lane on OCI3.

Never puts Antigravity OAuth into CPA; runs the local `agy` binary directly (under the owning non-root user
such as `ubuntu` when invoked as `root`) with all `CPA_*` environment variables stripped. Any non-supported
model, missing binary, cooldown, quota exhaustion, auth failure, timeout, or invalid response raises
`AgyFallbackError` (or exits non-zero in `text` CLI mode without touching `OUT_JSON`) so the caller falls
straight through to CPA.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterable, Mapping

MAX_INLINE_PROMPT_BYTES = 96_000
DEFAULT_COOLDOWN_S = 1800.0
MAX_COOLDOWN_S = 8 * 86400.0
STATE_DIR_ENV = "MANUAL_LANE_AGY_STATE_DIR"
COOLDOWN_FILENAME = "agy-cooldown.json"
BRAIN_DIR_ENV = "MANUAL_LANE_AGY_BRAIN_DIR"      # where agy keeps each conversation's transcript (default: the login's ~/.gemini/antigravity-cli/brain)

_FAMILIES = ("hydrogen", "neon", "carbon")
_CARBON_EFFORTS = frozenset({"low", "medium", "high"})
_ALL_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
_DISPLAY_RX = re.compile(
    r"^Gemini\s+4\s+(Hydrogen|Neon|Carbon)(?:\s+\((Low|Medium|High|XHigh)\))?$",
    re.IGNORECASE,
)
_SLUG_RX = re.compile(
    r"^gemini-4-(hydrogen|neon|carbon)(?:-(low|medium|high|xhigh))?$",
    re.IGNORECASE,
)
_RESETS_RX = re.compile(r"resets\s+in\s+((?:\d+\s*[dhms]\s*)+)", re.IGNORECASE)
_EPHEMERAL_UUID_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")



def _failure_class():
    """provider_failure_class, the one definition of a call outcome: the copy uploaded next to the tool, else the deployed
    repo's (the lane sets MANUAL_LANE_REMOTE_REPO; a checkout runs it in place)."""
    try:
        import provider_failure_class      # uploaded next to the tool (adapters.SshCpaJudge.ask): the same version as this file
        return provider_failure_class
    except ImportError:
        pass
    repo = os.environ.get("MANUAL_LANE_REMOTE_REPO") or str(Path(__file__).resolve().parents[3])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from src.autoslice import provider_failure_class
    return provider_failure_class


pfc = _failure_class()

_STATE_LOCK = threading.Lock()
_SEMAPHORE_LOCK = threading.Lock()
_SEMAPHORE_LIMIT: int | None = None
_SEMAPHORE: threading.Semaphore | None = None


class AgyFallbackError(RuntimeError):
    """Any clean reason to immediately fall back to CPA without damaging cached state."""

    def __init__(self, category: str, detail: str = "", rc: int | None = None, kind: str = "") -> None:
        self.category = category
        self.rc = rc
        self.detail = detail[:300]
        self.kind = kind     # the kind (provider_failure_class) of the whole diagnostic, which `detail` cuts short
        msg = f"{category}: {self.detail}" if self.detail else category
        super().__init__(msg)


def _concurrency_semaphore() -> threading.Semaphore:
    global _SEMAPHORE_LIMIT, _SEMAPHORE
    try:
        limit = max(1, int(os.environ.get("MANUAL_LANE_AGY_CONCURRENCY", "2")))
    except ValueError:
        limit = 2
    with _SEMAPHORE_LOCK:
        if _SEMAPHORE is None or limit != _SEMAPHORE_LIMIT:
            _SEMAPHORE_LIMIT = limit
            _SEMAPHORE = threading.Semaphore(limit)
        return _SEMAPHORE


def is_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Default ON in OCI3 remote execution (MANUAL_LANE_REMOTE_REPO set); OFF in local unit tests unless opted in."""
    e = os.environ if env is None else env
    raw = str(e.get("MANUAL_LANE_AGY_FIRST", "") or "").strip()
    if raw == "0":
        return False
    if raw == "1":
        return True
    return bool(str(e.get("MANUAL_LANE_REMOTE_REPO", "") or "").strip())


def _normalize_effort(family: str, explicit_effort: str | None) -> str:
    raw = (explicit_effort or "medium").strip().lower()
    if raw == "max":
        raw = "xhigh"
    if raw not in _ALL_EFFORTS:
        raw = "medium"
    if family == "carbon" and raw == "xhigh":
        raw = "high"
    return raw


def map_model(model: str, effort: str | None = None) -> str | None:
    """Map manual_lane Gemini 4 model + effort to an `agy` CLI model ID, or None if not supported."""
    value = str(model or "").strip()
    if not value:
        return None
    m_disp = _DISPLAY_RX.fullmatch(value)
    if m_disp:
        family = m_disp.group(1).lower()
        chosen_effort = _normalize_effort(family, m_disp.group(2) or effort)
        return f"gemini-4-{family}-{chosen_effort}"
    m_slug = _SLUG_RX.fullmatch(value)
    if m_slug:
        family = m_slug.group(1).lower()
        chosen_effort = _normalize_effort(family, m_slug.group(2) or effort)
        return f"gemini-4-{family}-{chosen_effort}"
    return None


def model_family(agy_model: str) -> str:
    m = _SLUG_RX.fullmatch(agy_model.strip())
    return m.group(1).lower() if m else "gemini"


def resolve_agy_bin(env: Mapping[str, str] | None = None) -> str | None:
    e = os.environ if env is None else env
    candidates: list[str] = []
    for key in ("MANUAL_LANE_AGY_BIN", "AGY_BIN"):
        val = str(e.get(key, "") or "").strip()
        if val:
            candidates.append(val)
    candidates.extend(["/home/user/.local/bin/agy", str(Path.home() / ".local" / "bin" / "agy")])
    which = shutil.which("agy")
    if which:
        candidates.append(which)
    for cand in candidates:
        p = Path(cand)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def _owning_home_user(binary: str) -> str | None:
    parts = Path(binary).parts
    # /home/<user>/...
    if len(parts) >= 4 and parts[0] == "/" and parts[1] == "home" and parts[2]:
        return parts[2]
    return None


def default_state_dir(binary: str, env: Mapping[str, str] | None = None) -> Path:
    """One cooldown table per agy login: the quota belongs to the account logged in under the binary's owner, so every
    caller (text as the lane user, listening and cover vision as root) reads and writes the same file."""
    e = os.environ if env is None else env
    override = str(e.get(STATE_DIR_ENV, "") or "").strip()
    if override:
        return Path(override)
    user = _owning_home_user(binary)
    home = Path("/home") / user if user else Path.home()
    return home / ".local" / "state" / "manual-lane-agy"


def _ensure_state_dir(path: Path, owner: tuple[int, int] | None) -> None:
    """Create the state directory; when root creates it, hand every new level to the agy login's user so the lane
    user can write the same table later."""
    missing: list[Path] = []
    cur = path
    while not cur.exists():
        missing.append(cur)
        cur = cur.parent
    path.mkdir(parents=True, exist_ok=True)
    if owner is not None and os.geteuid() == 0:
        for d in missing:
            os.chown(d, *owner)


def _binary_owner(binary: str) -> tuple[int, int] | None:
    try:
        st = os.stat(binary)
    except OSError:
        return None
    return st.st_uid, st.st_gid


def quota_reset_seconds(diagnostic: str) -> float | None:
    """`Resets in 3h2m53s` (agy's own quota message) -> seconds, or None when the message gives no time."""
    m = _RESETS_RX.search(diagnostic or "")
    if not m:
        return None
    unit = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    total = sum(int(n) * unit[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", m.group(1), re.IGNORECASE))
    return float(total) if total > 0 else None


def sanitized_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    return {k: v for k, v in src.items() if not k.upper().startswith("CPA_")}


def build_agy_command(binary: str, agy_args: Iterable[str], *, euid: int | None = None) -> list[str]:
    uid = os.geteuid() if euid is None else euid
    args_list = [str(a) for a in agy_args]
    if uid == 0:
        user = _owning_home_user(binary)
        if user and user != "root":
            return [
                "runuser",
                "-u",
                user,
                "--",
                "env",
                f"HOME=/home/{user}",
                f"USER={user}",
                f"LOGNAME={user}",
                binary,
                *args_list,
            ]
    return [binary, *args_list]


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _cooldown_path(cooldown_dir: str | Path | None) -> Path | None:
    if not cooldown_dir:
        return None
    return Path(cooldown_dir) / COOLDOWN_FILENAME


def _read_cooldowns(path: Path | None) -> dict[str, float]:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, float] = {}
    for k, v in data.items():
        if isinstance(k, str) and isinstance(v, (int, float)):
            out[k] = float(v)
    return out


def check_cooldown(cooldown_dir: str | Path | None, family: str, *, now: float | None = None) -> float:
    ts = time.time() if now is None else now
    path = _cooldown_path(cooldown_dir)
    with _STATE_LOCK:
        table = _read_cooldowns(path)
    until = max(table.get("*", 0.0), table.get(family, 0.0))
    return until if until > ts else 0.0


def record_cooldown(
    cooldown_dir: str | Path | None,
    key: str,
    seconds: float = DEFAULT_COOLDOWN_S,
    *,
    now: float | None = None,
    owner: tuple[int, int] | None = None,
) -> None:
    ts = time.time() if now is None else now
    path = _cooldown_path(cooldown_dir)
    if path is None:
        return
    seconds = min(max(60.0, float(seconds)), MAX_COOLDOWN_S)
    with _STATE_LOCK:
        table = _read_cooldowns(path)
        active = {k: v for k, v in table.items() if v > ts}
        active[key] = max(active.get(key, 0.0), ts + seconds)
        try:
            _ensure_state_dir(path.parent, owner)
            _write_json_atomic(path, active)
            if owner is not None and os.geteuid() == 0:
                os.chown(path, *owner)
            os.chmod(path, 0o644)
        except OSError as exc:
            # The cooldown is what keeps a spent quota from costing every later call a round trip: say so, then go on.
            print(f"AGY_COOLDOWN_NOT_RECORDED {path}: {exc}", file=sys.stderr, flush=True)


def _strip_json_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def _extract_agy_json(stdout: str, stderr: str) -> dict[str, Any]:
    raw = (stdout or "").strip()
    if not raw:
        raise AgyFallbackError("invalid_output", f"empty stdout; stderr={(stderr or '')[:160]}")
    try:
        doc = json.loads(raw)
    except ValueError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                doc = json.loads(raw[start : end + 1])
            except ValueError as exc:
                raise AgyFallbackError("invalid_output", f"unparseable agy json: {exc}") from exc
        else:
            raise AgyFallbackError("invalid_output", f"non-json agy output: {raw[:160]}") from None
    if not isinstance(doc, dict):
        raise AgyFallbackError("invalid_output", "agy output is not a JSON object")
    return doc


# agy's own names for the kinds it cools on (provider_failure_class has the one classification)
_CATEGORY = {pfc.BALANCE: "auth", pfc.QUOTA: "quota", pfc.STALL: "timeout"}


def failure_kind(diagnostic: str, seconds: float | None = None) -> str:
    """The kind (provider_failure_class) of an agy run that gave no answer, from what it said and how long it ran."""
    return pfc.classify_text(diagnostic, seconds=seconds)


def clear_cooldown(cooldown_dir: str | Path | None, family: str) -> None:
    """The family answers again: its entry leaves the table."""
    path = _cooldown_path(cooldown_dir)
    with _STATE_LOCK:
        table = _read_cooldowns(path)
        if path is not None and family in table:
            del table[family]
            _write_json_atomic(path, table)
            os.chmod(path, 0o644)


def _brain_dir(binary: str, env: Mapping[str, str]) -> Path:
    override = str(env.get(BRAIN_DIR_ENV, "") or "").strip()
    if override:
        return Path(override)
    user = _owning_home_user(binary)
    return (Path("/home") / user if user else Path.home()) / ".gemini" / "antigravity-cli" / "brain"


def _cleanup_ephemeral_session(binary: str, env: Mapping[str, str], conv_id: object) -> None:
    """Delete this one-shot headless UUID session (brain dir + conversations db) after terminal extraction."""
    if not isinstance(conv_id, str) or not _EPHEMERAL_UUID_RE.fullmatch(conv_id):
        return
    brain = _brain_dir(binary, env)
    convs = brain.parent / "conversations"
    try:
        session_dir = brain / conv_id
        if not session_dir.is_symlink() and session_dir.is_dir():
            shutil.rmtree(session_dir, ignore_errors=True)
        for suffix in (".db", ".db-wal", ".db-shm"):
            db_path = convs / f"{conv_id}{suffix}"
            if not db_path.is_symlink():
                db_path.unlink(missing_ok=True)
    except OSError:
        pass


def finished_answer(stdout: str, binary: str, env: Mapping[str, str]) -> str | None:
    """The whole answer of a run that agy ended with `print timeout after …` although the model had finished writing (12-06: 7 of
    37 timeouts, answers of 100-2600 characters complete in the transcript within seconds, then the turn hung until the time was
    out), else None.  Whether the answer is whole is agy's own record, not a guess from the text: the conversation's last planner
    step is DONE, asks for no tool, nothing follows it, and its text is the `response` the run printed.  A cut one (CANCELED, or
    a response shorter than the step's) is no answer.  The test of a whole answer is pfc.is_terminal_answer, the one definition."""
    try:
        doc = _extract_agy_json(stdout, "")
        conv = str(doc.get("conversation_id") or "")
        response = doc.get("response")
        if str(doc.get("status") or "").upper() != "ERROR" or "print timeout" not in str(doc.get("error") or "") \
                or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", conv) or not isinstance(response, str):
            return None
        path = _brain_dir(binary, env) / conv / ".system_generated" / "logs" / "transcript.jsonl"
        steps = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (AgyFallbackError, OSError, ValueError):
        return None
    planner = [(i, st) for i, st in enumerate(steps) if isinstance(st, dict) and st.get("type") == "PLANNER_RESPONSE"]
    if not planner:
        return None
    at, last = planner[-1]
    whole = (at == len(steps) - 1 and str(last.get("status") or "").upper() == "DONE" and not last.get("tool_calls")
             and isinstance(last.get("content"), str) and last["content"].strip() == response.strip())
    return response if pfc.is_terminal_answer({"complete": whole, "text": response}) else None


QUOTA_PROBE_PROMPT = "Reply with the single word OK."
QUOTA_PROBE_TIMEOUT_S = 60


def _quota_probe_key(family: str) -> str:
    return f"agy-quota:{family}"


def recovered_by_probe(cooldown_dir: str | Path | None, family: str, until: float, probe: Callable[[], Any], *,
                       now: float | None = None) -> bool:
    """A window is probed, not only waited out (REQUIREMENTS §8, U666/U337: the subscription comes back before the time the
    provider named): when the family's window is longer than the ordinary 30 minutes, or carries probe memory (a refusal
    that named no time, _after_stall), and its quiet interval is over, ONE caller sends the cheapest request (`probe`).  An
    answer closes the window at once, so the subscription is used again first; a failure keeps it and doubles the interval
    (up to 4 h), kept in provider_failure_class's backoff memory under the same directory.  A long window with no memory
    yet (one opened before this) is probed at the first call; a short one with none simply ends."""
    ts = time.time() if now is None else now
    if not cooldown_dir or check_cooldown(cooldown_dir, "*", now=ts) > 0:
        return False
    root, key = Path(cooldown_dir), _quota_probe_key(family)
    if until - ts <= DEFAULT_COOLDOWN_S and not pfc.backoff_state(root, key)["next_at"]:
        return False
    if not pfc.probe_claim(root, key, now=ts):
        return False
    try:
        probe()
    except AgyFallbackError:
        pfc.backoff_failure(root, key, base=pfc.QUOTA_PROBE_BASE_S, cap=pfc.QUOTA_PROBE_MAX_S, now=ts)
        return False
    clear_cooldown(cooldown_dir, family)
    pfc.backoff_success(root, key)
    return True


def _answered(cooldown_dir: str | Path | None, family: str) -> None:
    """The family gave an answer, whichever call it was (a probe, or any ordinary request after its window ran out by itself):
    its quota-probe memory starts over.  Without this a window that ended by the clock left the memory at its last interval
    (12-13: 37 and 35 failures, 4 h), and the next refusal would have waited the cap before the first probe."""
    if cooldown_dir:
        pfc.backoff_success(Path(cooldown_dir), _quota_probe_key(family))


def _after_stall(probe: Callable[[], Any] | None, cooldown_dir: str | Path | None, family: str,
                 owner: tuple[int, int] | None) -> None:
    """A turn that gave no answer in its time fails THIS call only: it says the call was too long or agy slow, not that the
    family is out (12-06: 30 of 37 print timeouts were neon-high still writing a 24-59k-token answer when the 240 s ran out,
    each followed by 30 idle minutes of the whole family).  Whether the family itself is stuck is asked (U337): ONE caller
    sends the cheapest request (`probe`, None when this call is the probe).  An answer leaves the family open; a refusal that
    recorded no window of its own (quota, auth) opens one that recovered_by_probe asks again from 2 minutes on, doubling."""
    if probe is None or not cooldown_dir:
        return
    root, key = Path(cooldown_dir), _quota_probe_key(family)
    if not pfc.probe_claim(root, key):
        return
    try:
        probe()
    except AgyFallbackError:
        if check_cooldown(cooldown_dir, family) <= 0:
            record_cooldown(cooldown_dir, family, owner=owner)
        pfc.backoff_failure(root, key, base=pfc.BUSY_WINDOW_BASE_S, cap=pfc.QUOTA_PROBE_MAX_S)
        return
    pfc.backoff_success(root, key)


def _cool_for(cat: str, diag: str, cooldown_dir: str | Path | None, family: str,
              owner: tuple[int, int] | None, probe: Callable[[], Any] | None = None) -> None:
    """The one place a failure becomes a window.  quota: that family until agy's own `Resets in` time (30 min when it names
    none); auth: every family 30 min; a turn that timed out: nothing until the probe says the family is stuck (_after_stall).
    Other failures belong to the one request and cool nothing."""
    if cat == "quota":
        record_cooldown(cooldown_dir, family, quota_reset_seconds(diag) or DEFAULT_COOLDOWN_S, owner=owner)
        if cooldown_dir:        # the first probe is due one interval after the refusal; a probe's own refusal doubles it
            pfc.backoff_failure(Path(cooldown_dir), _quota_probe_key(family), base=pfc.QUOTA_PROBE_BASE_S,
                                cap=pfc.QUOTA_PROBE_MAX_S)
    elif cat == "auth":
        record_cooldown(cooldown_dir, "*", owner=owner)
    elif cat == "timeout":
        _after_stall(probe, cooldown_dir, family, owner)


def _refuse(diag: str, head: str, other: str, cooldown_dir: str | Path | None, family: str,
            owner: tuple[int, int] | None, rc: int | None = None, *, seconds: float | None = None,
            probe: Callable[[], Any] | None = None) -> None:
    """A finished agy run that gave no answer: classify it (with the wall time it took), cool what the class says, fall back."""
    kind = failure_kind(diag, seconds)
    cat = _CATEGORY.get(kind, "subprocess_error")
    _cool_for(cat, diag, cooldown_dir, family, owner, probe)
    raise AgyFallbackError(other if cat == "subprocess_error" else cat, f"{head} {diag[:240]}", rc, kind)


def invoke_agy(
    prompt: str,
    *,
    model: str,
    effort: str | None = None,
    add_dirs: Iterable[Path] = (),
    cwd: Path | None = None,
    cooldown_dir: str | Path | None = None,
    timeout: int | None = None,
    output_tokens: int | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    env: Mapping[str, str] | None = None,
    probing: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Execute one headless `agy -p --output-format json` call. Returns (response_text, receipt).  `probing`: this call is
    the quota probe (recovered_by_probe), so the family's own window does not stop it.  `timeout` None: the time the call's
    model and the `output_tokens` it may write are given (pfc.agy_call_seconds, the one definition); a caller whose own wait is
    shorter passes pfc.agy_within(its wait).  A run that agy ended by its print timeout with the answer whole (finished_answer)
    returns that answer, the receipt saying the turn had not ended."""
    e = os.environ if env is None else env
    if not is_enabled(e):
        raise AgyFallbackError("disabled", "MANUAL_LANE_AGY_FIRST is off")
    agy_model = map_model(model, effort)
    if agy_model is None:
        raise AgyFallbackError("unsupported_model", str(model))
    family = model_family(agy_model)
    binary = resolve_agy_bin(e)
    if not binary:
        raise AgyFallbackError("binary_absent", "agy executable not found")
    if cooldown_dir is None:
        cooldown_dir = default_state_dir(binary, e)
    owner = _binary_owner(binary)
    cooldown_until = check_cooldown(cooldown_dir, family)
    probe = None if probing else lambda: invoke_agy(
        QUOTA_PROBE_PROMPT, model=model, effort="low", cooldown_dir=cooldown_dir, timeout=QUOTA_PROBE_TIMEOUT_S,
        runner=runner, env=env, probing=True)
    if probing or cooldown_until > 0 and recovered_by_probe(cooldown_dir, family, cooldown_until, probe):
        cooldown_until = 0.0
    if cooldown_until > 0:
        raise AgyFallbackError("cooldown", f"{family} cooling until {int(cooldown_until)}")

    timeout_s = max(15, int(timeout or pfc.agy_call_seconds(family, output_tokens)))
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="agy-cli-") as tmpd_str:
        tmpd = Path(tmpd_str)
        os.chmod(tmpd, 0o755)
        actual_prompt = prompt
        if len(prompt.encode("utf-8")) > MAX_INLINE_PROMPT_BYTES:
            prompt_file = tmpd / "prompt.txt"
            prompt_file.write_text(prompt, encoding="utf-8")
            os.chmod(prompt_file, 0o644)
            actual_prompt = (
                f"Use read_file on {prompt_file} to read the full instructions, then follow them exactly "
                "and output ONLY the final answer (do not call any other tools or inspect any other files)."
            )

        dirs: list[str] = [str(tmpd)]
        for d in add_dirs:
            ds = str(d)
            if ds not in dirs:
                dirs.append(ds)

        agy_args = [
            "--sandbox",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--model",
            agy_model,
            "--output-format",
            "json",
            "--print-timeout",
            f"{timeout_s}s",
        ]
        for ds in dirs:
            agy_args.extend(["--add-dir", ds])
        agy_args.extend(["-p", actual_prompt])

        cmd = build_agy_command(binary, agy_args)
        sub_env = sanitized_env(e)
        run_fn = runner or subprocess.run
        sem = _concurrency_semaphore()
        try:
            with sem:
                proc = run_fn(
                    cmd,
                    cwd=str(cwd or tmpd),
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s + pfc.AGY_STOP_GRACE_S,
                    check=False,
                )
        except subprocess.TimeoutExpired as exc:
            # A turn that never ends fails this call; _after_stall asks whether the family is stuck (it costs every later call
            # the same wait) or only this call was too long.
            _cool_for("timeout", "", cooldown_dir, family, owner, probe)
            raise AgyFallbackError("timeout", f"agy timed out after {timeout_s}s", kind=pfc.STALL) from exc
        except OSError as exc:
            raise AgyFallbackError("subprocess_error", str(exc)) from exc

    elapsed = round(time.monotonic() - started, 3)
    whole = finished_answer(proc.stdout or "", binary, e)
    if whole is not None:
        doc = _extract_agy_json(proc.stdout, "")
        _answered(cooldown_dir, family)
        _cleanup_ephemeral_session(binary, e, doc.get("conversation_id"))
        return whole, {"transport": "agy_cli", "agy_model": agy_model, "requested_model": model,
                       "agy_conversation_id": doc.get("conversation_id"), "usage": {}, "duration_seconds": doc.get("duration_seconds", elapsed),
                       "elapsed_seconds": elapsed, "status": "RESPONDED", "turn_ended": False,
                       "note": "turn not ended at the print timeout; answer whole per agy's transcript"}
    if proc.returncode != 0:
        _refuse(f"{proc.stdout or ''}\n{proc.stderr or ''}".strip(), f"rc={proc.returncode}", "subprocess_error",
                cooldown_dir, family, owner, proc.returncode, seconds=elapsed, probe=probe)
    doc = _extract_agy_json(proc.stdout or "", proc.stderr or "")
    status = str(doc.get("status") or "").upper()
    if status != "SUCCESS":
        _refuse(json.dumps(doc, ensure_ascii=False), f"status={status}", "invalid_output", cooldown_dir, family, owner,
                seconds=elapsed, probe=probe)

    response = doc.get("response")
    if not isinstance(response, str) or not response.strip():
        raise AgyFallbackError("invalid_output", "empty response in agy SUCCESS payload")

    receipt = {
        "transport": "agy_cli",
        "agy_model": agy_model,
        "requested_model": model,
        "agy_conversation_id": doc.get("conversation_id"),
        "usage": doc.get("usage") if isinstance(doc.get("usage"), dict) else {},
        "duration_seconds": doc.get("duration_seconds", elapsed),
        "elapsed_seconds": elapsed,
        "status": "RESPONDED",
    }
    _answered(cooldown_dir, family)
    _cleanup_ephemeral_session(binary, e, doc.get("conversation_id"))
    return response, receipt


def listen_audio(
    prompt: str,
    model_name: str,
    mp3_path: str | Path,
    *,
    cooldown_dir: str | Path | None = None,
    timeout: int | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Run blind audio dictation through `agy_cli` by staging clip.mp3 inside an isolated 0755 dir."""
    src = Path(mp3_path)
    if not src.is_file():
        raise AgyFallbackError("subprocess_error", f"missing audio file: {src}")
    with tempfile.TemporaryDirectory(prefix="agy-listen-") as tmpd_str:
        tmpd = Path(tmpd_str)
        os.chmod(tmpd, 0o755)
        staged = tmpd / "clip.mp3"
        shutil.copyfile(src, staged)
        os.chmod(staged, 0o644)
        full_prompt = (
            f"Use read_file once to listen to the audio excerpt at {staged}. "
            "Do not inspect any other files or call any other tools. "
            "Then follow the dictation instructions below and output ONLY the final JSON object:\n\n"
            f"{prompt}"
        )
        raw, receipt = invoke_agy(
            full_prompt,
            model=model_name,
            add_dirs=[tmpd],
            cwd=tmpd,
            cooldown_dir=cooldown_dir,
            timeout=timeout,
            runner=runner,
            env=env,
        )
    text = _strip_json_fences(raw)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise AgyFallbackError("invalid_output", "missing JSON object in agy listen response")
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise AgyFallbackError("invalid_output", f"bad JSON from agy listen: {exc}") from exc
    if not isinstance(parsed, dict) or parsed.get("error") or not isinstance(parsed.get("lines"), list):
        raise AgyFallbackError("invalid_output", "agy listen JSON missing valid lines list")
    return json.dumps(parsed, ensure_ascii=False), receipt


def _stage_vision_image(src: Path, width: int, dest: Path) -> None:
    try:
        from PIL import Image

        with Image.open(src) as im:
            im = im.convert("RGB")
            if width > 0 and im.width > width:
                im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=88)
        dest.write_bytes(buf.getvalue())
    except ImportError:
        shutil.copyfile(src, dest)
    os.chmod(dest, 0o644)


def ask_vision(
    question: str,
    images: Iterable[tuple[str | Path, int]],
    model_name: str,
    effort: str = "low",
    *,
    cooldown_dir: str | Path | None = None,
    timeout: int | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Run vision judgment through `agy_cli` by staging resized JPEG copies in a 0755 dir."""
    img_list = list(images)
    if not img_list:
        raise AgyFallbackError("subprocess_error", "no images supplied")
    with tempfile.TemporaryDirectory(prefix="agy-vision-") as tmpd_str:
        tmpd = Path(tmpd_str)
        os.chmod(tmpd, 0o755)
        staged_paths: list[Path] = []
        for idx, (path_like, width) in enumerate(img_list):
            src = Path(path_like)
            if not src.is_file():
                raise AgyFallbackError("subprocess_error", f"missing image file: {src}")
            dest = tmpd / f"img_{idx}.jpg"
            _stage_vision_image(src, int(width), dest)
            staged_paths.append(dest)
        joined = "\n".join(f"- Image {i + 1}: {p}" for i, p in enumerate(staged_paths))
        full_prompt = (
            "Use read_file to inspect ONLY these images in exact order, do not call other tools, "
            "then answer the prompt directly:\n"
            f"{joined}\n\n{question}"
        )
        raw, receipt = invoke_agy(
            full_prompt,
            model=model_name,
            effort=effort,
            add_dirs=[tmpd],
            cwd=tmpd,
            cooldown_dir=cooldown_dir,
            timeout=timeout,
            runner=runner,
            env=env,
        )
    return raw.strip(), receipt


def _matches_previous_terminal(path: Path, prompt: str, *, model: str, effort: str, max_tokens: int) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    if (
        doc.get("prompt_sha256") != prompt_sha
        or doc.get("model") != model
        or doc.get("effort") != effort
        or doc.get("max_output_tokens", 16000) != max_tokens
        or doc.get("stream") is not True
        or not pfc.is_terminal_answer(doc)
    ):
        return None
    return doc


def run_text_cli(
    argv: list[str] | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    ap = argparse.ArgumentParser(prog="agy_cli.py text")
    ap.add_argument("prompt_file")
    ap.add_argument("out_json")
    ap.add_argument("--model", default="gemini-4-neon")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--max-tokens", type=int, default=16000)
    ap.add_argument("--journal-dir")
    ap.add_argument("--logical-id")
    ap.add_argument("--source", help="JSON: where this request came from (task, call, cid); relayed into the record, never read")
    ap.add_argument("--timeout", type=int, help="seconds; default: what the model and --max-tokens are given (pfc.agy_call_seconds)")
    ap.add_argument("--images-json", help="optional JSON file of [{label, path, sha256}] multimodal image attachments")
    args = ap.parse_args(argv)

    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    out_path = Path(args.out_json)
    journal_dir = Path(args.journal_dir) if args.journal_dir else None
    terminal_path = (journal_dir / f"{args.logical_id}.terminal.json") if (journal_dir and args.logical_id) else None
    failure_path = Path(f"{out_path}.agy-failure.json")      # this run's reason, never an earlier run's
    failure_path.unlink(missing_ok=True)

    for candidate in (terminal_path, out_path):
        if candidate is None:
            continue
        prev = _matches_previous_terminal(
            candidate,
            prompt,
            model=args.model,
            effort=args.effort,
            max_tokens=args.max_tokens,
        )
        if prev is not None:
            if candidate != out_path:
                _write_json_atomic(out_path, prev)
            print(f"{args.out_json}: REUSED terminal answer")
            return 0

    img_specs = json.loads(Path(args.images_json).read_text(encoding="utf-8")) if args.images_json else []
    try:
        if img_specs:
            with tempfile.TemporaryDirectory(prefix="agy-text-img-") as img_dir_str:
                img_dir = Path(img_dir_str)
                os.chmod(img_dir, 0o755)
                lines_hdr = []
                for idx, spec in enumerate(img_specs):
                    dest = img_dir / f"frame_{idx}.jpg"
                    _stage_vision_image(Path(spec["path"]), 1280, dest)
                    lines_hdr.append(f"- Image {idx + 1} ({spec.get('label', '')}): {dest}")
                mm_prompt = "Use read_file to inspect these attached frame images in exact order, do not call any other tools, then follow the prompt:\n" + "\n".join(lines_hdr) + "\n\n" + prompt
                text, receipt = invoke_agy(mm_prompt, model=args.model, effort=args.effort, add_dirs=[img_dir], timeout=args.timeout, output_tokens=args.max_tokens, runner=runner, env=env)
        else:
            text, receipt = invoke_agy(
                prompt,
                model=args.model,
                effort=args.effort,
                timeout=args.timeout,
                output_tokens=args.max_tokens,
                runner=runner,
                env=env,
            )
    except AgyFallbackError as exc:
        print(f"AGY_FALLBACK_TO_CPA: {exc.category} {exc.detail}", file=sys.stderr, flush=True)
        # The reason survives the process: the CPA client that runs next carries it into the answer (cpa_text.py), so the
        # call's record says why Antigravity gave nothing (a spent quota looks like a 2-second failure otherwise).
        with contextlib.suppress(OSError):
            _write_json_atomic(failure_path, {"category": exc.category, "kind": exc.kind or failure_kind(exc.detail), "rc": exc.rc,
                                              "detail": exc.detail[:200], "at": round(time.time())})
        return 1

    payload = {
        "model": args.model,
        "effort": args.effort,
        "max_output_tokens": args.max_tokens,
        "stream": True,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "complete": True,
        "reason": None,
        "completion": {"complete": True, "reason": None, "terminal": "agy.success", "status": "completed"},
        "text": text,
        "partial_chars": 0,
        "usage": receipt["usage"],
        **({"turn_ended": False, "note": receipt["note"]} if receipt.get("turn_ended") is False else {}),
        "attempts": 1,
        "budget_attempts": 1,
        "elapsed_seconds": receipt["elapsed_seconds"],
        "http_log": [
            {
                "attempt": 1,
                "status": "FINISHED",
                "transport": "agy_cli",
                "agy_model": receipt["agy_model"],
                "complete": True,
                "chars": len(text),
            }
        ],
        "transport": "agy_cli",
        "agy_model": receipt["agy_model"],
        "agy_conversation_id": receipt["agy_conversation_id"],
        **({"source": json.loads(args.source)} if args.source else {}),
    }
    if terminal_path is not None:
        # The CPA journal directory is root's; the lane user may not write there, and out_json alone is the answer.
        with contextlib.suppress(OSError):
            _write_json_atomic(terminal_path, payload)
    _write_json_atomic(out_path, payload)
    print(f"{args.out_json}: OK (agy_cli {receipt['agy_model']}) {receipt['elapsed_seconds']}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(os.sys.argv[1:] if argv is None else argv)
    if not raw or raw[0] != "text":
        raise SystemExit("usage: agy_cli.py text PROMPT_FILE OUT_JSON [options]")
    return run_text_cli(raw[1:])


if __name__ == "__main__":
    raise SystemExit(main())
