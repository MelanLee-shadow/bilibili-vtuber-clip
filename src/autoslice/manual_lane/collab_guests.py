"""Who the host is in a call with, on a day whose session names no guest (11-23: step 4 heard 安晚awa and 礼墨Sumi by
voiceprint, the session named only her, and every title came out as 「游戏队友…」: the skill names the people of a
collab, 60-title 点名).

The ordinary path for a named collab is the session's participants (a participants.json by hand, until now the only
source).  This fills it from the evidence the lane already holds: the whole session's chat (danmaku/session.json,
step 3) is searched for the names of the knowledge graph's people; those the chat names often enough
go to one CPA call that tells a person in the call from one only talked about, quoting chat lines; a name is kept only
when each quote stands letter for letter in the chat lines that name it.  The answer is kept per broadcast day in the
task directory, so every clip of the day names the same guests, and is written into the clip's session block, where
title, cover, tags and review read the participants.

The chat is not the only witness (the channel's request): the
host announces a collab in her dynamics (11-22 「明天晚上八点的女大矿工见」) and the guests post about it (安晚awa 11-23
「矿工是对的但我要晕倒了」).  So the same call also reads the Bilibili dynamics of the host and of the reviewed streamer
registry's accounts (`read_dynamics`, at the time step 6 asks, so posts after the stream count) around the broadcast day.
Each account that posted then is a candidate even when the chat hardly names her, her posts go to CPA beside her chat
lines, with what ties them to the host's (`linked`: a word both wrote then and neither before, 矿工 not 晚安, or the
host's name); a quote may be one of her chat lines or stand in one of her own posts there, and one there only for her
posts is kept on a quote from a post that holds such a tie.  The live room's title is the host's own words about the
day too (11-23 「？！女大矿工？！」, in the recorder's header of the clip's chat file, `room_title`): it is shown beside
her dynamics and its words count as hers around the day.

That one judgement is not the only way onto the day's list (安晚awa sat in 礼墨Sumi's room and spoke through
her stream; the room title, the dynamics and the chat lines by name did not say so, the judge answered 礼墨Sumi alone, the
day's file was kept as asked, and the eight clips with guests were titled 【李豆沙×礼墨Sumi】 with her lines nobody's).  The lane had
measured her presence three other ways by then, and each clip in which someone else is heard now adds what it holds of
them to the day's record (`clip_evidence`, no model):

- voice: the frozen classifier's own guest classes on the clip's ~1.2 s chunks (speaker/chunks-pred.json);
- subtitles: lines of the host that name a person and are followed by a guest's line;
- peers: the titles other uploaders gave their clips of the same session (step 0's dedup/result.json), where a 【】
  that names the host names her too.

A person these name by `routes_needed` routes (`decide`; the numbers and what they were measured on are lane_rules
collab_guests) is confirmed on the day's list.  The chat judge's answer (`chat_guests`) is a hypothesis, not proof
from chat talk alone: a person it names is confirmed only when something other than chat talk backs her — a tie in the
dynamics or live room title (`linked`), or at least one of the three measured routes (counting the clip being processed
for voice, so the first clip of a real collab day is not run as solo).  Once confirmed, a guest is recorded in
`confirmed` and stays permanently on the day's list (`confirmed` guests only grow, whatever later recomputation or
clip revisions show); unconfirmed judge candidates stay in `chat_guests` and `routes` so later clips can confirm them,
and are not written into any clip's session.  Legacy records without `confirmed` migrate on first read: guests that
pass the rule now are recorded in `confirmed`, while never-confirmed candidates come off the list.  Clips whose session
disagrees with the day's list are found `behind` / `lacking` and redone from the speaker step (`catch_up`, cli run
--refresh-guests, every unattended round).  A list written by hand (participants.json) is not touched.

Two guests on one sound path (`path_voices`, `decide`): where step 4 found the clip in a guest's own recording
(arrival.py), each lag group that is not the host's is one sound path, and the classifier's guest classes on it say
whether one person or two speak there.  Two of the day's guests on one path in enough clips is kept as the day's
`shared_path` and written into the session (`session["shared_path"]`: a list of name lists), for the steps that would
otherwise take a path for a person."""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import peer_clips, text_overlap
from .collab_regime_core import (
    DEFAULT_COMMON_EXCLUSIONS,
    VALID_AUDIO_SUPPORT_STATES,
    AudioSupportState,
    SessionRegime,
    classify_audio_support,
    classify_session_regime,
    confirm_candidate,
    is_degraded_record,
    is_multi_state,
    match_longest_entities,
    normalize_regime_key,
    open_nonhost_min_chunks,
    voice_min_chunks_for_window,
)
from .lane_rules import rules
from .speaker_v8 import GUEST_LABEL, HOST

if TYPE_CHECKING:
    from .runner import Ctx

MIN_LINES = 5        # chat lines naming a streamer over the whole session before she is asked about
SHOWN = 20           # chat lines per candidate shown to CPA
CACHE = "knowledge/collab-guests-{date}.json"
PEERS_READ = 8       # registry accounts whose dynamics are read for one day (most named in the chat first)
AROUND_DAYS = 1      # a dynamic is about the broadcast day D when posted from D-1 to D+1, Beijing time
MIN_QUOTE = 4        # letters a quote from a dynamic must have (a dynamic is long; a quote is a part of it)
_BEIJING = dt.timezone(dt.timedelta(hours=8))
_HAN_PAIR = re.compile(r"(?=([一-鿿]{2}))")
_UID = re.compile(r"space\.bilibili\.com/(\d+)")
_ROOM_TITLE = re.compile(r'<BililiveRecorderRecordInfo\b[^>]*?\stitle="([^"]*)"')
HEADER_BYTES = 8192   # the recorder writes its record info in the first lines of the chat XML

Dynamics = dict[str, list[dict[str, str]]]          # account (HOST for the host) -> [{"published_at", "text"}]


def streamers(ctx: Ctx) -> dict[str, list[str]]:
    """The knowledge graph's accepted people (accepted person nodes grouped by accepted alias_of edges), the host
    left out: formal name -> spellings.  Her formal name is the reviewed streamer registry's when one of her spellings
    is a registry name (the title prefix needs that), else the node's official/display name; nodes with the same formal
    name are one person (person:安晚 and person:安晚awa).  Every spelling of a group that shares one with the host's
    names is the host's (李豆沙: 豆沙, lds, 小李 ...), and any group with one of those is left out."""
    from src.autoslice.profile.channel_envelope import HOST_NAMES, load_related_streamers

    from . import graph_context
    from .input_guard import InputUnreadable

    if (graph := (loaded := graph_context.load(ctx)).graph) is None:  # no names: the day's record would hold no guest
        raise InputUnreadable("知识图（当天联动嘉宾的名单）", loaded.reason)
    try:
        registry = set(load_related_streamers())
    except Exception as exc:  # without it a guest's formal spelling (the title prefix) silently changes
        raise InputUnreadable("联动主播登记（嘉宾正式名）", exc) from exc
    # accepted persons only, detection_name=false ones too (chat writing 安晚 or 礼墨 is evidence); never a candidate or a shared nickname
    shared = graph.shared_nicknames()
    accepted = {nid: n for nid, n in graph.nodes.items() if n.kind == "person" and n.status == "accepted" and nid not in shared}
    groups = [members for group in graph.alias_groups()
              if (members := [accepted[nid] for nid in group if nid in accepted])]
    alias_from = {e.from_id for e in graph.edges if e.type == "alias_of" and e.status == "accepted"}
    host = {*HOST_NAMES, HOST}
    for members in groups:
        surfaces = {s for n in members for s in n.surfaces()}
        if surfaces & host:
            host |= surfaces
    out: dict[str, set[str]] = {}
    for members in groups:
        surfaces = {s for n in members for s in n.surfaces()}
        if surfaces & host:
            continue
        formal = next((s for s in sorted(surfaces) if s in registry), None)
        if formal is None:
            primary = [n for n in members if n.id not in alias_from] or members
            node = sorted(primary, key=lambda n: n.id)[0]
            formal = node.names.get("official") or node.names.get("display") or sorted(surfaces)[0]
        out.setdefault(formal, set()).update(surfaces)
    folded = {name: {x.casefold() for x in spellings} for name, spellings in out.items()}
    # a node whose spellings another person has all of is that person (person:awa beside 安晚awa)
    within = {a for a in folded for b in folded if a != b and folded[a] < folded[b]}
    return {name: sorted(spellings) for name, spellings in out.items() if name not in within}


def _read_chat_json(path: Path) -> list[str]:
    """Read plain danmaku text lines from a single JSON file (`danmaku/session.json` or `danmaku/lines.json`)."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("rows") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    return [str(r.get("text") or "") for r in rows if isinstance(r, dict) and "type" not in r and r.get("text")]


def session_chat(clip_dir: Path) -> list[str]:
    """The session's chat texts (step 3's whole-session cache; the clip's own lines when there is none)."""
    for name in ("danmaku/session.json", "danmaku/lines.json"):
        path = clip_dir / name
        if path.exists():
            return _read_chat_json(path)
    return []


def candidates(chat: Sequence[str], known: dict[str, list[str]]) -> dict[str, list[str]]:
    """People the chat names in at least MIN_LINES lines, with those lines (a spelling counts as detection counts it:
    graph_context._spelled)."""
    return {name: lines for name, lines in mentions(chat, known).items() if len(lines) >= MIN_LINES}


