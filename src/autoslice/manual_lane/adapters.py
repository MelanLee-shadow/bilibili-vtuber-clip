"""Side-effect adapters for the manual-lane pipeline.

Every network, ssh or CPA call goes through one of these objects.  The
default instances raise AdapterNotConfigured, so a unit test (or a mis-wired
driver) cannot reach OCI3, N100, CPA or the upload chain by accident.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import importlib.util
import json
import os
import shlex
import signal
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NoReturn, NotRequired, Protocol, TypedDict, cast

from src.autoslice import provider_failure_class as pfc

from . import channel, host_watchdog, layout as _layout_mod
from .cost_receipts import receipt_attribution
from .layout import LayoutError, bound_task_dir, effective_mai_gate_dir, layout
from .local_runtime import archive_needs_sudo, credential_loaded, credential_probe, local_directory_probe, root_owned
from .state import sha256_file
from .task_root import confine

if TYPE_CHECKING:
    from types import ModuleType

    from src.autoslice.cpa_gemini_client import JsonMap, JsonValue

    from .layout import Layout

if TYPE_CHECKING:
    _LAYOUT: Layout
    REMOTE_HOST: str
    REMOTE_REPO: str
    REMOTE_PY: str
    PROFILE_ENV: str


def _default_profile_env() -> str:
    # the active channel and the lane's own state root, for every tool run on the media host (goldfish 5: a tool left at the
    # default base read the production publication registry under another channel's profile)
    return f"AUTOSLICE_PROFILE={shlex.quote(channel.PROFILE_ID)} AUTOSLICE_BASE={shlex.quote(layout().autoslice_base)}"


_DYN_SLOTS: dict[str, pfc.DynamicAttrSlot] = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {
            "_LAYOUT": lambda: _layout_mod.layout(),
            "REMOTE_HOST": lambda: layout().remote_host,
            "REMOTE_REPO": lambda: layout().remote_repo,
            "REMOTE_PY": lambda: layout().remote_py,
            "PROFILE_ENV": _default_profile_env,
        }
    )
)


def _env_layout() -> Any:
    return _DYN_SLOTS["_LAYOUT"].get()


def current_remote_host() -> str:
    return str(_DYN_SLOTS["REMOTE_HOST"].get())


def current_remote_repo() -> str:
    return str(_DYN_SLOTS["REMOTE_REPO"].get())


def current_remote_py() -> str:
    return str(_DYN_SLOTS["REMOTE_PY"].get())


def current_profile_env() -> str:
    return str(_DYN_SLOTS["PROFILE_ENV"].get())


def host_system_python(*, local: bool | None = None) -> str:
    """Interpreter used for stdlib watchdogs and probes: `sys.executable` for local non-root runs, `/usr/bin/python3` on remote hosts."""
    use_local = bool(getattr(layout(), "is_local_topology", False)) if local is None else local
    return sys.executable if use_local else REMOTE_SYSTEM_PY


def _portable_sha256_expr(path_expr: str) -> str:
    return (f"{{ command -v sha256sum >/dev/null 2>&1 && sha256sum < {path_expr} "
            f"|| command -v shasum >/dev/null 2>&1 && shasum -a 256 < {path_expr} "
            f"|| {REMOTE_SYSTEM_PY} -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())' < {path_expr}; }}")


CPA_JUDGE_MODEL = "gpt-6.2-sol"
CPA_JUDGE_EFFORT = "medium"
# How many attempts one answer gets, read by both layers that make an answer: cpa_text.py gets this number as --tries
# (its own default, now named once), and step_io._ask_cpa asks the same prompt again this many times when the text
# that came back is not a whole answer (TASK-35).  One number, not a second retry setting.
CPA_TEXT_TRIES = 10
CPA_TEXT_SCRIPT = Path(__file__).resolve().parents[3] / "assets" / "manual_lane" / "remote" / "cpa_text.py"
# cpa_text.py's shared retry budget and busy window of a model, uploaded into the same directory
BUSY_WINDOW_SCRIPT = CPA_TEXT_SCRIPT.with_name("cpa_busy_window.py")
QUALITY_FEEDBACK_SCRIPT = CPA_TEXT_SCRIPT.with_name("cpa_quality_feedback.py")
AGY_CLI_SCRIPT = Path(__file__).resolve().parents[3] / "assets" / "manual_lane" / "remote" / "agy_cli.py"
# cpa_text.py and agy_cli.py classify a failed call with this module, uploaded into the same directory (stdlib only)
FAILURE_CLASS_SCRIPT = Path(__file__).resolve().parents[3] / "src" / "autoslice" / "provider_failure_class.py"
REMOTE_SYSTEM_PY = "/usr/bin/python3"
# The program that bounds every script and every root command on the host (host_watchdog.py: its own process group, TERM, KILL
# after the grace, whatever `timeout` the host has).  Its text travels with the script; nothing is installed on the host.  It is
# imported (not only read as a file) so that whatever follows this module's imports carries it too.
WATCHDOG_SOURCE = Path(host_watchdog.__file__).read_text(encoding="utf-8")
# The LC_CTYPE the caller had, as the watchdog's argument: "=value", or the empty string when it was unset; as the host shell
# expands it (the `+` form tells unset from empty).
LC_CTYPE_SHELL_ARG = '"${LC_CTYPE+=$LC_CTYPE}"'



class AdapterNotConfigured(RuntimeError):
    """A stage tried to use a side effect that the caller did not inject."""


class ProviderError(TypedDict):
    code: str | None
    type: str | None


class CpaAttempt(TypedDict, total=False):
    attempt: int
    status: str
    billing: str
    wire_sha256: str
    http: int
    chars: int
    complete: bool
    reason: str | None
    body: str
    error: str
    provider_error: ProviderError
    quota_refusal: bool
    reported_model: str
    route_tag: str


class CpaPayload(TypedDict, total=False):
    model: str
    effort: str
    max_output_tokens: int
    stream: bool
    prompt_sha256: str
    complete: bool
    reason: str | None
    text: str
    attempts: int
    budget_attempts: int
    http_log: list[CpaAttempt]
    usage: JsonValue
    elapsed_seconds: float
    filtered_streak: int


class CpaResult(TypedDict):
    call_id: str
    model: str
    effort: str
    stream: bool
    rc: int
    complete: bool
    reason: str | None
    elapsed_s: float | None
    attempts: int | None
    budget_attempts: int | None
    http_log: list[CpaAttempt] | None
    usage: JsonValue
    prompt_sha256: str
    response_sha256: str | None
    response_text: str
    stderr_tail: str
    cached: NotRequired[bool]
    filtered_streak: NotRequired[int]   # cpa_text.py stopped early: answers held back in a row
    busy_window: NotRequired[dict[str, Any]]   # the model's shared busy window acted on this call (cpa_busy_window.py)
    transport: NotRequired[str]
    agy_model: NotRequired[str]
    agy_failure: NotRequired[dict[str, Any]]   # why Antigravity gave nothing before CPA was asked
    agy_conversation_id: NotRequired[str]
    request_id: NotRequired[str]
    route_tag: NotRequired[str]         # per-clip salted tag of the answering upstream: same tag, same upstream (absent when unknown)
    reported_model: NotRequired[str]    # the model name the upstream reported for that answer
    billing_tier: NotRequired[str]
    key_tier: NotRequired[str]
    cost_usd: NotRequired[str | int | float]
    recorded_at: NotRequired[str]


@dataclass(frozen=True)
class RemoteResult:
    rc: int
    stdout: str
    stderr: str


class Remote(Protocol):
    def run_script(self, *, name: str, body: str, timeout: int | None) -> RemoteResult: ...
    def sha256(self, remote_path: str) -> str | None: ...
    def put(self, local: Path, remote_path: str) -> None: ...
    def get(self, remote_path: str, local: Path) -> None: ...


class _Forbidden:
    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str) -> Callable[..., NoReturn]:
        def _raise(*_a: object, **_k: object) -> NoReturn:
            raise AdapterNotConfigured(f"{self._name}.{attr} was called but no adapter is configured")
        return _raise


@dataclass
class Adapters:
    remote: Any = field(default_factory=lambda: _Forbidden("remote"))
    cpa: Any = field(default_factory=lambda: _Forbidden("cpa"))
    danmaku: Any = field(default_factory=lambda: _Forbidden("danmaku"))
    lookup: Any = field(default_factory=lambda: _Forbidden("lookup"))   # work_lookup.WebLookup: Bangumi, wiki, baike, router


# ----- remote command builders ---------------------------------------------------------------
def remote_python(args: str, *, python: str | None = None) -> str:
    """The one way a lane body runs a Python tool on the media host: the deployed repo's location goes to the tool in
    MANUAL_LANE_REMOTE_REPO (the tools name no host path); the interpreter runs without writing bytecode.  The tool
    works for the channel this process works for (PROFILE_ENV): without it a tool on the media host reads the default
    profile, and another channel's clip got the example channel's tags ."""
    bcut_env_val = os.environ.get("MANUAL_LANE_BCUT_ENABLED")
    bcut_env = f"MANUAL_LANE_BCUT_ENABLED={shlex.quote(bcut_env_val)} " if bcut_env_val is not None else ""
    gate_env = ""
    if not os.environ.get("MANUAL_LANE_MAI_GATE_DIR", "").strip():
        gate_env = f"MANUAL_LANE_MAI_GATE_DIR=${{MANUAL_LANE_MAI_GATE_DIR:-{shlex.quote(str(effective_mai_gate_dir()))}}} "
    py = current_remote_py() if python is None else python
    return f"{current_profile_env()} {bcut_env}{gate_env}MANUAL_LANE_REMOTE_REPO={shlex.quote(current_remote_repo())} {shlex.quote(py)} -B {args}"


STOP_WAIT_MARGIN_S = 1.0    # a controller that stops a script waits the grace period plus this for the watchdog to finish
DEFAULT_GRACE_S = 1.0       # the grace period of a call without limit (and of a root command outside `_script`)


def root_watchdog_prefix() -> str:
    """Root watchdog (the same program as the host's, started by `sudo -n`) bounded by the current script's remaining caller
    time; zero means no limit.  The deadline is wall-clock seconds: a monotonic clock is not comparable between two processes
    on every platform (it is not on macOS).  The program text comes from the script's own header (`_script_timeout`)."""
    remaining = ("$(/usr/bin/python3 -c 'import os,time; d=os.environ.get(\"MANUAL_LANE_ROOT_DEADLINE\"); "
                 "print(max(.001,float(d)-time.time()) if d else 0)')")
    # An unset program text would run nothing and report success: outside an `_script` header the command stops loudly instead.
    return (f"sudo -n {REMOTE_SYSTEM_PY} -I -c \"${{MANUAL_LANE_WATCHDOG:?root command outside an adapters script}}\" \"{remaining}\" "
            f"\"${{MANUAL_LANE_ROOT_GRACE:-{DEFAULT_GRACE_S:g}}}\" {LC_CTYPE_SHELL_ARG}")


# The lane's run switches that a command started by `root_script` reads, carried through `sudo`'s environment reset by value
# (named one by one, never a pattern: a new switch is decided here, with the reason, or it does not cross).  Taken from every
# MANUAL_LANE_* name read by the tools that run in the root subshell (assets/manual_lane/remote) and by the repo modules they
# import (lane_rules, provider_failure_class):
#   AGY_FIRST          Antigravity first: default ON whenever MANUAL_LANE_REMOTE_REPO is set, so a test or measurement turns it off
#   AGY_BIN, AGY_STATE_DIR, AGY_BRAIN_DIR, AGY_CONCURRENCY   where agy is, where its cooldown record and its transcripts live, how many run at once (same reader)
#   VISION_MODEL, FALLBACK_MODEL, SUBTITLE_HYBRID, TITLE_PURE_GEMINI   the model and route choices pick_frame makes when reading
#                      images (a caller that needs a model of its own exports it in its command, after this, and wins)
#   RULES              the rules file lane_rules reads in any process that imports it
#   MODELS_FILE        same file in the synced media checkout, never the controller's absolute path
#   CHANNEL_WINDOW_DIR where the call layers record and read channel windows (provider_failure_class, imported by all of them)
# Not crossing: REMOTE_REPO, INTRO_DIR, PIN_INTRO (set by the generator of each command), ROOT_DEADLINE, ROOT_GRACE, WATCHDOG,
# PROMPT_EOF (this module's own protocol), and every switch only the lane process reads (ADJUDICATE_MODE, LADDER, REUSE_ONLY,
# SCORER, SEARCH_MCP_URL, SOL_PAID_AFTER, TWO_SPEAKER_DOUBTS, VOTE_SCHEME, WHOLE_WITNESS, WORK_ROOT, COVER_SKILL_SCRIPTS,
# SPEAKER_V8_PYTHON: their effect reaches the tools as arguments).  Credentials never cross: the provider env files are sourced
# inside the subshell, and no name of one is listed.
ROOT_ENV_PASSTHROUGH = tuple(f"MANUAL_LANE_{name}" for name in (
    "AGY_FIRST", "AGY_BIN", "AGY_STATE_DIR", "AGY_BRAIN_DIR", "AGY_CONCURRENCY", "VISION_MODEL", "FALLBACK_MODEL", "SUBTITLE_HYBRID",
    "TITLE_PURE_GEMINI", "RULES", "MODELS_FILE", "CHANNEL_WINDOW_DIR", "MAI_GATE_DIR",
    "BCUT_ENABLED", "DISCOVER_ASR_CHAIN", "STEP3_PRIMARY_ASR", "STEP3_SECONDARY_ASR",
    "WINDOW_MAI_MODE", "WINDOW_MAI_MAX_S"))


def _root_env_exports(*, system_py: str = REMOTE_SYSTEM_PY) -> str:
    """`export NAME=value; ...` for the listed switches the calling process has set (an empty value stays empty), quoted for the
    shell and once more for the single quotes of the `bash -c` they go into.  The value is read here, when the script is made,
    so it reaches the host whether the script is run there by ssh or by the lane itself."""
    from src.autoslice.base import mai_gate as _mai_gate, mai_gate_runtime as _mai_gate_rt

    values = {name: os.environ[name] for name in ROOT_ENV_PASSTHROUGH if name in os.environ}
    implicit_gate = ""
    if not values.get(_mai_gate.MAI_GATE_ENV, "").strip():
        resolved_gate = effective_mai_gate_dir()
        if resolved_gate != _mai_gate_rt.resolve_mai_gate_dir({}):
            values.pop(_mai_gate.MAI_GATE_ENV, None)
            # Conditional default assignment so a value sourced from mai.env wins unless caller set MANUAL_LANE_MAI_GATE_DIR explicitly.
            implicit_gate = (
                f'if [ -z "${{{_mai_gate.MAI_GATE_ENV}:-}}" ]; then '
                f"export {_mai_gate.MAI_GATE_ENV}={shlex.quote(str(resolved_gate))}; fi; "
            )
    check = ""
    if explicit := values.get(pfc.MODELS_ENV, "").strip():
        local = Path(explicit).resolve()
        if not local.is_relative_to(channel.REPO_ROOT):
            raise ValueError(f"{pfc.MODELS_ENV} must be inside the repository synced to the media host")
        pfc.load_models_override(local)
        values[pfc.MODELS_ENV] = str(PurePosixPath(current_remote_repo()) / local.relative_to(channel.REPO_ROOT))
        # Missing or stale model choices must fail before the tool can spend on a different route.
        digest = sha256_file(local)
        code = (f'import hashlib, os, sys; from pathlib import Path; '
                f'p = Path(os.environ["{pfc.MODELS_ENV}"]); '
                f'sys.exit(0 if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == "{digest}" else 1)')
        check = (f'{shlex.join([system_py, "-I", "-c", code])} || '
                 '{ echo "model configuration missing or out of sync on media host" >&2; exit 1; }; ')
    exports = "".join(f"export {name}={shlex.quote(value)}; " for name, value in values.items()) + implicit_gate + check
    return exports.replace("'", "'\\''")


def _credential_loads(env: Sequence[str], *, optional: bool, local: bool, python: str = REMOTE_SYSTEM_PY) -> str:
    lay = _env_layout()
    loads = []
    for name in env:
        path = lay.env_file(name)
        probe = credential_probe(path, python=python, local=local)
        missing = ":" if optional else f"echo {shlex.quote('missing credential: ' + path)} >&2; exit 1"
        clear_ambient = (
            "unset CPA_BASE_URL CPA_API_KEY CPA_RESPONSES_URL CPA_PROTOCOL "
            "GEMINI_BASE_URL GEMINI_API_KEY GOOGLE_API_KEY OPENAI_BASE_URL OPENAI_API_KEY; "
            if local and name == "cpa" else ""
        )
        if local:
            missing = f"if {credential_loaded(name)}; then :; else {missing}; fi"
        loads.append(f"if {probe}; then {clear_ambient}. {shlex.quote(path)} >/dev/null 2>&1 || "
                     f"{{ echo {shlex.quote('cannot load credential: ' + path)} >&2; exit 1; }}; "
                     f"else rc=$?; [ \"$rc\" = 1 ] || exit \"$rc\"; {missing}; fi; ")
    return "".join(loads).replace("'", "'\\''")


def root_script(cmd: str, *, env: Sequence[str], optional: bool = False, owned: str | None = None,
                recursive: bool = False, local_dirs: Sequence[str] = (),
                local_read_dirs: Sequence[str] = (), local_python: str | None = None) -> str:
    """Run in a media-host subshell with checked provider credentials. LocalRemote can select its own UID.

    The elevated path runs under the root watchdog and hands new outputs back to the lane user. `owned` names an
    additional path to hand back. `optional` allows missing credential files and rejects unsafe ones.
    """
    lay = layout()
    py = local_python or host_system_python()
    autoslice_base = str(getattr(lay, "autoslice_base", "") or "")
    local_base_export = (
        f'if [ -z "${{AUTOSLICE_BASE:-}}" ]; then export AUTOSLICE_BASE={shlex.quote(autoslice_base)}; fi; '
        if autoslice_base
        else ""
    ).replace("'", "'\\''")
    local_exports = local_base_export + _root_env_exports(system_py=py) + "export PYTHONDONTWRITEBYTECODE=1; "
    root_exports = _root_env_exports(system_py=REMOTE_SYSTEM_PY) + "export PYTHONDONTWRITEBYTECODE=1; "
    local_checks = ("".join(local_directory_probe(path, python=py, missing_ok=True, writable=True) + " || exit $?\n"
                            for path in local_dirs)
                    + "".join(local_directory_probe(path, python=py, missing_ok=True, writable=False) + " || exit $?\n"
                              for path in local_read_dirs))
    local_loads = _credential_loads(env, optional=optional, local=True, python=py)
    local_body = (f'if [ "${{_lane_local_user:-0}}" = 1 ]; then\n{local_checks}'
                  f"bash -c 'set -a; {local_loads}set +a; {local_exports}"
                  "export MANUAL_LANE_LOCAL_USER=1; '\"$_lane_command\"\nexit $?\nfi\n")
    # The root watchdog puts the elevated command in a group its unprivileged caller cannot signal.
    root_loads = _credential_loads(env, optional=optional, local=False, python=REMOTE_SYSTEM_PY)
    body = (f"{root_watchdog_prefix()} bash -c 'set -a; {root_loads}set +a; {root_exports}"
            "unset MANUAL_LANE_LOCAL_USER; '\"$_lane_command\"\n")
    user, work_root = _env_layout().remote_user, shlex.quote(lay.work_root)
    # The hand-back is a plain `sudo -n`, not bounded by the root deadline: after the root watchdog has ended the command the
    # deadline is spent, and a chown under it would be killed before it ran (root-owned results).  The files are found by
    # modification time because the host's find cannot tell a file's birth; a directory the run only added entries to is
    # therefore handed back as well, one it did not touch is not.  A failed hand-back does not change the exit code.
    stamp = '_root_stamp=$(mktemp "${TMPDIR:-/tmp}/root-script.XXXXXX") || _root_stamp=\n'
    found = (f'[ -z "$_root_stamp" ] || sudo -n find {work_root} -xdev -user root -newer "$_root_stamp" '
             f"-exec chown -h {user}:{user} {{}} + 2>/dev/null || true\n")
    own = f"sudo -n chown {'-R ' if recursive else ''}{user}:{user} {owned} 2>/dev/null || true\n" if owned is not None else ""
    return f"_lane_command='{cmd}'\n" + local_body + stamp + body + "rc=$?\n" + own + found + 'rm -f "$_root_stamp"\nexit $rc\n'


# ----- real implementations ----------------------------------------------------------------
SSH_CONNECT_ATTEMPTS = 3   # ssh exits 255 on connection failures (banner timeout, refused); retry only those
SSH_RETRY_WAIT_S = 30
# A long remote step (listening runs up to 90 min) can lose its connection without either end noticing; keepalive
# turns that into exit 255 within ~3 min, which the connection-level retry below then handles.
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=6"]


def _ssh(host: str, command: str, *, timeout: float | None, input_bytes: bytes | None = None) -> RemoteResult:
    """One ssh call.  A connection-level failure (exit 255, before the remote command ran) is retried a few times;
    any other exit code is the remote command's own result and is returned as is."""
    for attempt in range(1, SSH_CONNECT_ATTEMPTS + 1):
        proc = subprocess.run(["ssh", *SSH_OPTS, host, command],
                              input=input_bytes, capture_output=True, timeout=timeout,
                              check=False)   # the rc is the result: 255 retried below, any other returned
        result = RemoteResult(proc.returncode, proc.stdout.decode("utf-8", "replace"),
                              proc.stderr.decode("utf-8", "replace"))
        if result.rc != 255 or attempt == SSH_CONNECT_ATTEMPTS:
            return result
        time.sleep(SSH_RETRY_WAIT_S * attempt)
    raise AssertionError("unreachable")


def _timeout_limits(timeout: int) -> tuple[float, float, float]:
    """(margin, grace, root limit) of a call allowed `timeout` seconds.  The command keeps the whole `timeout` it always had:
    the root limit is `timeout`, the host's limit on the whole script is `timeout` + two graces, and the local wait is
    `timeout` + margin (SSH may take up to 15 s to connect before the host's clock starts).  A timeout is therefore
    reported up to `margin` seconds later than a plain local wait would."""
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    margin = min(25.0, timeout * 0.3)
    return margin, margin / 4, float(timeout)


def _local_wait(timeout: int | None) -> float | None:
    return None if timeout is None else timeout + _timeout_limits(timeout)[0]


def _script_timeout(timeout: int | None, *, system_py: str = REMOTE_SYSTEM_PY) -> tuple[str, list[str]]:
    """The script's header lines that set up the root commands inside it (the watchdog program they start, the absolute
    deadline of any root command), and the host watchdog's own command line, to which the script's command is appended."""
    # a shell variable, not exported: the root commands are expanded by this same shell, and no child needs the text
    header = f"MANUAL_LANE_WATCHDOG={shlex.quote(WATCHDOG_SOURCE)}\n"
    if timeout is None:
        return header + "unset MANUAL_LANE_ROOT_DEADLINE MANUAL_LANE_ROOT_GRACE\n", _watchdog_argv(0, DEFAULT_GRACE_S, system_py=system_py)
    _, grace, root_limit = _timeout_limits(timeout)
    setup = (f"export MANUAL_LANE_ROOT_GRACE={grace:g}\n"
             f"MANUAL_LANE_ROOT_DEADLINE=$({shlex.quote(system_py)} -c 'import time; print(time.time()+{root_limit:g})') "
             "|| { echo ROOT_DEADLINE_FAILED >&2; exit 125; }\n"
             "[ -n \"$MANUAL_LANE_ROOT_DEADLINE\" ] || { echo ROOT_DEADLINE_FAILED >&2; exit 125; }\n"
             "export MANUAL_LANE_ROOT_DEADLINE\n")
    return header + setup, _watchdog_argv(timeout + 2 * grace, grace, system_py=system_py)


def _watchdog_argv(limit: float, grace: float, *, system_py: str = REMOTE_SYSTEM_PY) -> list[str]:
    """The watchdog's command line up to the command; the LC_CTYPE state is added by whoever starts it (`_local_ctype_state`
    here, or the host shell for the ssh command)."""
    return [system_py, "-I", "-c", WATCHDOG_SOURCE, f"{limit:g}", f"{grace:g}"]


def _local_ctype_state() -> str:
    return "=" + os.environ["LC_CTYPE"] if "LC_CTYPE" in os.environ else ""


def _watchdog_expired(rc: int, started: float, timeout: int | None) -> bool:
    """Whether the watchdog ended the script: its 124 (TERM was enough) or 137 / -9 (KILL), after the time it was given.  A
    script's own 124 earlier than that is its result.  The caller still sees a TimeoutExpired, as before the host timed scripts."""
    if timeout is None or rc not in (124, 137, -signal.SIGKILL):
        return False
    _, _, root_limit = _timeout_limits(timeout)       # the earliest a watchdog can end it: the root deadline inside the script
    return time.monotonic() - started >= root_limit - 0.5


def _script(body: str, timeout: int | None, *, system_py: str = REMOTE_SYSTEM_PY) -> tuple[str, list[str]]:
    setup, watchdog = _script_timeout(timeout, system_py=system_py)
    return "#!/bin/bash\nset -uo pipefail\n" + setup + body, watchdog


def _grace(timeout: int | None) -> float:
    return DEFAULT_GRACE_S if timeout is None else _timeout_limits(timeout)[1]


def _run_in_own_group(argv: list[str], timeout: int | None, name: str) -> subprocess.CompletedProcess[bytes]:
    """subprocess.run whose end by the local wait (the host watchdog's own limit is shorter) or by any exception that leaves the
    wait (a person's Ctrl-C, SystemExit) also stops the script: the watchdog is asked to end its tree, then propagates.  The
    controller started the watchdog in a session of its own, so a signal that reaches only the controller would otherwise
    leave the script, possibly a root upload, running.  The local wait is reported as the caller's own timeout."""
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=_local_wait(timeout))
        except subprocess.TimeoutExpired as exc:
            _stop_group(proc, timeout)
            raise subprocess.TimeoutExpired(name, cast(float, timeout), output=exc.output, stderr=exc.stderr) from None
        except BaseException:
            _stop_group(proc, timeout)
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _stop_group(proc: subprocess.Popen[bytes], timeout: int | None) -> None:
    """Ask the watchdog to end the script (TERM to it: it TERMs the script's group, waits the grace period, KILLs what is left,
    reaps, and exits) and wait for it for the grace period plus margin.  The TERM is never skipped and the wait is only ever
    cut short, never turned into a KILL first: a further interrupt (a second Ctrl-C) arriving during either is held back until
    the TERM has been sent and then only ends the wait; the watchdog is then told to KILL at once (SIGQUIT), and only a
    watchdog that does not end after that is killed itself, last.  (An interrupt that arrives before the TERM is out only
    makes the SIGQUIT come first, which the watchdog answers with TERM and then KILL.)"""
    try:
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            _signal_group(proc.pid, signal.SIGTERM)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)        # a pending interrupt is raised here, after the TERM
        interrupted = _wait_for(proc, _grace(timeout) + STOP_WAIT_MARGIN_S)
    except BaseException:
        interrupted = True
    try:
        if interrupted or proc.poll() is None:
            _signal_group(proc.pid, signal.SIGQUIT)
            _wait_for(proc, 2 * STOP_WAIT_MARGIN_S)
    finally:
        _signal_group(proc.pid, signal.SIGKILL)
        proc.wait()


