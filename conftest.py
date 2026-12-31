"""Pytest 密闭性守卫：单测永不真打 LLM 网络。

套件的承诺是"无凭据/无网络可跑、LLM 边界全部 mock"。这个承诺以前只在
无凭据机器上偶然成立：开发机 shell 若带着真实 CPA 凭据，mock 打在死
seam 上的测试会静默走真网络"变绿"——每次全量套件都在真烧配额，且测
试结果取决于远端模型。这里把真实 CPA 命令通道在 pytest 进程内机械封
死：任何测试打到它都显式失败，而不是花钱变绿。

需要 LLM 输出的测试请 monkeypatch 使用方模块自己的 llm-call builder
（例如 ``pipeline._build_final_review_llm_call``）；patch
``build_llm_call`` 只对"该模块自己调用自己这个名字"的 seam 有效。

（direct transport 无生产调用点，其单测在 urlopen 层 mock，不在此拦。）
"""

import functools
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# What the shell gave, before this file pins anything of its own: `suite_environ` (below) is the difference.
_SHELL_ENV = dict(os.environ)

# 套件以默认 profile 为基准（README/AGENTS 的跑测前提）：机械兜底，防 shell
# 里带着 AUTOSLICE_PROFILE 时整套件换 profile。profile 在 import 时读取，
# 必须在任何测试模块导入前清掉。
os.environ.pop("AUTOSLICE_PROFILE", None)


def _grouped_by_directory(args: list[str]) -> list[str]:
    """命令行上的测试路径按所在目录归拢（目录首次出现的先后不变，组内顺序不变）。

    pytest 9：同一目录的文件被别的目录的文件隔开时（a/x.py b/y.py a/z.py），后一组
    a/z.py 拿不到 a/conftest.py 的夹具——包括 autouse 的隔离夹具（例如
    tests/manual_lane/conftest.py 的“不写主机共享资产”“不真等限流”）。测试因此
    走生产默认路径：轻则假失败，重则碰到真东西。CI 的定向清单常是这种顺序。"""
    groups: dict[str, list[str]] = {}
    for arg in args:
        path = Path(arg.split("::", 1)[0])
        key = str(path if path.is_dir() else path.parent)
        groups.setdefault(key, []).append(arg)
    return [arg for group in groups.values() for arg in group]


def pytest_configure(config):
    config.args[:] = _grouped_by_directory(list(config.args))


# Cross-file leaks of process state made a test's result depend on which file ran before it in the same shard
# (an exporter call left a synthetic src/ on sys.path and later spawned children could not import
# src.autoslice; a lazily imported module froze a test fake into its from-import).
# - sys.path and the working directory are process state the suite shares: after each test file, once every fixture
#   (monkeypatch included) has torn down, they are put back as the file found them. Media-host scripts the tests load
#   into this process put their own directory on the path, as they do in their own process (assets/manual_lane/remote).
# - A src module that still holds a function defined under tests/ cannot be put back: that is reported, at the file
#   that left it, and fixed where the binding is made (call the seam through its module, not a from-import).
_ROOT = Path(__file__).resolve().parent
_TESTS_DIR, _SRC_DIR = str(_ROOT / "tests") + os.sep, str(_ROOT / "src") + os.sep
_FILE_STATE: dict = {}
_REPORTED_FAKES: set = set()


@functools.lru_cache(maxsize=None)
def _real(path: str) -> str:
    return os.path.realpath(path)