def _detector() -> Callable[[str, Sequence[str]], bool]:
    """Whether a text writes one of a person's spellings, as detection counts a spelling (graph_context._spelled)."""
    from .graph_context import _spelled

    cfg = rules("detection")
    least = int(cfg.get("latin_min_letters") or 1)
    common = {w.lower() for w in cfg.get("latin_common_words") or []}
    return lambda text, spellings: any(_spelled(s, text, least, common) for s in spellings)


_GOSSIP_TITLE_CUES: tuple[str, ...] = (
    "提到", "提及", "聊起", "聊到", "说起", "说到", "谈起", "谈到",
    "吐槽", "八卦", "评价", "锐评", "点评", "模仿", "怎么有",
    "看切片", "看视频", "看录播", "看回放", "看二创", "看新歌", "听新歌",
    "聊八卦", "切片", "视频", "录播", "回放", "新歌", "翻唱",
    "二创", "刷到", "安利", "回应", "和粉丝", "跟粉丝", "私信",
)
_GOSSIP_TITLE_RE = re.compile(
    r"(?:看|听)[^，。！？\s]{0,12}(?:切片|视频|录播|回放|新歌|翻唱|二创|直播)"
)
_COPRESENCE_TITLE_CUES: tuple[str, ...] = ("现场", "同场", "同框", "礼物", "一起", "合体", "连线")
_DEFAULT_CALLIN_CUES: tuple[str, ...] = ("连麦", "水友", "点歌连麦", "观众连麦", "上麦")
_DEFAULT_COLLAB_CUES: tuple[str, ...] = (
    "联动", "礼物交换", "交换礼物", "圆桌", "茶话会", "派对", "线下", "合宿",
    "聚会", "团建", "多人", "双人", "三人", "四人", "五人",
)
_DEFAULT_SOLO_TITLE_CUES: tuple[str, ...] = (
    "单人", "单排", "单刷", "单通", "独自", "个人回", "个人杂谈", "个人歌回",
)
_DEFAULT_RECAP_TITLE_CUES: tuple[str, ...] = (
    "感想", "回顾", "回忆", "复盘", "总结", "repo", "游记", "返图", "后记", "vlog", "回看",
)
_DEFAULT_COLLAB_TITLE_EXCLUSIONS: tuple[str, ...] = (
    "动物派对", "猛兽派对", "蛋仔派对", "马力欧派对", "马里奥派对", "派对之星", "派对游戏", "线下漫展",
)
_DEFAULT_GROUP_PEER_CUES: tuple[str, ...] = ("几个人", "线下", "同框", "嘉宾", "联动", "全员")
_CHAT_NONLIVE_COLLAB_RE = re.compile(
    r"(?:期待|下次|以后|以后再|什么时候|啥时候|想看|希望|求|上次|之前|以前).{0,4}(?:联动|同框|线下|嘉宾|全员)"
)
_NAMED_HONORIFIC_RE = re.compile(
    r"(?:^|[^\u4e00-\u9fff]|[和跟与及、])"
    r"(?![我的她他是这那有在找跟和与给问当做叫喊听看帮请像让被把对向从离比好大小老新旧女男])"
    r"([\u4e00-\u9fff])老师"
)


def _has_gossip_title_cue(title: str) -> bool:
    """True when a clip/room title frames a peer as talked-about / watched-media rather than co-present."""
    return any(g in title for g in _GOSSIP_TITLE_CUES) or bool(_GOSSIP_TITLE_RE.search(title))


def _host_honorific_chars() -> frozenset[str]:
    """CJK characters from the channel host's own names, excluded from colleague honorific detection."""
    from src.autoslice.profile.channel_envelope import HOST_NAMES

    return frozenset(ch for s in (HOST, *HOST_NAMES) for ch in s if "\u4e00" <= ch <= "\u9fff")


def _has_non_host_honorific(line: str, host_chars: frozenset[str]) -> bool:
    return any(m.group(1) not in host_chars for m in _NAMED_HONORIFIC_RE.finditer(line))


def all_person_surfaces(ctx: Ctx) -> list[str]:
    """Return all accepted person surfaces from the knowledge graph for longest-entity span masking."""
    from . import graph_context

    loaded = graph_context.load(ctx)
    if loaded.graph is None:
        return []
    surfaces: set[str] = set()
    for node in loaded.graph.nodes.values():
        if node.kind == "person" and node.status == "accepted":
            surfaces.update(node.surfaces())
    return sorted(surfaces)


def _match_entities(
    text: str,
    known: Mapping[str, Sequence[str]],
    masker_surfaces: Sequence[str] = (),
) -> list[str]:
    det = rules("detection")
    least = max(1, int(det.get("latin_min_letters") or 1))
    common = {w.lower() for w in det.get("latin_common_words") or []}
    exclusions = tuple(rules("collab_guests").get("common_alias_exclusions") or DEFAULT_COMMON_EXCLUSIONS)
    return match_longest_entities(
        text,
        known,
        masker_surfaces,
        exclusions,
        latin_min_letters=least,
        latin_common_words=common,
    )


def _title_has_collab_cue(title: str, cfg: Mapping[str, Any] | None = None) -> bool:
    """True when a room title signals live co-present collab, excluding solo/recap/gossip/game-title false cues."""
    if not title or not title.strip():
        return False
    cfg_map = cfg if cfg is not None else rules("collab_guests")
    solo_cues = tuple(cfg_map.get("title_solo_cues") or _DEFAULT_SOLO_TITLE_CUES)
    recap_cues = tuple(cfg_map.get("title_recap_cues") or _DEFAULT_RECAP_TITLE_CUES)
    exclusions = tuple(cfg_map.get("title_collab_exclusions") or _DEFAULT_COLLAB_TITLE_EXCLUSIONS)
    collab_cues = tuple(cfg_map.get("title_collab_cues") or _DEFAULT_COLLAB_CUES)
    low = title.casefold()
    if any(c.casefold() in low for c in solo_cues):
        return False
    if any(c.casefold() in low for c in recap_cues):
        return False
    if _has_gossip_title_cue(title):
        return False
    masked = title
    for ex in sorted(exclusions, key=lambda s: (-len(s), s)):
        if ex:
            masked = masked.replace(ex, " ")
    return any(cue in masked for cue in (*collab_cues, "×"))


def _title_blocks_open_live_audio(title: str, cfg: Mapping[str, Any] | None = None) -> bool:
    """True when an explicit solo, gossip/watch-video, or pure recap/excluded-activity room title disqualifies segment OOD audio."""
    if not title or not title.strip():
        return False
    cfg_map = cfg if cfg is not None else rules("collab_guests")
    solo_cues = tuple(cfg_map.get("title_solo_cues") or _DEFAULT_SOLO_TITLE_CUES)
    low = title.casefold()
    if any(c.casefold() in low for c in solo_cues):
        return True
    if _has_gossip_title_cue(title):
        return True
    recap_cues = tuple(cfg_map.get("title_recap_cues") or _DEFAULT_RECAP_TITLE_CUES)
    exclusions = tuple(cfg_map.get("title_collab_exclusions") or _DEFAULT_COLLAB_TITLE_EXCLUSIONS)
    collab_cues = tuple(cfg_map.get("title_collab_cues") or _DEFAULT_COLLAB_CUES)
    has_recap = any(c.casefold() in low for c in recap_cues)
    has_exclusion = any(ex and ex in title for ex in exclusions)
    if has_recap or has_exclusion:
        masked = title
        for ex in sorted(exclusions, key=lambda s: (-len(s), s)):
            if ex:
                masked = masked.replace(ex, " ")
        if not any(cue in masked for cue in (*collab_cues, "×")):
            return True
    return False


def _extract_regime_signals(
    title: str,
    chat: Sequence[str],
    host_posted: Sequence[str],
    known: Mapping[str, Sequence[str]],
    *,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, int | bool]:
    """Extract generic structural interaction-regime cues from room title and danmaku."""
    _ = (host_posted, known, masker_surfaces)
    cfg = rules("collab_guests")
    callin_cues = tuple(cfg.get("title_callin_cues") or _DEFAULT_CALLIN_CUES)
    group_cues = tuple(cfg.get("chat_group_peer_cues") or _DEFAULT_GROUP_PEER_CUES)
    exclusions = tuple(cfg.get("title_collab_exclusions") or _DEFAULT_COLLAB_TITLE_EXCLUSIONS)
    sorted_exclusions = sorted((ex for ex in exclusions if ex), key=lambda s: (-len(s), s))
    title_callin_cue = any(cue in title for cue in callin_cues)
    title_collab_cue = _title_has_collab_cue(title, cfg)
    host_chars = _host_honorific_chars()
    chat_callin_hits = sum(1 for line in chat if any(cue in line for cue in callin_cues))
    chat_group_peer_hits = 0
    for line in chat:
        if any(cue in line for cue in callin_cues):
            continue
        masked_line = line
        for ex in sorted_exclusions:
            if ex in masked_line:
                masked_line = masked_line.replace(ex, " ")
        live_group_line = _CHAT_NONLIVE_COLLAB_RE.sub(" ", masked_line)
        if any(cue in live_group_line for cue in group_cues) or _has_non_host_honorific(masked_line, host_chars):
            chat_group_peer_hits += 1
    return {
        "title_collab_cue": title_collab_cue,
        "title_callin_cue": title_callin_cue,
        "chat_callin_hits": chat_callin_hits,
        "chat_group_peer_hits": chat_group_peer_hits,
    }


def _room_title_links(
    room_title: str,
    known: Mapping[str, Sequence[str]],
    *,
    title_collab_cue: bool,
    title_callin_cue: bool,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, list[str]]:
    """Direct host room-title tie when a collab-cued non-callin non-gossip live room title names a registered peer."""
    if not room_title or not title_collab_cue or title_callin_cue:
        return {}
    if _has_gossip_title_cue(room_title):
        return {}
    return {name: [room_title] for name in _match_entities(room_title, known, masker_surfaces)}


