#!/usr/bin/env python3
"""The audio of the guests' own public recordings of one broadcast day, for step 4's arrival evidence
(scripts/arrival_speakers.py: who speaks, from the order the same words reach two streams).

usage: guest_recording_audio.py --date YYYY-MM-DD --out-dir DIR --guest NAME [--guest NAME ...]

For each guest without audio in DIR/index.json: search 「<name> 录播」 and the live replay collections of any public accounts
resolved from the active channel's assets. Read back to the broadcast day's start, merge by BVID, and prefer the guest's own
replays. Space lookup problems are recorded in the index. A video counts when
it was published within WINDOW_H hours of the broadcast day's start (04:00 Beijing, U429), lasts at least MIN_MINUTES,
its title or uploader carries the guest's name (the name without its Latin tail counts: 礼墨Sumi's recordings are
titled 【礼墨】), and a date written in its title is the broadcast day's (【2026.11.24-19:01】 is not 11-23's).  At most MAX_VIDEOS videos per guest; of each, the audio-only track of every part that long is saved
as DIR/<bvid>-<cid>.m4s (never the picture).  Whether a file really is the same session is not decided here: the
arrival script finds the clip in it or reports NOT_FOUND.  A guest searched without result is searched again after
RETRY_MINUTES (a recording group uploads hours after the stream).  Prints one line: GUEST_AUDIO <json of the index>.
Public endpoints only, no login; the same transport and limits as the external duplicate check.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import sys
from collections.abc import Iterator
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.autoslice.external_duplicate_check import PublicBilibili, broadcast_day_start
from src.autoslice.knowledge.knowledge_graph import NODES_FILE, read_nodes
from src.autoslice.net.public_bilibili_search import API, Json, JsonMap, VerificationRequired, obj
from src.autoslice.profile.channel_profile import PROFILE_ENV, load_channel_profile
from src.autoslice.profile.streamer_registry_crawler import reviewed_account_records
from src.autoslice.timely_term_crawler import BILIBILI_USER_AGENT, WHOLE_RANGE, BoundedHttpClient, CrawlError

WINDOW_H = 72
MIN_MINUTES = 30
MAX_VIDEOS = 2
RETRY_MINUTES = 60
MAX_BYTES = 900 * 1024 * 1024
SPACE_MAX_PAGES = 20
PUBLIC_READ_ERRORS = (CrawlError, OSError, ValueError, HTTPException)
SPACE_MID = re.compile(r"https://space\.bilibili\.com/([1-9][0-9]*)/?")
BVID = re.compile(r"BV[0-9A-Za-z]{10}")


def short_name(name: str) -> str:
    """A streamer's name without its Latin tail (礼墨Sumi -> 礼墨, 安晚awa -> 安晚); the name itself when nothing is left."""
    return re.sub(r"[A-Za-z0-9_ ]+$", "", name).strip() or name


def minutes(value: object) -> float:
    """A search row's duration (「274:25」 minutes:seconds, or h:m:s) in minutes."""
    parts = [float(p) for p in str(value or "0").split(":") if p.strip().replace(".", "", 1).isdigit()]
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds / 60


def title_dates(title: str) -> set[str]:
    """The dates a title writes out, as YYYYMMDD (2026.11.23,, 20261123)."""
    return {f"{y}{int(m):02d}{int(d):02d}" for y, m, d in re.findall(r"(20\d\d)[.\-/年]?(\d{1,2})[.\-/月]?(\d{1,2})", title)}


def wanted(row: dict[str, object], names: tuple[str, ...], day_start: float, day: str = "") -> bool:
    title = re.sub(r"<[^>]+>", "", str(row.get("title") or ""))
    where = title + " " + str(row.get("author") or "")
    published = float(row.get("pubdate") or 0)      # type: ignore[arg-type]
    dates = title_dates(title)
    return (day_start <= published <= day_start + WINDOW_H * 3600 and minutes(row.get("duration")) >= MIN_MINUTES
            and any(n and n in where for n in names) and (not dates or not day or day in dates))