def _test_code_bound_in_src() -> set:
    """Functions defined under tests/ held by a real src module (one loaded from src/, not a test's own copy)."""
    found = set()
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None) if name.startswith("src.") else None
        if not file or not _real(file).startswith(_SRC_DIR):
            continue
        for attr, value in list(vars(module).items()):
            code = getattr(value, "__code__", None)
            if code is not None and _real(code.co_filename).startswith(_TESTS_DIR):
                found.add(f"{name}.{attr} -> {Path(code.co_filename).name}:{code.co_firstlineno}")
    return found


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    if _FILE_STATE.get("path") != item.path:
        _FILE_STATE.update(path=item.path, sys_path=list(sys.path), cwd=os.getcwd())
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    result = yield
    if nextitem is not None and nextitem.path == item.path:
        return result
    sys.path[:] = _FILE_STATE["sys_path"]
    os.chdir(_FILE_STATE["cwd"])
    fakes = _test_code_bound_in_src() - _REPORTED_FAKES
    if fakes:
        _REPORTED_FAKES.update(fakes)
        raise AssertionError(f"{item.path.relative_to(_ROOT)} left test code bound in src modules (a fake outliving "
                             f"its patch, e.g. frozen by a from-import made inside the patch): {sorted(fakes)[:10]}")
    return result


@pytest.fixture
def legacy_gemini_transport(monkeypatch):
    """Legacy argv/key-ladder tests explicitly exercise the emergency OFF path.

    Default-on and exception routing are exercised without this fixture in
    test_cpa_gemini_defaults.py and the native client contract tests.
    """
    monkeypatch.setenv("AUTOSLICE_CPA_GEMINI_ENABLED", "0")


@pytest.fixture(autouse=True)
def _never_real_cpa_gemini(monkeypatch):
    """A default-on transport must still require an explicit fake in unit tests."""
    from src.autoslice import cpa_gemini_client
    def forbidden(*args, **kwargs):
        pytest.fail("TEST_HERMETIC_CPA_GEMINI_BLOCKED: inject the native HTTP boundary")
    monkeypatch.setattr(cpa_gemini_client, "_open", forbidden)


@pytest.fixture(scope="session")
def _new_isolated_dir(tmp_path_factory):
    """Keep per-test host data outside tmp_path without numbering thousands of siblings there.

    pytest scans its base directory for every numbered mktemp. Only register the
    parent once per worker. Each call still atomically creates a fresh directory.
    """
    parent = tmp_path_factory.mktemp("isolation")

    def create(prefix):
        return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))

    return create


@pytest.fixture(autouse=True)
def _channel_windows_in_tmp(monkeypatch, _new_isolated_dir):
    """A refusal window (provider_failure_class.open_window) is read by every later call on the host: a test's window must
    neither land in the host's shared directory nor leak into the next test."""
    from src.autoslice.provider_failure_class import WINDOW_DIR_ENV
    monkeypatch.setenv(WINDOW_DIR_ENV, str(_new_isolated_dir("channel-windows")))


@pytest.fixture(autouse=True)
def _never_real_bilibili_dynamics(monkeypatch):
    """The Bilibili dynamics reader (manual_lane/dynamics_feed: step 6 and the news crawler) is a network read; a test
    that needs it gives its own `_get`."""
    from src.autoslice.manual_lane import dynamics_feed

    def forbidden(*args, **kwargs):
        pytest.fail("TEST_HERMETIC_BILIBILI_DYNAMICS_BLOCKED: give dynamics_feed._get or the reader a fake")
    monkeypatch.setattr(dynamics_feed, "_get", forbidden)


@pytest.fixture(scope="session", autouse=True)
def _never_production_runtime():
    """仅阻断真实生产根，保留临时 canonical 根的模拟回退。"""
    from src.autoslice import provider_slots

    production = Path("/opt/bilive/autoslice").resolve()
    original = provider_slots.configured_runtime_root

    def guarded_runtime_root():
        root = original()
        if root is not None:
            resolved = root.resolve()
            if resolved == production or production in resolved.parents:
                if not os.environ.get("AUTOSLICE_BASE"):
                    return None
                pytest.fail(
                    "TEST_PRODUCTION_RUNTIME_BLOCKED: configured_runtime_root() "
                    f"resolved to production runtime {root}",
                    pytrace=False,
                )
        return root

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(provider_slots, "configured_runtime_root", guarded_runtime_root)
        yield