def day_xml_context(ctx: Ctx, date: str) -> tuple[str, list[str], bool]:
    """Recover (room_title, chat_lines, local_xml_nonempty) with full-day priority (CE-14 / Stage 2 B4).

    Chat source priority prevents clip-level `danmaku/lines.json` (e.g. joined clip or OCR fallback)
    from shadowing full-day `discover/<date>/seg*/source.xml`:
      1. `danmaku/session.json` when at least as complete as discover segment XMLs;
      2. Full-day `discover/<date>/seg*` XMLs;
      3. `danmaku/session.json` (if non-empty);
      4. Clip-level `danmaku/lines.json` as last-resort fallback.
    """
    from . import discover_guests

    local_title = room_title(ctx.clip_dir)
    full_session_chat = _read_chat_json(ctx.clip_dir / "danmaku/session.json")
    seg_titles: list[str] = []
    seg_chat: list[str] = []
    if date:
        day_dir = _task(ctx) / "discover" / date
        if day_dir.is_dir():
            seg_dirs = sorted(p for p in day_dir.iterdir() if p.is_dir())
            if seg_dirs:
                scan = discover_guests.scan_day_xmls(seg_dirs)
                seg_titles = list(scan["titles"])
                seg_chat = list(scan["chat_lines"])
    merged_titles: list[str] = []
    for t in ([local_title] if local_title else []) + seg_titles:
        if t and t not in merged_titles:
            merged_titles.append(t)
    title = " / ".join(merged_titles)
    if full_session_chat and len(full_session_chat) >= len(seg_chat):
        chat = full_session_chat
    elif seg_chat:
        chat = seg_chat
    elif full_session_chat:
        chat = full_session_chat
    else:
        chat = _read_chat_json(ctx.clip_dir / "danmaku/lines.json")
    local_xml_nonempty = bool(title or chat or seg_titles or seg_chat)
    return title, chat, local_xml_nonempty


def mentions(
    chat: Sequence[str],
    known: Mapping[str, Sequence[str]],
    *,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, list[str]]:
    """Each person -> the chat lines that name her (longest-surface-first exclusive span matching)."""
    out: dict[str, list[str]] = {name: [] for name in known}
    for t in chat:
        for name in _match_entities(t, known, masker_surfaces):
            out[name].append(t)
    return out


def room_title(clip_dir: Path) -> str:
    """The live room's title when the clip's chat file was recorded (the recorder's header of danmaku/recording.xml,
    step 3's copy of the source recording's chat), or "" (no file; a joined clip's chat carries no header)."""
    path = clip_dir / "danmaku/recording.xml"
    if not path.exists():
        return ""
    with path.open("rb") as f:
        head = f.read(HEADER_BYTES).decode("utf-8", errors="replace")
    m = _ROOM_TITLE.search(head)
    return html.unescape(m.group(1)).strip() if m else ""


def accounts() -> dict[str, int]:
    """The reviewed streamer registry's people (the names a title prefix may use) -> the uid of their homepage."""
    from src.autoslice.profile.channel_envelope import load_related_streamers

    out = {}
    for name, row in load_related_streamers().items():
        m = _UID.search(row.homepage)
        if m and name != HOST:
            out[name] = int(m.group(1))
    return out


def read_dynamics(uids: Mapping[str, int]) -> tuple[Dynamics, list[str]]:
    """The recent dynamics (the first page of each account's opus feed, as the dynamics crawler reads it) of the host,
    whose uid comes from the channel's live room, and of each account; (dynamics, what could not be read).  Read once per
    broadcast day (the day's record keeps the answer), from the media host."""
    from . import dynamics_feed
    from .layout import layout

    out: Dynamics = {}
    errors = []
    targets: list[tuple[str, Callable[[], list[dict[str, str]]]]] = [(HOST, lambda: dynamics_feed.host_recent(layout().room_id))]
    targets += [(name, lambda uid=uid: dynamics_feed.recent(uid)) for name, uid in uids.items()]
    for name, fetch in targets:
        try:
            out[name] = fetch()
        except (dynamics_feed.FeedError, OSError, ValueError) as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc!s:.200}")
    return out, errors


def _around(items: Sequence[Mapping[str, str]], date: str) -> tuple[list[str], list[str]]:
    """(texts posted from D-1 to D+1 Beijing time, texts posted before that)."""
    day = dt.date.fromisoformat(date[:10])
    first, last = day - dt.timedelta(days=AROUND_DAYS), day + dt.timedelta(days=AROUND_DAYS)
    near, before = [], []
    for item in items:
        posted = dt.datetime.fromisoformat(str(item["published_at"]).replace("Z", "+00:00")).astimezone(_BEIJING).date()
        if first <= posted <= last:
            near.append(str(item["text"]))
        elif posted < first:
            before.append(str(item["text"]))
    return near, before


def _pairs(texts: Sequence[str]) -> set[str]:
    return {m.group(1) for t in texts for m in _HAN_PAIR.finditer(t)}


def _host_spellings() -> set[str]:
    from src.autoslice.profile.channel_envelope import HOST_NAMES

    from . import channel

    out = {HOST, *HOST_NAMES}
    nodes_path = channel.asset("knowledge/nodes.jsonl")
    if nodes_path.exists():
        try:
            for raw in nodes_path.read_text(encoding="utf-8").splitlines():
                if not raw.strip():
                    continue
                node = json.loads(raw)
                if node.get("kind") == "person" and (node.get("names") or {}).get("display") == HOST:
                    for alias in node.get("aliases") or ():
                        s = str(alias).strip()
                        if len(s) >= 2 and all("\u4e00" <= ch <= "\u9fff" for ch in s):
                            out.add(s)
                    break
        except (OSError, ValueError):
            pass
    return out


def linked(dynamics: Dynamics, date: str, title: str = "") -> dict[str, list[str]]:
    """Accounts whose dynamics around the broadcast day tie them to the host -> what ties them: a word (two Chinese
    characters) the host's dynamics around the day or the day's live room title (`title`) hold and that neither wrote
    before (女大矿工 / 矿工, not 晚安), or one of the host's names.  A shared new word can be chance (11-18: 电脑, 小播 in
    the dynamics of four accounts), so this is shown to CPA as a lead and asked of a quote (`kept`), not taken as the
    answer."""
    host_near, host_before = _around(dynamics.get(HOST, []), date)
    fresh = _pairs([*host_near, title]) - _pairs(host_before)
    host = _host_spellings()
    out = {}
    for name, items in dynamics.items():
        if name == HOST:
            continue
        near, before = _around(items, date)
        words = sorted((_pairs(near) & fresh) - _pairs(before))
        words += sorted(s for s in host if any(s in t for t in near))
        if words:
            out[name] = words
    return out


def kept(answer: Any, named: dict[str, list[str]], posted: Mapping[str, Sequence[str]] | None = None,
         links: Mapping[str, Sequence[str]] | None = None) -> list[str]:
    """The guests of the answer: a candidate, each of whose quotes is one of the chat lines that name her or stands in
    one of her own dynamics around the day (`posted`, at least MIN_QUOTE letters).  One the chat names in fewer than
    MIN_LINES lines is there for her dynamics, and is kept only when one of her quotes stands in a dynamic of hers that
    holds what ties her to the host (`links`)."""
    posted, links = posted or {}, links or {}
    out = []
    for item in (answer.get("in_call") or []) if isinstance(answer, dict) else []:
        name = str(item.get("name") or "").strip() if isinstance(item, dict) else ""
        quotes = [str(q).strip() for q in item.get("quotes") or []] if name in named else []
        lines = {text_overlap.key(t) for t in named.get(name, [])}
        own = [text_overlap.key(t) for t in posted.get(name, [])]
        tied = [text_overlap.key(t) for t in posted.get(name, []) if any(w in t for w in links.get(name, []))]

        def stands(q: str, texts: Sequence[str]) -> bool:
            k = text_overlap.key(q)
            return len(k) >= MIN_QUOTE and any(k in t for t in texts)
        if not quotes or not all(text_overlap.key(q) in lines or stands(q, own) for q in quotes) or name in out:
            continue
        if len(named.get(name, [])) >= MIN_LINES or any(stands(q, tied) for q in quotes):
            out.append(name)
    return out


def needed(ctx: Ctx, *, heard: bool | None = None) -> bool:
    """Someone else speaks in this clip, and its session's guests are the lane's to name: nobody is named yet, or they
    were named from the day's record (`guest_evidence`), which may hold more people by now.  A session whose guests
    were written by hand is left as written.  `heard` is step 4's answer before the lines carry speakers (the
    voiceprint hears others, step4_speaker.guests_heard); without it, a line step 4 labelled as a guest's, or a clip
    whose session/day-record still carries prior multi-state or multi-speech evidence that must be refreshed after a
    pure-host `speaker/speaker.srt` rebuild."""
    from .config import participant_names
    from .subtitle_track import read_track

    if [n for n in participant_names(ctx.session) if n != HOST] and not ctx.session.get("guest_evidence"):
        return False
    if heard is not None:
        return heard
    if any(c.get("speaker") == GUEST_LABEL for c in read_track(ctx.clip_dir)):
        return True
    ge = ctx.session.get("guest_evidence")
    if bool(ctx.session.get("collab_multi_state")) or (
        isinstance(ge, Mapping)
        and (bool(ge.get("is_multi_state")) or bool(ge.get("collab_multi_state")) or bool(ge.get("guests")))
    ):
        return True
    date = str(ctx.session.get("recording_date") or "")
    cid = str((ctx.state.data.get("clip") or {}).get("cid") or "")
    if date and cid:
        cache = _task(ctx) / CACHE.format(date=date)
        if cache.is_file():
            try:
                rec = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rec = None
            if isinstance(rec, Mapping):
                clips = rec.get("clips")
                prev = clips.get(cid) if isinstance(clips, Mapping) else None
                if isinstance(prev, Mapping) and (
                    bool(prev.get("live_multi_speech")) or bool(prev.get(SUBTITLES))
                ):
                    return True
    return False


