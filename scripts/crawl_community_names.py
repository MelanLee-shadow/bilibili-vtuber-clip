#!/usr/bin/env python3
"""Daily incremental Bilibili community-name and meme relation crawler."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice import provider_failure_class as pfc
from src.autoslice.cpa_model_ladder import TOP_CPA_MODEL, cpa_call_timeout_seconds
from src.autoslice.net import crawl_degradation
from src.autoslice.bilibili_search_router import router_search
from src.autoslice.net.public_bilibili_search import search_for
from src.autoslice.profile.channel_profile import ChannelProfile, load_channel_profile
from src.autoslice import community_collab_members
from src.autoslice.community_name_crawler import (
    CommunityNameError,
    RuntimeBudgetedLlmCall,
    canonical_json,
    crawl,
    load_config,
    load_state,
    validate_snapshot,
)
from src.autoslice.llm_client import LlmConfig, build_llm_call
from src.autoslice.streamer_registry_crawler import validate_snapshot as validate_registry
from src.autoslice.timely_term_crawler import (
    BoundedHttpClient,
    FetchLimitError,
    HttpCache,
)


if TYPE_CHECKING:
    PROFILE: ChannelProfile
    DEFAULT_LLM_COMMAND: str


def _default_llm_command() -> str:
    sec = pfc.cpa_fallback_section()
    model = str(sec.get("model") or TOP_CPA_MODEL).strip() or TOP_CPA_MODEL
    return f"bash scripts/llm_via_cpa.sh {{prompt_file}} {{completion_file}} '{model}' medium 1"


_DYN_SLOTS: dict[str, pfc.DynamicAttrSlot] = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {
            "PROFILE": lambda: load_channel_profile(ROOT),
            "DEFAULT_LLM_COMMAND": _default_llm_command,
        }
    )
)


def _current_profile() -> ChannelProfile:
    prof = _DYN_SLOTS["PROFILE"].get()
    assert isinstance(prof, ChannelProfile)
    return prof


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--registry", type=Path, required=False)
    result.add_argument(
        "--config", type=Path, default=_current_profile().asset_file("community_name_sources")
    )
    result.add_argument(
        "--cache-dir", type=Path, default=ROOT / ".cache/community-name-crawler"
    )
    result.add_argument("--state", type=Path, required=True)
    result.add_argument("--write", type=Path, required=True)
    result.add_argument("--entity", action="append", default=[])
    result.add_argument("--collab-seeds", type=Path, help="the lane's crawler seeds file whose collaborators are crawled too (default: references.seeds_path)")
    result.add_argument("--now")
    result.add_argument("--llm-command", default=str(_DYN_SLOTS["DEFAULT_LLM_COMMAND"].get()))
    result.add_argument("--no-llm", action="store_true")
    result.add_argument("--request-interval-seconds", type=float)
    result.add_argument("--max-runtime-seconds", type=int)
    return result


class _PacedClient:
    def __init__(self, client, *, interval_seconds: float, max_runtime_seconds: int):  # noqa: ANN001
        self._client = client
        self._interval = interval_seconds
        self._started = time.monotonic()
        self._deadline = self._started + max_runtime_seconds
        # The CPA batches share this run deadline; see RuntimeBudgetedLlmCall.
        self.deadline = self._deadline
        self._last_fetch: float | None = None

    def __getattr__(self, name):  # noqa: ANN001, ANN204
        return getattr(self._client, name)

    def fetch(self, url, **kwargs):  # noqa: ANN001, ANN201
        current = time.monotonic()
        if self._last_fetch is not None:
            remaining = self._interval - (current - self._last_fetch)
            if remaining > 0:
                if current + remaining > self._deadline:
                    raise FetchLimitError("community-name runtime budget exhausted")
                time.sleep(remaining)
        if time.monotonic() > self._deadline:
            raise FetchLimitError("community-name runtime budget exhausted")
        try:
            return self._client.fetch(url, **kwargs)
        finally:
            self._last_fetch = time.monotonic()


def _atomic_write(path: Path, text: str, *, mode: int) -> bool:
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
        temporary = None
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class _RegistryUnavailable(Exception):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def _load_registry(path: Path, now: dt.datetime) -> dict:
    """Return a fresh official registry, or name why the daily crawl must not run."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise _RegistryUnavailable("registry_missing", str(exc)) from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise _RegistryUnavailable("registry_unreadable", str(exc)) from exc
    try:
        checked = validate_registry(raw, as_of=None)
        expires_at = dt.datetime.fromisoformat(str(checked.get("expires_at")))
    except (ValueError, TypeError) as exc:
        raise _RegistryUnavailable("registry_invalid", str(exc)) from exc
    if expires_at.tzinfo is None or now > expires_at:
        raise _RegistryUnavailable("registry_expired", f"expired at {expires_at.isoformat()}")
    try:
        return validate_registry(checked, as_of=now)
    except ValueError as exc:
        raise _RegistryUnavailable("registry_invalid", str(exc)) from exc