# Everything this file pins in the environment lives in one directory of the session, made by pytest's own numbered-directory
# machinery (`<tmp>/pytest-of-<user>/pytest-N`: pytest keeps the last three and removes the older ones, a killed session's
# too).  Nothing is made in the system temp directory by itself, where a session that dies without running its exit handlers
# leaves it for good.  It is made here, at import, not in pytest_configure: pytest loads the conftest.py of a directory named
# on the command line (tests/manual_lane/...) before pytest_configure runs, that file imports src, and the lane's layout
# constants are read at import -- the environment must stand before the first src import, however pytest was started.
# The session root is a pytest-xdist worker's or a nested pytest's too: the first process makes it, the others (they inherit
# AUTOSLICE_TEST_LANE_HOST) take its parent directory.
_LANE_HOST_VAR = "AUTOSLICE_TEST_LANE_HOST"     # the session's lane host root, <session root>/lane-host


def _session_root() -> Path:
    if os.environ.get(_LANE_HOST_VAR):
        return Path(os.environ[_LANE_HOST_VAR]).parent
    from _pytest.tmpdir import TempPathFactory

    return TempPathFactory(None, 3, "all", lambda *_a, **_k: None, _ispytest=True).getbasetemp().resolve()


_SESSION_ROOT = _session_root()
# the process's default temp directory (mkdtemp/TemporaryDirectory/gettempdir of a test, the code under test, its children)
(_SESSION_ROOT / "tmp").mkdir(exist_ok=True)
tempfile.tempdir = os.environ["TMPDIR"] = str(_SESSION_ROOT / "tmp")


def _absent_default_base() -> str:
    """A path that does not exist and cannot be made (it lies in a read-only empty directory of the session root)."""
    holder = _SESSION_ROOT / "default-base"
    if not holder.exists():
        holder.mkdir()
        holder.chmod(0o555)
    return str(holder / "absent")


# 代码在 AUTOSLICE_BASE 未设置时落到的默认根（src/autoslice/base_default.py，唯一定义）。生产是
# /opt/bilive/autoslice：开发机上没有，生产主机上有——在那台主机上跑的测试读到了生产的运行时出版
# 登记、回执和锁文件（全量 80 多个失败）。这里在任何测试模块导入之前把它指到一个不存在、
# 也建不出来的路径（有的模块在导入时就算好默认根）：和开发机上的 /opt/bilive/autoslice 一样——不是“空目录”，
# 有的代码见到默认根存在就往里写，见到不存在才走临时根的回退。
os.environ["AUTOSLICE_DEFAULT_BASE"] = _absent_default_base()
# Isolate runtime_gc subprocess CLI invocations from real repo host profiles (e.g. OCI3 /home/user/.../work);
# temp deployed profiles under <base>/current/repo/profiles remain active.
os.environ.setdefault("AUTOSLICE_RUNTIME_GC_DISABLE_HOST_PROFILES", "1")


# ---- The lane's host paths in tests (brief I,) -------------------------------------------------------------
# Incident: on 12-05 OCI3's CI candidate tree wrote <the media host's production work root>/speaker-v8/clip-chunks (the production work
# root): tests/manual_lane/test_redo_recut_subtitles.py runs speaker_v8_run.sh through a real LocalRemote in the workdir
# layout().speaker_v8_root names, and layout() read the profile's production paths.  The relation (one definition,
# here): in a test process every host path the lane's layout() yields -- work_root and what derives from it
# (speaker_v8_root, cpa_journal_dir, free_asr_state_dir, session roots, assets), the profile's host paths (speaker_v8.*,
# autoslice_base, danmaku/recordings/archive roots) -- comes from fixture values under a temporary root, import-time
# constants included; and a test that still touches a production root fails.  The guard is below, in this file only.
_LANE_SPEAKER_KEYS = {"CODE_DIR": "", "PYTHON": "venv/bin/python", "MODEL": "model/campp", "SCORE": "score_oci3.py"}