class GuestsUnknown(RuntimeError):
    """The CPA call that tells who is in the call failed: the step fails and is run again, rather than titling a
    collab with its guests unnamed (11-23: nine of ten clips asked at once, the gateway refused the copies of the
    one prompt in flight, and each went on unnamed)."""


# ----- what a clip itself shows of who is in the call (no model) -------------------------------------------------

VOICE, SUBTITLES, PEERS = "voice", "subtitles", "peers"       # the routes read from the lane's own products
LINKED = "linked"                                              # a dynamics or room-title tie to the host
CHAT = "chat"                                                  # the judge's answer on the chat and the dynamics
VOICE_PREDS = "speaker/chunks-pred.json"       # the frozen classifier's probabilities of every class for each chunk
VOICE_UNITS = "speaker/chunks-units.json"      # where each chunk lies in the clip
_BRACKET = re.compile(r"【([^【】]*)】")


def _confident_with_total(clip_dir: Path, min_prob: float) -> tuple[list[str], list[tuple[str, str]], int]:
    """(guest classes, [(chunk id, confident guest class)], total_ok_chunks) of the clip's chunk run."""
    path = clip_dir / VOICE_PREDS
    if not path.exists():
        return [], [], 0
    classes: dict[str, None] = {}
    held = []
    total_ok = 0
    for row in json.loads(path.read_text(encoding="utf-8"))["predictions"]:
        if not row.get("ok"):
            continue
        total_ok += 1
        probs = {str(k): float(v) for k, v in row["probs"].items()}
        classes.update(dict.fromkeys(k for k in probs if k != HOST))
        top = max(probs, key=probs.__getitem__)
        if top != HOST and probs[top] >= min_prob:
            held.append((str(row["id"]), top))
    return list(classes), held, total_ok


def _confident(clip_dir: Path, min_prob: float) -> tuple[list[str], list[tuple[str, str]]]:
    """(the classifier's guest classes, [(chunk id, the guest class it holds with at least `min_prob`)]) of the clip's
    chunk run; ([], []) for a clip without one (no voiceprint workspace, a revision)."""
    classes, held, _total = _confident_with_total(clip_dir, min_prob)
    return classes, held


def voice_heard(clip_dir: Path, min_prob: float) -> dict[str, int]:
    """{each guest class of the classifier: the clip's chunks that are hers with at least `min_prob`}.  The classes are
    a closed set: a voice that is none of them (a guest it was not trained on, a watched video, the host singing) falls
    into one of them too, so this never names a person alone (`decide`)."""
    classes, held = _confident(clip_dir, min_prob)
    return {name: sum(1 for _id, top in held if top == name) for name in classes}


def path_voices(clip_dir: Path, min_prob: float) -> list[dict[str, int]]:
    """Per sound path of the guests in the clip's arrival evidence (arrival.py: a lag group that is not the host's),
    {guest class: the confident chunks lying on it}; [] without the evidence.  A chunk lies on the path whose
    stretches hold arrival.LINE_MIN_SHARE of the time any stretch covers of it."""
    from . import arrival

    evidence = arrival.load(clip_dir)
    classes, held = _confident(clip_dir, min_prob)
    if evidence is None or not held:
        return []
    spans = {str(u["id"]): (int(u["s"]), int(u["e"]))
             for u in json.loads((clip_dir / VOICE_UNITS).read_text(encoding="utf-8"))["units"]}
    paths = [label for label, named in evidence["named"].items() if named["speaker"] == GUEST_LABEL]
    out = {label: dict.fromkeys(classes, 0) for label in paths}
    for chunk, top in held:
        a, b = spans[chunk]
        on: dict[str, int] = {}
        for seg in evidence["segments"]:
            ov = min(b, int(seg["end_ms"])) - max(a, int(seg["start_ms"]))
            if ov > 0:
                on[str(seg.get("speaker"))] = on.get(str(seg.get("speaker")), 0) + ov
        if on and (label := max(on, key=on.__getitem__)) in out and on[label] >= arrival.LINE_MIN_SHARE * sum(on.values()):
            out[label][top] += 1
    return [out[label] for label in paths]


def answered(
    track: Sequence[Mapping[str, Any]],
    known: Mapping[str, Sequence[str]],
    within: int,
    *,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, int]:
    """{person: the host's lines that name her and have a guest's line among the `within` lines after}.  A name the
    host says while a guest answers is someone in the talk or someone talked about: one route, never enough alone."""
    from .subtitle_track import plain_text

    out: dict[str, int] = {}
    for i, cue in enumerate(track):
        if cue.get("speaker") != HOST or not any(c.get("speaker") == GUEST_LABEL for c in track[i + 1:i + 1 + within]):
            continue
        text = plain_text(str(cue["text"]))
        for name in _match_entities(text, known, masker_surfaces):
            out[name] = out.get(name, 0) + 1
    return out


def peer_titles(
    clip_dir: Path,
    known: Mapping[str, Sequence[str]],
    *,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, dict[str, Any]]:
    """{bvid: {"title", "names"}} for same-session peer videos whose title names the host and known peers
    either inside the same 【】 bracket or (when the 【】 is an event bracket without the host) side-by-side in the
    title body without talk-about/gossip phrasing."""
    videos = peer_clips.videos(clip_dir)
    if not videos:
        return {}
    writes, host = _detector(), sorted(_host_spellings())
    collab_cues = tuple(rules("collab_guests").get("title_collab_cues") or _DEFAULT_COLLAB_CUES)
    copresence_cues = (*collab_cues, *_COPRESENCE_TITLE_CUES)
    out: dict[str, dict[str, Any]] = {}
    for video in videos:
        if not video.get("same_session_confirmed"):
            continue
        title = str(video.get("title") or "")
        brackets = _BRACKET.findall(title)
        host_brackets = [part for part in brackets if writes(part, host)]
        if host_brackets:
            names = sorted({
                name
                for part in host_brackets
                if not _GOSSIP_TITLE_RE.search(part)
                for name in _match_entities(part, known, masker_surfaces)
            })
        elif brackets:
            outside = _BRACKET.sub(" ", title).strip()
            has_copresence = any(cue in title for cue in copresence_cues)
            if writes(outside, host) and has_copresence and not _has_gossip_title_cue(title):
                names = sorted(_match_entities(outside, known, masker_surfaces))
            else:
                names = []
        else:
            names = []
        if names:
            out[str(video["bvid"])] = {"title": title, "names": names}
    return out


def _watched_video(clip_dir: Path) -> bool:
    """Step 4 took the clip's other voices for a watched video or played media (not a live call participant)."""
    from .step4_speaker import OTHER_VOICES_MODE

    dec_path = clip_dir / "speaker/decision.json"
    if not dec_path.exists():
        return False
    try:
        doc = json.loads(dec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, Mapping):
        return False
    return doc.get("mode") == OTHER_VOICES_MODE or doc.get("other_voice_kind") == "played_media"


def _is_callin_clip(clip_dir: Path) -> bool:
    """True ONLY when Step 4 explicitly classified this clip as a viewer call-in in `speaker/decision.json`.

    Never read `speaker/presence.json` `"regime": "LIVE_CALLIN"` back upstream here: `presence.settle` emits
    `"LIVE_CALLIN"` unconditionally for ANY sustained live non-host speech whenever Step 4's prior
    `is_colleague_collab` was False (including unconfirmed colleague collabs awaiting Step 6 / `behind()`
    corroboration), so feeding it back into `collab_guests.clip_evidence` creates a circular self-lock.
    """
    dec_path = clip_dir / "speaker/decision.json"
    if dec_path.exists():
        try:
            doc = json.loads(dec_path.read_text(encoding="utf-8"))
            if isinstance(doc, Mapping) and (
                doc.get("other_voice_kind") == "callin" or doc.get("regime") == "VIEWER_CALLIN"
            ):
                return True
        except (OSError, ValueError):
            pass
    return False


def _is_broadcast_only(clip_dir: Path) -> bool:
    """True when `speaker/presence.json` settled the clip strictly as SC/gift/guard TTS `BROADCAST_ONLY`."""
    from . import presence

    doc = presence._read(clip_dir, presence.PATH)
    return isinstance(doc, Mapping) and doc.get("regime") == "BROADCAST_ONLY"


