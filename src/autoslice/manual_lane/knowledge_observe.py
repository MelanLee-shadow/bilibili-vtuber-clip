"""After a clip is sealed: the names it uses that the channel knowledge graph does not have yet.

the channel's request: a nickname heard in a clip,
a person or a work it names, is knowledge the next clip needs.  The accepted graph (assets/<id>/knowledge/) changes
only by a commit; what the clips show in between is kept here, with the lane's task, as persona_observe keeps traits:

- `after_run` (every run of a clip ends in cli._finish_run): once the review is done, one model call reads the final
  subtitles, the clip's chat and super chats (danmaku/lines.json) and the graph's spellings and names at most `observe_max` items: another name of an entity the graph has
  (`alias`, with the node it belongs to) or an entity it does not have (`entity`).  An item is kept only when the name
  is no spelling of the graph yet, the node exists (for an alias), and its quotes stand, letter for letter, in the
  final subtitles and contain the name; an entity whose every quote thanks a viewer for a gift is that viewer, not
  knowledge (`viewer_thanks`).  An item already observed gets this clip as another witness.
- what is kept goes three ways: the run's output line (the reviewer commits what holds into the graph, with the
  clip as its source); the news crawler's seeds (references.offer_seeds), so a new person or event is looked up; and,
  once witnessed in `observed_min_sessions` live sessions, the subtitle agent's channel facts as an unreviewed lead.
- the same reading also learns mishearings without a model call (`harvest_mishearings`, 维护者: a name she
  says fast is misheard the same ways again, so step 3 should find it in the table instead of working it out each
  time): pairs witnessed in `observed_min_sessions` sessions join the step 3 mishearing table; what is learned and
  how a pair leaves again (`contradict_mishearings`) are on those functions.

Nothing here stops or changes a clip: a failed call is written down and the next clip tries again.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from collections.abc import Iterable
from typing import Any

from src.autoslice.profile.channel_profile import load_channel_profile
from src.autoslice.knowledge.knowledge_graph import NODE_KINDS, Graph, load_graph

from . import answer_context, chat_window, name_evidence, outside_collab, persona_observe, text_overlap
from .lane_rules import rules
from .layout import REPO_ROOT
from .runner import Ctx
from .srt_text import _json_from_text
from .state import utc_now
from .step_io import _ask_cpa, _cpa_ok, _render

FILE = "knowledge/observations.json"    # under the lane's task directory: every clip of the task adds to it
MARK = "knowledge/observed.json"        # under the clip: this clip was read
CALL = "knowledge-observe"
ALIAS, ENTITY, FACT, MISHEARING = "alias", "entity", "fact", "mishearing"


def graph() -> Graph:
    return load_graph(load_channel_profile(REPO_ROOT).asset_root)


def _known(g: Graph) -> str:
    """The graph's entities with their spellings, one line each, for the prompt."""
    return "\n".join(f"{n.id}：{'、'.join(dict.fromkeys(n.surfaces()))}"
                     for n in sorted(g.nodes.values(), key=lambda n: n.id) if n.status != "retired")


