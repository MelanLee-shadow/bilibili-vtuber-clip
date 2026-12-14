"""Stop a validation channel's recorder and delete its recordings, only once that channel has a clip online.

the channel's request.
「那搞错了，我要求用花礼也测试一遍」 — 花礼's recordings had been deleted before any clip of hers existed.
So the release is refused unless the given BV is public, sits in the profile's talk season (the 「流水线验证」 collection),
and its title names the channel; the recordings directory must be the profile's room.  Without --apply it only checks.

    python scripts/release_validation_recording.py --profile huali --bvid BV... \
        --container huali_recorder --recordings /home/user/huali-rec/Videos/1820703922 [--apply]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
VALIDATION_SEASON_TITLE = "流水线验证"     # the channel's request
MEDIA_SUFFIXES = (".flv", ".xml", ".mp4", ".jsonl", ".meta.json")


def _profile(profile_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    profile = json.loads((ROOT / "profiles" / profile_id / "profile.json").read_text(encoding="utf-8"))
    assets = profile["assets"]
    routes = json.loads((ROOT / assets["root"] / assets["files"]["season_routes"]).read_text(encoding="utf-8"))
    return profile["identity"], routes["routes"]["talk"]


def _public_view(bvid: str) -> dict[str, Any] | None:
    from src.autoslice.lane_publish import bili
    return bili.public_view(bvid)


def problems(profile_id: str, bvid: str, recordings: Path,
             view: Callable[[str], dict[str, Any] | None] = _public_view) -> list[str]:
    identity, talk = _profile(profile_id)
    found = []
    if talk.get("season_title") != VALIDATION_SEASON_TITLE:
        found.append(f"{profile_id} 的谈话合集不是「{VALIDATION_SEASON_TITLE}」，不是验证频道")
    if recordings.name != str(identity["room_id"]):
        found.append(f"录像目录 {recordings} 不是 {profile_id} 的直播间 {identity['room_id']}")
    data = view(bvid)
    if data is None:
        found.append(f"{bvid} 还没有公开")
        return found
    if (data.get("ugc_season") or {}).get("id") != talk.get("season_id"):
        found.append(f"{bvid} 不在合集 {talk.get('season_id')}")
    names = {identity.get("display_name"), identity.get("short_name")} - {None, ""}
    if not any(name in str(data.get("title") or "") for name in names):
        found.append(f"{bvid} 的标题不含 {sorted(names)}")
    return found


def release(container: str, recordings: Path, bvid: str,
            run: Callable[[list[str]], None] = lambda argv: subprocess.run(argv, check=True)) -> list[Path]:
    run(["docker", "update", "--restart", "no", container])
    run(["docker", "stop", container])
    deleted = sorted(p for p in recordings.rglob("*") if p.is_file() and p.name.endswith(MEDIA_SUFFIXES))
    for path in deleted:
        path.unlink()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (recordings / f"RELEASED-{time.strftime('%Y%m%d', time.gmtime())}.txt").write_text(
        f"{stamp} released after {bvid} went online\n" + "".join(f"{p}\n" for p in deleted), encoding="utf-8")
    return deleted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--bvid", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--recordings", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    found = problems(args.profile, args.bvid, args.recordings)
    if found:
        print("REFUSED: " + "；".join(found))
        return 2
    if not args.apply:
        print(f"OK: {args.bvid} 已在「{VALIDATION_SEASON_TITLE}」公开，可以停 {args.container}、删 {args.recordings} 的录像（加 --apply）")
        return 0
    deleted = release(args.container, args.recordings, args.bvid)
    print(f"RELEASED: stopped {args.container}, deleted {len(deleted)} files under {args.recordings}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