def clip_evidence(
    ctx: Ctx,
    known: Mapping[str, Sequence[str]],
    *,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, Any]:
    """What this clip adds to the day's record: the three measured routes, sound paths, and chunk-horizon metadata."""
    from .subtitle_track import read_track

    cfg = rules("collab_guests")
    min_prob = float(cfg["voice_min_prob"])
    classes, held, total_ok = _confident_with_total(ctx.clip_dir, min_prob)
    vh = {name: sum(1 for _id, top in held if top == name) for name in classes}
    watched = _watched_video(ctx.clip_dir)
    is_callin = _is_callin_clip(ctx.clip_dir)
    if watched or is_callin:
        return {
            VOICE: dict.fromkeys(vh, 0),
            SUBTITLES: {},
            PEERS: peer_titles(ctx.clip_dir, known, masker_surfaces=masker_surfaces),
            "paths": [],
            "voice_total_chunks": total_ok,
            "is_callin": is_callin,
            "is_played_media": watched,
            "live_multi_speech": False,
            "speaker_observed": True,
        }
    has_speaker_srt = (ctx.clip_dir / "speaker/speaker.srt").is_file()
    broadcast_only = _is_broadcast_only(ctx.clip_dir)
    track = read_track(ctx.clip_dir)
    guest_cues = sum(1 for c in track if c.get("speaker") == GUEST_LABEL) if has_speaker_srt else 0
    live_multi = has_speaker_srt and guest_cues >= 1 and not broadcast_only
    return {
        VOICE: dict.fromkeys(vh, 0) if broadcast_only else vh,
        SUBTITLES: {} if broadcast_only else answered(track, known, int(cfg["answer_within"]), masker_surfaces=masker_surfaces),
        PEERS: peer_titles(ctx.clip_dir, known, masker_surfaces=masker_surfaces),
        "paths": [] if broadcast_only else path_voices(ctx.clip_dir, min_prob),
        "voice_total_chunks": total_ok,
        "is_callin": False,
        "is_played_media": False,
        "live_multi_speech": live_multi,
        "speaker_observed": live_multi,
    }


def _clip_audio_observed(ev: Mapping[str, Any]) -> bool:
    """True when a clip's Step-4 audio/screen state was actually observed (not legacy, degraded, or pre-speaker.srt)."""
    return isinstance(ev, Mapping) and "live_multi_speech" in ev and ev.get("speaker_observed") is not False


def _sanitize_degraded_clips(clips: Mapping[str, Any]) -> dict[str, Any]:
    """Preserve evidence from pre-heal degraded-cache clips while preventing stale solo/uniform_host shells
    from poisoning `observed_clips` into `AUDIO_SOLO_OBSERVED` (P1 cold-start equivalence)."""
    out: dict[str, Any] = {}
    for cid, ev in clips.items():
        if isinstance(ev, Mapping):
            copy_ev = dict(ev)
            if not (copy_ev.get("live_multi_speech") and not copy_ev.get("is_callin") and not copy_ev.get("is_played_media")):
                copy_ev["speaker_observed"] = False
            out[str(cid)] = copy_ev
        else:
            out[str(cid)] = ev
    return out


def _scan_day_discover_voices(
    task: Path,
    date: str,
) -> tuple[bool, dict[str, dict[str, int]], dict[str, int], dict[str, int]]:
    """Scan segment-level `discover/<date>/<seg>/voiceprint/pred.json` for Step 4 parity with `discover_guests`."""
    if not date:
        return False, {}, {}, {}
    day_dir = task / "discover" / date
    if not day_dir.is_dir():
        return False, {}, {}, {}
    seg_dirs = sorted(p for p in day_dir.iterdir() if p.is_dir())
    if not seg_dirs:
        return False, {}, {}, {}
    from . import discover_guests

    cfg = rules("collab_guests")
    min_prob = float(cfg["voice_min_prob"])
    has_vp, seg_voices, seg_totals = discover_guests.scan_discover_voiceprints_with_totals(seg_dirs, min_prob)
    if not has_vp:
        return False, {}, {}, {}
    raw_open_nonhost = discover_guests.scan_discover_open_nonhost_counts(seg_dirs)
    seg_names = sorted(set(seg_totals) | set(seg_voices) | set(raw_open_nonhost))
    seg_nonhost_counts: dict[str, int] = {
        seg_name: max(
            int(raw_open_nonhost.get(seg_name, 0)),
            sum(int(v) for v in seg_voices.get(seg_name, {}).values()),
        )
        for seg_name in seg_names
    }
    return (
        True,
        {seg: dict(sv) for seg, sv in seg_voices.items()},
        {seg: int(tot) for seg, tot in seg_totals.items()},
        seg_nonhost_counts,
    )


def _shared_paths(
    clips: Mapping[str, Mapping[str, Any]],
    out: Sequence[str],
    cfg: Mapping[str, Any],
) -> list[list[str]]:
    together: dict[tuple[str, str], int] = {}
    min_chunks = int(cfg["shared_path_min_chunks"])
    min_share = float(cfg["shared_path_min_share"])
    for ev in clips.values():
        pairs = set()
        for path in ev.get("paths") or ():
            on = sorted(((n, name) for name, n in path.items() if name in out), reverse=True)[:2]
            if len(on) == 2 and on[1][0] >= min_chunks and on[1][0] >= min_share * sum(path.values()):
                pairs.add(tuple(sorted((on[0][1], on[1][1]), key=out.index)))
        for pair in pairs:
            key = cast("tuple[str, str]", pair)
            together[key] = together.get(key, 0) + 1
    min_clips = int(cfg["shared_path_min_clips"])
    return [list(pair) for pair, n in sorted(together.items()) if n >= min_clips]


def decide(
    clips: Mapping[str, Mapping[str, Any]],
    chat: Sequence[str],
    guests: Sequence[str] = (),
    *,
    links: Mapping[str, Sequence[str]] | None = None,
    confirmed: Mapping[str, Any] | Sequence[str] = (),
    callin_regime_veto: bool = False,
) -> tuple[dict[str, dict[str, Any]], list[str], list[list[str]]]:
    """Per-candidate locally independent confirmation lattice with scale-homogeneous voice thresholds and
    non-voice hard veto (`collab_regime_core.confirm_candidate`)."""
    cfg = rules("collab_guests")
    links = links or {}
    chat_set = set(chat)
    prior = list(confirmed)
    prior_set = set(prior)
    seen: dict[str, dict[str, Any]] = {}

    def row(name: str) -> dict[str, Any]:
        return seen.setdefault(name, {CHAT: name in chat_set, LINKED: list(links.get(name) or []),
                                        VOICE: 0, SUBTITLES: [0, 0], PEERS: [], "routes": []})

    base_min_chunks = int(cfg["voice_min_chunks"])
    for ev in clips.values():
        skip_voice = bool(ev.get("is_callin")) or bool(ev.get("is_played_media"))
        thr = voice_min_chunks_for_window(int(ev.get("voice_total_chunks") or 0), bool(ev.get("is_segment")), base_min_chunks)
        for name, n in (ev.get(VOICE) or {}).items():
            row(name)[VOICE] += int((not skip_voice) and int(n) >= thr)
        for name, n in (ev.get(SUBTITLES) or {}).items():
            row(name)[SUBTITLES] = [row(name)[SUBTITLES][0] + int(n), row(name)[SUBTITLES][1] + 1]
        for bvid, video in (ev.get(PEERS) or {}).items():
            for name in video["names"]:
                row(name)[PEERS] = sorted({*row(name)[PEERS], bvid})
    for name in (*prior, *guests, *chat):
        row(name)

    need = int(cfg["routes_needed"])
    voice_min_clips = int(cfg["voice_min_clips"])
    answered_min = int(cfg["answered_min"])
    answered_min_clips = int(cfg["answered_min_clips"])
    peer_min_videos = int(cfg["peer_min_videos"])

    active: set[str] = set()
    for name, got in seen.items():
        is_chat = bool(got[CHAT])
        has_linked = bool(got[LINKED])
        sub_ok = got[SUBTITLES][0] >= answered_min and got[SUBTITLES][1] >= answered_min_clips
        peers_ok = len(got[PEERS]) >= peer_min_videos
        is_conf, _rc, voice_used = confirm_candidate(
            in_prior_confirmed=(name in prior_set),
            is_chat=is_chat,
            has_linked=has_linked,
            voice_clips_passed=int(got[VOICE]),
            subtitles_passed=sub_ok,
            peers_passed=peers_ok,
            callin_regime_veto=callin_regime_veto,
            routes_needed=need,
            voice_min_clips=voice_min_clips,
        )
        got["routes"] = [
            route
            for route, rings in (
                (LINKED, is_chat and has_linked),
                (VOICE, voice_used),
                (SUBTITLES, sub_ok),
                (PEERS, peers_ok),
            )
            if rings
        ]
        if is_conf:
            active.add(name)

    out = list(dict.fromkeys(n for n in (*prior, *guests, *chat, *sorted(active)) if n in active))
    shared = _shared_paths(clips, out, cfg)
    return {n: got for n, got in seen.items() if got[CHAT] or got["routes"] or n in out}, out, shared


# ----- the day's record ---------------------------------------------------------------------------------------------