# The title-cover skill (brief skill-path-hermetic,): the lane reads it from layout().cover_skill_scripts, which the
# profile writes relative to the code version (the deployment layout); a development tree has no skill beside it.  The tests'
# skill is the commit config/title_skill_source.json pins, materialised from the agent-toolkit repository under the session's
# temporary root (tests/title_skill_pin.py: the one definition; none = a tree that pins nothing keeps the profile's own).
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))
try:
    import title_skill_pin
except ModuleNotFoundError:
    title_skill_pin = None  # minimal test directory without tests/title_skill_pin.py

_TITLE_SKILL_VAR = "MANUAL_LANE_COVER_SKILL_SCRIPTS"


def _lane_host_env(work_root: Path, frozen: Path) -> dict:
    """MANUAL_LANE_<KEY> (layout.py: the environment overrides the profile) -> fixture value; None = unset.  `work_root`
    is the test's (everything that is written or replayed lives under it), `frozen` the session's read-only side (the
    frozen v8 workspace, the deployed runtime base, the archive): those paths are also fixed at import time."""
    v8 = frozen / "speaker-env" / "v8"
    env: dict = {
        "MANUAL_LANE_WORK_ROOT": str(work_root),
        "MANUAL_LANE_AUTOSLICE_BASE": str(frozen / "autoslice"),
        "MANUAL_LANE_DANMAKU_ROOT": str(work_root / "recordings-direct"),
        "MANUAL_LANE_RECORDINGS_DIRECT_ROOT": str(work_root / "recordings-direct"),
        "MANUAL_LANE_ARCHIVE_ROOT": str(frozen / "archive"),
        "MANUAL_LANE_INTRO_DIR": None, "MANUAL_LANE_COVER_FONT": None, "MANUAL_LANE_PEOPLE_DIR": None,   # derived from work_root
    }
    env[_TITLE_SKILL_VAR] = str(_TITLE_SKILL_SCRIPTS) if _TITLE_SKILL_SCRIPTS else None
    for key, rel in _LANE_SPEAKER_KEYS.items():
        env[f"MANUAL_LANE_SPEAKER_V8_{key}"] = str(v8 / rel) if rel else str(v8)
    env.update({name: None for name in os.environ if name.startswith("SPEAKER_V8_")})     # what the shell tools read directly
    return env


_LANE_FROZEN = _SESSION_ROOT / "lane-host"
_LANE_FROZEN.mkdir(exist_ok=True)
os.environ[_LANE_HOST_VAR] = str(_LANE_FROZEN)
_TITLE_SKILL_SCRIPTS, _TITLE_SKILL_WHY = (
    title_skill_pin.session_scripts(_LANE_FROZEN) if title_skill_pin is not None else (None, "")
)
# before any test module is imported: modules that read layout() at import (adapters, step4_speaker, step6_cover ...)
for _name, _value in _lane_host_env(_LANE_FROZEN / "manual-work", _LANE_FROZEN).items():
    if _value is None:
        os.environ.pop(_name, None)
    else:
        os.environ[_name] = _value
# A pytest-xdist worker or a nested pytest was handed the session's pins by its parent: they are the suite's, not the shell's
# (`suite_environ` is the difference from the shell's).
if _SHELL_ENV.get(_LANE_HOST_VAR):
    for _name in ("AUTOSLICE_DEFAULT_BASE", "AUTOSLICE_RUNTIME_GC_DISABLE_HOST_PROFILES", "TMPDIR", _LANE_HOST_VAR,
                  *(n for n, v in _lane_host_env(_LANE_FROZEN / "manual-work", _LANE_FROZEN).items() if v is not None)):
        _SHELL_ENV.pop(_name, None)

# state of the guard; the audit hook cannot be removed, so it is installed once per process and reads this
_GUARD = getattr(sys, "_autoslice_production_guard", None)
if _GUARD is None:
    _GUARD = sys._autoslice_production_guard = {"on": False, "roots": (), "hits": []}