def _wait_for(proc: subprocess.Popen[bytes], seconds: float) -> bool:
    """Wait for the end of `proc`; whether an interrupt cut the wait (the end of the time is not one)."""
    try:
        proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return False
    except BaseException:
        return True
    return False


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass        # nothing of the group is left; or only root members are (the `sudo` and what it started): the root watchdog's


class SshRemote:
    """Runs scripts on OCI3 over ssh.  Bodies are written to a file first and executed as a file,
    never as a nested `bash -c` string (see memory: inline quoting stalled a worker for 7 h)."""

    def __init__(self, host: str | None = None, *, scripts_dir: str):
        self.host = current_remote_host() if host is None else host
        self.scripts_dir = confine(scripts_dir, "the remote script directory")

    def run_script(self, *, name: str, body: str, timeout: int | None) -> RemoteResult:
        path = f"{self.scripts_dir}/{name}.sh"
        script, watchdog = _script("_lane_local_user=0\n" + body, timeout)
        put = _ssh(self.host, f"mkdir -p {shlex.quote(self.scripts_dir)} && cat > {shlex.quote(path)}",
                   timeout=60, input_bytes=script.encode("utf-8"))
        if put.rc != 0:
            return put
        started = time.monotonic()
        # Only the local ssh is ours to stop on an exception (subprocess.run kills it); the remote script is bounded by its own
        # watchdog and does not end sooner, so an interrupted controller leaves it to run to that limit.
        command = " ".join([*(shlex.quote(part) for part in watchdog), LC_CTYPE_SHELL_ARG, "bash", shlex.quote(path)])
        result = _ssh(self.host, command, timeout=_local_wait(timeout))
        if timeout is not None and _watchdog_expired(result.rc, started, timeout):
            raise subprocess.TimeoutExpired(name, timeout, output=result.stdout.encode(), stderr=result.stderr.encode())
        return result

    def sha256(self, remote_path: str) -> str | None:
        q = shlex.quote(remote_path)
        cmd = (
            f"if command -v sha256sum >/dev/null 2>&1; then sha256sum {q}; "
            f"elif command -v shasum >/dev/null 2>&1; then shasum -a 256 {q}; "
            f"else {REMOTE_SYSTEM_PY} -c 'import hashlib,sys; from pathlib import Path; "
            f"print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' {q}; fi"
        )
        res = _ssh(self.host, cmd, timeout=600)
        if res.rc != 0 or not res.stdout.strip():
            return None
        return res.stdout.split()[0]

    def put(self, local: Path, remote_path: str) -> None:
        confine(remote_path, "the remote file")
        data = Path(local).read_bytes()
        res = _ssh(self.host, f"mkdir -p {shlex.quote(str(Path(remote_path).parent))} && cat > {shlex.quote(remote_path)}",
                   timeout=900, input_bytes=data)
        if res.rc != 0:
            raise RuntimeError(f"put to {remote_path} failed: rc={res.rc}")

    def get(self, remote_path: str, local: Path) -> None:
        local.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(1, SSH_CONNECT_ATTEMPTS + 1):   # same connection-level retry as _ssh (exit 255 only)
            proc = subprocess.run(["ssh", *SSH_OPTS, self.host, f"cat {shlex.quote(remote_path)}"],
                                  capture_output=True, timeout=900, check=False)   # rc checked below
            if proc.returncode == 0:
                local.write_bytes(proc.stdout)
                return
            if proc.returncode != 255 or attempt == SSH_CONNECT_ATTEMPTS:
                raise RuntimeError(f"get {remote_path} failed: rc={proc.returncode}")
            time.sleep(SSH_RETRY_WAIT_S * attempt)