def _chat_record(
    ctx: Ctx,
    date: str,
    known: dict[str, list[str]],
    ask: Callable[[str, str], dict[str, Any] | None],
    *,
    masker_surfaces: Sequence[str] = (),
) -> dict[str, Any]:
    """The judge's part of the day's record, asked once: the people the chat names often enough or who posted around
    the day, their lines and posts, one CPA call, and the guests whose quotes stand (`kept`)."""
    title, chat, _xml_ne = day_xml_context(ctx, date)
    said = mentions(chat, known, masker_surfaces=masker_surfaces)
    named = {name: lines for name, lines in said.items() if len(lines) >= MIN_LINES}
    uids = accounts()
    uids = dict(sorted(uids.items(), key=lambda kv: -len(said.get(kv[0], [])))[:PEERS_READ])
    dynamics, unread = read_dynamics(uids)
    links = linked(dynamics, date, title)
    for name, items in dynamics.items():
        if name != HOST and _around(items, date)[0]:
            named.setdefault(name, said.get(name, []))
    posted = {name: _around(dynamics.get(name, []), date)[0] for name in named}
    host_posted = _around(dynamics.get(HOST, []), date)[0]
    signals = _extract_regime_signals(title, chat, host_posted, known, masker_surfaces=masker_surfaces)
    for name, cues in _room_title_links(
        title,
        known,
        title_collab_cue=bool(signals["title_collab_cue"]),
        title_callin_cue=bool(signals["title_callin_cue"]),
        masker_surfaces=masker_surfaces,
    ).items():
        links.setdefault(name, []).extend(c for c in cues if c not in links.get(name, []))
    seen = {"room_title": title, "host": host_posted, "accounts": {n: v for n, v in posted.items() if v}, "linked": links, "unread": unread}
    has_vp, disc_voices, disc_totals, disc_nh = _scan_day_discover_voices(_task(ctx), date)
    vp_fields: dict[str, Any] = (
        {
            "discover_voices": disc_voices,
            "discover_voice_totals": disc_totals,
            "discover_nonhost_counts": disc_nh,
        }
        if has_vp
        else {}
    )
    if not named:
        return {
            "date": date,
            "xml_ingested": True,
            "cpa_asked": False,
            "candidates": {},
            "dynamics": seen,
            "chat_guests": [],
            "regime_signals": signals,
            **vp_fields,
        }
    from .step_io import _render

    prompt = _render("collab_guests.md", room_title=title or "（没读到）",
                     host_dynamics="\n".join(f"- {t}" for t in host_posted) or "（没有）",
                     candidates="\n\n".join(_candidate_block(name, lines, posted[name], links.get(name))
                                            for name, lines in named.items()))
    answer = ask("collab-guests", prompt)
    if answer is None:
        raise GuestsUnknown("CPA did not answer who is in the call (collab-guests)")
    return {
        "date": date,
        "xml_ingested": True,
        "cpa_asked": True,
        "candidates": {n: len(v) for n, v in named.items()},
        "dynamics": seen,
        "answer": answer,
        "chat_guests": kept(answer, named, posted, links),
        "regime_signals": signals,
        **vp_fields,
    }


def _candidate_block(name: str, lines: Sequence[str], posted: Sequence[str], words: Sequence[str] | None) -> str:
    head = f"### {name}（弹幕里 {len(lines)} 条提到）"
    chat = "\n".join(f"- {t}" for t in lines[:SHOWN]) or "- （弹幕里没有提到她）"
    own = ("\n她这几天自己发的动态：\n" + "\n".join(f"- {t}" for t in posted)) if posted else ""
    shared = (f"\n她的动态和主播这几天的动态或直播间标题都写到、两人以前都没写过的词：{'、'.join(words)}"
              if words else "")
    return f"{head}\n{chat}{own}{shared}"


def _task(ctx: Ctx) -> Path:
    return ctx.clip_dir.parent.parent


