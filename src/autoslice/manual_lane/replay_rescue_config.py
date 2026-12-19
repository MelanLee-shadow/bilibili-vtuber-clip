"""What the automatic recording-gap rescue is configured with (docs/pipeline/10-source-recording.md, 手推选片的录像缺口).

Two places, one each for what they hold: the numbers are the lane's rules (`lane_rules.json` section `replay_rescue`, every number with its
source); the host's own facts - the other recording copies, the downloader command, where its cookie file is, the replay series of the
room - are the channel profile's `manual_lane.json` key `replay_rescue` (the profile names every host path; the code names none).  The
controller reads both and hands them to the host tool inside the job, so the tool that runs on the media host reads no configuration.

A profile without the `replay_rescue` key has no rescue: the round says so (the gap event's replay field) and runs nothing.
"""

from __future__ import annotations

import functools
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import layout as _layout_mod
from .lane_rules import rules

SECTION = "replay_rescue"


class ConfigInvalid(ValueError):
    """A malformed `replay_rescue` block (the profile's, the environment's, or lane_rules').  The one error type this module's loaders raise:
    whatever shape the block has, the round reports it as one failure and goes on."""


def _mapping(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigInvalid(f"replay_rescue: {what} must be an object, not {type(value).__name__}")
    return value


def _guarded(what: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Whatever a parse of `what` throws for a block of the wrong shape (TypeError, AttributeError, KeyError, ...) is a ConfigInvalid."""
    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def inner(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except ConfigInvalid:
                raise
            except (TypeError, AttributeError, KeyError, ValueError, OverflowError) as exc:
                raise ConfigInvalid(f"replay_rescue: {what} cannot be read: {type(exc).__name__}: {str(exc)[:150]}") from exc
        return inner
    return wrap


def apart(named: Mapping[str, str]) -> None:
    """The directories are pairwise disjoint (neither is, or lies in, another): a copy of another recorder's files that is fetched into the
    directory the recordings are read from would replace the recording of the same name.  ValueError names the pair."""
    paths = {name: Path(os.path.realpath(raw)) for name, raw in named.items() if raw}
    names = list(paths)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            x, y = paths[a], paths[b]
            if x == y or x in y.parents or y in x.parents:
                raise ValueError(f"replay_rescue: {a} ({x}) and {b} ({y}) are the same directory or one holds the other")


@dataclass(frozen=True)
class Rules:
    retry_minutes: tuple[int, ...]
    after_stream_minutes: float
    scan_window_s: float
    scan_step_s: float
    anchor_window_s: float
    anchor_min_ncc: float
    anchor_peak_ratio: float
    scan_offset_tolerance_s: float
    max_drift_rate: float
    residual_tolerance_s: float
    name_tolerance_s: float
    piece_seconds: float
    overlap_seconds: float
    junction_min_ncc: float
    min_replay_bytes_per_second: float
    duration_slack_s: float
    min_part_seconds: float
    max_attempts: float
    max_running_hours: float
    stage_free_floor_bytes: float
    list_max_pages: float
    probe_timeout_s: float
    media_timeout_s: float
    decode_error_pattern: str

    @classmethod
    @_guarded("the lane rules' section")
    def from_mapping(cls, raw: Mapping[str, Any]) -> Rules:
        _mapping(raw, "the lane rules' section")
        retry = tuple(int(m) for m in raw["retry_minutes"])
        if not retry or min(retry) <= 0:
            raise ValueError("replay_rescue.retry_minutes must be a nonempty list of positive minutes")
        numbers = {name: raw[name] for name in cls.__dataclass_fields__ if name not in ("retry_minutes", "decode_error_pattern")}
        return cls(retry_minutes=retry, decode_error_pattern=str(raw["decode_error_pattern"]),
                   **{name: float(value) for name, value in numbers.items()})

    def to_mapping(self) -> dict[str, Any]:
        return {**asdict(self), "retry_minutes": list(self.retry_minutes)}


@dataclass(frozen=True)
class Copy:
    """Another recorder's copy of the room's recordings: `<root>/<room>/<date>/<stem>.flv|.xml`.  `rsync_from` (`HOST:DIR`, DIR holding
    `<room>/`) is fetched read-only into `root` before the copy is looked at; `events` is that recorder's own webhook journal, whose
    FileClosed events give its files' verdicts.  Both are optional."""
    name: str
    root: str
    rsync_from: str = ""
    events: str = ""

    def __post_init__(self) -> None:
        if not self.root or not os.path.isabs(self.root):
            raise ValueError(f"replay_rescue.copies[{self.name}].root must be an absolute directory, not {self.root!r}")
        if self.rsync_from.startswith("-"):
            raise ValueError(f"replay_rescue.copies[{self.name}].rsync_from {self.rsync_from!r} starts with '-': it would be read as an option")


@dataclass(frozen=True)
class Series:
    """The room's 「直播回放」 series of uploads: space `mid`, `kind` (`season` or `series`) and `id`."""
    mid: int
    kind: str
    id: int


@dataclass(frozen=True)
class HostConfig:
    enabled: bool                         # the switch the profile's owner turns on once the downloader and the series are in place
    copies: tuple[Copy, ...]
    downloader_argv: tuple[str, ...]      # {bvid} {out_dir} {cookie_file} are replaced; empty: no downloader is configured
    cookie_file: str                      # a path only: the code never opens it
    series: Series | None

    def check_apart(self, protected: Mapping[str, str]) -> HostConfig:
        """Refuse a configuration whose copies' roots overlap the directories the recordings live in (`protected`: name -> path)."""
        apart({**protected, **{f"the copy {c.name}": c.root for c in self.copies}})
        return self

    @classmethod
    @_guarded("the profile's block")
    def from_mapping(cls, raw: Mapping[str, Any]) -> HostConfig:
        _mapping(raw, "the block")
        listed = raw.get("copies") or []
        if not isinstance(listed, (list, tuple)):
            raise ConfigInvalid(f"replay_rescue: copies must be a list, not {type(listed).__name__}")
        copies = tuple(Copy(name=str(_mapping(c, "a copy")["name"]), root=str(c["root"]), rsync_from=str(c.get("rsync_from") or ""),
                            events=str(c.get("events") or "")) for c in listed)
        downloader = _mapping(raw.get("downloader") or {}, "downloader")
        series = _mapping(raw.get("series") or {}, "series")
        if not isinstance(downloader.get("argv") or [], (list, tuple)):
            raise ConfigInvalid("replay_rescue: downloader.argv must be a list of words")
        mid, series_id = int(series.get("mid") or 0), int(series.get("id") or 0)
        found = Series(mid, str(series.get("kind") or ""), series_id) if mid and series_id else None
        if found is not None and found.kind not in ("season", "series"):
            raise ValueError(f"replay_rescue.series.kind must be season or series, not {found.kind!r}")
        return cls(enabled=raw.get("enabled") is True, copies=copies, downloader_argv=tuple(str(a) for a in downloader.get("argv") or []),
                   cookie_file=str(downloader.get("cookie_file") or ""), series=found)

    def to_mapping(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "copies": [asdict(c) for c in self.copies],
                "downloader": {"argv": list(self.downloader_argv), "cookie_file": self.cookie_file},
                "series": None if self.series is None else asdict(self.series)}


@_guarded("the lane rules' section")
def load_rules() -> Rules:
    return Rules.from_mapping(rules(SECTION))  # type: ignore[arg-type]


def _override(raw: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    """The profile's `replay_rescue` block with `MANUAL_LANE_REPLAY_RESCUE_<KEY>` taken over it (layout.py's convention: nested keys joined
    with "_"): the switch and the streamer's space and series ids can be set where the lane runs without editing the profile."""
    prefix = f"{_layout_mod.ENV_PREFIX}{SECTION.upper()}_"
    out = {**_mapping(raw, "the block"), "downloader": dict(_mapping(raw.get("downloader") or {}, "downloader")),
           "series": dict(_mapping(raw.get("series") or {}, "series"))}
    if (value := env.get(prefix + "ENABLED")):
        out["enabled"] = value.strip().lower() in ("1", "true", "yes", "on")
    if (value := env.get(prefix + "COOKIE_FILE")):
        out["downloader"]["cookie_file"] = value
    for key in ("mid", "kind", "id"):
        if (value := env.get(prefix + "SERIES_" + key.upper())):
            out["series"][key] = value
    return out


@_guarded("the profile's block")
def load_host_config(environ: Mapping[str, str] | None = None, *, path: Path | None = None,
                     protected: Mapping[str, str] | None = None) -> HostConfig | None:
    """The profile's `replay_rescue` block (with the environment's overrides), or None when the profile has none (no rescue configured).
    `protected` is where the recordings live (name -> directory: the direct recordings root, the archive root); a copy whose root is one of
    them, or holds or lies in one, is a ValueError here, at load, not a clobbered recording later."""
    env = os.environ if environ is None else environ
    source = path or _layout_mod._profile_dir(env) / _layout_mod.LAYOUT_FILE
    block = _mapping(json.loads(source.read_text(encoding="utf-8")), "the profile").get(SECTION)
    if block is None or block == {} or block == []:
        return None
    config = HostConfig.from_mapping(_override(block, env))
    return config.check_apart(protected) if protected else config