class LocalRemote:
    """The same remote protocol when the controller runs on the media host itself."""

    def __init__(self, *, scripts_dir: str):
        self.scripts_dir = confine(scripts_dir, "the script directory")

    def uses_sudo(self) -> bool:
        lay = layout()
        env_lay = _env_layout()
        try:
            room: str | None = getattr(lay, "archive_room_dir", None)
        except LayoutError:
            room = None
        return (os.geteuid() == 0 or root_owned(env_lay.env_file("cpa")) or root_owned(lay.work_root)
                or bool(room and any(archive_needs_sudo(path) for path in (room, str(Path(room).parent)))))

    def run_script(self, *, name: str, body: str, timeout: int | None) -> RemoteResult:
        directory = Path(self.scripts_dir)
        directory.mkdir(parents=True, exist_ok=True)
        local = not self.uses_sudo()
        if local and directory.stat().st_uid != os.geteuid():
            return RemoteResult(1, "", f"script directory is not owned by the effective user: {directory}")
        path = directory / f"{name}.sh"
        py = host_system_python(local=local)
        script, watchdog = _script(f"_lane_local_user={int(local)}\n" + body, timeout, system_py=py)
        path.write_text(script, encoding="utf-8")
        started = time.monotonic()
        proc = _run_in_own_group([*watchdog, _local_ctype_state(), "bash", str(path)], timeout, name)
        if timeout is not None and _watchdog_expired(proc.returncode, started, timeout):
            raise subprocess.TimeoutExpired(name, timeout, output=proc.stdout, stderr=proc.stderr)
        return RemoteResult(proc.returncode, proc.stdout.decode("utf-8", "replace"),
                            proc.stderr.decode("utf-8", "replace"))

    def sha256(self, remote_path: str) -> str | None:
        try:
            return sha256_file(Path(remote_path))
        except OSError:
            return None

    @staticmethod
    def _copy(source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and source.is_file() and source.samefile(target):
            return
        shutil.copyfile(source, target)

    def put(self, local: Path, remote_path: str) -> None:
        self._copy(Path(local), Path(confine(remote_path, "the file")))

    def get(self, remote_path: str, local: Path) -> None:
        self._copy(Path(remote_path), Path(local))


def _wire_prompt(prompt_text: str) -> str:
    """The exact heredoc body sent to the remote prompt file, including its final newline."""
    return prompt_text + "\n"


def _decode_cpa_result(*, call_id: str, prompt_text: str, model: str, effort: str,
                       payload: CpaPayload | None, rc: int, elapsed_s: float | None, stderr: str,
                       recovered: bool = False) -> CpaResult:
    """The single OUT_JSON-to-result mapping for ordinary calls and terminal recovery."""
    complete = payload is not None and payload.get("complete") is True
    reason = (None if complete else str(payload.get("reason") or "CPA_INCOMPLETE")) if payload is not None else "NO_OUT_JSON"
    raw_text = payload.get("text") if payload is not None and complete else ""
    response = raw_text if isinstance(raw_text, str) else ""
    ok = complete and bool(response.strip())
    stderr_tail = pfc.redact_secrets("\n".join(stderr.strip().splitlines()[-6:]))[:800]
    safe_reason = None if ok else pfc.redact_secrets(reason or "EMPTY_ANSWER")
    result: CpaResult = {
        "call_id": call_id, "model": model, "effort": effort, "stream": True,
        "rc": 0 if ok else (rc or 1), "complete": ok, "reason": safe_reason,
        "elapsed_s": elapsed_s, "attempts": payload.get("attempts") if payload is not None else None,
        "budget_attempts": payload.get("budget_attempts") if payload is not None else None,
        "http_log": payload.get("http_log", None if recovered else []) if payload is not None else [],
        "usage": payload.get("usage") if payload is not None else None,
        "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
        "response_sha256": hashlib.sha256(response.encode("utf-8")).hexdigest() if response else None,
        "response_text": response,
        "stderr_tail": stderr_tail if ok else f"CPA_NOT_COMPLETE {safe_reason or 'EMPTY_ANSWER'}\n{stderr_tail}"[:800],
    }
    if recovered:
        result["cached"] = True
    if payload is not None and isinstance(agy := payload.get("agy_failure"), dict):
        result["agy_failure"] = agy        # why Antigravity gave nothing before CPA was asked (agy_cli.py via cpa_text.py)
    if payload is not None and isinstance(busy := payload.get("busy_window"), dict):
        result["busy_window"] = busy           # the model's shared busy window acted on this call (cpa_busy_window.py)
    if payload is not None and not ok and isinstance(streak := payload.get("filtered_streak"), int):
        result["filtered_streak"] = streak     # cpa_text.py stopped the tries early: answers held back in a row
    return cast(CpaResult, {**result, **receipt_attribution(cast("JsonMap", payload))}) if payload else result


_READ_CPA_TERMINAL = '''import base64,json,os,sys
from pathlib import Path
out,prompt=map(Path,sys.argv[1:])
try:
    raw=out.read_bytes()
except FileNotFoundError:
    sys.exit(45 if os.path.lexists(out) else 44)
except OSError:
    sys.exit(45)
try:
    wire=prompt.read_bytes()
except OSError:
    sys.exit(45)
print(json.dumps({"out":base64.b64encode(raw).decode("ascii"),"prompt":base64.b64encode(wire).decode("ascii")}))
'''


def is_terminal_answer(payload: object) -> bool:
    """The one test of an OUT_JSON as a terminal answer: the model gave a whole answer with text.  A refusal of the channel or
    the account (HTTP 402/403/429/5xx, a closed channel window, a timeout), an empty answer and an empty file are not: a
    resume asks again for them (cpa_text.py and agy_cli.py apply the same test beside the file)."""
    return pfc.is_terminal_answer(payload)


def recover_cpa_terminal(remote: Remote, *, call_id: str, prompt_text: str, model: str,
                         effort: str, remote_dir: str, max_output_tokens: int = 16000) -> CpaResult | None:
    """Read an existing matching terminal without modifying it; None when there is no terminal answer to reuse (no file, an
    empty file, or a matching record that is not a whole answer, is_terminal_answer): the caller asks again."""
    cdir = f"{remote_dir}/cpa"
    out_path, prompt_path = f"{cdir}/{call_id}.out.json", f"{cdir}/{call_id}.prompt.txt"
    sys_py = host_system_python(local=isinstance(remote, LocalRemote) and not remote.uses_sudo())
    body = (f"{shlex.quote(sys_py)} -c {shlex.quote(_READ_CPA_TERMINAL)} "
            f"{shlex.quote(out_path)} {shlex.quote(prompt_path)}\n")
    result = remote.run_script(name=f"cpa-recover-{call_id}", body=body, timeout=120)
    if result.rc == 44:
        return None
    if result.rc != 0:
        raise RuntimeError(f"focused terminal read failed: rc={result.rc}")
    try:
        envelope = json.loads(result.stdout)
        wire = base64.b64decode(envelope["prompt"], validate=True)
        raw = base64.b64decode(envelope["out"], validate=True)
        if not raw.strip():
            return None
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise ValueError("focused terminal is unreadable") from exc
    expected_wire = _wire_prompt(prompt_text).encode("utf-8")
    if wire != expected_wire:
        raise ValueError("focused terminal prompt bytes differ")
    # cpa_text.py hashes Path.read_text's output, including Python's universal newline handling.
    provider_prompt = wire.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if (not isinstance(payload, dict) or payload.get("prompt_sha256") != hashlib.sha256(provider_prompt.encode()).hexdigest()
            or payload.get("model") != model or payload.get("effort") != effort
            or payload.get("max_output_tokens", 16000) != max_output_tokens or payload.get("stream") is not True):
        raise ValueError("focused terminal request identity differs")
    if not is_terminal_answer(payload):
        return None
    elapsed = payload.get("elapsed_seconds")
    if elapsed is not None and type(elapsed) not in (int, float):
        raise ValueError("focused terminal elapsed time is invalid")
    if payload.get("attempts") is not None and type(payload["attempts"]) is not int:
        raise ValueError("focused terminal attempts are invalid")
    if payload.get("budget_attempts") is not None and type(payload["budget_attempts"]) is not int:
        raise ValueError("focused terminal budget attempts are invalid")
    if payload.get("http_log") is not None and not isinstance(payload["http_log"], list):
        raise ValueError("focused terminal HTTP log is invalid")
    return _decode_cpa_result(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                              payload=cast(CpaPayload, payload), rc=0,
                              elapsed_s=float(elapsed) if elapsed is not None else None, stderr="", recovered=True)


@functools.lru_cache(maxsize=1)
def _load_local_agy_cli() -> ModuleType | None:
    if not AGY_CLI_SCRIPT.is_file():
        return None
    spec = importlib.util.spec_from_file_location("manual_lane_agy_cli", AGY_CLI_SCRIPT)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _supports_agy_cli(model: str, effort: str) -> bool:
    return pfc.agy_usable(_load_local_agy_cli(), model, effort,
                          enabled=os.environ.get("MANUAL_LANE_AGY_FIRST", "1").strip() != "0")


class SshCpaJudge:
    """CPA text judge on OCI3.  Same client as the lidousha title judge (cpa_text.py): /responses,
    gpt-6.2-sol, effort medium, stream on.  The root wrapper (root_script) loads cpa.env inside the script; the key
    is never printed.  Streaming avoids the 524 that non-streaming high-effort calls hit (10-31 diagnosis)."""

    def __init__(self, remote: Remote):
        self.remote = remote

    def ask(self, *, call_id: str, prompt_text: str, model: str = CPA_JUDGE_MODEL,
            effort: str = CPA_JUDGE_EFFORT, remote_dir: str, tries: int = CPA_TEXT_TRIES,
            max_output_tokens: int | None = None, cache_key: str | None = None, json_object: bool = False,
            source: Mapping[str, str] | None = None, images: Sequence[Mapping[str, str]] | None = None) -> CpaResult:
        """`json_object`: the answer is one JSON object, so the request asks for the provider's JSON mode (the format is
        response_format.JSON_OBJECT, the one structured_output.openai_format sends on every other CPA transport).  It reaches the CPA client only; Antigravity
        (agy_cli.py) has no format constraint on this route and the caller's own reading and re-asking cover it.
        `source`: where the call came from (cid); journal metadata only, never part of the request identity."""
        from ..prompt_material_hash import prompt_material_sha256
        from ..response_format import JSON_OBJECT, guard_json_object

        cdir = f"{remote_dir}/cpa"
        prompt_path = f"{cdir}/{call_id}.prompt.txt"
        out_path = f"{cdir}/{call_id}.out.json"
        history_dir = f"{cdir}/history"
        journal_dir = layout().cpa_journal_dir
        client_path = f"{cdir}/{call_id}/cpa_text.py"
        agy_client_path = f"{cdir}/{call_id}/agy_cli.py"
        material_hash = cast(Callable[[str], str], prompt_material_sha256)(prompt_text)
        identity = [call_id, model, effort, material_hash]
        if max_output_tokens is not None:
            identity.append(f"max_output_tokens={max_output_tokens}")
        response_format = guard_json_object(dict(JSON_OBJECT), _wire_prompt(prompt_text)) if json_object else None
        if json_object and response_format is None:
            raise ValueError("JSON_MODE_NEEDS_THE_WORD_JSON_IN_THE_PROMPT")   # the provider refuses json_object without it
        if response_format:
            identity.append(f"response_format={json.dumps(response_format, sort_keys=True)}")
        images_arg, images_heredoc = "", ""
        if images:
            img_rows = [{"label": str(i.get("label") or ""), "path": str(i["remote_path"]), "sha256": str(i.get("sha256") or "")} for i in images]
            identity.append(f"images={[r['sha256'] for r in img_rows]}")
            images_path = f"{cdir}/{call_id}.images.json"
            images_arg = f" --images-json {shlex.quote(images_path)}"
            images_heredoc = f"cat > {shlex.quote(images_path)} <<'MANUAL_LANE_IMAGES_EOF'\n{json.dumps(img_rows, ensure_ascii=False)}\nMANUAL_LANE_IMAGES_EOF\n"
        request_id = hashlib.sha256(json.dumps(identity,
                                               ensure_ascii=False).encode()).hexdigest()
        token_arg = f" --max-tokens {shlex.quote(str(max_output_tokens))}" if max_output_tokens is not None else ""
        cache_arg = f" --cache-key {shlex.quote(cache_key)}" if cache_key else ""
        format_arg = f" --response-format {shlex.quote(json.dumps(response_format))}" if response_format else ""
        # Where the record came from, for whoever reads the journal later: metadata only, never part of the request identity.
        origin = json.dumps({k: v for k, v in {"task_dir": bound_task_dir(), "call_id": call_id, **(source or {})}.items() if v},
                            ensure_ascii=False, sort_keys=True)
        source_arg = f" --source {shlex.quote(origin)}"
        self.remote.put(CPA_TEXT_SCRIPT, client_path)
        self.remote.put(FAILURE_CLASS_SCRIPT, f"{cdir}/{call_id}/provider_failure_class.py")
        self.remote.put(BUSY_WINDOW_SCRIPT, f"{cdir}/{call_id}/cpa_busy_window.py")
        self.remote.put(QUALITY_FEEDBACK_SCRIPT, f"{cdir}/{call_id}/cpa_quality_feedback.py")
        is_local = isinstance(self.remote, LocalRemote) and not self.remote.uses_sudo()
        sys_py = host_system_python(local=is_local)
        cpa_cmd = (f"{shlex.quote(sys_py)} -B {shlex.quote(client_path)} {shlex.quote(prompt_path)} "
                   f"{shlex.quote(out_path)} --model {shlex.quote(model)} --effort {shlex.quote(effort)} "
                   f"--tries {tries}{token_arg}{cache_arg}{format_arg}{images_arg} --stream --route-salt {shlex.quote(PurePosixPath(remote_dir).name)} --journal-dir {shlex.quote(journal_dir)} --logical-id {request_id}{source_arg}")
        cpa_step = root_script(cpa_cmd.replace("'", "'\\''"), env=["cpa"], owned=shlex.quote(out_path), local_python=sys_py)
        agy_cmd = None
        if _supports_agy_cli(model, effort):
            self.remote.put(AGY_CLI_SCRIPT, agy_client_path)
            agy_cmd = (f"MANUAL_LANE_AGY_FIRST=1 {shlex.quote(sys_py)} -B {shlex.quote(agy_client_path)} text "
                       f"{shlex.quote(prompt_path)} {shlex.quote(out_path)} --model {shlex.quote(model)} "
                       f"--effort {shlex.quote(effort)}{token_arg}{images_arg} --journal-dir {shlex.quote(journal_dir)} "
                       f"--logical-id {request_id}{source_arg}")
        dispatch_block = pfc.agy_then_cpa_shell(agy_cmd, cpa_step)      # Antigravity first, CPA only when it fails: one definition
        hash_prompt = shlex.join([sys_py, "-I", "-c",
                                  "import hashlib, sys; from pathlib import Path; print(hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest())",
                                  prompt_path])
        body = (
            f"mkdir -p {shlex.quote(cdir)}\n"
            f"mkdir -p {shlex.quote(history_dir)}\n"
            f"if [ -f {shlex.quote(prompt_path)} ]; then psha=$({hash_prompt}); "
            f"cp -n {shlex.quote(prompt_path)} {shlex.quote(history_dir)}/{shlex.quote(call_id)}.prompt.$psha.txt; fi\n"
            f"cat > {shlex.quote(prompt_path)} <<'MANUAL_LANE_PROMPT_EOF'\n{_wire_prompt(prompt_text)}MANUAL_LANE_PROMPT_EOF\n"
            + images_heredoc + dispatch_block
        )
        t0 = time.time()
        # The client limits idle reads per attempt; do not kill a stream which is still making progress.
        res = self.remote.run_script(name=f"cpa-{call_id}", body=body, timeout=None)
        elapsed = round(time.time() - t0, 1)
        proc = self.remote.run_script(name=f"cpa-read-{call_id}", body=f"cat {shlex.quote(out_path)}\n", timeout=120)
        payload = cast(CpaPayload, json.loads(proc.stdout)) if proc.rc == 0 and proc.stdout.strip() else None
        wire = _wire_prompt(prompt_text).replace("\r\n", "\n").replace("\r", "\n")
        if payload is not None and (payload.get("prompt_sha256") != hashlib.sha256(wire.encode()).hexdigest()
                                    or payload.get("model") != model or payload.get("effort") != effort
                                    or payload.get("max_output_tokens", 16000) !=
                                    (max_output_tokens if max_output_tokens is not None else 16000)
                                    or payload.get("stream") is not True):
            payload = None
            res = RemoteResult(res.rc or 1, res.stdout, "CPA_RESULT_IDENTITY_MISMATCH")
        return _decode_cpa_result(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                                  payload=payload, rc=res.rc, elapsed_s=elapsed, stderr=res.stderr,
                                  recovered="REUSED terminal answer" in res.stdout)


class DanmakuSource:
    """Reads the recording's danmaku XML from the recording archive (read-only cat over ssh).  Returns the raw bytes."""

    def __init__(self, host: str | None = None):
        self.host = layout().danmaku_host if host is None else host

    def fetch(self, remote_path: str) -> bytes:
        proc = subprocess.run(["ssh", *SSH_OPTS, self.host, f"cat {shlex.quote(remote_path)}"],
                              capture_output=True, timeout=600, check=False)   # rc checked below
        if proc.returncode != 0:
            raise RuntimeError(f"danmaku fetch failed: rc={proc.returncode}")
        return proc.stdout

    def names(self, remote_dir: str) -> list[str]:
        """The XML files of one recording date (one live session), by name."""
        proc = subprocess.run(["ssh", *SSH_OPTS, self.host, f"ls -1 {shlex.quote(remote_dir)}"],
                              capture_output=True, timeout=600, check=False)   # rc checked below
        if proc.returncode != 0:
            raise RuntimeError(f"danmaku listing failed: rc={proc.returncode}")
        return [n for n in proc.stdout.decode("utf-8").splitlines() if n.endswith(".xml")]