_PATH_ARGS = {"os.mkdir": (0,), "os.rmdir": (0,), "os.remove": (0,), "os.rename": (0, 1), "os.symlink": (1,), "os.link": (1,),
              "os.truncate": (0,), "os.chmod": (0,), "os.utime": (0,), "shutil.copyfile": (1,), "shutil.move": (0, 1),
              "shutil.rmtree": (0,)}
_RUN_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


@functools.lru_cache(maxsize=1)
def _production_roots() -> tuple:
    """The production host roots of the default profile (manual_lane.json, the recorder topology) and the registered
    production root under which a frozen runtime dependency lives."""
    from src.autoslice.manual_lane import layout as layout_mod

    doc = layout_mod._read_doc(os.environ, None)
    topology = json.loads(layout_mod.TOPOLOGY_FILE.read_text(encoding="utf-8"))
    raw = [doc.get(k) for k in ("work_root", "autoslice_base", "danmaku_root", "recordings_direct_root")]
    raw += [topology.get("archive_root"), layout_mod.PRODUCTION_HOST_ROOT]
    return tuple(sorted({os.path.normpath(r) for r in raw
                         if isinstance(r, str) and r.startswith("/") and os.path.normpath(r) != "/"}))


def _under_root(path, roots) -> str | None:
    try:
        text = os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None                                  # a file descriptor, None ...
    return next((r for r in roots if text == r or text.startswith(r + "/")), None)


def _mentions_root(text: str, roots) -> str | None:
    return next((r for r in roots if re.search(r"(?<![\w./-])" + re.escape(r) + r"(?![\w.-])", text)), None)


def _production_touch(event: str, args, roots) -> str | None:
    """What a test just did to a production root, in words; None = nothing (a read, or elsewhere).  Writes in process
    (the audit events), and a command handed to a real executor: a word of it that is a path in a production root (also
    after `--option=`), or its cwd.  Text inlined into `bash -c` is not judged (a test may run a piece of a deploy
    script that only mentions the root); a script the lane hands to its real shell is judged by its body, in
    LocalRemote.run_script below: the body is what names the directories."""
    if event == "open":
        path, flags = args[0], args[2] if len(args) > 2 and isinstance(args[2], int) else 0
        return f"open for writing {path}" if flags & _WRITE_FLAGS and _under_root(path, roots) else None
    if event in _PATH_ARGS:
        hit = next((args[i] for i in _PATH_ARGS[event] if i < len(args) and _under_root(args[i], roots)), None)
        return f"{event} {hit}" if hit is not None else None
    if event not in _RUN_EVENTS:
        return None
    words = [os.fsdecode(w) for w in args[:1] if isinstance(w, (str, bytes, os.PathLike))]
    for item in args[1:]:
        words += [os.fsdecode(w) for w in (item if isinstance(item, (list, tuple)) else [item])
                  if isinstance(w, (str, bytes, os.PathLike))]
    for word in words:
        for part in (word, word.partition("=")[2]):
            if part.startswith("/") and (root := _under_root(part, roots)) is not None:
                return f"{event} runs a command that names {root}: {word[:120]}"
    return None


def _audit(event, args):
    if _GUARD["on"] and (found := _production_touch(event, args, _GUARD["roots"])) is not None:
        _GUARD["hits"].append(found)
        raise PermissionError(f"TEST_PRODUCTION_ROOT_BLOCKED: {found}")


if not getattr(sys, "_autoslice_production_guard_installed", False):
    sys.addaudithook(_audit)
    sys._autoslice_production_guard_installed = True


def _layout_off_production(lay, roots) -> list:
    """The host paths of a resolved Layout that lie in a production root: `field=value`."""
    paths = {k: getattr(lay, k) for k in ("work_root", "host_shared_root", "autoslice_base", "danmaku_root",
                                          "recordings_direct_root", "archive_root", "intro_dir", "cover_font", "people_dir")}
    paths.update({f"speaker_v8.{k}": v for k, v in lay.speaker_v8.items()})
    return [f"{k}={v}" for k, v in paths.items() if v and _under_root(v, roots)]