def _published_matching(task: Path, date: str, pred: Callable[[list[str]], bool]) -> list[str]:
    out = []
    for path in sorted((task / "state").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        session = data.get("session") or {}
        if (session.get("recording_date") == date and session.get("guest_evidence") is not None
                and data["clip"].get("status") != "SUPERSEDED"
                and (data.get("steps") or {}).get("upload", {}).get("status") == "DONE"
                and pred([str(g[0]) for g in session.get("participants") or [] if g])):
            out.append(str(data["clip"]["cid"]))
    return out


def _published_without(task: Path, date: str, names: Sequence[str]) -> list[str]:
    """The day's clips that went online named from the day's record while it lacked one of `names` (their titles are
    the owner's to change, not the lane's)."""
    return _published_matching(task, date, lambda have: any(n not in have for n in names))


def _published_with(task: Path, date: str, names: Sequence[str]) -> list[str]:
    """The day's clips that went online named from the day's record while it held one of `names` (their titles are
    the owner's to change, not the lane's)."""
    return _published_matching(task, date, lambda have: any(n in have for n in names))


_DAY_LOCKS_GUARD = threading.Lock()
_DAY_LOCKS: dict[Path, threading.RLock] = {}
_DAY_LOCK_DEPTH = threading.local()


@contextmanager
def _day_lock(cache: Path) -> Iterator[None]:
    """The day's lock: held by whoever reads or rewrites the day's record (in-process + cross-process)."""
    import fcntl

    lock_path = cache.with_suffix(".lock").resolve()
    depths: dict[Path, int] = getattr(_DAY_LOCK_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _DAY_LOCK_DEPTH.depths = depths
    if depths.get(lock_path, 0) > 0:
        depths[lock_path] += 1
        try:
            yield
        finally:
            depths[lock_path] -= 1
        return
    with _DAY_LOCKS_GUARD:
        tlock = _DAY_LOCKS.setdefault(lock_path, threading.RLock())
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tlock, open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        depths[lock_path] = 1
        try:
            yield
        finally:
            depths[lock_path] = 0


def _record_is_degraded(record: Mapping[str, Any], local_xml_nonempty: bool) -> bool:
    dyn = record.get("dynamics") if isinstance(record.get("dynamics"), Mapping) else {}
    has_cands_key = "candidates" in record and isinstance(record.get("candidates"), Mapping)
    cands = record.get("candidates") if has_cands_key else {}
    total_hits = sum(int(v) for v in cands.values() if isinstance(v, (int, float)))
    if not has_cands_key:
        chat_guests = record.get("chat_guests")
        if isinstance(chat_guests, Sequence) and not isinstance(chat_guests, str):
            total_hits += len(chat_guests)
    confirmed = record.get("confirmed") if isinstance(record.get("confirmed"), Mapping) else {}
    guests = record.get("guests") if isinstance(record.get("guests"), Sequence) and not isinstance(record.get("guests"), str) else ()
    return is_degraded_record(
        xml_ingested=bool(record.get("xml_ingested", False)),
        room_title=str(dyn.get("room_title") or ""),
        total_candidate_hits=total_hits,
        confirmed_count=len(confirmed),
        guest_count=len(guests),
        local_xml_nonempty=local_xml_nonempty,
    )


def _recompute(record: dict[str, Any], task: Path, *, clip: str | None = None) -> bool:
    """Recompute routes, confirmed guests, shared_path, and interaction_regime on `record`; returns whether changed."""
    from .state import utc_now
    from .step_io import superseded

    before = [str(g) for g in record.get("guests") or []]
    had_chat = "chat_guests" in record
    had_confirmed = "confirmed" in record
    had_regime = "interaction_regime" in record and "is_multi_state" in record
    chat = [str(g) for g in record.setdefault("chat_guests", before)]
    raw_confirmed = record.get("confirmed")
    confirmed: dict[str, dict[str, Any]] = (
        {str(k): dict(v) for k, v in raw_confirmed.items() if isinstance(v, Mapping)}
        if isinstance(raw_confirmed, Mapping) else {}
    )
    live = {c: ev for c, ev in (record.get("clips") or {}).items() if not superseded(task, c)}
    decide_clips: dict[str, Mapping[str, Any]] = dict(live)
    raw_disc_v = record.get("discover_voices")
    raw_disc_t = record.get("discover_voice_totals")
    if isinstance(raw_disc_v, Mapping):
        totals_map = raw_disc_t if isinstance(raw_disc_t, Mapping) else {}
        for seg_name, sv in raw_disc_v.items():
            if isinstance(sv, Mapping):
                decide_clips[f"discover:{seg_name}"] = {
                    VOICE: sv,
                    SUBTITLES: {},
                    PEERS: {},
                    "paths": [],
                    "is_segment": True,
                    "voice_total_chunks": int(totals_map.get(seg_name) or 0),
                }

    dyn = record.get("dynamics") if isinstance(record.get("dynamics"), Mapping) else {}
    links = dyn.get("linked") or {}
    raw_sig = record.get("regime_signals") if isinstance(record.get("regime_signals"), Mapping) else {}
    room_t = str(dyn.get("room_title") or "")
    cfg = rules("collab_guests")
    base_min_chunks = int(cfg["voice_min_chunks"])
    callin_cues = tuple(cfg.get("title_callin_cues") or _DEFAULT_CALLIN_CUES)
    title_callin_cue = bool(raw_sig.get("title_callin_cue")) if "title_callin_cue" in raw_sig else any(c in room_t for c in callin_cues)
    title_collab_cue = (
        (bool(raw_sig.get("title_collab_cue")) and (not room_t or _title_has_collab_cue(room_t, cfg)))
        if "title_collab_cue" in raw_sig
        else _title_has_collab_cue(room_t, cfg)
    )
    chat_callin_hits = int(raw_sig.get("chat_callin_hits") or 0)
    chat_group_peer_hits = int(raw_sig.get("chat_group_peer_hits") or 0)
    clip_callin_count = sum(1 for ev in live.values() if isinstance(ev, Mapping) and ev.get("is_callin"))
    clip_live_multi_count = sum(
        1 for ev in live.values()
        if isinstance(ev, Mapping) and ev.get("live_multi_speech") and not ev.get("is_callin") and not ev.get("is_played_media")
    )
    callin_clips = max(clip_callin_count, int(raw_sig.get("callin_clips") or 0))

    disc_v_map = raw_disc_v if isinstance(raw_disc_v, Mapping) else {}
    disc_t_map = raw_disc_t if isinstance(raw_disc_t, Mapping) else {}
    raw_disc_nh = record.get("discover_nonhost_counts")
    disc_nh_map = raw_disc_nh if isinstance(raw_disc_nh, Mapping) else {}
    has_seg_vp = bool(disc_t_map) or bool(disc_v_map) or bool(disc_nh_map)
    seg_total_chunks = sum(int(v) for v in disc_t_map.values() if isinstance(v, (int, float)))
    all_seg_names = set(disc_t_map) | set(disc_v_map) | set(disc_nh_map)
    seg_nonhost_by_name = {
        sn: max(
            int(disc_nh_map.get(sn) or 0),
            sum(int(x) for x in (disc_v_map.get(sn) or {}).values()) if isinstance(disc_v_map.get(sn), Mapping) else 0,
        )
        for sn in all_seg_names
    }
    seg_open_nonhost_chunks = sum(seg_nonhost_by_name.values())
    callin_prelim = bool(title_callin_cue or (not title_collab_cue and chat_callin_hits >= 5))
    day_open_ok = (
        seg_total_chunks >= 20
        and seg_open_nonhost_chunks >= open_nonhost_min_chunks(seg_total_chunks, base_min_chunks)
    )
    seg_open_multi_segs = (
        0
        if (callin_prelim or not day_open_ok)
        else sum(
            1
            for sn, tot_raw in disc_t_map.items()
            if isinstance(tot_raw, (int, float))
            and int(tot_raw) >= 20
            and seg_nonhost_by_name.get(sn, 0) >= open_nonhost_min_chunks(int(tot_raw), base_min_chunks)
        )
    )
    seg_live_multi = (
        seg_open_multi_segs
        if (not _title_blocks_open_live_audio(room_t, cfg) and (title_collab_cue or chat_group_peer_hits >= 5))
        else 0
    )
    stored_live_multi = int(raw_sig.get("nonmedia_live_multi_clips") or 0) if (not has_seg_vp and not live) else 0
    nonmedia_live_multi_clips = max(clip_live_multi_count, seg_live_multi, stored_live_multi)
    observed_clips = sum(1 for ev in live.values() if _clip_audio_observed(ev))
    audio_support: AudioSupportState = classify_audio_support(
        has_seg_vp=has_seg_vp,
        seg_total_chunks=seg_total_chunks,
        seg_open_nonhost_chunks=seg_open_nonhost_chunks,
        seg_open_multi_segs=seg_open_multi_segs,
        observed_clips=observed_clips,
        nonmedia_live_multi_clips=nonmedia_live_multi_clips,
        base_min_chunks=base_min_chunks,
    )
    callin_dominant = bool(
        title_callin_cue
        or (not title_collab_cue and (chat_callin_hits >= 5 or (callin_clips >= 1 and nonmedia_live_multi_clips == 0)))
    )

    routes, guests, shared = decide(
        decide_clips, chat, before, links=links, confirmed=confirmed, callin_regime_veto=callin_dominant,
    )
    new_confirmed = dict(confirmed)
    now: str | None = None
    for g in guests:
        if g not in new_confirmed:
            if now is None:
                now = utc_now()
            got = routes[g]
            new_confirmed[g] = {"by": [*([CHAT] if got[CHAT] else []), *got["routes"]], "at": now, "clip": clip}

    regime = classify_session_regime(
        named_guest_count=len(guests),
        title_collab_cue=title_collab_cue,
        title_callin_cue=title_callin_cue,
        chat_callin_hits=chat_callin_hits,
        chat_group_peer_hits=chat_group_peer_hits,
        nonmedia_live_multi_clips=nonmedia_live_multi_clips,
        callin_clips=callin_clips,
        audio_support=audio_support,
    )
    multi = is_multi_state(regime)
    new_signals: dict[str, int | bool | str] = {
        "title_collab_cue": title_collab_cue,
        "title_callin_cue": title_callin_cue,
        "chat_callin_hits": chat_callin_hits,
        "chat_group_peer_hits": chat_group_peer_hits,
        "nonmedia_live_multi_clips": nonmedia_live_multi_clips,
        "callin_clips": callin_clips,
        "audio_support": audio_support.value,
    }
    changed = (
        not had_chat
        or not had_confirmed
        or not had_regime
        or record.get("confirmed") != new_confirmed
        or record.get("routes") != routes
        or record.get("guests") != guests
        or record.get("shared_path") != shared
        or record.get("interaction_regime") != regime.value
        or bool(record.get("is_multi_state")) != multi
        or record.get("regime_signals") != new_signals
    )
    record["confirmed"] = new_confirmed
    record["routes"], record["guests"], record["shared_path"] = routes, guests, shared
    record["interaction_regime"] = regime.value
    record["is_multi_state"] = multi
    record["regime_signals"] = new_signals
    return changed


def _read_record(task: Path, cache: Path, *, persist: bool = False, persist_migration: bool = False) -> dict[str, Any]:
    """Read a stored day record under its lock and recompute it under the current rule; persist if requested."""
    from .step_io import _write_atomic

    with _day_lock(cache):
        try:
            loaded = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        record = cast(dict[str, Any], loaded) if isinstance(loaded, dict) else {}
        migrating = "confirmed" not in record
        changed = _recompute(record, task)
        if changed and (persist or (persist_migration and migrating)):
            _write_atomic(cache, json.dumps(record, ensure_ascii=False, indent=1))
        return record


def migrate_day_record(task: Path, date: str) -> None:
    """If the day's record exists without `confirmed` (pre-G1 format), migrate and persist it before a clip is superseded."""
    if not date:
        return
    cache = task / CACHE.format(date=date)
    if cache.exists():
        _read_record(task, cache, persist_migration=True)


def _day_record(
    ctx: Ctx,
    cache: Path,
    date: str,
    ask: Callable[[str, str], dict[str, Any] | None],
    *,
    allow_ask: bool = True,
) -> dict[str, Any]:
    """The day's record after this clip: read from the task directory (healing degraded pre-XML shells when
    `allow_ask=True`), update this clip's evidence, and recompute guests and interaction_regime under `_day_lock`."""
    from .state import utc_now
    from .step_io import _write_atomic

    with _day_lock(cache):
        existed = cache.exists()
        known = streamers(ctx)
        maskers = all_person_surfaces(ctx)
        healed = False
        is_deg_healed = False
        if existed:
            try:
                loaded_rec = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded_rec = None
            if not isinstance(loaded_rec, dict):
                existed = False
            else:
                record = cast(dict[str, Any], loaded_rec)
        if existed:
            _t, _c, xml_ne = day_xml_context(ctx, date)
            is_deg = _record_is_degraded(record, xml_ne)
            cpa_deferred = (
                record.get("cpa_asked") is False
                and "answer" not in record
                and isinstance(record.get("candidates"), Mapping)
                and bool(record.get("candidates"))
                and normalize_regime_key(str(record.get("interaction_regime") or ""))
                != SessionRegime.VIEWER_CALLIN.value
            )
            if allow_ask and (is_deg or cpa_deferred):
                old_clips = record.get("clips") if isinstance(record.get("clips"), dict) else {}
                old_disc_v = record.get("discover_voices") if isinstance(record.get("discover_voices"), dict) else None
                old_disc_t = (
                    record.get("discover_voice_totals")
                    if isinstance(record.get("discover_voice_totals"), dict)
                    else None
                )
                old_disc_nh = (
                    record.get("discover_nonhost_counts")
                    if isinstance(record.get("discover_nonhost_counts"), dict)
                    else None
                )
                old_conf = (
                    dict(record["confirmed"])
                    if (not is_deg and isinstance(record.get("confirmed"), dict))
                    else {}
                )
                record = _chat_record(ctx, date, known, ask, masker_surfaces=maskers)
                record["clips"] = _sanitize_degraded_clips(old_clips) if is_deg else dict(old_clips)
                record["confirmed"] = old_conf
                if not is_deg and "discover_voices" not in record and old_disc_v is not None:
                    record["discover_voices"] = dict(old_disc_v)
                if not is_deg and "discover_voice_totals" not in record and old_disc_t is not None:
                    record["discover_voice_totals"] = dict(old_disc_t)
                if not is_deg and "discover_nonhost_counts" not in record and old_disc_nh is not None:
                    record["discover_nonhost_counts"] = dict(old_disc_nh)
                healed = True
                is_deg_healed = is_deg
        else:
            record = _chat_record(ctx, date, known, ask, masker_surfaces=maskers)
        before = [str(g) for g in record.get("guests") or []]
        cid = str(ctx.state.data["clip"]["cid"])
        if existed and not healed and "confirmed" not in record:
            _recompute(record, _task(ctx))
        new_ev = clip_evidence(ctx, known, masker_surfaces=maskers)
        prev_ev = (record.get("clips") or {}).get(cid)
        if (
            not is_deg_healed
            and not (ctx.clip_dir / "speaker/speaker.srt").is_file()
            and not new_ev.get("is_played_media")
            and not new_ev.get("is_callin")
            and isinstance(prev_ev, Mapping)
            and not prev_ev.get("is_played_media")
            and not prev_ev.get("is_callin")
            and prev_ev.get("live_multi_speech")
        ):
            # Step 4 unlinks speaker.srt on rewind/re-run before calling _name_guests(); retain prior
            # speaker.srt-derived evidence until the rebuilt speaker.srt is read at Step 6 / behind().
            if not new_ev.get(SUBTITLES) and isinstance(prev_ev.get(SUBTITLES), Mapping):
                new_ev[SUBTITLES] = dict(prev_ev[SUBTITLES])
            new_ev["live_multi_speech"] = True
            new_ev["speaker_observed"] = bool(prev_ev.get("speaker_observed", True))
        record.setdefault("clips", {})[cid] = new_ev
        _recompute(record, _task(ctx), clip=cid)
        added = [g for g in record["guests"] if g not in before]
        removed = [g for g in before if g not in record["guests"]]
        if added and existed and not healed:
            record.setdefault("added", []).append({
                "at": utc_now(), "clip": cid, "guests": added, "by": {g: record["routes"][g]["routes"] for g in added},
                "judge_said_not": [g for g in added if g in ((record.get("answer") or {}).get("not_in_call") or [])],
                "published_without": _published_without(_task(ctx), date, added)})
        if removed and existed and not healed:
            record.setdefault("removed", []).append({
                "at": utc_now(), "clip": cid, "guests": removed,
                "published_with": _published_with(_task(ctx), date, removed)})
        _write_atomic(cache, json.dumps(record, ensure_ascii=False, indent=1))
        return record


def _is_host_group(group: Sequence[Any]) -> bool:
    return any(str(s).strip() == HOST for s in group)

def _session_guests(session: Mapping[str, Any]) -> list[str]:
    """Named guests currently in `session["participants"]` (excluding the host and anonymous placeholders)."""
    from .config import unknown_participant

    groups = [g for g in session.get("participants") or () if g]
    has_host = any(_is_host_group(g) for g in groups)
    out: list[str] = []
    for i, group in enumerate(groups):
        if _is_host_group(group) or (not has_host and i == 0):
            continue
        name = str(group[0]).strip()
        if name and not unknown_participant(name):
            out.append(name)
    return out


def _evidence_by(g: str, routes: Mapping[str, Any] | None, confirmed: Mapping[str, Any]) -> list[str]:
    if routes is not None and g in routes and routes[g].get("routes"):
        return [*([CHAT] if routes[g].get(CHAT) else []), *routes[g]["routes"]]
    if isinstance(confirmed.get(g), Mapping) and confirmed[g].get("by"):
        return [str(r) for r in confirmed[g]["by"]]
    if routes is not None and g in routes and routes[g].get(CHAT):
        return [CHAT]
    return []


def _apply(ctx: Ctx, record: Mapping[str, Any], name: str) -> list[str]:
    """Sync the clip's session with the day's confirmed guests, interaction_regime, and shared sound paths."""
    from .config import unknown_participant

    session = cast(dict[str, Any], ctx.session)
    have = _session_guests(session)
    want = [str(g) for g in record.get("guests") or []]
    added = [g for g in want if g not in have]
    removed = [g for g in have if g not in want]
    changed = [*added, *removed]
    shared = [list(p) for p in record.get("shared_path") or []]
    routes = record.get("routes")
    confirmed = record.get("confirmed") if isinstance(record.get("confirmed"), Mapping) else {}
    regime_str = normalize_regime_key(str(record.get("interaction_regime") or (
        SessionRegime.COLLEAGUE_COLLAB_NAMED.value if want else SessionRegime.SOLO.value
    )))
    multi = bool(record.get("is_multi_state")) if "is_multi_state" in record else is_multi_state(SessionRegime(regime_str))
    if want:
        multi = True
        regime_str = SessionRegime.COLLEAGUE_COLLAB_NAMED.value
    evidence: dict[str, Any] = {
        "source": "collab_guests",
        "record": name,
        "guests": want,
        "by": {g: _evidence_by(g, routes, confirmed) for g in want},
        "interaction_regime": regime_str,
        "is_multi_state": multi,
    }
    raw_sig = record.get("regime_signals")
    if isinstance(raw_sig, Mapping):
        aud_str = str(raw_sig.get("audio_support") or "")
        if aud_str in VALID_AUDIO_SUPPORT_STATES:
            evidence["audio_support"] = aud_str
    prev_groups = list(session.get("participants") or [])
    has_host = any(g and _is_host_group(g) for g in prev_groups)
    is_base = [not g or _is_host_group(g) or (not has_host and i == 0) or unknown_participant(str(g[0]))
               for i, g in enumerate(prev_groups)]
    keep_base = [g for g, base in zip(prev_groups, is_base, strict=True) if base]
    by_name = {str(g[0]).strip(): g for g, base in zip(prev_groups, is_base, strict=True) if not base}
    new_participants = [*keep_base, *(by_name.get(g, [g]) for g in want)]
    if (
        not changed
        and session.get("participants") == new_participants
        and session.get("guest_evidence") == evidence
        and bool(session.get("collab_multi_state")) == multi
        and (session.get("shared_path") or []) == shared
    ):
        return []
    session["participants"] = new_participants
    session["guest_evidence"] = evidence
    session["collab_multi_state"] = multi
    if shared or "shared_path" in session:
        session["shared_path"] = shared
    ctx.state.save()
    from .discover_guests import sync_day_session_file
    sync_day_session_file(_task(ctx), str(session.get("recording_date") or ""))
    return changed


def name_guests(ctx: Ctx, ask: Callable[[str, str], dict[str, Any] | None], *, heard: bool | None = None) -> list[str]:
    """When `needed`: put this clip's evidence into the day's record, and sync the clip's session with the day's
    confirmed guests; returns the names added or removed.  `ask` sends the judge's prompt and returns the parsed answer,
    None when the call failed (GuestsUnknown); it is asked once a day (_day_record)."""
    if not needed(ctx, heard=heard):
        return []
    date = str(ctx.session.get("recording_date") or "")
    cache = _task(ctx) / CACHE.format(date=date)
    return _apply(ctx, _day_record(ctx, cache, date, ask), cache.name)


MULTI_STATE_CHANGED = "场次多人联动状态变更"


def process_line(ctx: Ctx, changed: Sequence[str]) -> str:
    """The PROCESS line of a clip whose session synced guests with the day's record: who was added or removed, by which
    routes, and what the record says of people sharing a sound path."""
    evidence = ctx.session.get("guest_evidence") or {}
    said = {CHAT: "整场弹幕与动态的判断", LINKED: "动态或直播间标题关联", VOICE: "声纹分类",
            SUBTITLES: "字幕里主播点名后嘉宾接话", PEERS: "同场他人切片标题"}
    listed = set(evidence.get("guests") or ())
    filtered = [g for g in changed if g != MULTI_STATE_CHANGED]
    added = [g for g in filtered if g in listed]
    removed = [g for g in filtered if g not in listed]
    parts = []
    if added:
        by = evidence.get("by") or {}
        who = "、".join(f"{g}（{'＋'.join(said.get(r, r) for r in by.get(g, ())) or '当天名单早先认定，现有片的证据已不够'}）"
                       for g in added)
        parts.append(f"写进 {who}")
    if removed:
        parts.append(f"移出未证实候选 {'、'.join(removed)}")
    if MULTI_STATE_CHANGED in changed and not parts:
        parts.append("更新场次多人联动状态")
    now = "、".join(evidence.get("guests") or ()) or "无"
    line = f"本场连线：本片场次{'、'.join(parts) or '未改'}；当天名单 {now}（{evidence.get('record', '')}）"
    shared = cast("dict[str, Any]", ctx.session).get("shared_path") or []
    return line + "".join(f"；{'、'.join(p)} 共用一路声音" for p in shared)


def lacking(ctx: Ctx) -> list[str]:
    """Guests (or open-set multi-state regime) the day's confirmed record and the clip's session disagree on (guests to
    add first, then stale never-confirmed guests to remove; or `[MULTI_STATE_CHANGED]` when only open-set
    `collab_multi_state` flipped); [] for a clip that never asked the record, one whose people were written by hand,
    and a day without a record.  Migrates a legacy record without `confirmed` on first read; otherwise read-only."""
    cache = _task(ctx) / CACHE.format(date=str(ctx.session.get("recording_date") or ""))
    if ctx.session.get("guest_evidence") is None or not cache.exists():
        return []
    record = _read_record(_task(ctx), cache, persist_migration=True)
    have = _session_guests(ctx.session)
    want = [str(g) for g in record.get("guests") or []]
    diff = [*(g for g in want if g not in have), *(g for g in have if g not in want)]
    if diff:
        return diff
    ge = ctx.session.get("guest_evidence")
    have_multi = bool(have) or bool(ctx.session.get("collab_multi_state")) or bool(
        isinstance(ge, Mapping) and (ge.get("is_multi_state") or ge.get("collab_multi_state"))
    )
    want_multi = bool(record.get("is_multi_state")) if "is_multi_state" in record else bool(want)
    if have_multi != want_multi:
        return [MULTI_STATE_CHANGED]
    return []


def behind(ctx: Ctx) -> list[str]:
    """For a clip whose session was named from the day's record (its steps may all be done by now): put what its
    products show today into the record (or recompute and persist the stored record when subtitles are being remade),
    and return the guests its session disagrees on (`lacking`).  Nobody is asked (strict 0-CPA contract B2)."""
    date = str(ctx.session.get("recording_date") or "")
    cache = _task(ctx) / CACHE.format(date=date)
    if ctx.session.get("guest_evidence") is None or not cache.exists():
        return []

    def not_asked(_call_id: str, _prompt: str) -> dict[str, Any] | None:
        raise AssertionError("the day's record exists: the judge is not asked again")
    if (ctx.clip_dir / "subs/final.srt").exists():
        _day_record(ctx, cache, date, not_asked, allow_ask=False)
    else:
        _read_record(_task(ctx), cache, persist=True)
    return lacking(ctx)


def catch_up(ctx: Ctx) -> list[str]:
    """Sync the session of a clip that is `behind` with the recomputed day's record; returns the guests added or
    removed.  Nobody is asked and no clip evidence is added: the clip adds its own when its steps run again."""
    cache = _task(ctx) / CACHE.format(date=str(ctx.session.get("recording_date") or ""))
    record = _read_record(_task(ctx), cache, persist=True)
    return _apply(ctx, record, cache.name)
