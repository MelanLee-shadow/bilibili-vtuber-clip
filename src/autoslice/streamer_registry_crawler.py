"""Organization-neutral, occurrence-neutral streamer registry crawler.

The registry answers only "which official entity/name exists?".  It is a
stable identity anchor for the separate daily community-name crawler; it is
never cue-occurrence evidence and never authorizes a subtitle rewrite.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Mapping

from .profile.streamer_registry_crawler import StreamerRegistryError as StreamerRegistryError, _safe_atom as _safe_atom, load_source_config as load_source_config, reviewed_account_records as reviewed_account_records


SNAPSHOT_SCHEMA = "vtuber-slice.streamer-registry.v1"
SNAPSHOT_TTL = dt.timedelta(days=35)
OCCURRENCE_POLICY = "ENTITY_EXISTENCE_ONLY_NOT_CUE_OCCURRENCE_EVIDENCE"
_SPACE_URL_RX = re.compile(
    r"(?P<name>[^\s：:\n|]{1,64})[：:]\s*https?://space\.bilibili\.com/(?P<mid>[0-9]{1,32})"
)
_HTML_RX = re.compile(r"<[^>]{1,256}>")
_ASCII_SUFFIX_RX = re.compile(r"^(.+?)([A-Za-z][A-Za-z0-9_. -]{0,31})$")


def reviewed_accounts_context(path: Path, *, as_of: dt.datetime | None = None) -> str:
    """Render reviewed source records for the existing glossary consumer."""
    records = reviewed_account_records(load_source_config(path), as_of=as_of)
    if not records:
        return ""
    lines = [
        "已核实主播资料与历史观看事件（人工核实的来源补充，非完整名单爬虫刷新；",
        "账号与事件按源录播日期提供；所属仅为核实日期观察到的账号简介，",
        "不回溯断言录播时所属或出道日期；历史观看/评论录播切片不代表实时联动。",
        "只供实体及话题候选，不证明当前句出现，也不授权改字或声称在场）:",
    ]
    lines.extend("- " + json.dumps(row, ensure_ascii=False, sort_keys=True) for row in records)
    return "\n".join(lines) + "\n"


def _surface_parts(surface: str) -> tuple[str, ...]:
    match = _ASCII_SUFFIX_RX.fullmatch(surface)
    if not match:
        return (surface,)
    left = match.group(1).strip(" _-")
    right = match.group(2).strip(" _-")
    return tuple(item for item in (surface, left, right) if item)


def _member_key(*, organization: str, surface: str, official_mid: int | None) -> str:
    if official_mid is not None:
        return f"bilibili:{official_mid}"
    digest = hashlib.sha256(
        f"{organization}\0{unicodedata.normalize('NFKC', surface).casefold()}".encode("utf-8")
    ).hexdigest()[:20]
    return f"{organization}:surface:{digest}"


def _add_member(
    members: dict[str, dict[str, Any]],
    *,
    organization: str,
    canonical: str,
    surfaces: list[str],
    aliases: list[str],
    official_mid: int | None,
    source: Mapping[str, Any],
) -> None:
    canonical = _safe_atom(canonical, label="member canonical")
    cleaned_surfaces = {
        _safe_atom(item, label=f"{canonical}.official_surface") for item in surfaces if item
    }
    cleaned_surfaces.add(canonical)
    cleaned_aliases = {
        _safe_atom(item, label=f"{canonical}.alias") for item in aliases if item
    }
    key = _member_key(
        organization=organization,
        surface=canonical,
        official_mid=official_mid,
    )
    row = members.setdefault(
        key,
        {
            "entity_id": key,
            "canonical": canonical,
            "official_surfaces": set(),
            "aliases": set(),
            "official_mid": official_mid,
            "affiliations": set(),
            "official_sources": {},
        },
    )
    # A Bilibili MID is the identity authority.  Prefer the more descriptive
    # official surface if a later announcement supplies it.
    if len(canonical) > len(row["canonical"]):
        row["canonical"] = canonical
    row["official_surfaces"].update(cleaned_surfaces)
    row["aliases"].update(cleaned_aliases)
    row["affiliations"].add(organization)
    source_url = str(source["url"])
    row["official_sources"][source_url] = dict(source)


def _parse_psplive(
    *,
    payload: Mapping[str, Any],
    source: Mapping[str, Any],
    legacy_config: Mapping[str, Any],
    members: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    from src.autoslice.psplive_roster_crawler import build_snapshot

    generated_at = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    snapshot = build_snapshot(
        api_payloads=[payload], config=legacy_config, generated_at=generated_at
    )
    provenance = snapshot["sources"][0]
    public_url = str(provenance["url"])
    for row in snapshot["members"]:
        _add_member(
            members,
            organization=str(source["organization_id"]),
            canonical=str(row["canonical"]),
            surfaces=[str(row["official_surface"])],
            aliases=list(row["aliases"]),
            official_mid=None,
            source={
                "source_id": str(source["source_id"]),
                "kind": str(source["kind"]),
                "url": public_url,
                "title": str(provenance["title"]),
            },
        )
    return {
        "source_id": str(source["source_id"]),
        "kind": str(source["kind"]),
        "url": public_url,
        "member_count": len(snapshot["members"]),
    }


def _parse_virtuareal_api(
    *,
    payload: Mapping[str, Any],
    source: Mapping[str, Any],
    members: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    rows = payload.get("content")
    if not isinstance(rows, list) or len(rows) < int(source["minimum_members"]):
        raise StreamerRegistryError("VirtuaReal member API returned an unexpectedly short list")
    accepted = 0
    for index, item in enumerate(rows):
        if not isinstance(item, Mapping):
            raise StreamerRegistryError(f"VirtuaReal member {index} is malformed")
        name_cn = _safe_atom(item.get("nameCn"), label=f"VirtuaReal member {index}.nameCn")
        name_en_raw = item.get("nameEn")
        name_en = _safe_atom(name_en_raw, label=f"VirtuaReal member {index}.nameEn") if name_en_raw else ""
        try:
            official_mid = int(str(item.get("bilibiliUID")))
        except ValueError as exc:
            raise StreamerRegistryError(f"VirtuaReal member {index} has invalid bilibiliUID") from exc
        project = _safe_atom(item.get("project"), label=f"VirtuaReal member {index}.project")
        full_surface = f"{name_cn}{name_en}" if name_en else name_cn
        _add_member(
            members,
            organization=str(source["organization_id"]),
            canonical=full_surface,
            surfaces=[name_cn, name_en, full_surface],
            aliases=[],
            official_mid=official_mid,
            source={
                "source_id": str(source["source_id"]),
                "kind": str(source["kind"]),
                "url": str(source["public_url"]),
                "project": project,
            },
        )
        accepted += 1
    return {
        "source_id": str(source["source_id"]),
        "kind": str(source["kind"]),
        "url": str(source["public_url"]),
        "member_count": accepted,
    }


def _parse_virtuareal_announcements(
    *,
    payload: Mapping[str, Any],
    source: Mapping[str, Any],
    generated_at: dt.datetime,
    members: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if payload.get("code") != 0:
        raise StreamerRegistryError("VirtuaReal announcement search was not successful")
    rows = payload.get("data", {}).get("result")
    if not isinstance(rows, list):
        raise StreamerRegistryError("VirtuaReal announcement search result is malformed")
    owner_mid = int(source["owner_mid"])
    title_anchor = str(source["title_contains"])
    announcement_count = 0
    found_mids: set[int] = set()
    for row in rows:
        if (
            not isinstance(row, Mapping)
            or int(row.get("mid") or 0) != owner_mid
            or row.get("author") != source["owner_name"]
        ):
            continue
        title = _HTML_RX.sub("", str(row.get("title") or ""))
        if title_anchor not in title:
            continue
        try:
            published_at = dt.datetime.fromtimestamp(int(row.get("pubdate") or 0), dt.timezone.utc)
        except (OSError, OverflowError, ValueError):
            continue
        if published_at > generated_at.astimezone(dt.timezone.utc):
            continue
        bvid = str(row.get("bvid") or "")
        if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
            continue
        announcement_count += 1
        public_url = f"https://www.bilibili.com/video/{bvid}/"
        for match in _SPACE_URL_RX.finditer(str(row.get("description") or "")):
            surface = _safe_atom(match.group("name"), label="VirtuaReal announcement member")
            official_mid = int(match.group("mid"))
            found_mids.add(official_mid)
            parts = _surface_parts(surface)
            _add_member(
                members,
                organization=str(source["organization_id"]),
                canonical=surface,
                surfaces=list(parts),
                aliases=[],
                official_mid=official_mid,
                source={
                    "source_id": str(source["source_id"]),
                    "kind": str(source["kind"]),
                    "url": public_url,
                    "title": title[:120],
                    "published_at": published_at.isoformat(timespec="seconds"),
                },
            )
    if announcement_count < int(source["minimum_announcements"]):
        raise StreamerRegistryError("too few official VirtuaReal announcements were verified")
    if len(found_mids) < int(source["minimum_members"]):
        raise StreamerRegistryError("too few VirtuaReal announcement members were parsed")
    return {
        "source_id": str(source["source_id"]),
        "kind": str(source["kind"]),
        "url": str(source["public_url"]),
        "announcement_count": announcement_count,
        "member_count": len(found_mids),
    }


def _parse_source(
    *,
    kind: object,
    payload: Mapping[str, Any],
    source: Mapping[str, Any],
    legacy_config: Mapping[str, Any],
    generated_at: dt.datetime,
    members: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if kind == "psplive_bilibili_video":
        return _parse_psplive(
            payload=payload, source=source, legacy_config=legacy_config, members=members
        )
    if kind == "virtuareal_member_api":
        return _parse_virtuareal_api(payload=payload, source=source, members=members)
    if kind == "virtuareal_bilibili_announcements":
        return _parse_virtuareal_announcements(
            payload=payload, source=source, generated_at=generated_at, members=members
        )
    raise StreamerRegistryError(f"unsupported source kind: {kind}")


def _within_snapshot_ttl(fetched_at: object, generated_at: dt.datetime) -> bool:
    try:
        parsed = dt.datetime.fromisoformat(str(fetched_at))
    except ValueError:
        return False
    if parsed.tzinfo is None or parsed > generated_at:
        return False
    return generated_at - parsed <= SNAPSHOT_TTL


def build_snapshot(
    *,
    payloads: Mapping[str, Mapping[str, Any]],
    config: Mapping[str, Any],
    legacy_psplive_config: Mapping[str, Any],
    generated_at: dt.datetime,
    previous: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the registry per source.

    Each source is parsed in isolation. A source whose fresh payload is missing
    or fails its own minimum gates falls back to its last-good payload (``previous``,
    keyed by source_id, ``{"fetched_at": iso, "payload": {...}}``) while that payload is
    inside the snapshot TTL; the provenance row is then marked ``stale``. A source
    with neither is marked ``unavailable``. The snapshot stays ``fresh`` overall.
    """
    if generated_at.tzinfo is None or generated_at.utcoffset() is None:
        raise StreamerRegistryError("generated_at must be timezone-aware")
    members: dict[str, dict[str, Any]] = {}
    provenance: list[dict[str, Any]] = []
    previous = previous or {}
    for source in config["sources"]:
        source_id = str(source["source_id"])
        kind = source["kind"]
        candidates: list[tuple[str, Mapping[str, Any], str]] = []
        fresh = payloads.get(source_id)
        if isinstance(fresh, Mapping):
            candidates.append(("fresh", fresh, generated_at.isoformat(timespec="seconds")))
        last_good = previous.get(source_id)
        if (
            isinstance(last_good, Mapping)
            and isinstance(last_good.get("payload"), Mapping)
            and _within_snapshot_ttl(last_good.get("fetched_at"), generated_at)
        ):
            candidates.append(("stale", last_good["payload"], str(last_good["fetched_at"])))
        reasons: list[str] = []
        for status, payload, fetched_at in candidates:
            backup = copy.deepcopy(members)
            try:
                entry = _parse_source(
                    kind=kind,
                    payload=payload,
                    source=source,
                    legacy_config=legacy_psplive_config,
                    generated_at=generated_at,
                    members=members,
                )
            except (StreamerRegistryError, KeyError, TypeError, ValueError) as exc:
                members.clear()
                members.update(backup)
                reasons.append(f"{status}: {type(exc).__name__}: {exc}")
                continue
            entry.update({"status": status, "fetched_at": fetched_at})
            provenance.append(entry)
            break
        else:
            provenance.append({
                "source_id": source_id,
                "kind": str(kind),
                "url": str(source.get("public_url") or source.get("api_url") or ""),
                "status": "unavailable",
                "reason": "; ".join(reasons) or "no payload and no last-good payload",
            })
    if not any(row["status"] in {"fresh", "stale"} for row in provenance):
        raise StreamerRegistryError("no official source could be refreshed or reused")
    rendered_members: list[dict[str, Any]] = []
    for row in members.values():
        canonical = row["canonical"]
        official_surfaces = sorted(
            row["official_surfaces"], key=lambda item: (item.casefold(), item)
        )
        aliases = sorted(
            (row["aliases"] - set(official_surfaces) - {canonical}),
            key=lambda item: (item.casefold(), item),
        )
        rendered_members.append(
            {
                "entity_id": row["entity_id"],
                "canonical": canonical,
                "official_surfaces": official_surfaces,
                "aliases": aliases,
                "official_mid": row["official_mid"],
                "affiliations": sorted(row["affiliations"]),
                "official_sources": sorted(
                    row["official_sources"].values(), key=lambda item: item["url"]
                )[:8],
            }
        )
    snapshot = {
        "schema_version": SNAPSHOT_SCHEMA,
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "expires_at": (generated_at + SNAPSHOT_TTL).isoformat(timespec="seconds"),
        "status": "fresh",
        "authority": "official_organization_sources",
        "occurrence_policy": OCCURRENCE_POLICY,
        "sources": provenance,
        "members": sorted(
            rendered_members,
            key=lambda row: (row["canonical"].casefold(), row["entity_id"]),
        ),
    }
    return validate_snapshot(snapshot)