_LANE_REAL: dict = {}   # what _lane_host_in_the_test_tmp_root replaces, kept as it was before any test ran


@pytest.fixture
def real_production_root(_lane_host_in_the_test_tmp_root, monkeypatch):
    """Opt-in: the lane's real production-root relation (layout._production_root: the profile's work_root when it
    exists on this host), which every other test runs without. For tests that build a simulated production root
    under tmp_path and judge paths against it. The one way back to it: a test that imported the function itself got
    whichever object was bound at its import, the real one or the suite's stand-in, depending on test order."""
    from src.autoslice.manual_lane import layout as layout_mod

    monkeypatch.setattr(layout_mod, "_production_root", _LANE_REAL["production_root"])
    layout_mod.layout.cache_clear()


@pytest.fixture(autouse=True)
def _lane_host_in_the_test_tmp_root(_new_isolated_dir, monkeypatch):
    """Every test: the lane's layout() work_root is a directory of its own and every host path of the layout a fixture
    value (see the block comment above); no production root on this host (a run on a task directory outside it would
    re-root the work root on the media host, and the suite must not depend on which host it runs on); the binding of a
    task is dropped after the test (test_work_root_isolation puts a production root back)."""
    from src.autoslice.manual_lane import adapters, layout as layout_mod

    host = _new_isolated_dir("lane-host")
    for name, value in _lane_host_env(host / "manual-work", _LANE_FROZEN).items():
        monkeypatch.delenv(name, raising=False) if value is None else monkeypatch.setenv(name, value)
    _LANE_REAL.setdefault("production_root", layout_mod._production_root)
    monkeypatch.setattr(layout_mod, "_production_root", lambda doc: None)
    layout_mod.layout.cache_clear()
    _GUARD.update(roots=_production_roots(), hits=[], on=True)
    real_run_script = adapters.LocalRemote.run_script

    def guarded_run_script(self, *, name, body, timeout):
        """The lane's real shell: a script that names a production root is not run (LocalRemote and its subclasses)."""
        if (root := _mentions_root(body, _GUARD["roots"])) is not None and _GUARD["on"]:
            _GUARD["hits"].append(f"LocalRemote.run_script {name} names {root}")
            raise PermissionError(f"TEST_PRODUCTION_ROOT_BLOCKED: LocalRemote.run_script {name} names {root}")
        return real_run_script(self, name=name, body=body, timeout=timeout)
    monkeypatch.setattr(adapters.LocalRemote, "run_script", guarded_run_script)
    yield
    _GUARD["on"] = False
    layout_mod.unbind_task_work_root()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """A test that reached for the title-cover skill when this machine cannot materialise the pinned commit (no agent-toolkit
    repository, or the commit is not in it) is skipped, with the reason -- not a FileNotFoundError on the path configured for
    an unavailable skill.  Only a failure that names that path counts; any other failure stays one."""
    report = yield
    if _TITLE_SKILL_WHY and report.failed and str(_TITLE_SKILL_SCRIPTS.parent) in report.longreprtext:
        report.outcome = "skipped"
        report.longrepr = (str(item.path), item.location[1] or 0, "Skipped: " + _TITLE_SKILL_WHY)
    return report


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    """The guard's verdict, as a failure of the test itself: a production root was touched (the hook also refused it),
    or the layout the test's code resolved names one."""
    result = yield
    if _GUARD["on"]:
        from src.autoslice.manual_lane import layout as layout_mod

        found = list(_GUARD["hits"])
        if layout_mod.layout.cache_info().currsize:
            found += [f"layout() {x}" for x in _layout_off_production(layout_mod.layout(), _GUARD["roots"])]
        if found:
            pytest.fail("TEST_PRODUCTION_ROOT_TOUCHED (conftest, brief I 2026-12-05): " + "; ".join(found), pytrace=False)
    return result