def _with_own_uploads(config: dict) -> dict:
    """The config with this host's own upload account added to `own_uploader_mids` (read from the login at run time, never from the profile)."""
    from src.autoslice.lane_publish import bili
    from src.autoslice.lane_publish.common import Config, base

    if not (base() / "lane_publish.json").is_file():
        return config
    return {**config, "own_uploader_mids": sorted({*config.get("own_uploader_mids", []), bili.account_mid(Config.load())})}   # its videos prove nothing about what others call someone


def _collaborators(seeds: Path | None, registry: dict, config: dict) -> list[dict]:
    """Collaborators from outside the roster whom the lane offered (community_collab_members); none when the lane's layout is not on this host."""
    room = int(config["max_registry_members"]) - len(registry["members"])
    prof = _current_profile()
    try:
        return community_collab_members.for_host(seeds, registry["members"], prof.display_name, prof.asset_root,
                                                 limit=min(room, community_collab_members.MAX_COLLABORATORS))
    except Exception as exc:  # noqa: BLE001 - the roster is still crawled; the log says the collaborators were not read
        print(f"collaborators unavailable: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
        return []


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    now = (
        dt.datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        if args.now
        else dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    )
    registry_path = args.registry or _current_profile().asset_file("streamer_registry")
    try:
        registry = _load_registry(registry_path, now)
    except _RegistryUnavailable as exc:
        # Degraded: no crawl, and --write/--state are left exactly as they were.
        print(
            json.dumps(
                {
                    "community_names": "degraded",
                    "degraded": True,
                    "reason": exc.reason,
                    "detail": str(exc),
                    "registry": str(registry_path),
                    "snapshot_changed": False,
                    "state_changed": False,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2
    try:
        config = load_config(args.config)
        state = load_state(args.state)
        llm_call = None
        if not args.no_llm:
            llm_call = build_llm_call(
                LlmConfig(
                    transport="command",
                    command_template=args.llm_command,
                    timeout_seconds=cpa_call_timeout_seconds(),
                )
            )
        config = _with_own_uploads(config)
        collaborators = _collaborators(args.collab_seeds, registry, config)
        raw_client = BoundedHttpClient(
            allowed_hosts=frozenset(str(item).lower() for item in config["source_hosts"]),
            max_requests=int(config["max_requests"]),
            max_response_bytes=512 * 1024,
            timeout_seconds=15,
            cache=HttpCache(
                args.cache_dir,
                max_body_bytes=512 * 1024,
                max_entries=1024,
                max_total_bytes=256 * 1024 * 1024,
            ),
            cache_ttl=dt.timedelta(hours=18),
            stale_if_error=dt.timedelta(days=7),
            now=now,
        )
        interval = (
            args.request_interval_seconds
            if args.request_interval_seconds is not None
            else float(config["request_interval_seconds"])
        )
        runtime = (
            args.max_runtime_seconds
            if args.max_runtime_seconds is not None
            else int(config["max_runtime_seconds"])
        )
        if interval < 0 or not 60 <= runtime <= 3600:
            raise CommunityNameError("invalid request pacing override")
        client = _PacedClient(
            raw_client,
            interval_seconds=interval,
            max_runtime_seconds=runtime,
        )
        if llm_call is not None:
            llm_call = RuntimeBudgetedLlmCall(
                llm_call, deadline=client.deadline, clock=time.monotonic
            )
        search_for(client, now=now, router=router_search())  # the one supplementary web query when the search circuit opens
        result = crawl(
            client=client,
            registry=registry,
            config=config,
            state=state,
            now=now,
            llm_call=llm_call,
            forced_entities=args.entity or None,
            collaborators=tuple(collaborators),
        )
        state_changed = _atomic_write(args.state, canonical_json(result["state"]), mode=0o600)
        snapshot_changed = False
        if result["snapshot"] is not None:
            validate_snapshot(result["snapshot"], as_of=now)
            snapshot_changed = _atomic_write(
                args.write, canonical_json(result["snapshot"]), mode=0o444
            )
        last_run = result["state"]["last_run"]
        print(
            json.dumps(
                {
                    "accepted": len(
                        [row for row in result["state"]["mappings"] if row["status"] == "accepted"]
                    ),
                    "candidates": len(
                        [row for row in result["state"]["mappings"] if row["status"] == "candidate"]
                    ),
                    "conflicts": len(
                        [row for row in result["state"]["mappings"] if row["status"] == "conflict"]
                    ),
                    "full_failure": result["full_failure"],
                    "judge_error": last_run["judge_error"],
                    "semantic_review_error": last_run.get("semantic_review_error"),
                    "semantic_review_batches": last_run.get("semantic_review_batches", 0),
                    "semantic_review_count": last_run.get("semantic_review_count", 0),
                    "relation_kind_changes": last_run.get("relation_kind_changes", []),
                    "network_requests": last_run["network_requests"],
                    "selected_entities": len(last_run["selected_entities"]),
                    "successful_entities": len(last_run["successful_entities"]),
                    "search_stats": last_run["search_stats"],
                    "comment_stats": last_run["comment_stats"],
                    "search_circuit": last_run["search_circuit"],
                    "comment_circuit": last_run["comment_circuit"],
                    "snapshot_changed": snapshot_changed,
                    "state_changed": state_changed,
                    "ts": crawl_degradation.stamp(),
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2 if result["full_failure"] else 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError, CommunityNameError) as exc:
        print(f"community-name crawler failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
