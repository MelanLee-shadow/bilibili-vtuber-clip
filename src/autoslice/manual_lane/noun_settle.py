"""Noun settlement: a noun nobody could hear clearly is settled once for the whole clip, by the same machinery as the pronouns.

维护者: the agent making the subtitles notes "this is a name, I am not sure of it", the later agents ask the same,
the questions are summed up and everything is settled together at the end; heard-unclearly nouns and doubts take the same
road as the pronouns (docs/pipeline/45-entity-settle.md).  So here, after the pronouns and before the writing table:

1. code finds every place (`collect`): the questions the agents recorded (`noun_questions` on a doubt row, or `ask`), the
   name groups name_consistency left open, the spellings a vote or a near-sound check raised.  The same spelling asked
   twice is one object; its places are found by exact search in subs/final.srt.
2. each place is hidden as `〔n001〕` (entity_pronoun.mask); the model (purpose entity-settle, prompts/entity_noun.md)
   only says what it is: a graph node, a named thing for code to look up, not a noun, unknown.  It writes no spelling.
3. code decides the spelling from a source (administrator).  Alone enough: the accepted graph, an observed fact, the
   clip's own text (an SC's words, a record she reads aloud, text seen on the screen), a free-source search whose quote stands
   letter for letter in a row with an openable link (entity_lookup.rows_of).  Only corroboration: the recorded chat (viewers
   misspell names): it adds weight to a source that already holds and settles nothing alone.  A spelling must sound like the
   spelling that was heard (`_same_sound`): the same pinyin syllable for syllable, tones aside; a blurred sound (n/l, zh/z,
   an/ang, lü/li) passes only for an OBJECT (not a spelling: the accepted nodes tied by alias_of are one) that a source other than
   the one that gave the spelling also confirms in the clip (an SC, a record she reads aloud, the screen, a guest of the
   session, an exact sound settled at another place, or one of its graph names spelled where nobody asked).  A search never
   turns a noun into another entity.
4. only the recorded places are rewritten (entity_pronoun.rewrite proves the rest is letter for letter the same); a place
   with no source keeps its words and is `open`, with the reason.  An open place blocks the clip only when it affects the
   meaning (entity_settle.affects_meaning: which object is meant is not determined - the one definition pronouns share);
   a settlement that did not run, or a record without its `nouns` key, blocks too (`unsettled`).
5. the record is the `nouns` key of subs/entity_settle.json; a name settled from a source the graph does not know is added to
   the observed names (knowledge_observe.add_observed, the same entry the after-run reading uses) and the heard->written
   pair to the observed facts, for the reviewer to commit with their source; the accepted graph is not written at run time.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from src.autoslice.knowledge.knowledge_graph import NODE_KINDS, Graph, Node

from . import entity_lookup, knowledge_observe, name_match, name_sound, noun_common, persona_observe, text_overlap, writing_canon
from . import entity_pronoun as ep
from . import entity_settle as es
from .config import participant_names
from .graph_context import named
from .runner import Ctx, StepOutcome
from .srt_text import _json_from_text
from .state import utc_now
from .step_io import HOST_LABEL, _cpa_ok, _fail, _render

if TYPE_CHECKING:
    from .state import CpaEvent

KEY = "nouns"                       # the key of subs/entity_settle.json this module owns
QUESTIONS = "subs/noun_questions.json"
SOURCES = ("subs/doubts.json", "subs/name_consistency.json", QUESTIONS)      # the files the questions are read from
ATTR = "writing"                    # knowledge_observe fact: the heard spelling -> its written form
KINDS = ("person", "work", "term", "other")
ASKED, NAME_GROUP, VOTE = "asked", "name_group", "vote"
ANSWERS = ("node", "name", "not_noun", "unknown")

SETTLED, CONFIRMED, OPEN, NOT_NOUN = "settled", "confirmed", "open", "not_noun"
KEPT_UNKNOWN, KEPT_AMBIGUOUS, KEPT_NO_SOURCE = es.KEPT_UNKNOWN, es.KEPT_AMBIGUOUS, es.KEPT_NO_SOURCE
KEPT_SOUND, KEPT_NO_FIT, KEPT_LOOKUP, KEPT_NOT_IN_TEXT, KEPT_DANMAKU, KEPT_COMMON = (
    "sound_mismatch", "no_fit", "lookup_failed", "not_in_text", "danmaku_only", "common_word")
_KEPT_WORDS = {KEPT_DANMAKU: "只有弹幕这一处写法（弹幕常写错名字，只能佐证）", KEPT_UNKNOWN: "不知道它是什么（模型也认不出，或复核新写的词和图谱里的名字同音而写法不同、又没有出处）", KEPT_NO_SOURCE: "没有出处（图谱、已观察事实、检索引文都没有）",
               KEPT_SOUND: "出处里的写法和听到的读音不同，不凭语境换音", KEPT_AMBIGUOUS: "图谱里比上不止一个不同的对象",
               KEPT_COMMON: "听到的写法是普通词，片内（字幕、SC、弹幕）没有出现过被引的写法本身，不凭同音换名",
               KEPT_NO_FIT: "新写法放不进显示行", KEPT_LOOKUP: "查询失败", KEPT_NOT_IN_TEXT: "问题里的写法在终稿里找不到"}
ROWS_KEPT = 8


@dataclass
class Place:
    id: str
    cue: int                  # 1-based, as subs/final.srt numbers it
    start: int
    end: int


@dataclass
class Noun:
    """One spelling the clip asks about, with everything that asked it and every place it stands."""
    surface: str
    kind: str
    asks: list[dict[str, Any]] = field(default_factory=list)       # {source, by, why[, sentence]}
    places: list[Place] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)            # spellings the asker named as the likely one

    @property
    def key(self) -> str:
        return _key(self.surface)

    @property
    def affects(self) -> bool:
        """An asking agent declared that which object is meant stays unclear without the answer (es.affects_meaning)."""
        return any(a.get("affects_meaning") is True for a in self.asks)


def _key(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).lower().split())


# ----- the intake: agents record, code merges --------------------------------------------------------------------
def ask(clip_dir: Path, *, text: str, kind: str, why: str, by: str, affects_meaning: bool, sentence: str = "") -> None:
    """The one way a step outside a doubt row (a reviewer, a later agent) records a noun question: it is appended to
    subs/noun_questions.json and settled with the rest at the end of step 3."""
    path = clip_dir / QUESTIONS
    rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    rows.append({"text": text, "kind": kind, "why": why, "by": by, "affects_meaning": affects_meaning,
                 **({"sentence": sentence} if sentence else {})})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


def _bad(entry: object, sentence: str) -> str:
    """Why a recorded question is not usable, or "": the form is checked where it comes in."""
    if not isinstance(entry, dict) or not isinstance(entry.get("text"), str) or not entry["text"].strip():
        return "no text"
    if entry.get("kind") not in KINDS:
        return f"kind is not one of {KINDS}"
    if not isinstance(entry.get("why"), str) or not entry["why"].strip():
        return "no reason"
    if not isinstance(entry.get("affects_meaning"), bool):
        return "affects_meaning is not true or false"
    if sentence and entry["text"] not in sentence:
        return "the text is not a quote of the sentence it was asked on"
    return ""


def _asked(clip_dir: Path, doubts: Sequence[Mapping[str, Any]]) -> tuple[list[tuple[dict[str, Any], str, str]], list[dict[str, Any]]]:
    """[(question, who asked, the sentence it was asked on)] from the doubt rows and the questions file, and the ones that break the form."""
    got: list[tuple[dict[str, Any], str, str]] = []
    rejected: list[dict[str, Any]] = []
    for row in doubts:
        for entry in row.get("noun_questions") or []:
            sentence = str(row.get("final_text") or "")
            if why := _bad(entry, sentence):
                rejected.append({"question": entry, "by": str(row.get("id")), "why": why})
            else:
                got.append((entry, f"doubt:{row.get('id')}", sentence))
    path = clip_dir / QUESTIONS
    for entry in json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []:
        if why := _bad(entry, str(entry.get("sentence") or "") if isinstance(entry, dict) else ""):
            rejected.append({"question": entry, "by": str(entry.get("by")) if isinstance(entry, dict) else "?", "why": why})
        else:
            got.append((entry, str(entry.get("by") or "file"), str(entry.get("sentence") or "")))
    return got, rejected


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _places(texts: Sequence[str], surface: str, sentence: str) -> list[tuple[int, int, int]]:
    """(cue index, start, end) of every exact occurrence of `surface`, only in the sentences that hold `sentence` when it is given.
    A Latin spelling is a whole word."""
    pattern = re.compile((rf"(?<![A-Za-z0-9]){re.escape(surface)}(?![A-Za-z0-9])" if surface.isascii() else re.escape(surface)),
                         re.IGNORECASE if surface.isascii() else 0)
    flat = text_overlap.key(sentence)
    out = []
    for i, text in enumerate(texts):
        if flat and flat not in text_overlap.key(text):
            continue
        out += [(i, m.start(), m.end()) for m in pattern.finditer(text)]
    return out


def collect(clip_dir: Path, texts: Sequence[str]) -> tuple[list[Noun], list[dict[str, Any]]]:
    """Every noun the clip asks about, merged by spelling, each with its places in `texts` (one per final sentence), and
    the recorded questions that broke the form.  Three sources: what the agents recorded, the name groups left open by
    name_consistency, the spellings a vote or near-sound check raised (`vote_conflicts`)."""
    doubts = _read_json(clip_dir / "subs/doubts.json") or []
    consistency = _read_json(clip_dir / "subs/name_consistency.json") or {}
    asked, rejected = _asked(clip_dir, doubts)
    wants: list[tuple[str, str, dict[str, Any], str, list[str]]] = [        # (surface, kind, ask, sentence, candidates)
        (str(q["text"]).strip(), str(q["kind"]), {"source": ASKED, "by": by, "why": str(q["why"]),
                                                  "affects_meaning": q["affects_meaning"]}, sentence,
         [str(c) for c in q.get("candidates") or [] if isinstance(c, str)]) for q, by, sentence in asked]
    for group in consistency.get("groups") or []:
        if group.get("group") in (consistency.get("undecided") or []):
            wants += [(spelling, "person", {"source": NAME_GROUP, "by": str(group["group"]), "why": str(group.get("reason") or ""),
                                            "affects_meaning": False},
                       "", list(group.get("table") or [])) for spelling in group.get("spellings") or {}]
    for row in doubts:
        for conflict in (c for c in row.get("vote_conflicts") or [] if not c.get("split_vote")):    # audio decides those
            wants += [(spelling, "other", {"source": VOTE, "by": f"doubt:{row.get('id')}", "why": str(conflict.get("phonetic") or ""),
                                           "affects_meaning": False},
                       str(row.get("final_text") or ""), [c for c in conflict["candidates"] if c != spelling])
                      for spelling in conflict.get("candidates") or [] if spelling in str(row.get("final_text") or "")]
    nouns: dict[str, Noun] = {}
    for surface, kind, why, sentence, candidates in wants:
        noun = nouns.setdefault(_key(surface), Noun(surface, kind))
        noun.asks.append({**why, **({"sentence": sentence} if sentence else {})})
        noun.candidates += [c for c in candidates if c not in noun.candidates]
    ordered = sorted(nouns.values(), key=lambda n: -len(n.surface))          # a longer spelling takes its places first
    taken: list[tuple[int, int, int]] = []
    for noun in ordered:
        found = {p for ask_ in noun.asks for p in _places(texts, noun.surface, str(ask_.get("sentence") or ""))}
        for cue, start, end in sorted(found):
            if not any(c == cue and start < e and s < end for c, s, e in taken):
                taken.append((cue, start, end))
                noun.places.append(Place("", cue + 1, start, end))
    n = 0
    for noun in sorted(nouns.values(), key=lambda m: min(((p.cue, p.start) for p in m.places), default=(10**9, 0))):
        for place in sorted(noun.places, key=lambda p: (p.cue, p.start)):
            n += 1
            place.id = f"n{n:03d}"
    return sorted(nouns.values(), key=lambda m: (m.places[0].id if m.places else "z", m.key)), rejected


# ----- the question to the model ---------------------------------------------------------------------------------
def _spoken_surfaces(node: Node) -> tuple[str, ...]:
    rules = (node.subtitle or {}).get("profile_surface_rules")
    extra = [str(r["surface"]).strip() for r in (rules if isinstance(rules, list) else ())
             if isinstance(r, Mapping) and isinstance(r.get("surface"), str) and str(r["surface"]).strip()]
    return tuple(dict.fromkeys([*node.surfaces(), *extra]))


def candidates_of(graph: Graph, texts: Sequence[str], nouns: Sequence[Noun]) -> list[Node]:
    """The graph nodes the model may name: those the clip's texts spell, those any asked spelling (or the spelling the
    asker proposed) is a name or alias of, and those with a spelling that sounds like an asked one, nearly or exactly (a mishearing is no
    spelling of the node, so its sound is how the node is found); retired nodes never."""
    found = {n.id: n for n, _ in named(graph, texts)}
    for noun in nouns:
        for name in [noun.surface, *noun.candidates]:
            for node in graph.find(name) + graph.find(writing_canon.canonical_form(name)):
                found[node.id] = node
        found.update({n.id: n for n in graph.nodes.values()
                      if any(len(s) >= 2 and (_same_sound(noun.surface, s, loose=True) or name_sound.near_sound(noun.surface, s))
                             for s in _spoken_surfaces(n))})
    return [n for _, n in sorted(found.items()) if n.status != "retired"]


def _node_json(node: Node) -> dict[str, Any]:
    return {"id": node.id, "kind": node.kind, "names": list(_spoken_surfaces(node)), "status": node.status,
            **({"summary": node.summary} if node.summary else {})}


def _problem(value: object, marks: set[str], node_ids: set[str]) -> str:
    """Why an answer breaks the contract, or "": every mark answered once, a node is one of those shown, a name is a name."""
    if not isinstance(value, dict) or not isinstance(value.get("bindings"), list):
        return "ENTITY_NOUN_ANSWER_INVALID: no bindings list"
    rows = value["bindings"]
    if not all(isinstance(r, dict) for r in rows):
        return "ENTITY_NOUN_ANSWER_INVALID: a binding is not an object"
    got = [str(r.get("id")) for r in rows]
    if len(set(got)) != len(got) or set(got) != marks:
        return "ENTITY_NOUN_ANSWER_INVALID: the answered marks are not the asked ones, once each"
    for r in rows:
        answer = r.get("answer")
        if answer not in ANSWERS:
            return f"ENTITY_NOUN_ANSWER_INVALID: {r.get('id')}: answer is not one of {ANSWERS}"
        if answer == "node" and r.get("node") not in node_ids:
            return f"ENTITY_NOUN_ANSWER_INVALID: {r.get('id')}: the node is not one of the shown nodes"
        if answer == "name" and not (isinstance(r.get("name"), str) and 2 <= len(r["name"].strip()) <= 40):
            return f"ENTITY_NOUN_ANSWER_INVALID: {r.get('id')}: a name needs the name"
    return ""


def _ask_model(ctx: Ctx, call_id: str, nouns: Sequence[Noun], nodes: Sequence[Node], masked: Sequence[str],
               marks: Sequence[ep.Occurrence], hints: str = "") -> dict[str, dict[str, Any]]:
    by_id = {p.id: n for n in nouns for p in n.places}
    asked = "\n".join(f"- {m.id}（{by_id[m.id].kind}）：{'；'.join(sorted({str(a.get('why')) for a in by_id[m.id].asks if a.get('why')})) or '没有写理由'}"
                      for m in marks)
    prompt = _render("entity_noun.md", rows=es._rows(masked), asked=asked, clip_hints=hints or "（没有）",
                     nodes=json.dumps([_node_json(n) for n in nodes], ensure_ascii=False, indent=1))
    node_ids, wanted = {n.id for n in nodes}, {m.id for m in marks}
    record = es.ask(ctx, call_id, prompt, purpose=es.PURPOSE, accepts=lambda v: _problem(v, wanted, node_ids), json_object=True)
    if not _cpa_ok(record):
        raise es.EntitySettleFailed(record.get("stderr_tail", "") or "no answer")
    try:
        value = _json_from_text(record["response_text"])
        bad = _problem(value, wanted, node_ids)
    except ValueError as exc:
        value, bad = None, str(exc)
    if bad:
        Path(str(record.get("cache_path", ""))).unlink(missing_ok=True)
        raise es.EntitySettleFailed(f"the answer cannot be read: {bad}")
    return {str(r["id"]): r for r in cast("dict[str, Any]", value)["bindings"]}


# ----- the clip's own words: what can settle a spelling alone, and what only corroborates ---------------------------------
@dataclass
class ClipTexts:
    """standalone: (kind, ref, text) of the clip's original text - an SC's words, a record she reads aloud, text seen on the
    screen; each can settle a spelling alone.  danmaku: the recorded chat lines (corroboration only: viewers misspell names)."""
    standalone: list[tuple[str, str, str]] = field(default_factory=list)
    danmaku: list[tuple[str, str]] = field(default_factory=list)

    def holding(self, name: str) -> tuple[str, str, str] | None:
        return next((r for r in self.standalone if name in r[2]), None)

    def chat_holding(self, name: str) -> tuple[str, str] | None:
        return next((r for r in self.danmaku if name in r[1]), None)


def clip_texts(clip_dir: Path) -> ClipTexts:
    """Read what step 3 left on disk: danmaku/lines.json (type sc = an SC's words and the name it was sent under - the
    display name the room shows with it, the clip's own text; the rest chat), the read-aloud records the doubt rows carry
    (`read_aloud`), and the screen reading of the prelisten step (subs/prelisten-screen/receipt.json)."""
    out = ClipTexts()
    for row in _read_json(clip_dir / "danmaku/lines.json") or []:
        text = " ".join(str(row.get("text") or "").split())
        sender = " ".join(str(row.get("sender") or "").split()) if row.get("type") == "sc" else ""
        if sender:      # 0_290910: 「谢谢叹七的SC」 thanks the SC sent as 叹十七 (noun measurement)
            out.standalone.append(("sc_sender", f"sc@{row.get('t_s')}s:sender", sender))
        if text and row.get("type") == "sc":
            out.standalone.append(("sc", f"sc@{row.get('t_s')}s", text))
        elif text and row.get("type") is None:
            out.danmaku.append((f"danmaku@{row.get('t_s')}s", text))
    for row in _read_json(clip_dir / "subs/doubts.json") or []:
        if row.get("read_aloud"):
            out.standalone.append(("read_aloud", f"read_aloud:{row.get('id')}", " ".join(str(row["read_aloud"]).split())))
    for row in (_read_json(clip_dir / "subs/prelisten-screen/receipt.json") or {}).get("evidence") or []:
        if row.get("text"):
            out.standalone.append(("screen", f"screen@{row.get('start')}s", " ".join(str(row["text"]).split())))
    return out


def _snippet(text: str, name: str) -> str:
    at = text.index(name)
    return text[max(0, at - 12):at + len(name) + 12]


def _hints(nouns: Sequence[Noun], clip: ClipTexts) -> str:
    """For the model's eyes only, a clue and no evidence: spans of the clip's own text that sound like an asked spelling."""
    out = []
    for noun in nouns:
        size = len(noun.surface)
        for kind, ref, text in clip.standalone:
            for i in range(len(text) - size + 1):
                span = text[i:i + size]
                if span != noun.surface and _same_sound(noun.surface, span, loose=True):
                    out.append(f"- 「{noun.surface}」听起来像片内原文里的「{span}」（{kind}，{ref}：{_snippet(text, span)}）")
                    break
    return "\n".join(dict.fromkeys(out))[:1500]


# ----- what code writes: a spelling with a source ---------------------------------------------------------------
@dataclass
class Found:
    spelling: str
    basis: str                # graph | observed | clip | search
    ref: str = ""
    quote: str = ""
    node: str = ""
    corroborated: str = ""    # a recorded chat line that writes it the same (adds weight, never decides)
    alias: str = ""           # the registered alias of the node that was written (the node's own written name did not sound like the heard one)
    common: str = ""          # heard | spelling: the heard word, or the written one, is an ordinary word (noun_common) - the spelling itself must stand in the clip
    seen: str = ""            # where the spelling itself stands in the clip (subtitle | sc | read_aloud | screen | danmaku): what lets it over a common word
    unjudged: bool = False    # a graph spelling over a heard word that is neither in the phrase dictionary nor in the published subtitles: the prompt alone stood
    fuzzy: str = ""           # why a blurred sound was allowed: near_sound (the line's ordinary recognisers wrote a near sound) or the other source that confirms the object (screen, sc, read_aloud, guest, elsewhere, graph_text)
    short_of: str = ""        # the source's full name the heard spelling is a short form of (`_short_form`): the heard glyphs are confirmed


def _han_latin(text: str, loose: bool) -> tuple[tuple[str, ...] | None, str]:
    key = name_match.sound_key(text) if loose else name_match.raw_pinyin(text)
    return key, "".join(re.findall(r"[A-Za-z0-9]", text)).lower()


def _same_sound(heard: str, written: str, *, loose: bool = False) -> bool:
    """The heard spelling and the written one sound alike as spoken: the Chinese run has the same pinyin syllable for
    syllable (name_match.raw_pinyin; tones are not compared), and a Latin part, where both have one, is the same letters.
    `loose`: the blurred key the lane's detection shares (n/l, zh/z, an/ang, lü/li one sound) - a way to FIND a candidate, and
    a way to PASS one only with independent confirmation (`_independent`).  A spelling without Chinese is compared letter
    for letter, case aside."""
    (hk, hl), (wk, wl) = _han_latin(heard, loose), _han_latin(written, loose)
    if hk is None or wk is None:
        return _key(heard) == _key(written)
    return hk == wk and (not hl or not wl or hl == wl)


def _short_form(heard: str, full: str) -> bool:
    """Whether the heard spelling is a short form of a source's name, written in that name's own glyphs: two or more
    characters, the name's first character first, the rest in the name's order (叹七 of the SC sender 叹十七; 0_290910, noun
    measurement).  The sound gate compares syllable for syllable and refuses it; this does not rewrite either -
    what was said keeps its length (that was the listening's), the source only confirms its glyphs.  An ordinary word is no
    short form (noun_common.is_common)."""
    if len(heard) < 2 or len(heard) >= len(full) or heard[0] != full[0] or noun_common.is_common(heard):
        return False
    rest = iter(full[1:])
    return all(ch in rest for ch in heard[1:])


def _from_node(node: Node) -> Found | None:
    if node.status != "accepted":
        return None
    shown = node.names.get("subtitle") or node.names.get("display") or ""
    return Found(writing_canon.canonical_form(shown), "graph", ref=node.id, node=node.id) if shown else None


def _judged(found: Found, heard: str) -> Found:
    """Mark a graph spelling written over `heard`: `common` when the heard word is an ordinary word (noun_common.is_common, the
    phrase dictionary and the published subtitles) or the written one is in the phrase dictionary; `unjudged` when neither
    is - then the prompt alone stood.  A spelling that is the heard word needs neither."""
    if found.spelling != heard:
        found.common = "heard" if noun_common.is_common(heard) else "spelling" if noun_common.in_phrase_dict(found.spelling) else ""
        found.unjudged = not found.common
    return found


def _by_alias(heard: str, node: Node, cite: str, found: Found | None) -> Found | None:
    """The node's own written name when it sounds like `heard`; else the registered ALIAS the answer cited, written, when both
    hold (administrator): (a) it is an alias of this accepted node, which carries sources (code checks the graph);
    (b) `heard` and the alias sound the same syllable for syllable (`_same_sound`, tones aside).  Either way the spelling is
    judged (`_judged`): over an ordinary word it passes the sound gate in `settle` only when the spelling itself stands in the
    clip.  Otherwise `found` stays as it was and the gate refuses what does not sound alike."""
    if found is not None and _same_sound(heard, found.spelling):
        return _judged(found, heard)
    spoken = tuple(s for s in _spoken_surfaces(node) if s not in node.names.values())
    if node.status != "accepted" or not node.sources or cite not in (*node.aliases, *spoken) or not _same_sound(heard, cite, loose=True):
        return found
    spelling = writing_canon.canonical_form(cite)
    if not (_same_sound(heard, spelling, loose=True) or _same_sound(heard, cite, loose=True)):
        return found
    # an alias that only sounds blurred alike goes on to the sound gate like the node's own name: it passes there only with
    # an independent confirmation of the object (`_independent`); 0_290910: 小绿 -> 小李 (noun measurement)
    return _judged(Found(spelling, "graph", ref=node.id, node=node.id, alias=cite), heard)


def _lookup_prompt_rows(material: Sequence[tuple[str, str]]) -> str:
    return "\n".join(f"[{n}] {text}（出处：{src}）" for n, (text, src) in enumerate(material[:ROWS_KEPT], 1))


def _search(ctx: Ctx, heard: str, name: str, masked: Sequence[str], cache: dict[str, tuple[Found | None, str]]
            ) -> tuple[Found | None, str]:
    """(the spelling a free source gives for `name`, or why not).  The model reads the rows and answers with a quote;
    the quote must stand letter for letter in the row it names, carry `name`, and the row must have an openable link."""
    if name in cache:
        return cache[name]
    material, failed = entity_lookup.rows_of(ctx, name)
    if not material:
        cache[name] = (None, KEPT_LOOKUP if failed else KEPT_NO_SOURCE)
        return cache[name]
    material = material[:ROWS_KEPT]
    sentences = "\n".join(f"- {t}" for t in masked if heard in t)[:1500] or "（没有直接含这个写法的句子）"
    prompt = _render("entity_noun_lookup.md", heard=heard, name=name, sentences=sentences, rows=_lookup_prompt_rows(material))
    record = es.ask(ctx, f"{es.PURPOSE}-noun-lookup-{len(cache) + 1}", prompt, purpose=es.PURPOSE, json_object=True)
    if not _cpa_ok(record):
        cache[name] = (None, KEPT_LOOKUP)
        return cache[name]
    try:
        answer = cast("dict[str, Any]", _json_from_text(record["response_text"]))
        text, link = material[int(answer["source"]) - 1]
        quote = entity_lookup._flat(str(answer["quote"]).strip())
    except (ValueError, KeyError, IndexError, TypeError):
        cache[name] = (None, KEPT_NO_SOURCE)
        return cache[name]
    ok = (answer.get("same") is True and quote in entity_lookup._flat(text) and name in quote and len(quote) >= 2)
    cache[name] = (Found(name, "search", ref=link, quote=quote), "") if ok else (None, KEPT_NO_SOURCE)
    return cache[name]


def _unique_node(graph: Graph, name: str) -> tuple[Node | None, bool]:
    """(the node `name` is a name or alias of, whether it fits more than one different object; a candidate node counts for
    the ambiguity and is no source).  Nodes tied by an accepted alias_of edge are one object (Graph.alias_groups)."""
    group_of = {i: tuple(g) for g in graph.alias_groups() for i in g}
    nodes = [n for n in graph.find(name) + graph.find(writing_canon.canonical_form(name)) if n.status != "retired"]
    groups = {group_of.get(n.id, (n.id,)) for n in nodes}
    if len(groups) != 1:
        return None, len(groups) > 1
    return sorted(nodes, key=lambda n: (n.status != "accepted", n.id))[0], False


def _decide(ctx: Ctx, noun: Noun, answer: Mapping[str, Any], graph: Graph, masked: Sequence[str], clip: ClipTexts,
            lookup_cache: dict[str, tuple[Found | None, str]]) -> tuple[Found | None, str]:
    """(the spelling with its source, why there is none).  The model's answer says what the thing is; the spelling is a
    source's: graph, observed fact, the clip's own text, search, in that order.  The recorded chat only adds weight."""
    kind = answer["answer"]
    if kind == "unknown":
        return None, KEPT_UNKNOWN
    found: Found | None = None
    if kind == "node":
        node = graph.nodes[str(answer["node"])]
        found = _by_alias(noun.surface, node, str(answer.get("cite") or "").strip(), _from_node(node))
        name = found.spelling if found else ""
    else:
        name = str(answer["name"]).strip()
        node, many = _unique_node(graph, name)
        if many:
            return None, KEPT_AMBIGUOUS
        found = _by_alias(noun.surface, node, name, _from_node(node)) if node is not None else None
    if found is None:
        task = persona_observe.task_of(ctx)
        if (known := knowledge_observe.fact(task, noun.surface, ATTR)) is not None:
            ev = known["evidence"]
            found = Found(str(known["value"]), "observed", ref=str(ev.get("ref") or ""), quote=str(ev.get("quote") or ""))
    if found is None and name and (row := clip.holding(name)) is not None:
        found = Found(name, "clip", ref=row[1], quote=_snippet(row[2], name))
    if found is None and kind == "name":
        found, kept = _search(ctx, noun.surface, name, masked, lookup_cache)
        if found is None:      # the chat may write it and nothing else does: that is no source of its own
            return None, KEPT_DANMAKU if clip.chat_holding(name) is not None else kept
    if found is None:
        return None, KEPT_NO_SOURCE
    if (chat := clip.chat_holding(found.spelling)) is not None:
        found.corroborated = chat[1]
    return found, ""


def _entity(graph: Graph, spelling: str) -> tuple[str, tuple[str, ...]]:
    """(key, every name): the object a spelling is.  The accepted nodes it names, tied by alias_of, are one object (Graph.
    alias_groups) and all their names are its names; a spelling no accepted node names (or more than one different object
    does) is its own object under its own spelling."""
    group_of = {i: tuple(g) for g in graph.alias_groups() for i in g}
    nodes = [n for n in graph.find(spelling) + graph.find(writing_canon.canonical_form(spelling)) if n.status == "accepted"]
    groups = {group_of.get(n.id, (n.id,)) for n in nodes}
    if len(groups) != 1:
        return "text:" + _key(spelling), (spelling,)
    group = next(iter(groups))
    names = {s for i in group for s in graph.nodes[i].surfaces() if len(s) >= 2}
    return "node:" + min(group), tuple(sorted({spelling, *names}))


def _independent(ctx: Ctx, found: Found, clip: ClipTexts, graph: Graph, confirmed: set[str], masked: Sequence[str]) -> str:
    """Why `found` counts as independently confirmed in this clip (administrator), or "": the same OBJECT (not the
    same spelling) is confirmed in the clip by a source other than the one that gave `found` - written in an SC, a record
    she reads aloud or on the screen (`clip.standalone`), a guest of this session, settled by an exact sound at another
    place (`confirmed`, object keys), or spelled by one of its graph names where nobody asked (`masked`)."""
    entity, names = _entity(graph, found.spelling)
    for kind, ref, text in clip.standalone:
        if ref != found.ref and any(n in text for n in names):
            return kind
    # the host is in every session of her own: her presence confirms no hearing (你姐 is not 李姐 for it), a guest's does
    if any(n in participant_names(ctx.session) and n != HOST_LABEL for n in names):
        return "guest"
    if entity in confirmed:
        return "elsewhere"
    return "graph_text" if entity.startswith("node:") and any(n in t for t in masked for n in names) else ""


# ----- the settlement --------------------------------------------------------------------------------------------
@dataclass
class Settled:
    texts: list[str]
    record: dict[str, Any]
    cpa: list[CpaEvent] = field(default_factory=list)


def _observe(ctx: Ctx, bindings: Sequence[Mapping[str, Any]], kinds: Mapping[str, str], graph: Graph) -> None:
    """What a source taught the clip goes where the lane keeps what it learns, with the source: the heard->written pair
    (a fact, the next clip's `observed` level) and, for a name the graph does not know, the name itself as an observed
    entity (knowledge_observe.add_observed, the entry the after-run reading uses) for the reviewer to commit."""
    task = persona_observe.task_of(ctx)
    witness = {"cid": ctx.state.data["clip"]["cid"], "recording_date": ctx.session.get("recording_date")}
    for b in bindings:
        src = b.get("source")
        if b["state"] not in (SETTLED, CONFIRMED) or not src or src["basis"] not in ("clip", "search"):
            continue
        evidence = {"kind": src["basis"], "ref": src["ref"], "quote": src["quote"], "at": utc_now()}
        if b["state"] == SETTLED:
            knowledge_observe.add_fact(task, name=b["before"], attr=ATTR, value=b["after"], of="", evidence=evidence,
                                       witness={**witness, "quotes": [src["quote"]]})
        name = src.get("short_of") or src["spelling"]      # a short form's source names the full name
        if not graph.find(name):
            kind = kinds.get(b["object"], "")
            knowledge_observe.add_observed(task, [{"type": knowledge_observe.ENTITY, "name": name,
                                                   "kind": kind if kind in NODE_KINDS else "",
                                                   "why": f"片末名词定案：片里听到的写法「{b['before']}」，出处 {src['ref']}",
                                                   "quotes": [src["quote"]], "evidence": evidence}], witness)


def settle(ctx: Ctx, texts: Sequence[str], nouns: Sequence[Noun], graph: Graph, rejected: Sequence[dict[str, Any]] = (), *,
           fits: Callable[[int, str], bool] | None = None, call_id: str = es.PURPOSE + "-noun",
           clip: ClipTexts | None = None, heard: Mapping[int, Sequence[str]] | None = None) -> Settled:
    """Every asked place of `texts` (one per sentence) bound and, where a source gives a spelling that sounds like it, written.
    `clip`: the clip's own texts (clip_texts); `fits(cue, text)` says whether a sentence still fits its display lines with
    the new spelling.  `heard`: {index of a sentence: what its ordinary recognisers wrote} (name_sound.ordinary_by_cue); given,
    a graph or observed name is written over a word only where one of them is a near sound of the name (`name_sound.line_near`),
    a sentence without any reading keeps its word.  Raises es.EntitySettleFailed when the model cannot be had or never answers in the contract.
    Every model call of it - the noun answer and each spelling search - is recorded in `Settled.cpa` (es.ask)."""
    with es.recording() as cpa:
        return _settle(ctx, texts, nouns, graph, rejected, cpa, fits=fits, call_id=call_id, clip=clip or ClipTexts(), heard=heard)


def _known_canonical_node(graph: Graph, token: str) -> Node | None:
    node, many = _unique_node(graph, token)
    if node is None or many or node.status != "accepted" or not node.sources or noun_common.is_common(token):
        return None
    return node if _key(token) in {_key(v) for v in node.names.values()} else None


def _settle(ctx: Ctx, texts: Sequence[str], nouns: Sequence[Noun], graph: Graph, rejected: Sequence[dict[str, Any]],
            cpa: list[CpaEvent], *, fits: Callable[[int, str], bool] | None, call_id: str, clip: ClipTexts,
            heard: Mapping[int, Sequence[str]] | None = None) -> Settled:
    marks = [ep.Occurrence(p.id, p.cue - 1, p.start, p.end, texts[p.cue - 1][p.start:p.end]) for n in nouns for p in n.places]
    pre_nodes = {m.id: node for m in marks if (node := _known_canonical_node(graph, m.token)) is not None}
    to_ask = [m for m in marks if m.id not in pre_nodes]
    answers: dict[str, dict[str, Any]] = {
        mid: {"id": mid, "answer": "node", "node": node.id, "cite": next(iter(node.names.values())), "why": "已是图谱规范专名"}
        for mid, node in pre_nodes.items()
    }
    if to_ask:
        masked = ep.mask(texts, to_ask)
        asked_nouns = [n for n in nouns if any(p.id not in pre_nodes for p in n.places)]
        raw = _ask_model(ctx, call_id, asked_nouns, candidates_of(graph, texts, asked_nouns), masked, to_ask, _hints(asked_nouns, clip))
        answers.update({k: _cited(v, graph) for k, v in raw.items()})
    else:
        masked = list(texts)
    cache: dict[str, tuple[Found | None, str]] = {}
    owner = {p.id: n for n in nouns for p in n.places}
    chosen: dict[str, tuple[Found | None, str]] = {}
    for occ in marks:
        if occ.id in pre_nodes:
            node = pre_nodes[occ.id]
            chosen[occ.id] = (Found(occ.token, "graph", ref=node.id, node=node.id), "")
            continue
        answer = answers[occ.id]
        chosen[occ.id] = (None, "") if answer["answer"] == "not_noun" else _decide(ctx, owner[occ.id], answer, graph, masked, clip, cache)
    # the sound gate, two passes: exact first; a blurred sound passes only with independent confirmation (which may be
    # what the first pass settled)
    confirmed = {_entity(graph, f.spelling)[0] for o, (f, _k) in chosen.items()
                 if f is not None and not f.common and _same_sound(next(m.token for m in marks if m.id == o), f.spelling)}
    for occ in marks:
        found, kept = chosen[occ.id]
        if found is None or found.spelling == occ.token:
            continue
        if _short_form(occ.token, found.spelling):
            found.short_of, found.spelling = found.spelling, occ.token      # confirmed as heard, nothing rewritten
            continue
        if heard is not None and found.basis in ("graph", "observed") and not any(
                name_sound.line_near(heard.get(occ.cue, ()), name) for name in (found.spelling, found.alias) if name):
            chosen[occ.id] = (None, KEPT_SOUND)          # the ordinary recognisers did not write anything near this name here
            continue
        if found.basis == "graph" and (found.common or noun_common.is_common(occ.token)):
            # an ordinary word: only the spelling ITSELF in the clip lets it over; another name of the object does not
            if not _same_sound(occ.token, found.spelling, loose=True):
                chosen[occ.id] = (None, KEPT_SOUND)
            elif where := noun_common.seen(found.spelling, clip.standalone, clip.danmaku, masked):
                found.seen, found.common, found.unjudged = where, found.common or "heard", False
            else:
                chosen[occ.id] = (None, KEPT_COMMON)
            continue
        if _same_sound(occ.token, found.spelling):
            continue
        if heard is not None and found.basis in ("graph", "observed"):
            # a recogniser's usual miss (a vowel or a nasal off) is no exact sound: the line's ordinary recognisers having written a near
            # sound, and this word being one, is what lets it over (checked above and here), not a second source
            near = any(name_sound.near_sound(occ.token, name) for name in (found.spelling, found.alias) if name)
            chosen[occ.id] = (replace_fuzzy(found, "near_sound"), "") if near else (None, KEPT_SOUND)
            continue
        why = _independent(ctx, found, clip, graph, confirmed, masked) if _same_sound(occ.token, found.spelling, loose=True) else ""
        chosen[occ.id] = (replace_fuzzy(found, why), "") if why else (None, KEPT_SOUND)
    glyphs: dict[str, str] = {}
    bindings: list[dict[str, Any]] = []
    now = list(texts)      # the sentences as written so far; places go right to left, so the earlier offsets still hold
    for occ in sorted(marks, key=lambda o: (o.cue, o.start), reverse=True):
        noun, answer = owner[occ.id], answers[occ.id]
        found, kept = chosen[occ.id]
        state, written = (NOT_NOUN, "") if answer["answer"] == "not_noun" else (OPEN, "")
        if found is not None:
            written = found.spelling
            state = CONFIRMED if written == occ.token else SETTLED
            put = now[occ.cue][:occ.start] + written + now[occ.cue][occ.end:]
            if state == SETTLED and fits is not None and not fits(occ.cue + 1, put):
                state, kept, found, written = OPEN, KEPT_NO_FIT, None, ""
            elif state == SETTLED:
                now[occ.cue] = put
        if state == SETTLED:
            glyphs[occ.id] = written
        bindings.append({"id": occ.id, "cue": occ.cue + 1, "start": occ.start, "end": occ.end, "before": occ.token,
                         "after": written if state == SETTLED else occ.token, "object": noun.key, "state": state,
                         "changed": state == SETTLED, "why": str(answer.get("why") or "").strip(),
                         **({"demoted": answer["demoted"]} if answer.get("demoted") else {}),
                         **({"kept": kept} if state == OPEN else {}),
                         **({"source": {k: v for k, v in found.__dict__.items() if v}} if found else {}),
                         "affects_meaning": state == OPEN and es.affects_meaning(kept, noun.affects)})
    bindings.sort(key=lambda b: (b["cue"], b["start"]))
    new_texts = ep.rewrite(texts, marks, glyphs) if marks else list(texts)
    _observe(ctx, bindings, {n.key: n.kind for n in nouns}, graph)
    objects = [{"key": n.key, "surface": n.surface, "kind": n.kind, "asks": n.asks, "places": [p.id for p in n.places]} for n in nouns]
    record = {"status": "settled", "objects": objects, "bindings": bindings,
              "changes": [{"cue": b["cue"], "from": b["before"], "to": b["after"], "binding": b["id"]} for b in bindings if b["changed"]],
              "questions": questions_of(objects, bindings), "rejected": list(rejected), "calls": cpa, "error": ""}
    return Settled(new_texts, record, cpa)


def _cited(answer: dict[str, Any], graph: Graph) -> dict[str, Any]:
    """A `node` answer must cite the alias or reference it rests on (`cite`), and the quote must be one of that node's names
    or aliases in the graph (administrator); an answer whose quote is missing or not there is `not_noun` - the
    model's word that a node is meant is no evidence without it."""
    if answer["answer"] != "node":
        return answer
    cite = answer.get("cite")
    if isinstance(cite, str) and cite.strip() and _key(cite) in {_key(x) for x in _spoken_surfaces(graph.nodes[str(answer["node"])])}:
        return answer
    return {**answer, "answer": "not_noun", "node": None, "demoted": f"answered node {answer['node']} without a citation found in its names: {cite!r}"}


def replace_fuzzy(found: Found, why: str) -> Found:
    found.fuzzy = why
    return found


def questions_of(objects: Sequence[Mapping[str, Any]], bindings: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What is still not settled, for the reviewer to answer into the graph: one question per spelling with an open place,
    and one for a spelling asked but not found in the final text.  From the record's own objects and bindings, so that what
    is settled after step 3 (noun_recheck) recomputes it the same way."""
    out: list[dict[str, Any]] = []
    for obj in objects:
        affects = any(a.get("affects_meaning") is True for a in obj["asks"])
        mine = [b for b in bindings if b["object"] == obj["key"]]
        if not obj["places"]:
            out.append({"id": f"q{len(out) + 1}", "about": obj["key"], "surface": obj["surface"], "state": OPEN,
                        "reason": KEPT_NOT_IN_TEXT, "affects_meaning": affects})
        elif opened := [b for b in mine if b["state"] == OPEN]:
            out.append({"id": f"q{len(out) + 1}", "about": obj["key"], "surface": obj["surface"], "state": OPEN,
                        "cues": sorted({b["cue"] for b in opened}), "reasons": sorted({b["kept"] for b in opened}),
                        "affects_meaning": any(b["affects_meaning"] for b in opened), "asks": obj["asks"]})
    return out


def process_lines(record: Mapping[str, Any]) -> list[str]:
    """The summary line, then one line per open spelling (the owner reads these)."""
    bindings = record["bindings"]
    if not bindings and not record["questions"] and not record["rejected"]:
        return []
    states = [b["state"] for b in bindings]
    changes = "、".join(f"{c['from']}→{c['to']}" for c in record["changes"])
    line = (f"名词定案：问题处 {len(bindings)} 处，改 {len(record['changes'])} 处" + (f"（{changes}）" if changes else "")
            + f"，原样确认 {states.count(CONFIRMED)}，不是名词 {states.count(NOT_NOUN)}，待定 {states.count(OPEN)}"
            + (f"；格式不合的问题 {len(record['rejected'])} 条（{'；'.join(r['why'] for r in record['rejected'])[:160]}）" if record["rejected"] else ""))
    opens = [f"名词定案待定（open）：「{q['surface']}」" + (f"句{'、'.join(str(c) for c in q['cues'])}，" if q.get("cues") else "，")
             + "、".join(_KEPT_WORDS[r] for r in (q.get("reasons") or [q["reason"]])) + "，保留原字"
             + ("；影响意思，拦发布（ENTITY_UNSETTLED）" if q["affects_meaning"] else "")
             for q in record["questions"]]
    unjudged = [f"名词定案未判常用词：句{b['cue']}「{b['before']}」→「{b['after']}」，听到的写法既不在拼音词组表也不在已发片字幕里，只靠提示词"
                for b in bindings if b["changed"] and (b.get("source") or {}).get("unjudged")]
    return [line, *unjudged, *opens]


# ----- step 3 and the step 8 gate ---------------------------------------------------------------------------------
def settle_step3(ctx: Ctx, outcome: StepOutcome, *, graph: Graph) -> StepOutcome:
    """subs/final.srt with the asked nouns settled, called right after the pronouns (entity_settle.settle_step3) and before
    the writing table.  Only the asked places change; sentences, times and speakers stay.  The record is written even when
    nothing was asked (an empty list is still the `nouns` key the step 8 check requires).  A failed call suspends the clip in
    the one place a failed call does: the `nouns` record says so and the step stops on the call."""
    from . import subtitle_track as st

    if not outcome.ok:
        return outcome
    path = ctx.clip_dir / "subs/final.srt"
    cues = st.parse_blocks(path.read_text(encoding="utf-8"))
    joined = [writing_canon.join_lines(str(c["text"])) for c in cues]
    nouns, rejected = collect(ctx.clip_dir, joined)

    def fits(cue: int, text: str) -> bool:
        try:
            writing_canon._wrap(text, cue)
        except writing_canon.WritingCanonFailed:
            return False
        return True

    try:
        doubts = _read_json(ctx.clip_dir / "subs/doubts.json")
        heard = name_sound.ordinary_by_cue([r for r in doubts if isinstance(r, dict)], joined) if isinstance(doubts, list) else {}
        heard = heard or None             # a clip that recorded no ordinary recogniser text at all cannot be checked
        res = settle(ctx, joined, nouns, graph, rejected, fits=fits, clip=clip_texts(ctx.clip_dir), heard=heard)
        changed = [n for n, (was, now) in enumerate(zip(joined, res.texts, strict=True)) if was != now]
        wrapped = {n: writing_canon._wrap(res.texts[n], n + 1) for n in changed}
    except es.EntitySettleFailed as exc:
        save(ctx.clip_dir, {"status": "suspended", "error": exc.detail, "calls": exc.cpa})
        return _fail(es.SUSPENDED, exc.detail, cpa=[*outcome.cpa, *exc.cpa], process=outcome.process)
    for n, lines in wrapped.items():
        cues[n]["text"] = "\n".join(lines)
    if changed:
        path.write_text(st.format_blocks(cues, labels=True), encoding="utf-8")
    outcome.cpa.extend(res.cpa)
    save(ctx.clip_dir, res.record)
    outcome.process.extend(process_lines(res.record))
    return outcome


def save(clip_dir: Path, record: dict[str, Any]) -> Path:
    """The record joins subs/entity_settle.json under `nouns`; the pronoun record beside it is carried over untouched."""
    return es.save(clip_dir, {**es.load(clip_dir), KEY: record})


def unsettled(record: Mapping[str, Any]) -> str:
    """"" when the noun settlement ran, else why not: for ENTITY_UNSETTLED.  A record of RECORD_VERSION or later must hold the
    `nouns` key - the generator (es.settle, noun_settle.settle_step3) and this check share es.NOUNS_FROM - and an empty list
    is a key; an older record is exempt.  Open places block only when they affect the meaning (es.affects_meaning)."""
    if record.get("version", 1) < es.NOUNS_FROM:
        return ""
    nouns = record.get(KEY)
    if nouns is None:
        return f"实体定案记录（版本 {record.get('version')}）没有 nouns 键：名词定案没有执行"
    if nouns.get("status") != "settled":
        return f"名词定案没有跑成（{nouns.get('status')}）：{nouns.get('error') or ''}"[:600]
    for b in [*(b for b in nouns["bindings"] if not b.get("superseded")),
              *(b for r in nouns.get("review") or [] for b in r["bindings"] if not b.get("superseded"))]:
        if b["state"] == OPEN and b["affects_meaning"]:
            return f"句{b['cue']}「{b['before']}」指的是什么没有定下（{_KEPT_WORDS[b['kept']]}），影响意思"[:600]
    return ""