@pytest.fixture(autouse=True)
def _hermetic_autoslice_base(monkeypatch):
    """磁盘密闭：逐测试清掉 ambient AUTOSLICE_BASE，并保证默认根仍是上面那个不存在的路径。

    内容寻址裁决缓存按 env 根在调用时落盘：shell 带着可写 AUTOSLICE_BASE 跑套件时用例互吃缓存
    （实测 11 红）。套件的作者基线是“未设置 base＝缓存关、不落盘”——设成任何目录（哪怕只读）都会
    打开那些分支（实测：只读根让请求生命周期去建 cache 目录而失败）。所以 base 仍然删掉，
    落到的默认根由上面那一行管；需要缓存行为或别的根的测试自己 setenv 一个 tmp 根。
    """

    monkeypatch.delenv("AUTOSLICE_BASE", raising=False)
    monkeypatch.setenv("AUTOSLICE_DEFAULT_BASE", os.environ["AUTOSLICE_DEFAULT_BASE"])


@pytest.fixture(autouse=True)
def _isolate_runtime_gc_host_profiles():
    """Isolate ``runtime_gc.collect()`` / ``main()`` from real repo host work_roots during tests.

    Uses a dedicated ``pytest.MonkeyPatch.context()`` instead of sharing the test function's
    ``monkeypatch`` fixture so test-local ``monkeypatch.undo()`` calls cannot strip host isolation
    on a production Linux host where ``<the media host's production work root>/lane/task/state`` exists on disk.
    Direct calls to ``layout.configured_host_paths()`` remain untouched, temp deployed profiles
    under ``<base>/current/repo/profiles`` are still read, and tests exercising manual-work GC
    pass ``configured=frozenset({str(work)})`` explicitly.
    """
    from src.autoslice import runtime_gc as gc
    from src.autoslice.manual_lane import layout as layout_mod

    real_configured = layout_mod.configured_host_paths

    def _scoped_configured(profiles_root: Path | None = None) -> frozenset[str]:
        if profiles_root is None:
            return frozenset()
        return real_configured(profiles_root)

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("AUTOSLICE_RUNTIME_GC_DISABLE_HOST_PROFILES", "1")
        patch.setattr(gc, "configured_host_paths", _scoped_configured)
        yield


@pytest.fixture
def suite_environ():
    """The variables this suite pins for isolation, as they stand in the test (set or changed since the shell gave its
    environment): the lane's host paths (MANUAL_LANE_*), the default base, the channel-window directory, the agy stubs ...
    -- whatever this file and tests/manual_lane/conftest.py set, so a new one is in it without a second list.  A fixture that
    replaces or empties os.environ (to hide the shell's credentials) starts from this, not from {}: without it layout()
    falls back to the profile's production paths (TEST_PRODUCTION_ROOT_TOUCHED,, tests/test_no_dead_imports.py)."""
    return {name: value for name, value in os.environ.items() if _SHELL_ENV.get(name) != value}


# 回归评测 worker/run_package 按 CLI 进程语义直接写
# os.environ（scripts/subtitle_regression_eval.py）。
# 测试在同一进程调用它们时，这些值会漏给后续用例：实测漏出的
# AUTOSLICE_FINAL_REVIEW_RUNTIME_ROOT 让 final_review / meaning_policy 用例按
# 顺序变红。逐测试恢复调用前的原值（含 ambient 值），不改 CLI 行为，也不改
# 任何单个用例自己看到的环境。
_PROCESS_SCOPED_EVALUATOR_ENV = (
    "AUTOSLICE_FINAL_REVIEW_RUNTIME_ROOT",
    "AUTOSLICE_CPA_ARCHIVE_TEXT_EXCHANGES",
    "AUTOSLICE_CPA_USAGE_FILE",
)