def _objects(value: Json, label: str) -> list[JsonMap]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label}: expected list")
    return [obj(row, label) for row in value]


def _positive_int(value: Json) -> int:
    return int(str(value)) if re.fullmatch(r"[1-9][0-9]*", str(value)) else 0


def _problem(notes: list[str], where: str, exc: BaseException) -> None:
    notes.append(f"{where}: {type(exc).__name__}: {str(exc)[:200]}")


def resolve_guest_mids(name: str, notes: list[str], *, root: Path = ROOT) -> tuple[int, ...]:
    """Find public accounts by the active profile's reviewed names, registry members, and person nodes."""
    if not os.environ.get(PROFILE_ENV):
        notes.append(f"{PROFILE_ENV} unset; guest space lookup skipped")
        return ()
    try:
        profile = load_channel_profile(root)
    except (OSError, ValueError) as exc:
        _problem(notes, "channel profile", exc)
        return ()

    names = {name.strip().casefold(), short_name(name.strip()).casefold()}
    mids: set[int] = set()
    assets_read = False
    try:
        for node in read_nodes(profile.asset_root / NODES_FILE):
            if node.kind != "person" or node.status != "accepted":
                continue
            surfaces = {surface.strip().casefold() for surface in node.surfaces()}
            if not names & surfaces:
                continue
            for source in node.sources:
                match = SPACE_MID.fullmatch(source.ref)
                if match:
                    mids.add(int(match[1]))
        assets_read = True
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        _problem(notes, NODES_FILE, exc)

    sources = profile.asset_files.get("streamer_registry_sources", profile.asset_root / "streamer_registry_sources.v1.json")
    base = Path(os.environ.get("AUTOSLICE_BASE") or root)
    snapshots = dict.fromkeys([base / "state/streamer_registry.json", root / "state/streamer_registry.json",
                               profile.asset_files.get("streamer_registry")])
    for path in (sources, *snapshots):
        if path is None:
            continue
        try:
            data = obj(json.loads(path.read_text(encoding="utf-8")), path.name)
            records = reviewed_account_records(data) if path == sources else _objects(data.get("members"), "registry members")
            for record in records:
                surfaces = [record.get("canonical"), record.get("account_name")]
                for field in ("aliases", "official_surfaces"):
                    values = record.get(field)
                    if isinstance(values, list):
                        surfaces.extend(values)
                # The reviewed-account reader validates the MID and returns it in the homepage.
                mid = _positive_int(record["homepage"].rsplit("/", 1)[-1] if path == sources else record.get("official_mid"))
                if mid and names.intersection(s.strip().casefold() for s in surfaces if isinstance(s, str)):
                    mids.add(mid)
            assets_read = True
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            _problem(notes, path.name, exc)
    if not mids:
        notes.append("no public Bilibili MID for guest" if assets_read else "no readable guest account assets")
    return tuple(sorted(mids))


def _space_data(api: PublicBilibili, endpoint: str, **params: str | int) -> JsonMap:
    data = obj(api.get(f"{API}{endpoint}?{urlencode(params)}").get("data"), "space data")
    if data.get("v_voucher"):
        raise VerificationRequired("BILIBILI_SPACE_VERIFICATION_REQUIRED")
    return data


def _last_page(data: JsonMap, page: int, size: int, count: int) -> bool:
    info = data.get("page")
    total = _positive_int(info.get("total")) if isinstance(info, dict) else 0
    return count == 0 or (page * size >= total if total else count < size)


