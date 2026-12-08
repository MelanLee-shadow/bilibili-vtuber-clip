"""CPA prompts and strict parsing for the news/event crawler.

CPA decides whether a search result shows an event, project, alliance or collaboration, what kind it is, who takes
part and how they relate; this module only states the question, requires structured JSON and rejects answers that
break the contract (unknown url, wrong type, bad relation).  It carries no name list.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, cast

from src.autoslice.knowledge_graph import Graph, JsonValue
from src.autoslice.llm_client import extract_json_object

EVENT_KINDS = ("event", "project", "group")
PARTICIPANT_KINDS = ("person", "group", "project", "event", "community")
RELATIONS = ("member_of", "founded", "participates_in", "related_to")
CATALOG_KINDS = ("person", "group", "project", "event")
WORK_CATALOG_KINDS = ("work", "character")
WORK_PRONOUNS = ("他", "她", "它")
MAX_WORK_CHARACTERS = 20
CATALOG_CANDIDATE_LIMIT = 250
MAX_NAME_CHARS = 40
MAX_SUMMARY_CHARS = 160
MAX_ALIASES = 6
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


class JudgeError(ValueError):
    """The CPA answer does not fit the requested JSON contract."""


class Row(TypedDict):
    """One search result as CPA sees it."""
    title: str | None
    url: str
    snippet: str | None


Batch = Sequence[tuple[str, Sequence[Row]]]   # (seed, its search results)


@dataclass(frozen=True)
class Participant:
    name: str
    kind: str
    relation: str
    id: str | None = None


@dataclass(frozen=True)
class Finding:
    url: str
    seed: str
    kind: str
    name: str
    participants: tuple[Participant, ...]
    id: str | None = None
    aliases: tuple[str, ...] = ()
    summary: str = ""
    valid_from: str | None = None
    valid_until: str | None = None


@dataclass(frozen=True)
class WorkCharacter:
    name: str
    url: str
    aliases: tuple[str, ...] = ()
    summary: str = ""
    pronoun: str | None = None


@dataclass(frozen=True)
class WorkResult:
    name: str
    url: str
    characters: tuple[WorkCharacter, ...]
    id: str | None = None
    aliases: tuple[str, ...] = ()
    summary: str = ""


def work_catalog(graph: Graph) -> list[dict[str, JsonValue]]:
    """Known work and character nodes CPA may reference by id."""
    out: list[dict[str, JsonValue]] = []
    for node in graph.nodes.values():
        if node.kind in WORK_CATALOG_KINDS and node.status != "retired":
            out.append({"id": node.id, "kind": node.kind, "name": node.names["display"], "aliases": list(node.aliases[:4])})
    return out


def work_prompt(category: str, work: str, aliases: Sequence[str], nodes: Sequence[Mapping[str, JsonValue]],
                rows: Sequence[Row]) -> str:
    alias_text = "、".join(aliases) if aliases else "无"
    return (
        f"你在整理频道常提到的作品及其主要角色（以百合题材为主，具体题材以检索结果为准；分类提示：{category}），"
        f"供字幕与作品核查使用。目标作品：「{work}」（别称：{alias_text}）。下面给出了网页检索结果（标题、网址、摘要）。\n\n"
        "任务：只依据所给标题与摘要确认该作品与它的主要登场角色；不要补充自己记得的内容，"
        "结果未确认目标作品或没有主要角色时返回 work=null、characters=[]。\n"
        "规则：\n"
        "1. 每个 url 必须逐字取自下面的检索结果。\n"
        "2. 只能输出目标作品本身，不能把别的作品填进来；work.id 若与已知 work 节点中同一作品匹配则填其 id，否则不填；work.name 写作品通行中文全称。\n"
        "3. characters 列主要角色（最多 20 位）：name 写中文全名（如有），aliases 写简称/日文原名/外文名，"
        "pronoun 取 他/她/它（不确定填 null），summary 一两句简要介绍。\n\n"
        f"已知节点：{json.dumps(list(nodes), ensure_ascii=False)}\n\n"
        f"检索材料：{json.dumps(list(rows), ensure_ascii=False)}\n\n"
        '只输出 JSON：{"work": {"id"?: str, "name": str, "aliases"?: [str], "summary"?: str, "url": str} | null, '
        '"characters": [{"name": str, "aliases"?: [str], "summary"?: str, "pronoun"?: "他"|"她"|"它"|null, "url": str}]}')


def _work_key(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _clean_aliases(raw: JsonValue, *, skip: str) -> tuple[str, ...]:
    if raw in (None, ""):
        return ()
    if not isinstance(raw, list):
        raise JudgeError("aliases must be a list")
    cleaned = (a.strip() for a in raw if isinstance(a, str))
    return tuple(dict.fromkeys(a for a in cleaned if a and a != skip and len(a) <= MAX_NAME_CHARS))[:MAX_ALIASES]


def parse_work_judgement(raw: str, rows: Sequence[Row], *, seed_name: str | None = None,
                         seed_aliases: Sequence[str] = (), resolved_work_id: str | None = None,
                         known: Graph | None = None) -> tuple[WorkResult | None, Counter[str]]:
    """Parse CPA's structured judgement about one work seed and its characters.

    Identity belongs strictly to the requested seed: the returned `work.name` must match `seed_name` or
    `seed_aliases` (model-returned aliases never establish identity), and when `work.id` is provided it must
    match the seed's resolved `work` node ID.
    """
    obj = _object(raw)
    work_raw = obj.get("work")
    rejected: Counter[str] = Counter()
    if work_raw is None:
        return None, rejected
    if not isinstance(work_raw, dict):
        raise JudgeError("work must be an object or null")
    valid_urls = {r["url"] for r in rows}
    work_url = work_raw.get("url")
    if not isinstance(work_url, str) or work_url not in valid_urls:
        raise JudgeError("work url is not one of the search results")
    work_name = _text(work_raw.get("name"), "work.name", limit=MAX_NAME_CHARS)
    work_id = _id(work_raw.get("id"))
    if work_id and known is not None and work_id in known.nodes and known.nodes[work_id].kind != "work":
        rejected["work id is not a work node"] += 1
        return None, rejected
    if seed_name is not None:
        seed_key = _work_key(seed_name)
        seed_keys = {_work_key(s) for s in (seed_name, *seed_aliases) if _work_key(s)}
        if _work_key(work_name) not in seed_keys:
            rejected["work name does not match requested seed"] += 1
            return None, rejected
        expected_id = resolved_work_id
        if expected_id is None and known is not None:
            accepted_hits = [
                n for n in known.nodes.values()
                if n.kind == "work" and n.status == "accepted"
                and any(_work_key(surface) in seed_keys for surface in n.surfaces())
            ]
            if len(accepted_hits) == 1:
                expected_id = accepted_hits[0].id
            elif not accepted_hits:
                candidate_hits = [
                    n for n in known.nodes.values()
                    if n.kind == "work" and n.status == "candidate"
                    and (n.id == f"work:{seed_name}" or (bool(seed_key) and _work_key(n.names["display"]) == seed_key))
                ]
                if len(candidate_hits) == 1:
                    expected_id = candidate_hits[0].id
        if work_id is not None and (expected_id is None or work_id != expected_id):
            rejected["work id does not match resolved seed node"] += 1
            return None, rejected
    raw_chars = obj.get("characters") or []
    if not isinstance(raw_chars, list):
        raise JudgeError("characters must be a list")
    chars: list[WorkCharacter] = []
    for entry in raw_chars[:MAX_WORK_CHARACTERS]:
        if not isinstance(entry, dict):
            rejected["character must be an object"] += 1
            continue
        char_url = entry.get("url")
        if not isinstance(char_url, str) or char_url not in valid_urls:
            rejected["character url is not one of the search results"] += 1
            continue
        try:
            char_name = _text(entry.get("name"), "character.name", limit=MAX_NAME_CHARS)
            char_aliases = _clean_aliases(entry.get("aliases"), skip=char_name)
            char_summary = _optional_text(entry.get("summary"), "character.summary", limit=MAX_SUMMARY_CHARS)
        except JudgeError as exc:
            rejected[str(exc)] += 1
            continue
        raw_pronoun = entry.get("pronoun")
        pronoun = str(raw_pronoun) if isinstance(raw_pronoun, str) and raw_pronoun in WORK_PRONOUNS else None
        chars.append(WorkCharacter(name=char_name, url=char_url, aliases=char_aliases, summary=char_summary, pronoun=pronoun))
    return WorkResult(
        name=work_name,
        url=work_url,
        characters=tuple(chars),
        id=work_id,
        aliases=(),
        summary=_optional_text(work_raw.get("summary"), "work.summary", limit=MAX_SUMMARY_CHARS),
    ), rejected


def catalog(graph: Graph) -> list[dict[str, JsonValue]]:
    """People, groups, projects and events the answer may point to by id: every accepted node, and the newest
    candidates (those this crawler found earlier) up to CATALOG_CANDIDATE_LIMIT."""
    def entry(node_id: str) -> dict[str, JsonValue]:
        node = graph.nodes[node_id]
        return {"id": node.id, "kind": node.kind, "name": node.names["display"], "aliases": list(node.aliases[:4])}

    wanted = [n for n in graph.nodes.values() if n.kind in CATALOG_KINDS]
    accepted = [n.id for n in wanted if n.status == "accepted"]
    newest = sorted((n for n in wanted if n.status == "candidate"),
                    key=lambda n: max(s.at or "" for s in n.sources))
    candidates = [n.id for n in newest][-CATALOG_CANDIDATE_LIMIT:]
    return [entry(node_id) for node_id in (*accepted, *candidates)]


def mention_prompt(owner: str, texts: Sequence[str]) -> str:
    body = "\n".join(f"- {text}" for text in texts)
    return (
        f"下面是主播「{owner}」自己最近发的 B 站动态原文。请列出文中提到的其他人物（主播、嘉宾、联动对象）、"
        "企划、活动、联盟、游戏或赛事的名称，供之后联网检索它们的近期新闻。\n"
        "规则：名称必须逐字出现在动态原文里，不要补全、翻译或猜测；不含主播自己；没有就返回空列表。\n"
        f"动态：\n{body}\n\n"
        '只输出 JSON：{"mentions": ["名称", ...]}')


def parse_mentions(raw: str, texts: Sequence[str]) -> list[str]:
    """The names CPA listed that really occur in the dynamics text (an invented name never becomes a seed)."""
    names = _object(raw).get("mentions")
    if not isinstance(names, list):
        raise JudgeError("mentions must be a list")
    haystack = "\n".join(texts)
    out: list[str] = []
    for name in names:
        if isinstance(name, str) and 2 <= len(name.strip()) <= MAX_NAME_CHARS and name.strip() in haystack \
                and name.strip() not in out:
            out.append(name.strip())
    return out


def judge_prompt(owner: str, today: str, nodes: Sequence[Mapping[str, JsonValue]], batches: Batch) -> str:
    material = [{"seed": seed, "results": list(rows)} for seed, rows in batches]
    return (
        f"今天是 {today}。你在为主播「{owner}」所在的虚拟主播圈整理事件、企划、联盟与联动，供字幕、标题和人设"
        "查阅。下面每个检索词（seed）带着若干检索结果（标题、网址、摘要）。\n\n"
        "任务：逐条判断一条结果是否表明一个具体的事件、企划、联盟、联动或活动（例如联动直播、联合企划、成立的联盟、"
        "夜谈类系列节目、展会合作、周年活动），以及谁参与、各自是什么关系。以下不要输出：与圈内无关的结果"
        "（小说、百科词条、广告）、只是泛泛介绍某人的结果、仅仅是某人某一场普通直播或某个视频本身（除非它自己就是"
        "一次联动或活动）。\n"
        "规则：\n"
        "1. 只依据所给标题和摘要，不补充你自己记得的内容；拿不准就不输出。\n"
        "2. url 必须逐字取自该条结果；一条结果最多输出一项。\n"
        "3. kind：event（一次或一个系列活动、联动）、project（企划/节目/合作项目）、group（联盟/团体）。\n"
        "4. name 用结果里通行的写法；aliases 写同一事物的其他叫法。summary 一两句话（不超过 160 字），"
        "写清是什么、谁参与、何时。\n"
        "5. 每项都要写它作为圈内新闻的时效（YYYY-MM-DD）：valid_from＝开始或公布的日子；valid_until＝它不再算"
        "当前新闻的日子。时效长短看事情本身：一次性的活动、节日企划只在举办前后有效，一般写到结束后一周左右"
        "（例如国庆期间的“七天乐”只在国庆前后约两周有效）；仍在进行的长期企划、联盟、团体 valid_until 留空。"
        "日期必须能从这条结果的标题、摘要或网址里读出，date_basis 逐字抄写你依据的那段日期文字；"
        "结果没写年份时按今天往前最近的那一年算；读不出任何日期的结果不要输出。\n"
        "6. 先对照下面的“已知节点”：结果说的事物或人物就是其中某一个（同一件事的简称、繁简体、近音近形写法也算）时，"
        "在 id 填该节点的 id（逐字），name 仍写结果里的写法；确实不在其中才不填 id。同一件事在不同结果里"
        "写法不同，也要用同一个 name。\n"
        "7. participants 是参与者：relation 取 member_of（是某团体/联盟的成员）、founded（发起了它）、"
        "participates_in（参加了该事件/项目）、related_to（有关但不属于以上）；关系方向为“参与者 → 本项”。"
        "参与者同样可填已知节点 id。\n"
        "8. 检索词以「B站动态·」开头的，结果是这个人自己发的 B 站动态原文，标题写着发布日期（date_basis 抄标题里"
        "这段日期）。她在动态里预告、回顾或说到自己参加的联动、活动（例如「明天晚上八点的女大矿工见」），就按一项"
        "活动输出；几个人同几天的动态写到同一件事（同一个少见的说法、互相点名）时，用同一个 name，每人的动态各输出"
        "一项。每项的参与者只写这条动态的作者本人和动态里点了名的人，不按别人的动态替她补。只是问候、晒图、"
        "转发、带货、日常的动态不输出。\n\n"
        f"已知节点：{json.dumps(nodes, ensure_ascii=False)}\n\n"
        f"检索材料：{json.dumps(material, ensure_ascii=False)}\n\n"
        '只输出 JSON：{"items": [{"url", "kind", "id"?, "name", "aliases"?, "summary"?, "valid_from", '
        '"valid_until"?, "date_basis", "participants": [{"id"?, "name", "kind", "relation"}]}]}；'
        '没有符合的就返回 {"items": []}。')


def _object(raw: str) -> Mapping[str, JsonValue]:
    return cast("Mapping[str, JsonValue]", extract_json_object(raw))


def _text(value: JsonValue, field: str, *, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise JudgeError(f"{field} must be a non-empty string of at most {limit} characters")
    return value.strip()


def _optional_text(value: JsonValue, field: str, *, limit: int) -> str:
    return "" if value in (None, "") else _text(value, field, limit=limit)


def _date(value: JsonValue) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _DATE.match(value):
        raise JudgeError("date must be YYYY-MM-DD")
    return value


def _id(value: JsonValue) -> str | None:
    return value if isinstance(value, str) and value else None


def _participant(part: JsonValue) -> Participant:
    if not isinstance(part, dict) or part.get("kind") not in PARTICIPANT_KINDS \
            or part.get("relation") not in RELATIONS:
        raise JudgeError("participant needs a known kind and relation")
    return Participant(_text(part.get("name"), "participant name", limit=MAX_NAME_CHARS),
                       str(part["kind"]), str(part["relation"]), _id(part.get("id")))


def _finding(row: JsonValue, seed_of_url: Mapping[str, str]) -> Finding:
    if not isinstance(row, dict):
        raise JudgeError("item must be an object")
    url = row.get("url")
    if not isinstance(url, str) or url not in seed_of_url:
        raise JudgeError("url is not one of the search results")
    kind = row.get("kind")
    if not isinstance(kind, str) or kind not in EVENT_KINDS:
        raise JudgeError(f"kind {kind!r} is not one of {EVENT_KINDS}")
    participants = row.get("participants")
    if not isinstance(participants, list):
        raise JudgeError("participants must be a list")
    aliases = row.get("aliases") or []
    if not isinstance(aliases, list):
        raise JudgeError("aliases must be a list")
    clean = (a.strip() for a in aliases if isinstance(a, str))
    return Finding(
        url=url, seed=seed_of_url[url], kind=kind, name=_text(row.get("name"), "name", limit=MAX_NAME_CHARS),
        participants=tuple(_participant(p) for p in participants), id=_id(row.get("id")),
        aliases=tuple(dict.fromkeys(a for a in clean if a and len(a) <= MAX_NAME_CHARS))[:MAX_ALIASES],
        summary=_optional_text(row.get("summary"), "summary", limit=MAX_SUMMARY_CHARS),
        **_window(row))


def _window(row: Mapping[str, JsonValue]) -> dict[str, str | None]:
    """The item's time as news (owner 2010-05-16: each item carries its own real validity): a start is required and
    must be read from the result (date_basis), an end may be open; an item with no date is not placed in time."""
    start, end = _date(row.get("valid_from")), _date(row.get("valid_until"))
    if start is None:
        raise JudgeError("valid_from is required")
    _text(row.get("date_basis"), "date_basis", limit=MAX_SUMMARY_CHARS)
    if end is not None and end < start:
        raise JudgeError("valid_until is before valid_from")
    return {"valid_from": start, "valid_until": end}


def parse_judgement(raw: str, batches: Batch) -> tuple[list[Finding], Counter[str]]:
    """Findings that satisfy the contract, and a count of rejected items by reason.  A malformed envelope raises."""
    items = _object(raw).get("items")
    if not isinstance(items, list):
        raise JudgeError("items must be a list")
    seed_of_url = {row["url"]: seed for seed, rows in batches for row in rows}
    found: list[Finding] = []
    rejected: Counter[str] = Counter()
    for row in items:
        try:
            found.append(_finding(row, seed_of_url))
        except JudgeError as exc:
            rejected[str(exc)] += 1
    return found, rejected


DATE_BATCH = 20


def date_prompt(today: str, items: Sequence[Mapping[str, JsonValue]]) -> str:
    """Asks for the news time of items collected before every item carried one (id, kind, name, summary, urls)."""
    return (
        f"今天是 {today}。下面是以前从网页收集的虚拟主播圈事件、企划和联盟，当时没有记下时效。请只依据每项的名称、"
        "摘要和网址，写出它作为圈内新闻的时效（YYYY-MM-DD）：valid_from＝开始或公布的日子；valid_until＝它不再算"
        "当前新闻的日子。一次性的活动、节日企划只在举办前后有效，一般写到结束后一周左右（例如国庆期间的“七天乐”"
        "只在国庆前后约两周有效）；仍在进行的长期企划、联盟、团体 valid_until 留空。date_basis 逐字抄写你依据的"
        "那段文字（摘要或网址里的日期）。材料里读不出任何日期的项不要输出，不要凭自己的记忆补。\n"
        f"材料：{json.dumps(list(items), ensure_ascii=False)}\n\n"
        '只输出 JSON：{"items": [{"id", "valid_from", "valid_until"?, "date_basis"}]}')


def parse_dates(raw: str, ids: Sequence[str]) -> dict[str, dict[str, str | None]]:
    """id -> {"from", "until"} for the items CPA could date; an item it could not date, or dated badly, is absent."""
    items = _object(raw).get("items")
    if not isinstance(items, list):
        raise JudgeError("items must be a list")
    out: dict[str, dict[str, str | None]] = {}
    for row in items:
        if not isinstance(row, dict) or row.get("id") not in ids:
            continue
        try:
            window = _window(row)
        except JudgeError:
            continue
        out[str(row["id"])] = {"from": window["valid_from"], "until": window["valid_until"]}
    return out
