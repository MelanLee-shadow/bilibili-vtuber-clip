#!/usr/bin/env python3
"""Fetch the public official pictures of streamers the channels collaborate with (the person asset pack).

    fetch_person_assets.py --out DIR                      refresh everyone in the manifest
    fetch_person_assets.py --out DIR --add 名字:MID        add a streamer (MID: her bilibili account id), then refresh
    fetch_person_assets.py --out DIR --garb 名字:SUIT_ID   record her bilibili decoration (emote pack) id, then refresh
    fetch_person_assets.py --out DIR --check              verify DIR against the manifest; changes nothing, exit 1 on a difference
    fetch_person_assets.py --out DIR --grid               also write <id>.grid.png for pictures whose face is not measured

Sources, all read without login, cookie or account (a source that asks for one is not used):
- psplive.com member config: the transparent standing picture and the transparent avatar (matched by account id);
- api.bilibili.com/x/web-interface/card: the account's current avatar;
- api.bilibili.com/x/garb/v2/mall/suit/detail: the emotes of a decoration whose id the manifest records.

The pictures are written under DIR/<mid>/ and never into the repository.  The lane reads them from its own shared
assets on the media host, <work_root>/assets/people (manual_lane.json's work_root; layout.people_dir; AUTOSLICE_PEOPLE_DIR
overrides), so that is the DIR to fetch into there, as the lane's user.  A refresh rewrites the manifest it reads
(fetched_at, and a changed picture's record): on the media host pass --manifest a copy, not the deployed one; --check
writes nothing.  The manifest
(assets/manual_lane/person_assets.v1.json) keeps, per picture, where it came from, when, its sha256, size, whether it
has a transparent ground, the figure's box (`fig`), which picture edges cut the figure (`cut_edges`) and the measured
face box (`face`, kept while the bytes are unchanged).  A picture whose bytes changed moves the old record to
`superseded` and loses its face until it is measured again (--grid, then write `face` into the manifest); meanwhile,
like a colleague just added, her face is read on the media host when a cover needs it (cover_pack_guests.faces).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "assets/manual_lane/person_assets.v1.json"
SCHEMA = "manual-lane-person-assets.v1"
PSPLIVE = "https://psplive.com/"
CARD = "https://api.bilibili.com/x/web-interface/card?mid={mid}"
GARB = "https://api.bilibili.com/x/garb/v2/mall/suit/detail?item_id={suit}&part=suit"
SUFFIX = {"WEBP": ".webp", "PNG": ".png", "JPEG": ".jpg", "GIF": ".gif"}


def http_get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=40) as response:   # the fixed https sources listed above
        return response.read()


def psplive_members(page: str, config: str) -> dict[int, dict[str, str]]:
    """{account id: {key, name, body, avatar}} from the member config script the home page loads (a JavaScript literal)."""
    base = PSPLIVE + "static/images/"
    members = {}
    for block in config.split("{key:")[1:]:
        fields = {name: re.search(pattern, block) for name, pattern in (
            ("key", r'^"([^"]+)"'), ("name", r'name:"([^"]+)"'), ("mid", r"buid:(0x[0-9a-fA-F]+|\d+)"),
            ("body", r'body_image:"([^"]+)"'), ("avatar", r'avatar_image:"([^"]+)"'))}
        if all(fields.values()):
            members[int(fields["mid"].group(1), 0)] = {"key": fields["key"].group(1), "name": fields["name"].group(1),
                                                       "body": base + fields["body"].group(1),
                                                       "avatar": base + fields["avatar"].group(1), "page": page}
    return members


def psplive_config_url(home: str) -> str:
    match = re.search(r"static/js/homepage-config-[0-9a-zA-Z]+\.js", home)
    if not match:
        raise SystemExit("PSPLIVE_CONFIG_NOT_FOUND: the home page no longer names its member config")
    return PSPLIVE + match.group(0)


def facts(data: bytes) -> dict:
    """What the cover layout needs to know about a picture, read from its bytes."""
    with Image.open(io.BytesIO(data)) as im:
        fmt, size = im.format, list(im.size)
        alpha = im.convert("RGBA").getchannel("A")
    box = alpha.point(lambda v: 255 if v > 128 else 0).getbbox()
    transparent = alpha.getextrema()[0] < 128
    fig = list(box) if box else [0, 0, *size]
    edges = [side for side, cut in zip("LTRB", (fig[0] <= 0, fig[1] <= 0, fig[2] >= size[0], fig[3] >= size[1]), strict=True) if cut]
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "format": fmt, "size": size,
            "alpha": transparent, "fig": fig if transparent else None, "cut_edges": edges if transparent else None}


def merged(person: dict, found: list[dict], now: str) -> dict:
    """The person's record with the pictures just fetched: an unchanged picture keeps its record (and its measured
    face); a changed one replaces it and the old record goes to `superseded`; a picture no source lists any more stays."""
    old = {a["id"]: a for a in person.get("assets") or []}
    superseded = list(person.get("superseded") or [])
    assets = []
    for new in found:
        before = old.pop(new["id"], None)
        if before and before["sha256"] == new["sha256"]:
            assets.append(before)
            continue
        if before:
            superseded.append(dict(before, superseded_at=now))
        assets.append(dict(new, fetched_at=now, face=None))
    return dict(person, assets=[*assets, *old.values()], superseded=superseded)


def sources_of(person: dict, members: dict[int, dict[str, str]]) -> list[dict]:
    """[{id, kind, source_page, source_url, label?}] for one streamer."""
    mid = int(person["bilibili_mid"])
    out = []
    member = members.get(mid)
    if member:
        out += [{"id": f"psplive-{kind}", "kind": kind, "source_page": member["page"], "source_url": member[kind]}
                for kind in ("body", "avatar")]
    card = json.loads(http_get(CARD.format(mid=mid)))
    if card.get("code") == 0:
        out.append({"id": "bilibili-face", "kind": "face", "source_page": f"https://space.bilibili.com/{mid}",
                    "source_url": card["data"]["card"]["face"]})
    suit = (person.get("sources") or {}).get("garb_suit_id")
    if suit:
        detail = json.loads(http_get(GARB.format(suit=suit)))
        if detail.get("code") != 0:
            raise SystemExit(f"GARB_SUIT_UNREADABLE: {person['name']} {suit}: {detail.get('message')}")
        for package in (detail["data"].get("suit_items") or {}).get("emoji_package") or []:
            for n, item in enumerate(package.get("items") or [], 1):
                props = item.get("properties") or {}
                out.append({"id": f"garb-{suit}-{n:02d}", "kind": "emote", "label": item.get("name"),
                            "sale_type": props.get("sale_type"), "source_url": props["image"],
                            "source_page": f"https://www.bilibili.com/h5/mall/suit/detail?id={suit}"})
    return out


def grid(data: bytes, out: Path) -> None:
    """The picture on a grey ground with a line every 50 px (labelled every 100), to read the face box off."""
    with Image.open(io.BytesIO(data)) as im:
        picture = im.convert("RGBA")
    canvas = Image.new("RGBA", picture.size, (150, 150, 150, 255))
    canvas.alpha_composite(picture)
    draw = ImageDraw.Draw(canvas)
    for x in range(0, picture.width, 50):
        draw.line([(x, 0), (x, picture.height)], fill=(255, 0, 0, 255) if x % 100 == 0 else (255, 170, 170, 255))
        if x % 100 == 0:
            draw.text((x + 2, 2), str(x), fill=(255, 255, 0, 255))
    for y in range(0, picture.height, 50):
        draw.line([(0, y), (picture.width, y)], fill=(255, 0, 0, 255) if y % 100 == 0 else (255, 170, 170, 255))
        if y % 100 == 0:
            draw.text((2, y + 2), str(y), fill=(255, 255, 0, 255))
    canvas.convert("RGB").save(out)


def dumps(manifest: dict) -> str:
    """The manifest as text: one picture per line, so a refresh shows as the lines that changed."""
    def row(value: dict) -> str:
        return json.dumps(value, ensure_ascii=False)
    head = json.dumps({k: v for k, v in manifest.items() if k != "people"}, ensure_ascii=False, indent=1)
    people = []
    for person in manifest["people"]:
        fields = [f'   {json.dumps(k, ensure_ascii=False)}: {row(v)}' for k, v in person.items() if k not in ("assets", "superseded")]
        lists = [f'   "{k}": [' + "".join("\n    " + row(a) + ("," if i < len(person[k]) - 1 else "") for i, a in enumerate(person[k]))
                 + ("\n   ]" if person[k] else "]") for k in ("assets", "superseded")]
        people.append("  {\n" + ",\n".join([*fields, *lists]) + "\n  }")
    return head[:-2] + ',\n "people": [\n' + ",\n".join(people) + "\n ]\n}\n"


def check(manifest: dict, out: Path) -> list[str]:
    """Every difference between DIR and the manifest (a missing file, other bytes)."""
    problems = []
    for person in manifest["people"]:
        for asset in person["assets"]:
            path = out / asset["file"]
            if not path.is_file():
                problems.append(f"MISSING {person['name']} {asset['id']} {path}")
            elif hashlib.sha256(path.read_bytes()).hexdigest() != asset["sha256"]:
                problems.append(f"CHANGED {person['name']} {asset['id']} {path}")
    return problems


def refresh(manifest: dict, out: Path, *, grids: bool, now: str) -> dict:
    home = http_get(PSPLIVE).decode("utf-8")
    config_url = psplive_config_url(home)
    members = psplive_members(config_url, http_get(config_url).decode("utf-8"))
    people = []
    for person in manifest["people"]:
        mid = int(person["bilibili_mid"])
        found = []
        for source in sources_of(person, members):
            data = http_get(source["source_url"])
            info = facts(data)
            rel = f"{mid}/{source['id']}{SUFFIX[info.pop('format')]}"
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            (out / rel).write_bytes(data)
            found.append({**source, "file": rel, **info})
        person = merged(person, found, now)
        if members.get(mid):
            person["sources"] = dict(person.get("sources") or {}, psplive_key=members[mid]["key"])
        for asset in person["assets"] if grids else []:
            if asset.get("alpha") and asset.get("face") is None and asset["kind"] != "emote":
                grid((out / asset["file"]).read_bytes(), out / f"{mid}/{asset['id']}.grid.png")
        print(f"{person['name']}: {len(found)} pictures, {sum(1 for a in person['assets'] if a.get('face'))} with a measured face")
        people.append(person)
    return dict(manifest, people=people)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, type=Path, help="the pack's media directory (never inside the repository)")
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--add", action="append", default=[], metavar="NAME:MID")
    parser.add_argument("--garb", action="append", default=[], metavar="NAME:SUIT_ID")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--grid", action="store_true")
    args = parser.parse_args(argv)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA:
        raise SystemExit(f"{args.manifest}: schema_version must be {SCHEMA}")
    out = args.out.resolve()
    if out.is_relative_to(REPO):
        raise SystemExit("--out must be outside the repository: the pictures are not committed")
    if args.check:
        problems = check(manifest, out)
        print("\n".join(problems) or "OK")
        return 1 if problems else 0
    by_name = {p["name"]: p for p in manifest["people"]}
    for name, mid in (item.rsplit(":", 1) for item in args.add):
        if name not in by_name:
            by_name[name] = {"name": name, "bilibili_mid": int(mid), "sources": {}, "assets": [], "superseded": []}
            manifest["people"].append(by_name[name])
    for name, suit in (item.rsplit(":", 1) for item in args.garb):
        by_name[name]["sources"] = dict(by_name[name].get("sources") or {}, garb_suit_id=int(suit))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = refresh(manifest, out, grids=args.grid, now=now)
    args.manifest.write_text(dumps(manifest), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