# The old runner (scripts/session_autoslice.py) applies the selected channel to os.environ
# when it is imported, i.e. while tests are collected; a later subprocess started with
# AUTOSLICE_PROFILE=sumi then still read lidousha through the leaked manifest variables.
# Each test starts from the values the shell gave, captured before collection.
_PROFILE_ENV = (
    "AUTOSLICE_PROFILE",
    "AUTOSLICE_PROFILE_BINDING",
    "AUTOSLICE_PROFILE_MANIFEST",
    "AUTOSLICE_PROFILE_MANIFEST_SNAPSHOT",
)
_PROFILE_ENV_AT_START = {name: os.environ.get(name) for name in _PROFILE_ENV}


@pytest.fixture(autouse=True)
def _profile_env_as_the_shell_gave_it(monkeypatch):
    for name, value in _PROFILE_ENV_AT_START.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


@pytest.fixture(autouse=True)
def _restore_process_scoped_evaluator_env():
    saved = {name: os.environ.get(name) for name in _PROCESS_SCOPED_EVALUATOR_ENV}
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


from src.autoslice import llm_client as _llm_client

# conftest.py is executed a second time by tests/test_pytest_arg_grouping.py (to reach _grouped_by_directory);
# take the real channel through `.real` so the second run does not record the first guard as the real one
_REAL_CALL_COMMAND = getattr(_llm_client._call_command, "real", _llm_client._call_command)


def _hermetic_call_command(prompt, config):
    if "llm_via_cpa.sh" in (getattr(config, "command_template", "") or ""):
        raise _llm_client.LlmCallError(
            "TEST_HERMETIC_LLM_BLOCKED: pytest 内禁止真实 CPA 通道；"
            "请 monkeypatch 该 stage 的 llm-call builder"
        )
    return _REAL_CALL_COMMAND(prompt, config)


# a test of the channel itself takes the real one from here; `from conftest import ...` finds whichever
# directory's conftest was imported last (tests/manual_lane has one too)
_hermetic_call_command.real = _REAL_CALL_COMMAND
_llm_client._call_command = _hermetic_call_command


@pytest.fixture(scope="session")
def _agy_stub_dir(tmp_path_factory):
    stub_dir = tmp_path_factory.mktemp("agy-hermetic")
    stub = stub_dir / "agy"
    stub.write_text("#!/bin/sh\necho TEST_HERMETIC_AGY_BLOCKED >&2\nexit 97\n", encoding="utf-8")
    stub.chmod(0o755)
    return stub_dir


@pytest.fixture(autouse=True)
def _never_real_agy(monkeypatch, _agy_stub_dir):
    """The official Antigravity CLI (assets/manual_lane/remote/agy_cli.py) is a real model call on whatever account
    the machine is logged into: off by default, and even a command line that forces it on (SshCpaJudge's text step)
    gets a stub binary that refuses, with its cooldown table in a temporary directory.  A test of the agy route sets
    its own fake binary, MANUAL_LANE_AGY_FIRST and state directory."""
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(_agy_stub_dir / "agy"))
    monkeypatch.setenv("MANUAL_LANE_AGY_STATE_DIR", str(_agy_stub_dir / "state"))


# ---- tests that cannot hold in the public tree (tests/public_expected_failures.txt) ----------------------------
def _public_expected_failures():
    from pathlib import Path as _Path

    path = _Path(__file__).resolve().parent / "tests" / "public_expected_failures.txt"
    rows = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#") and "|" in line:
                prefix, reason = (part.strip() for part in line.split("|", 1))
                rows.append((prefix, reason))
    return rows


def pytest_collection_modifyitems(config, items):
    import pytest as _pytest

    rows = _public_expected_failures()
    for item in items:
        for prefix, reason in rows:
            if item.nodeid.startswith(prefix):
                item.add_marker(_pytest.mark.xfail(reason=reason, strict=False))
                break