def load(task: Path) -> list[dict[str, Any]]:
    try:
        rows = json.loads((task / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


def sessions(row: dict[str, Any]) -> int:
    """How many live sessions (recording dates) witnessed the row: the one definition every reader counts by."""
    return len({w.get("recording_date") for w in row.get("witnesses", [])})


def describe(row: dict[str, Any], g: Graph | None = None) -> str:
    if row["type"] == FACT:
        return f"「{row['name']}」的{row['attr']}是{row['value']}（出处：{row['evidence'].get('ref') or row['evidence'].get('kind')}）"
    if row["type"] == MISHEARING:
        owner = g.name(row["of"], "display") if g is not None and row["of"] in g.nodes else row["of"].split(":", 1)[-1]
        return f"「{row['name']}」常是「{owner}」的误听"
    if row["type"] == ALIAS:
        owner = g.name(row["of"], "display") if g is not None and row["of"] in g.nodes else row["of"].split(":", 1)[-1]
        return f"「{row['name']}」是「{owner}」的另一个叫法"
    return f"「{row['name']}」（{row.get('kind') or '名字'}）" + (f"：{row['why']}" if row.get("why") else "")


def observed_mishearing_pairs(task: Path | None) -> list[dict[str, Any]]:
    """Mishearing pairs witnessed across at least `observed_min_sessions` live sessions, ready for step 3 hints.  A pair
    whose misheard surface a later sealed clip kept as what she said (`kept_as_said`, `contradict_mishearings`) is out:
    that surface is also a real way of speaking, so it no longer stands for the name."""
    if task is None:
        return []
    least = int(rules("knowledge_observe")["observed_min_sessions"])
    out = []
    for row in load(task):
        if row.get("type") == MISHEARING and sessions(row) >= least and not row.get("kept_as_said"):
            std = str(row.get("of") or "").split(":", 1)[-1]
            out.append({"misheard": row["name"], "standard": std, "conflicts": [], "evidence": [{
                "scope": {"kind": "context", "description": f"{sessions(row)} 场封存成片自动对齐收集"},
                "authority": "observed_mishearing",
            }]})
    return out


def _corroborated(row: dict[str, Any], canon_low: str, context: Any = None) -> bool:
    """Evidence for the name in this sentence that does not come from the step being learned from: a recogniser
    other than MAI wrote the name here, or a viewer wrote it in the chat around the sentence.  MAI is left out because it
    carries the channel's hot words and leans toward writing exactly these names; a channel emote such as [李豆沙_大笑]
    is not a viewer naming her, nor is an SC whose sender's name is the only place the name stands (admin 12-13).  The chat
    is the row's own (its producer attached it) or, when it has none, its context's (answer_context.Context, one definition)."""
    readings = row.get("readings")
    for key, raw in (readings.items() if isinstance(readings, dict) else ()):
        if not str(key).startswith("asr:mai") and isinstance(raw, str) and canon_low in text_overlap.key(raw).casefold():
            return True
    lines = [answer_context.chat_body(str(x)) for x in row.get("danmaku") or ()]
    if not lines and context is not None and (k := context.index_of(row.get("cue_id"))) is not None:
        lines = context.bodies(k)
    return any(canon_low in text_overlap.key(name_evidence.strip_emotes(line)).casefold() for line in lines)


def _sealed_rows(ctx: Ctx) -> list[dict[str, Any]]:
    path = ctx.clip_dir / "subs/doubts.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def harvest_mishearings(ctx: Ctx, g: Graph) -> list[dict[str, Any]]:
    """Mechanically align raw recogniser readings in `subs/doubts.json` against sealed `final_text` to collect
    `misheard -> canonical` pairs for accepted graph proper nouns (zero model calls).

    The final text is the lane's own output, so what is learned is guarded where that output is most often wrong
    (维护者): a sentence step 3 itself wrote with low confidence is not learned from; and when the misheard
    surface is an ordinary expression (`noun_common.is_common`: 宠物, 理论上, 流沙 …, a sentence that reads fine as
    heard), the pair is learned only with `_corroborated` evidence in that sentence.  A misheard surface that is no
    word (里都杀 for 李豆沙) is learned freely: the literal reading does not make sense, so the name is the reading."""
    from difflib import SequenceMatcher
    from . import name_match, noun_common

    doubts = _sealed_rows(ctx)
    if not doubts:
        return []
    from .lane_rules import primary_asr_srt_path
    from .srt_text import parse_srt
    bcut = primary_asr_srt_path(ctx.clip_dir)
    context = answer_context.Context(parse_srt(bcut.read_text(encoding="utf-8")) if bcut.is_file() else [], chat_window.rows(ctx.clip_dir))
    targets: list[tuple[str, str]] = []
    for node in g.nodes.values():
        if node.status != "accepted":
            continue
        canon = (node.names.get("subtitle") or node.names.get("display") or "").strip()
        if len(canon) >= 2 and not name_match._is_common_word_span(canon):
            targets.append((canon, node.id))
    targets.sort(key=lambda pair: -len(pair[0]))
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in doubts:
        if row.get("dropped") or row.get("read_aloud") or row.get("confidence") == "低":
            continue
        final_text = str(row.get("final_text") or "").strip()
        if not final_text or _thanks_viewer(final_text):
            continue
        f_key = text_overlap.key(final_text)
        f_low = f_key.casefold()
        readings = row.get("readings")
        if not isinstance(readings, dict) or not f_key:
            continue
        for canon, node_id in targets:
            c_key = text_overlap.key(canon)
            c_low = c_key.casefold()
            if not c_low or c_low not in f_low:
                continue
            if canon.isascii() and not re.search(rf"(?<![A-Za-z0-9]){re.escape(canon)}(?![A-Za-z0-9])", final_text, re.IGNORECASE):
                continue
            i0 = f_low.index(c_low)
            i1 = i0 + len(c_low)
            for raw in readings.values():
                if not isinstance(raw, str) or not raw.strip():
                    continue
                r_key = text_overlap.key(raw)
                r_low = r_key.casefold()
                if not r_key or c_low in r_low:
                    continue
                ops = SequenceMatcher(None, f_low, r_low, autojunk=False).get_opcodes()
                has_anchor = any(tag == "equal" and (a1 - a0) >= 2 for tag, a0, a1, _b0, _b1 in ops)
                if not has_anchor:
                    continue
                for tag, a0, a1, b0, b1 in ops:
                    if tag == "replace" and a0 <= i0 and i1 <= a1 and (a1 - a0) <= len(c_low) + 2:
                        heard = r_key[b0:b1]
                        if (2 <= len(heard) <= 6 and any("\u4e00" <= ch <= "\u9fff" for ch in heard)
                                and not all(ch in name_match.COMMON_CHARS for ch in heard)
                                and not g.find(heard) and (heard, node_id) not in seen
                                and (not noun_common.is_common(heard) or _corroborated(row, c_low, context))):
                            seen.add((heard, node_id))
                            found.append({"type": MISHEARING, "name": heard, "of": node_id,
                                          "why": "封存成片对齐收集", "quotes": [final_text]})
    return found


def contradict_mishearings(task: Path, ctx: Ctx, witness: dict[str, Any]) -> list[str]:
    """The exit for a learned pair: a sealed clip whose final text keeps a learned misheard surface as what she said
    (the review or the owner left it, or step 3 judged it literal) records the clip under `kept_as_said`, and the pair
    stops being a step 3 hint (`observed_mishearing_pairs`).  Returns the surfaces newly contradicted."""
    rows = load(task)
    learned = [r for r in rows if r.get("type") == MISHEARING and isinstance(r.get("name"), str) and r["name"]]
    if not learned:
        return []
    finals = [str(r.get("final_text") or "") for r in _sealed_rows(ctx) if not r.get("dropped")]
    keyed = [(text_overlap.key(f).casefold(), f) for f in finals if f.strip()]
    hit = []
    for row in learned:
        surface = text_overlap.key(row["name"]).casefold()
        quote = next((f for k, f in keyed if surface and surface in k), None)
        kept = row.setdefault("kept_as_said", [])
        if quote is not None and all(w.get("cid") != witness.get("cid") for w in kept):
            kept.append({**witness, "quote": quote})
            hit.append(row["name"])
    if hit:
        (task / FILE).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return hit


def typed(row: dict[str, Any]) -> list[name_evidence.Typed]:
    """The human-typed evidence a row carries (name_evidence); the finished subtitles it was found in are not any."""
    return name_evidence.typed_from(row.get("typed") or ())


def lines(task: Path, here: Iterable[str] = ()) -> list[str]:
    """The observed names a prompt may carry, one line each.  A name with enough typed evidence (name_evidence.enough) is a
    lead; one with some is a candidate, shown only when `here` (this clip's own chat, title or recogniser texts) holds it
    and never as a spelling to change to; one with none is kept and not shown."""
    low = "\n".join(text_overlap.key(t).casefold() for t in here)
    least = int(rules("knowledge_observe")["observed_min_sessions"])
    out = []
    for row in load(task):
        if row.get("kept_as_said"):
            continue
        if row.get("type") in (FACT, MISHEARING):       # a looked-up fact and a learned mishearing are not names to enter
            if sessions(row) >= least:
                out.append(f"- {describe(row)}（{sessions(row)} 场直播的切片里出现过，尚未审定）")
            continue
        level = name_evidence.tier(typed(row))
        if level == name_evidence.HOTWORD:
            out.append(f"- {describe(row)}（{sessions(row)} 场直播的切片里出现过，有人手打的字为证，尚未审定）")
        elif level == name_evidence.LEAD and text_overlap.key(str(row.get("name") or "")).casefold() in low:
            out.append(f"- {describe(row)}（候选：本片的弹幕、标题或识别结果里有它，证据不足，只作提示，不据此改字）")
    return out


def chat(ctx: Ctx) -> list[str]:
    """The clip's chat and super chats as step 3 wrote them (danmaku/lines.json), one text a line.  A name the viewers
    use often stands only here: the subtitles carry what ASR heard (11-14: 「李李」 in the chat, "lily" in the subtitles)."""
    try:
        rows = json.loads((ctx.clip_dir / "danmaku/lines.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    texts = [" ".join(name_evidence.strip_emotes(r["text"]).split()) for r in rows if isinstance(r, dict)
             and isinstance(r.get("text"), str) and r.get("type") in (None, "sc")]
    return [t for t in texts if t]


def _kept(answer: object, texts: tuple[str, ...], g: Graph) -> list[dict[str, Any]]:
    """The answer's items that pass: a name the graph does not spell yet, quotes that contain it and stand letter for
    letter in the subtitles or in one chat line, and for an alias a node of the graph."""
    rows, seen = [], set()
    for item in (answer.get("items") if isinstance(answer, dict) else None) or []:
        if not (isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("quotes"), list)):
            continue
        name, kind = item["name"].strip(), item.get("type")
        if kind not in (ALIAS, ENTITY) or len(text_overlap.letters(name)) < 2 or g.find(name) or name in seen:
            continue
        if kind == ALIAS and item.get("of") not in g.nodes:
            continue
        quotes = [str(q).strip() for q in item["quotes"]
                  if text_overlap.letters(name) in text_overlap.letters(q)
                  and any(text_overlap.letters(q) in t for t in texts)]
        if not quotes or kind == ENTITY and all(_thanks_viewer(q) for q in quotes):
            continue
        seen.add(name)
        row = {"type": kind, "name": name, "why": str(item.get("why") or "").strip(), "quotes": quotes}
        if kind == ALIAS:
            row["of"] = item["of"]
        else:
            row["kind"] = item.get("kind") if item.get("kind") in NODE_KINDS else ""
        rows.append(row)
    return rows[:int(rules("knowledge_observe")["observe_max"])]


SENDER_SLOT_MAX = 16      # letters between a thanks word and the gift: a viewer's name with 送的/的 around it, no clause


def thanked_senders(text: str) -> list[str]:
    """What stands in the sender slot of each 「谢谢 ___ 的〔礼物〕」 in `text` (thanks and gift words of lane_rules
    knowledge_observe.viewer_thanks): the letters between a thanks word and the first gift word after it, without a
    trailing 送的 / 的 / 送 / 的个.  Only that slot names the viewer who sent the gift; another name in the same sentence
    (「感谢大家的礼物，刚才 kmx 说」) is not a sender (维护者)."""
    cfg = rules("knowledge_observe")["viewer_thanks"]
    low = text.lower()
    out: list[str] = []
    for thanks in cfg["thanks"]:
        start = low.find(thanks)
        while start != -1:
            after = start + len(thanks)
            gifts = [i for g in cfg["gifts"] if (i := low.find(g.lower(), after)) != -1]
            if gifts:
                slot = re.sub(r"(送的|的个|的|送)$", "", text[after:min(gifts)].strip(" ，,、:：")).strip()
                if slot and len(text_overlap.key(slot)) <= SENDER_SLOT_MAX:
                    out.append(slot)
            start = low.find(thanks, after)
    return out


def _thanks_viewer(quote: str) -> bool:
    """The line thanks a viewer for a gift (lane_rules knowledge_observe.viewer_thanks): the name in it is a viewer's."""
    cfg = rules("knowledge_observe")["viewer_thanks"]
    return any(w in quote for w in cfg["thanks"]) and any(w.lower() in quote.lower() for w in cfg["gifts"])


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """The same observation: a name that differs only in case is one name (doro and Doro)."""
    return (a["type"] == b["type"] and a["name"].casefold() == b["name"].casefold() and a.get("of") == b.get("of")
            and a.get("attr") == b.get("attr"))


def fact(task: Path, name: str, attr: str) -> dict[str, Any] | None:
    """The observed fact `attr` of `name` (an unreviewed lookup result kept with its source), or None."""
    return next((r for r in load(task) if r.get("type") == FACT and r["name"] == name and r["attr"] == attr), None)


def add_fact(task: Path, *, name: str, attr: str, value: str, evidence: dict[str, Any], witness: dict[str, Any],
             of: str = "") -> None:
    """Keep a looked-up fact with its source for the reviewer to commit into the graph (the accepted graph changes
    only by a commit).  Another clip finding the same fact adds itself as a witness; a different value for the same
    name and attribute is a row of its own, never an overwrite.  `of` is the graph node the fact belongs to, when the
    name is one: the reviewer's commit then adds it to that node (its pronoun, with this evidence as a source)."""
    rows = load(task)
    new = {"type": FACT, "name": name, "attr": attr, "value": value, "evidence": evidence, **({"of": of} if of else {})}
    row = next((r for r in rows if _same(r, new) and r["value"] == value), None)
    if row is None:
        row = {**new, "witnesses": []}
        rows.append(row)
    if all(w.get("cid") != witness.get("cid") for w in row["witnesses"]):
        row["witnesses"].append(witness)
    (task / FILE).parent.mkdir(parents=True, exist_ok=True)
    (task / FILE).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def chat_typed(ctx: Ctx, name: str) -> list[dict[str, Any]]:
    """Typed evidence for `name` from this clip's chat: one row per chat line that holds it (emote codes taken out), with the
    session and, where the line has one, the viewer.  The subtitles are not read: a model wrote them."""
    key = text_overlap.letters(name)
    day = str(ctx.session.get("recording_date") or "")
    return [{"kind": "chat", "session": day, "who": str(r.get("uid") or r.get("sender") or ""), "at": r.get("t_s")}
            for r in chat_rows(ctx) if key and key in text_overlap.letters(name_evidence.strip_emotes(str(r["text"])))]


def title_typed(ctx: Ctx, name: str) -> list[dict[str, Any]]:
    """Typed evidence for `name` from the live room's title, which the streamer typed (the recorder's header)."""
    from .collab_guests import room_title

    key = text_overlap.letters(name)
    return [{"kind": "title", "session": str(ctx.session.get("recording_date") or ""), "who": ""}] \
        if key and key in text_overlap.letters(room_title(ctx.clip_dir)) else []


def typed_for(ctx: Ctx, name: str) -> list[dict[str, Any]]:
    """Every piece of typed evidence this clip has for `name`: its chat lines and the room title."""
    return [*chat_typed(ctx, name), *title_typed(ctx, name)]


def chat_rows(ctx: Ctx) -> list[dict[str, Any]]:
    try:
        rows = json.loads((ctx.clip_dir / "danmaku/lines.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("text"), str) and r.get("type") in (None, "sc")]


def add_observed(task: Path, items: list[dict[str, Any]], witness: dict[str, Any]) -> None:
    """Add observed names (`alias` / `entity` items: type, name, of or kind, why, quotes[, evidence]) to the task's
    observations for the reviewer to commit into the graph with their source.  The one way a name enters the file, for the
    after-run reading (`after_run`) and for a noun the clip settled from a source (noun_settle): the same item found
    again adds this clip as a witness, it is never written twice."""
    rows = load(task)
    for item in items:
        row = next((r for r in rows if _same(r, item)), None)
        if row is None:
            row = {k: v for k, v in item.items() if k != "quotes"} | {"witnesses": []}
            rows.append(row)
        if all(w.get("cid") != witness.get("cid") for w in row["witnesses"]):
            row["witnesses"].append({**witness, "quotes": item["quotes"]})
            if item.get("typed") and row is not item:
                row["typed"] = [*row.get("typed", []), *(t for t in item["typed"] if t not in row.get("typed", []))]
    (task / FILE).parent.mkdir(parents=True, exist_ok=True)
    (task / FILE).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def after_run(ctx: Ctx) -> str:
    """Read the sealed clip once.  Returns a line for the run's output ("" when there was nothing to do)."""
    from collections.abc import Mapping

    from . import compilation_coherence_gate as ccg
    from . import wide_held
    from .references import offer_seeds

    mark = ctx.clip_dir / MARK
    if ctx.state.step("review").get("status") != "DONE" or mark.is_file():
        return ""
    if not wide_held._is_clip_sealed(ctx.clip_dir, ctx.state):
        return ""
    rev = ctx.state.data.get("review")
    if isinstance(rev, Mapping) and not ccg.structural_seal_gate(rev).ok:
        return ""
    try:
        g = graph()
        subtitles, _own = persona_observe.host_text(ctx)
        said = chat(ctx)
        texts = (text_overlap.letters(subtitles), *(text_overlap.letters(line) for line in said))
        record = _ask_cpa(ctx, CALL, _render("knowledge_observe.md", known=_known(g), lines=subtitles,
                                             chat="\n".join(said) or "（这条片没有弹幕记录）",
                                             most=str(rules("knowledge_observe")["observe_max"])), purpose=CALL,
                             json_object=True)
        found = _kept(_json_from_text(record["response_text"]), texts, g) if _cpa_ok(record) else None
    except Exception as exc:  # noqa: BLE001 - an observation is never a reason to fail a clip that is done
        return f"知识图观察：未完成（{type(exc).__name__}: {str(exc)[:120]}），下次运行再读"
    if found is None:
        return "知识图观察：模型没有回答，下次运行再读"
    task = persona_observe.task_of(ctx)
    cid = ctx.state.data["clip"]["cid"]
    witness = {"cid": cid, "recording_date": ctx.session.get("recording_date")}
    contradict_mishearings(task, ctx, witness)        # before this clip's own harvest: a pair is never its own exit
    harvested = harvest_mishearings(ctx, g)
    add_observed(task, [{**item, "typed": typed_for(ctx, item["name"])} if item["type"] in (ALIAS, ENTITY) else item
                        for item in [*found, *harvested]], witness)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(json.dumps({"found": found, "mishearings": harvested, "model": record.get("model"),
                                "effort": record.get("effort")}, ensure_ascii=False, indent=2), encoding="utf-8")
    offer_seeds([{"name": item["name"], "term": item["name"], "kind": f"knowledge_{item['type']}", "status": "observed",
                  "cid": cid, "seen": utc_now()} for item in found])
    offer_seeds([{"name": name, "term": name, "kind": outside_collab.COLLAB_KIND, "status": "observed", "cid": cid, "seen": utc_now()}
                 for name in outside_collab.collab_targets(load(task), in_graph=g.nodes_surfaces(),
                                                           least=int(rules("knowledge_observe")["typed"]["min_sessions"]))])
    return "知识图观察：" + ("；".join(describe(item, g) for item in found) if found else "这条片没有知识图里还没有的名字")