def validate_snapshot(payload: object, *, as_of: dt.datetime | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("schema_version") != SNAPSHOT_SCHEMA:
        raise StreamerRegistryError("unsupported streamer registry snapshot")
    if payload.get("occurrence_policy") != OCCURRENCE_POLICY:
        raise StreamerRegistryError("streamer registry occurrence-neutral policy is missing")
    if payload.get("status") not in {"fresh", "unconfigured"}:
        raise StreamerRegistryError("streamer registry status is invalid")
    members = payload.get("members")
    if not isinstance(members, list) or len(members) > 256:
        raise StreamerRegistryError("streamer registry member count is invalid")
    if payload.get("status") == "fresh" and len(members) < 20:
        raise StreamerRegistryError("fresh streamer registry is unexpectedly short")
    normalized: list[dict[str, Any]] = []
    entity_ids: set[str] = set()
    official_mids: set[int] = set()
    for index, row in enumerate(members):
        required = {
            "entity_id",
            "canonical",
            "official_surfaces",
            "aliases",
            "official_mid",
            "affiliations",
            "official_sources",
        }
        if not isinstance(row, dict) or set(row) != required:
            raise StreamerRegistryError(f"streamer registry member {index} has invalid fields")
        entity_id = _safe_atom(row["entity_id"], label=f"member {index}.entity_id")
        if entity_id in entity_ids:
            raise StreamerRegistryError("duplicate streamer registry entity_id")
        entity_ids.add(entity_id)
        official_mid = row["official_mid"]
        if official_mid is not None:
            if not isinstance(official_mid, int) or official_mid <= 0:
                raise StreamerRegistryError(f"member {index}.official_mid is invalid")
            if official_mid in official_mids:
                raise StreamerRegistryError("duplicate streamer registry official_mid")
            official_mids.add(official_mid)
        for key, limit in (("official_surfaces", 12), ("aliases", 24), ("affiliations", 8)):
            values = row[key]
            if not isinstance(values, list) or not values or len(values) > limit:
                if key == "aliases" and values == []:
                    continue
                raise StreamerRegistryError(f"member {index}.{key} is invalid")
            for value in values:
                _safe_atom(value, label=f"member {index}.{key}")
        sources = row["official_sources"]
        if not isinstance(sources, list) or not sources or len(sources) > 8:
            raise StreamerRegistryError(f"member {index}.official_sources is invalid")
        normalized.append(dict(row))
    if as_of is not None and payload.get("status") == "fresh":
        expires_at = dt.datetime.fromisoformat(str(payload.get("expires_at")))
        if expires_at.tzinfo is None or as_of > expires_at:
            raise StreamerRegistryError("streamer registry snapshot is expired")
    result = dict(payload)
    result["members"] = normalized
    return result


def snapshot_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