def _replay_collections(api: PublicBilibili, mid: int) -> Iterator[tuple[str, int]]:
    seen: set[tuple[str, int]] = set()
    for page in range(1, SPACE_MAX_PAGES + 1):
        data = _space_data(api, "/x/polymer/web-space/seasons_series_list", mid=mid, page_num=page, page_size=20)
        listings = obj(data.get("items_lists", data), "space collections")
        count = 0
        for kind, key in (("series", "series_list"), ("season", "seasons_list")):
            items = _objects(listings.get(key), key)
            count += len(items)
            for item in items:
                meta = obj(item.get("meta", item), "collection metadata")
                collection_id = _positive_int(meta.get(f"{kind}_id"))
                collection = (kind, collection_id)
                if collection_id and collection not in seen and re.search(r"回放|录播", str(meta.get("name") or "")):
                    seen.add(collection)
                    yield collection
        if _last_page(listings, page, 20, count):
            return
    raise CrawlError("space collection page limit reached")


def _archive_time(row: JsonMap) -> float:
    for key in ("pubdate", "ctime", "created"):
        value = row.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return 0.0


def _replay_archives(api: PublicBilibili, mid: int, kind: str, collection_id: int, since: float) -> Iterator[JsonMap]:
    newest_first, previous = True, float("inf")
    for page in range(1, SPACE_MAX_PAGES + 1):
        if kind == "season":
            data = _space_data(api, "/x/polymer/web-space/seasons_archives_list", mid=mid, season_id=collection_id,
                               sort_reverse="true", page_num=page, page_size=30)
        else:
            data = _space_data(api, "/x/series/archives", mid=mid, series_id=collection_id, only_normal="true",
                               sort="desc", pn=page, ps=30)
        rows = _objects(data.get("archives"), "space archives")
        dated = 0
        for row in rows:
            published = _archive_time(row)
            if published:
                newest_first = newest_first and published <= previous
                previous = published
                dated += 1
            if published >= since:
                yield {**row, "pubdate": published}
        if _last_page(data, page, 30, len(rows)) or (newest_first and dated == len(rows) and previous < since):
            return
    raise CrawlError("space archive page limit reached before the broadcast day")


def _space_replays(api: PublicBilibili, mid: int, names: tuple[str, ...], day_start: float, day: str,
                   notes: list[str]) -> Iterator[JsonMap]:
    found_collection = found_replay = False
    try:
        for kind, collection_id in _replay_collections(api, mid):
            found_collection = True
            try:
                for row in _replay_archives(api, mid, kind, collection_id, day_start):
                    if not BVID.fullmatch(str(row.get("bvid") or "")):
                        continue
                    # These archive rows use seconds and may omit the owner of the resolved space.
                    duration = row.get("duration")
                    owner = row.get("owner")
                    author = owner.get("name") if isinstance(owner, dict) else row.get("author")
                    candidate = {**row, "author": author or names[0],
                                 "duration": f"0:{duration}" if isinstance(duration, (int, float)) else duration}
                    if wanted(candidate, names, day_start, day):
                        found_replay = True
                        yield candidate
            except PUBLIC_READ_ERRORS as exc:
                _problem(notes, f"space MID {mid} {kind} {collection_id}", exc)
        if not found_collection:
            notes.append(f"space MID {mid} has no replay collections")
        elif not found_replay:
            notes.append(f"space MID {mid} returned no replay matching the broadcast day")
    except PUBLIC_READ_ERRORS as exc:
        _problem(notes, f"space MID {mid} collections", exc)


def find(api: PublicBilibili, name: str, day_start: float, day: str, *, mids: tuple[int, ...] = (),
         space_api: PublicBilibili | None = None, notes: list[str] | None = None) -> tuple[list[JsonMap], bool]:
    """The guest's videos accepted by `wanted`, best first, and whether the keyword search covered its window."""
    names = (name, short_name(name))
    notes = [] if notes is None else notes
    search_error = None
    try:
        found, covered = api.search_window(f"{short_name(name)} 录播", since=day_start)
        rows = [row for row in found if row.get("bvid") and wanted(row, names, day_start, day)]
    except PUBLIC_READ_ERRORS as exc:
        search_error = exc
        rows, covered = [], False
    official = [row for mid in mids for row in _space_replays(space_api or api, mid, names, day_start, day, notes)]
    if search_error is not None:
        if not official:
            raise search_error
        _problem(notes, "site-wide search", search_error)
    official.sort(key=lambda r: -minutes(r.get("duration")))
    rows.sort(key=lambda r: ("录播" not in str(r.get("title")), -minutes(r.get("duration"))))
    merged: dict[str, JsonMap] = {}
    for row in [*official, *rows]:
        merged.setdefault(str(row["bvid"]), row)
    return list(merged.values()), covered


