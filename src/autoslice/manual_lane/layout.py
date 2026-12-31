"""Where the manual lane's runtime lives: hosts, deployed tools, work directories, frozen models (U125: the code names
no host path; the project is public).

One definition, read once.  The values come from `manual_lane.json` in the active channel profile's directory (the
profile the repo already selects: channel_profile.resolve_channel_profile_manifest, AUTOSLICE_PROFILE /
AUTOSLICE_PROFILE_MANIFEST); every key can be overridden by the environment variable MANUAL_LANE_<KEY> (nested keys
joined with "_", upper case, e.g. MANUAL_LANE_SPEAKER_V8_PYTHON).  Everything else is derived here from those few roots,
so a caller never spells a deployed path itself.  Channel facts stay in their own assets: the room id in the profile
manifest, the emote media root in the emote library, the intro file names in the branding-intro manifest.  A session's
work directory is <work_root>/<recording date>; no default is a particular day's directory.  The lane's shared assets
(verified intro copies, the cover font, the collaborators' official pictures) live under <work_root>/assets, not in
any task's directory: archiving a task directory must never break the next clip.

A run whose task directory lies outside the production work root (a measurement sandbox) keeps nothing in it: every
cache, journal and replay record the lane writes under `work_root` goes to the work root that follows the task
directory (`<task>/.work-root`), see `bind_task_work_root`.  Two roots, two kinds of state: `work_root` holds what one
run's answers or products would hand to another run (replay records, result caches, history) and follows the task;
`host_shared_root` holds what coordinates a resource every run on the host uses (the free ASR providers' pacing) and
stays on the production root, so a sandbox and production never pace the same provider separately.
"""

from __future__ import annotations

import getpass
import json
import os
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, cast

from src.autoslice.models import deployed_code_root as _dcr
from src.autoslice.models.deployed_code_root import task_code_root_reference
from src.autoslice.profile.channel_profile import PROFILE_BINDING_ENV
from . import channel as _channel

if TYPE_CHECKING:
    from src.autoslice.cpa_gemini_client import JsonValue

REPO_ROOT = Path(__file__).resolve().parents[3]
LAYOUT_FILE = "manual_lane.json"
SCHEMA = "manual-lane.runtime-layout.v1"
ENV_PREFIX = "MANUAL_LANE_"
_STRINGS = ("remote_host", "remote_user", "autoslice_base", "work_root", "danmaku_host", "danmaku_root",
            "cover_skill_scripts")
LOCAL_HOSTS = frozenset({"", "local", "localhost", "127.0.0.1", "::1"})
_LOCAL_OPTIONAL = frozenset({"remote_user", "autoslice_base", "danmaku_host", "danmaku_root"})
LANE_DIR = "lane"                                      # <work_root>/lane: the cover history and the lock that serialises its readers
PRODUCTION_TASK = "task"                               # <work_root>/lane/task: production's task directory
ASSETS_DIR = "assets"                                  # <work_root>/assets: the lane's shared, undated assets
INTRO_SUBDIR = "intro"                                 # ... /intro: verified copies of the branding intros
COVER_FONT_FILE = "assets/manual_lane/fonts/ResourceHanRoundedCN-Heavy.ttf"  # bundled SIL OFL cover font
PEOPLE_SUBDIR = "people"                               # ... /people/<mid>/: the person asset pack's pictures
TASK_WORK_ROOT = ".work-root"                          # <task dir>/.work-root: the work root of a run outside production
_SPEAKER_V8 = ("code_dir", "python", "model", "score")
PRODUCTION_HOST_ROOT = "/opt/bilive"                   # the registered production root on the media host: what a profile points a frozen runtime dependency at lives under it
TOPOLOGY_FILE = REPO_ROOT / "ops" / "recording" / "oci3-recording-topology.json"
_FREE_ASR = ("min_interval_s", "rate_limit_cooldown_s", "attempts", "rate_limit_attempts")


def is_local_host(host: str) -> bool:
    """Whether `remote_host` targets the current machine directly rather than a remote SSH host."""
    return host.strip().lower() in LOCAL_HOSTS


def required_layout_keys(doc: Mapping[str, JsonValue], *, local_topology: bool) -> set[str]:
    """Top-level string keys required by `load_layout()` (plus `archive_root` when local or declared in `doc`)."""
    if local_topology:
        return (set(_STRINGS) - _LOCAL_OPTIONAL - {"remote_host"}) | {"archive_root"}
    keys = set(_STRINGS)
    if "archive_root" in doc:
        keys.add("archive_root")
    return keys


def _resolve_code_root(autoslice_base: str, *, local_topology: bool) -> str:
    ref = task_code_root_reference(Path(autoslice_base))
    if local_topology and not ref.is_dir():
        return str(REPO_ROOT)
    return str(ref)


def effective_layout_strings(doc: Mapping[str, JsonValue], environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Top-level string values of `manual_lane.json` after applying `MANUAL_LANE_<KEY>` overrides."""
    env = os.environ if environ is None else environ
    out: dict[str, str] = {}
    for key, raw in doc.items():
        if key.startswith("_") or key == "schema":
            continue
        if isinstance(raw, str):
            env_key = ENV_PREFIX + key.upper()
            if key == "remote_host":
                out[key] = env.get(env_key, raw)
            else:
                env_val = env.get(env_key)
                out[key] = env_val if env_val else raw
    return out


class LayoutError(ValueError):
    """manual_lane.json is missing, malformed, or a required key is empty."""


class WorkRootRefused(LayoutError):
    """The run would write into the production work root from a task directory outside it (WORK_ROOT_REFUSED)."""


@dataclass(frozen=True)
class FreeAsrPacing:
    """Pacing of the free ASR providers (BCUT, jianying; U152).  See assets/manual_lane/remote/free_asr_paced.py."""
    min_interval_s: float
    rate_limit_cooldown_s: float
    attempts: int
    rate_limit_attempts: int


@dataclass(frozen=True)
class Layout:
    remote_host: str              # ssh alias of the media host (OCI3)
    remote_user: str              # the unprivileged user that owns the lane's remote files
    autoslice_base: str           # deployed autoslice runtime base on the media host
    work_root: str                # the lane's work root on the media host (sessions, frozen-model workdirs); follows the task
    host_shared_root: str         # the production work root on this host: state that paces shared external resources
    danmaku_host: str             # ssh alias of the recording archive (N100)
    danmaku_root: str             # recordings root on the archive; <room id>/<date>/<name>.xml below it
    room_id: str                  # the channel's live room (profile identity.room_id)
    intro_dir: str                # verified copies of the branding intros, readable by remote_user (<work_root>/assets/intro)
    cover_font: str               # the cover font on the media host, readable by remote_user (<work_root>/assets/fonts/...)
    people_dir: str               # the person asset pack's pictures, written and read by remote_user (<work_root>/assets/people)
    cover_skill_scripts: Path     # local: the title-cover skill's scripts (render_cover.py, redraw_background.py)
    cover_skill_configured: str   # cover_skill_scripts as the profile (or MANUAL_LANE_COVER_SKILL_SCRIPTS) writes it, unresolved
    speaker_v8: Mapping[str, str]  # the frozen v8 speaker workspace: code_dir, python, model, score
    free_asr: FreeAsrPacing
    search_mcp_url: str = ""      # Search Router MCP address (work/circle lookup); optional, "" = not configured
    recordings_direct_root: str = ""   # recordings copied straight from the recorder to the media host (<root>/<room id>/<date>/);
    #                                    optional: a day found there is read from there, any other day from the archive
    recordings_direct_host: str = ""   # the media host's ssh alias of the recorder's recordings (read-only rsync); optional:
    #                                    with it and the root, discover copies the newest days before it looks
    archive_root: str = ""             # the recordings on the media host, <root>/<room id>/<date>/ (video and chat files);
    #                                    optional: unset = the archive root of the recorder topology (ops/recording)
    production_work_root: str = ""     # the profile's own work_root, whatever this run's work_root is: where a recorded
    #                                    clip directory of a production task lies (rebase_to_work_root)
    xasr_model_dir: str = ""           # optional local X-ASR-zh-en INT8 model directory on the media host
    configured_remote_repo: str = ""   # optional explicit remote_repo override (MANUAL_LANE_REMOTE_REPO / manual_lane.json)
    configured_remote_py: str = ""     # optional explicit remote_py override (MANUAL_LANE_REMOTE_PY / manual_lane.json)

    def is_managed_production(self) -> bool:
        """Whether this layout targets the managed production root (PRODUCTION_HOST_ROOT)."""
        return (bool(self.autoslice_base)
                and self.autoslice_base.startswith("/")
                and PurePath(os.path.normpath(self.autoslice_base)).is_relative_to(PurePath(PRODUCTION_HOST_ROOT)))

    @property
    def cover_skill_name(self) -> str:
        """The title-cover skill's name: the directory cover_skill_scripts names as configured.  Not the resolved path's: a
        versioned install (scripts/deploy_oci3_title_skill.py install) is a link named after the skill pointing at
        versions/<content hash>, so the resolved directory is a hash."""
        return PurePath(self.cover_skill_configured).parent.name

    @property
    def is_local_topology(self) -> bool:
        """True when the lane runs directly on this machine (remote_host is empty/local/localhost/127.0.0.1/::1)."""
        return is_local_host(self.remote_host)

    @property
    def archive_room_dir(self) -> str:
        """The room's recordings on the media host: the one place discover and the chat reader look."""
        if self.archive_root:
            return f"{self.archive_root}/{self.room_id}"
        if self.is_local_topology:
            raise LayoutError(f"{LAYOUT_FILE}: archive_root is not set (or set {ENV_PREFIX}ARCHIVE_ROOT)")
        root = str(json.loads(TOPOLOGY_FILE.read_text(encoding="utf-8"))["archive_root"])
        return f"{root}/{self.room_id}"

    def need_speaker_v8(self) -> None:
        """The voiceprint workspace is per channel; a clip with one voice never asks for it."""
        missing = [k for k, v in self.speaker_v8.items() if not v]
        if missing:
            raise LayoutError(f"{LAYOUT_FILE}: speaker_v8.{'/'.join(missing)} is not set: this clip has more than one "
                              "voice (a guest, or a watched video) and telling them apart needs the channel's voiceprint workspace")

    def speaker_v8_off_production(self) -> list[str]:
        """The speaker_v8 keys whose path does not lie under PRODUCTION_HOST_ROOT (a work or experiment directory is not a
        place a production run may depend on: it gets cleaned up).  Judged on the normalised text; preflight also asks
        the host where each one resolves to.  Only enforced in managed production mode."""
        if not self.is_managed_production():
            return []
        root = PurePath(PRODUCTION_HOST_ROOT)
        return [k for k, v in self.speaker_v8.items()
                if v and not PurePath(os.path.normpath(v)).is_relative_to(root)]

    @property
    def remote_repo(self) -> str:
        """The code the media host's tools read for this task: explicit override, the version this process runs
        (task_code_root_reference), else current/repo (or REPO_ROOT in-place for a single-host local topology without a
        deployed current/repo).  Every media-side code path (the repo, its fonts, the tool scripts) derives from this one."""
        if self.configured_remote_repo:
            return self.configured_remote_repo
        return _resolve_code_root(self.autoslice_base, local_topology=self.is_local_topology)

    @property
    def remote_py(self) -> str:
        if self.configured_remote_py:
            return self.configured_remote_py
        deployed = Path(self.autoslice_base) / "venv-main" / "bin" / "python"
        if self.is_local_topology and not deployed.exists():
            local_venv = REPO_ROOT / ".venv" / "bin" / "python"
            return str(local_venv if local_venv.exists() else Path(sys.executable))
        return str(deployed)

    def env_file(self, name: str) -> str:
        """A provider's credentials file on the media host (sourced only inside a root subshell, never read here)."""
        return f"{self.autoslice_base}/{name}.env"

    @property
    def usage_ledger(self) -> str:
        return f"{self.autoslice_base}/state/cpa-gemini/requests.jsonl"

    @property
    def news_graph_root(self) -> str:
        """The news/event crawler's candidate graph (scheduled_crawlers.v1.json, job news-events: --write-root)."""
        return f"{self.autoslice_base}/state/news_event_graph"

    @property
    def dynamics_snapshot_path(self) -> str:
        """The owner's recent Bilibili dynamics snapshot (scheduled_crawlers.v1.json, job streamer-dynamics: --write)."""
        return f"{self.autoslice_base}/state/streamer_dynamics.json"

    @property
    def speaker_v8_root(self) -> str:
        return f"{self.work_root}/speaker-v8"

    @property
    def cpa_journal_dir(self) -> str:
        """The CPA text calls' request journal: answers are replayed from it by request identity."""
        return f"{self.work_root}/.cpa-text-journal"

    @property
    def external_asr_cache_dir(self) -> str:
        """Transcripts of other people's clips, by (bvid, cid, audio SHA-256): one answer for every clip and round that fetches
        the same audio (external_asr_cache.py).  Under the work root: it hands one run's answers to another, so it follows the task."""
        return f"{self.work_root}/.external-asr-cache"

    @property
    def free_asr_state_dir(self) -> str:
        """Pacing of the free ASR providers: one provider for every run on the host, so host-shared, not per task."""
        return f"{self.host_shared_root}/.free-asr-pace"

    @property
    def mai_gate_dir(self) -> str:
        """Host-shared MAI circuit-breaker state directory, honoring MANUAL_LANE_MAI_GATE_DIR."""
        return os.environ.get("MANUAL_LANE_MAI_GATE_DIR", "").strip() or f"{self.host_shared_root}/.mai-gate"

    def session_root(self, recording_date: str) -> str:
        return f"{self.work_root}/{recording_date}"

    @property
    def danmaku_dir(self) -> str:
        if not self.danmaku_root and self.is_local_topology:
            return self.archive_room_dir
        return f"{self.danmaku_root}/{self.room_id}"


def configured_host_paths(profiles_root: Path = REPO_ROOT / "profiles") -> frozenset[str]:
    """Every absolute path any channel profile's manual_lane.json names, at any depth (keys starting with "_" are
    notes): work and recording roots as well as frozen dependencies.  A cleanup on the media host must not take one of
    these or a directory holding one (12-04 a sumi work root went with a sandbox sweep; 12-05 the lidousha voiceprint
    workspace).  The profile files are the one record; safe_rm.sh on the host greps the deployed copy of the same files."""
    found: set[str] = set()

    def walk(value: JsonValue) -> None:
        if isinstance(value, str):
            if value.startswith("/"):
                found.add(os.path.normpath(value))
        elif isinstance(value, dict):
            for key, item in value.items():
                if not key.startswith("_"):
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for source in sorted(profiles_root.glob(f"*/{LAYOUT_FILE}")):
        walk(json.loads(source.read_text(encoding="utf-8")))
    return frozenset(found)


def profile_guard(base: Path, configured: frozenset[str] | None = None) -> Callable[[Path], str]:
    """For the lifecycle GC on `base`: "profile-configured" for a root holding a path a channel profile names (that
    channel's work or recordings root, or a frozen dependency: never a collectable run), else "".  The GC version's own
    profiles and the deployed ones (what safe_rm.sh greps) may differ between installs; either naming it is enough."""
    if configured is None:
        configured = configured_host_paths() | configured_host_paths(base / "current" / "repo" / "profiles")
    paths = [Path(path) for path in configured]
    return lambda root: "profile-configured" if any(path.is_relative_to(root) for path in paths) else ""


def _profile_dir(environ: Mapping[str, str]) -> Path:
    from src.autoslice.channel_profile import load_channel_profile, resolve_channel_profile_manifest

    if PROFILE_BINDING_ENV in environ:
        return load_channel_profile(REPO_ROOT, environ=environ).manifest_path.parent
    return resolve_channel_profile_manifest(REPO_ROOT, environ=environ).parent


def _room_id(environ: Mapping[str, str]) -> str:
    from src.autoslice.channel_profile import load_channel_profile

    return load_channel_profile(REPO_ROOT, environ=environ).room_id


def _value(doc: Mapping[str, JsonValue], key: str, environ: Mapping[str, str], *, section: str = "") -> JsonValue:
    env = ENV_PREFIX + (f"{section}_{key}" if section else key).upper()
    env_val = environ.get(env)
    if env_val is not None and env_val.strip():
        return env_val
    if section:
        sec = doc.get(section)
        if sec is not None and not isinstance(sec, Mapping):
            raise LayoutError(f"{LAYOUT_FILE}: {section} must be a JSON object")
        raw = cast("Mapping[str, JsonValue]", sec or {}).get(key)
    else:
        raw = doc.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise LayoutError(f"{LAYOUT_FILE}: {section + '.' if section else ''}{key} is not set (or set {env})")
    return raw


def _read_doc(env: Mapping[str, str], path: Path | None) -> dict[str, JsonValue]:
    source = path or _profile_dir(env) / LAYOUT_FILE
    try:
        doc = cast("dict[str, JsonValue]", json.loads(Path(source).read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise LayoutError(f"cannot read the lane's runtime layout {source}: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise LayoutError(f"{source}: schema must be {SCHEMA!r}")
    return doc


def _production_root(doc: Mapping[str, JsonValue]) -> Path | None:
    """The profile's work root when this host has it (the media host); None elsewhere (the controller over ssh)."""
    raw = doc.get("work_root")
    root = Path(str(raw)).resolve() if raw else None
    return root if root is not None and root.is_dir() else None


def _optional_str(doc: Mapping[str, JsonValue], key: str, environ: Mapping[str, str]) -> str:
    env_key = ENV_PREFIX + key.upper()
    if env_key in environ:
        return environ[env_key]
    raw = doc.get(key)
    return "" if raw is None else str(raw)


def load_layout(environ: Mapping[str, str] | None = None, *, path: Path | None = None) -> Layout:
    env = os.environ if environ is None else environ
    doc = _read_doc(env, path)
    remote_host = _optional_str(doc, "remote_host", env)
    local_topology = is_local_host(remote_host)
    archive_root = str(env.get(ENV_PREFIX + "ARCHIVE_ROOT") or doc.get("archive_root") or "")
    strings: dict[str, str] = {"remote_host": remote_host}
    for k in _STRINGS:
        if k == "remote_host":
            continue
        if local_topology and k in _LOCAL_OPTIONAL:
            strings[k] = _optional_str(doc, k, env)
        else:
            strings[k] = str(_value(doc, k, env))
    if local_topology:
        if not strings["remote_user"]:
            strings["remote_user"] = getpass.getuser()
        if not strings["autoslice_base"]:
            strings["autoslice_base"] = strings["work_root"]
        if not strings["danmaku_root"]:
            strings["danmaku_root"] = archive_root
    strings["host_shared_root"] = str(doc["work_root"]) if _production_root(doc) else strings["work_root"]
    # Derived from work_root unless pinned by the profile or MANUAL_LANE_<KEY> (the derivation is the one definition).
    assets = f"{strings['work_root']}/{ASSETS_DIR}"
    strings["intro_dir"] = str(env.get(ENV_PREFIX + "INTRO_DIR") or doc.get("intro_dir") or f"{assets}/{INTRO_SUBDIR}")
    raw_font = str(env.get(ENV_PREFIX + "COVER_FONT") or doc.get("cover_font") or "").strip() or COVER_FONT_FILE
    strings["cover_font"] = raw_font
    strings["people_dir"] = str(env.get(ENV_PREFIX + "PEOPLE_DIR") or doc.get("people_dir") or f"{assets}/{PEOPLE_SUBDIR}")
    configured_remote_repo = str(env.get(ENV_PREFIX + "REMOTE_REPO") or doc.get("remote_repo") or "").strip().rstrip("/")
    configured_remote_py = str(env.get(ENV_PREFIX + "REMOTE_PY") or doc.get("remote_py") or "").strip()
    pacing = {k: _value(doc, k, env, section="free_asr") for k in _FREE_ASR}
    try:
        free_asr_cfg = FreeAsrPacing(
            min_interval_s=float(cast("str | float | int", pacing["min_interval_s"])),
            rate_limit_cooldown_s=float(cast("str | float | int", pacing["rate_limit_cooldown_s"])),
            attempts=int(cast("str | float | int", pacing["attempts"])),
            rate_limit_attempts=int(cast("str | float | int", pacing["rate_limit_attempts"])),
        )
    except (TypeError, ValueError) as exc:
        raise LayoutError(f"{LAYOUT_FILE}: invalid free_asr setting: {exc}") from exc
    raw_speaker_v8 = doc.get("speaker_v8")
    if raw_speaker_v8 is not None and not isinstance(raw_speaker_v8, Mapping):
        raise LayoutError(f"{LAYOUT_FILE}: speaker_v8 must be a JSON object")
    speaker_v8_doc = cast("Mapping[str, JsonValue]", raw_speaker_v8 or {})
    skill_scripts = Path(os.path.expanduser(strings["cover_skill_scripts"]))
    if not skill_scripts.is_absolute():
        skill_scripts = (REPO_ROOT / skill_scripts).resolve()
    raw_work_root = str(doc.get("work_root") or "")
    prod_work_root = strings["work_root"] if (not raw_work_root or "replace_me" in raw_work_root.lower()) else raw_work_root
    lay = Layout(**{k: v for k, v in strings.items() if k != "cover_skill_scripts"},
                 production_work_root=prod_work_root, cover_skill_scripts=skill_scripts, cover_skill_configured=strings["cover_skill_scripts"],
                 search_mcp_url=str(env.get(ENV_PREFIX + "SEARCH_MCP_URL") or doc.get("search_mcp_url") or ""),
                 recordings_direct_root=str(env.get(ENV_PREFIX + "RECORDINGS_DIRECT_ROOT")
                                            or doc.get("recordings_direct_root") or ""),
                 recordings_direct_host=str(env.get(ENV_PREFIX + "RECORDINGS_DIRECT_HOST")
                                            or doc.get("recordings_direct_host") or ""),
                 archive_root=archive_root,
                 xasr_model_dir=str(env.get(ENV_PREFIX + "XASR_MODEL_DIR") or doc.get("xasr_model_dir") or ""),
                 configured_remote_repo=configured_remote_repo,
                 configured_remote_py=configured_remote_py,
                 room_id=str(env.get(ENV_PREFIX + "ROOM_ID") or _room_id(env)),
                 speaker_v8={k: str(env.get(f"{ENV_PREFIX}SPEAKER_V8_{k.upper()}")
                                    or speaker_v8_doc.get(k) or "")
                             for k in _SPEAKER_V8},
                 free_asr=free_asr_cfg)
    if not lay.cover_font.startswith("/"):        # a font shipped in the repo, as deployed on the media host
        lay = replace(lay, cover_font=f"{lay.remote_repo.rstrip('/')}/{lay.cover_font.lstrip('/')}")
    return lay


def task_work_root(task_dir: Path, environ: Mapping[str, str] | None = None, *, path: Path | None = None) -> str | None:
    """The work root a run on `task_dir` must use instead of the configured one, or None (nothing changes).

    The relation: a run keeps its caches, journals and replay records under the work root, and the production work
    root (the profile's `work_root`) is shared by every production run.  A task directory that lies outside it on
    the host that has it (a measurement sandbox) therefore gets its own work root beside its state, so its records
    can never be replayed by, or into, another run.  A work root set by MANUAL_LANE_WORK_ROOT is the caller's choice
    and stays, unless it is the production one: that would put the sandbox's records into production -> refused.
    A host without the production root (the controller driving the media host over ssh) has no such relation."""
    env = os.environ if environ is None else environ
    production = _production_root(_read_doc(env, path))
    task = Path(task_dir).resolve()
    # under <root>/lane only production's task (<root>/lane/task: the lane service's --task-dir, runtime_gc) is production;
    # another task there is a sandbox (12-12: <root>/lane/sandbox-*/task fed production's cover history and lock)
    lane = production / LANE_DIR if production is not None else None
    sandbox_in_lane = lane is not None and lane in task.parents and task != lane / PRODUCTION_TASK
    if production is None or task == production or (production in task.parents and not sandbox_in_lane):
        return None
    explicit = env.get(ENV_PREFIX + "WORK_ROOT")
    if explicit and Path(explicit).resolve() == production:
        raise WorkRootRefused(f"WORK_ROOT_REFUSED: {ENV_PREFIX}WORK_ROOT is the production work root {production} but the "
                              f"task directory {task} is not under it; unset it (the run then keeps its records in "
                              f"{task / TASK_WORK_ROOT}) or point it at a directory of this run")
    return None if explicit else str(task / TASK_WORK_ROOT)


_task_root: str | None = None
_task_dir: str | None = None


_ORIG_LOAD_LAYOUT = load_layout
_ORIG_PROFILE_DIR = _profile_dir
_LAYOUT_LOCK = threading.RLock()
_LAYOUT_BINDING_SIGS: dict[tuple[Any, ...], tuple[str, int, int]] = {}


def _load_layout_uncached() -> Layout:
    base = load_layout()
    return base if _task_root is None else replace(base, work_root=_task_root)


def _layout_cache_key() -> tuple[Any, ...]:
    exec_repo = _dcr._EXECUTING_REPO
    ml_env = tuple(sorted((k, v) for k, v in os.environ.items() if k.startswith(ENV_PREFIX)))
    return (
        _task_root,
        _channel.profile_cache_key(),
        os.environ.get(_dcr._VERSION_ENV),
        str(exec_repo) if exec_repo is not None else None,
        os.environ.get("HOME"),
        ml_env,
    )


@lru_cache(maxsize=8)
def _cached_layout(
    task_root: str | None,
    _profile_key: tuple[str | None, str | None, str | None, str | None],
    _version_root_env: str | None,
    _executing_repo: str | None,
    _home_env: str | None,
    _manual_lane_env: tuple[tuple[str, str], ...],
) -> Layout:
    base = load_layout()
    result = base if task_root is None else replace(base, work_root=task_root)
    if PROFILE_BINDING_ENV in os.environ:
        sig = _channel.file_cache_key(_channel.profile().manifest_path)
        key = (task_root, _profile_key, _version_root_env, _executing_repo, _home_env, _manual_lane_env)
        with _LAYOUT_LOCK:
            _LAYOUT_BINDING_SIGS[key] = sig
    return result


class _LayoutLookup:
    """The process's layout, keyed by active task root, all profile selectors, runtime version root, and MANUAL_LANE_*.

    Binding or unbinding a task clears the cache, and switching profile/version/MANUAL_LANE_* env vars in-process
    resolves cleanly without split-brain against `channel.profile()`.
    """

    __name__ = "layout"
    __qualname__ = "layout"
    __wrapped__ = staticmethod(_load_layout_uncached)

    def __call__(self) -> Layout:
        if load_layout is not _ORIG_LOAD_LAYOUT or _profile_dir is not _ORIG_PROFILE_DIR:
            return _load_layout_uncached()
        key = _layout_cache_key()
        lay = _cached_layout(*key)
        if PROFILE_BINDING_ENV in os.environ:
            with _LAYOUT_LOCK:
                recorded = _LAYOUT_BINDING_SIGS.get(key)
            if recorded is not None and _channel.file_cache_key(Path(recorded[0])) != recorded:
                self.cache_clear()
                lay = _cached_layout(*key)
        return lay

    def cache_clear(self) -> None:
        with _LAYOUT_LOCK:
            _LAYOUT_BINDING_SIGS.clear()
        _cached_layout.cache_clear()

    def cache_info(self) -> Any:
        return _cached_layout.cache_info()

    def cache_parameters(self) -> dict[str, int | bool | None]:
        return _channel.lru_cache_parameters(_cached_layout)


layout = _LayoutLookup()


def rebase_to_work_root(path: str) -> str:
    """A work-directory path a state recorded, as this run's work root has it.

    The relation: a run writes only under its own task directory or work root, and a task copied into another root
    (a sandbox) carries the clip's work directory it was recorded with, in the root of the run it was copied from:
    the profile's production work root, or another task's `<task>/.work-root`.  Such a path is moved onto this run's
    work root, keeping what follows the root (`<date>/<cid>`), so the copy's remote steps work in a directory of its
    own.  A path elsewhere, and any path in a run whose work root is the one recorded, is returned as it is: a path
    that lies outside the run's roots is refused where it would be written (task_root.confine), not guessed at."""
    lay = layout()
    mine, production = os.path.normpath(lay.work_root), os.path.normpath(lay.production_work_root or lay.work_root)
    path = os.path.normpath(path)
    marker = f"/{TASK_WORK_ROOT}/"
    if path == mine or path.startswith(mine + "/"):
        return path
    if marker in path:                      # another task's work root (it may itself lie under the production one)
        return mine + "/" + path.split(marker, 1)[1]
    if path == production or path.startswith(production + "/"):
        return mine + path[len(production):]
    return path


def write_roots() -> tuple[str, ...]:
    """The directories this run may write: its task directory and its work root (empty before a command is bound)."""
    return () if _task_dir is None else (os.path.normpath(_task_dir), os.path.normpath(layout().work_root))


def bind_task_work_root(task_dir: str | Path) -> str:
    """Call once per process, before the first write, with the command's task directory (cli.main); gives it absolute."""
    global _task_root, _task_dir
    task = Path(task_dir).resolve()
    root = task_work_root(task)
    if root is None and load_layout().is_local_topology:
        root = str(task)
    if root is not None:
        # by the running user, with the cover directory production provisions; the root wrapper only adds its journal below
        (Path(root) / LANE_DIR).mkdir(parents=True, exist_ok=True)
    _task_root, _task_dir = root, str(task)
    layout.cache_clear()
    return str(task)


def unbind_task_work_root() -> None:
    """Forget the bound task (the one reset entry; a process binds once, so only tests need it)."""
    global _task_root, _task_dir
    _task_root = _task_dir = None
    layout.cache_clear()


def bound_task_dir() -> str | None:
    """The task directory of this process's command (where a record's source is named); None before a command is bound."""
    return _task_dir


def production_task_dir() -> str:
    """Production's task directory on the media host (`<profile work_root>/lane/task`): where the lane service keeps its clip states
    and records, and what the slice monitor reads; a sandbox's task directory is another one, whatever AUTOSLICE_BASE is."""
    return f"{layout().production_work_root}/{LANE_DIR}/{PRODUCTION_TASK}"


def effective_mai_gate_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Single source of truth for the host-shared MAI circuit-breaker directory.

    Honors any explicit environment override (`MANUAL_LANE_MAI_GATE_DIR`, `MANUAL_LANE_HOST_SHARED_ROOT`,
    `MANUAL_LANE_WORK_ROOT`, `AUTOSLICE_BASE`, `PROVIDER_FAILURE_WINDOW_DIR`). When none is set (e.g.
    production service defaults), respects the `_production_root(doc)` seam (returning
    `<prod_root>/.mai-gate` on the media host while staying hermetic under pytest), then checks an
    explicit `MANUAL_LANE_AUTOSLICE_BASE` directory, and otherwise falls back to
    `mai_gate_runtime.resolve_mai_gate_dir()`.
    """
    from src.autoslice.base import mai_gate_runtime as _mai_gate_rt

    env = os.environ if environ is None else environ
    resolved = _mai_gate_rt.resolve_mai_gate_dir(env)
    if env.get("MANUAL_LANE_MAI_GATE_DIR", "").strip() or resolved != _mai_gate_rt.resolve_mai_gate_dir({}):
        return resolved
    doc = _read_doc(env, None)
    prod_root = _production_root(doc)
    if prod_root is not None:
        return prod_root / ".mai-gate"
    explicit_base = env.get(ENV_PREFIX + "AUTOSLICE_BASE", "").strip()
    if explicit_base and Path(explicit_base).is_dir():
        return Path(explicit_base) / "state" / "mai-gate"
    return resolved