def fetch(api: PublicBilibili, now: dt.datetime, bvid: str, out_dir: Path) -> list[dict[str, object]]:
    files: list[dict[str, object]] = []
    for page in api.pages(bvid):
        if not isinstance(page, dict) or float(page.get("duration") or 0) < MIN_MINUTES * 60:      # type: ignore[arg-type]
            continue
        cid = int(page["cid"])      # type: ignore[arg-type]
        path = out_dir / f"{bvid}-{cid}.m4s"
        if not path.is_file():
            client = BoundedHttpClient(allowed_hosts=frozenset({"bilivideo.com", "bilivideo.cn", "bilibili.com"}),
                                       max_requests=1, max_response_bytes=MAX_BYTES, timeout_seconds=900, now=now)
            body = client.fetch(api.audio_url(bvid, cid), headers={
                "User-Agent": BILIBILI_USER_AGENT, "Range": WHOLE_RANGE,
                "Referer": f"https://www.bilibili.com/video/{bvid}/"}).body
            tmp = path.with_suffix(".part")
            tmp.write_bytes(body)
            tmp.rename(path)
        files.append({"bvid": bvid, "cid": cid, "part": page.get("part"), "duration_s": page.get("duration"), "path": str(path)})
    return files


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--guest", action="append", required=True)
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    day_start = broadcast_day_start(dt.date.fromisoformat(args.date))
    index_path = args.out_dir / "index.json"
    with open(args.out_dir / "index.lock", "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {"date": args.date, "guests": {}}
        api = PublicBilibili(BoundedHttpClient(allowed_hosts=frozenset({"bilibili.com", "hdslb.com"}), max_requests=120,
                                               timeout_seconds=15, now=now), now=now, min_interval_seconds=1.0)
        # Space pages have their own budget so an incomplete listing cannot exhaust search or audio requests.
        space_api = PublicBilibili(BoundedHttpClient(allowed_hosts=frozenset({"bilibili.com"}), max_requests=120,
                                                     timeout_seconds=15, now=now), now=now)
        for name in args.guest:
            rec = index["guests"].get(name) or {}
            searched = dt.datetime.fromisoformat(rec["searched_at"]) if rec.get("searched_at") else None
            if rec.get("files") or (searched and (now - searched).total_seconds() < RETRY_MINUTES * 60):
                continue
            notes: list[str] = []
            rec = {"searched_at": now.isoformat(), "files": [], "videos": [], "space_notes": notes}
            mids = resolve_guest_mids(name, notes)
            try:
                rows, rec["window_covered"] = find(api, name, day_start, args.date.replace("-", ""),
                                                    mids=mids, space_api=space_api, notes=notes)
            except PUBLIC_READ_ERRORS as exc:
                rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
                rows = []
            for row in rows[:MAX_VIDEOS]:
                bvid = str(row["bvid"])
                rec["videos"].append({"bvid": bvid, "title": re.sub(r"<[^>]+>", "", str(row.get("title"))),
                                      "uploader": row.get("author")})
                try:
                    rec["files"] += fetch(api, now, bvid, args.out_dir)
                except (*PUBLIC_READ_ERRORS, KeyError, TypeError) as exc:
                    rec.setdefault("error", f"{type(exc).__name__}: {exc}"[:300])
            index["guests"][name] = rec
            index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("GUEST_AUDIO " + json.dumps(index, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
