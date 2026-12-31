"""Entity settlement: who each pronoun points at is decided once for the whole clip, and the glyph is written by code.

Part one (entity_pronoun.py) lists every pronoun in the clip and hides each as `〔pNNN〕`.  This step asks the model one
question per clip (purpose `entity-settle`, prompts/entity_settle.md): which object does each mark point at - one of
the clip's objects (the host, the guests, the graph's people), a new one it names, or nothing (not a pronoun).  The
model never writes a pronoun glyph.  Code then decides the glyph of each object from the best evidence there is:

    graph (accepted, with a recorded pronoun) > observed (an earlier unreviewed fact) > search > the clip's own words
    > the channel's default for that class of referent (entity_pronoun.load_class_defaults, §六 of the channel rules)

and rewrites only the recorded spans.  A group the model calls mixed or of unknown gender gets the channel's glyph for
such a group (the MIXED / UNKNOWN markers of §六, `entity_pronoun.default_for`) - but only where the group's kind has a
source.  What a group is made of is the model's reading of the clip, so a group called mixed or unknown must carry its reason
(`group_reason`: a quote of the clip, or a common-sense category such as parents, a family, an audience, or a search
finding).  A reason that names a common-sense mixed kind (§六 `MIXEDOF`) makes the group mixed whatever the model called it;
a group without a reason, and a named group nobody looked up, are `no_source` (`decide`): the draft glyph stays, `open`.
Code changes a glyph only for a pronoun bound to exactly one specific object
whose gender has a source (the evidence above, or the class default of a class that itself has a source: the session's
host and guests, a graph node).  Everything else - a class that is only the model's guess, a pronoun the model says may
point at two or more objects or that is generic ("孩子", "他说" for anyone), a pronoun whose number does not fit its object (singular for a group, plural for one unknown person), conflicting
evidence - keeps the draft glyph and is `open`.  Open items never block the clip: they are written into its PROCESS
record and into the record's question list, for the reviewer to answer into the graph later.  Every decision, with its
source, is in subs/entity_settle.json (objects with their evidence, one binding per pronoun, the changes, the questions).

A call that fails does not end the clip.  The step stops with ENTITY_SETTLE_SUSPENDED and the record says so; the stop
carries the failed call, which the auto round already reads as "waiting for the provider" (auto_run.provider_failed),
so the clip is run again next round and is not counted stuck.  Step 3 is not done, so nothing downstream - the package
included - is made from it.  `suspended` is the one place that behaviour lives.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from src.autoslice.knowledge import nickname_pick
from src.autoslice.knowledge.knowledge_graph import Graph, Node

from . import entity_pronoun as ep
from . import chat_window, read_aloud_copy, step_io, writing_canon
from .config import participant_names
from .graph_context import named
from .runner import Ctx, StepOutcome
from .srt_text import _json_from_text
from .step_io import PKG_ROOT, _ask_cpa, _cpa_ok, _fail, _log, _render

if TYPE_CHECKING:
    from .stage_package import ReviewApplied
    from .state import CpaEvent
    from .step_import import ImportRecord
    from .subtitle_track import TrackCue

PURPOSE = "entity-settle"
FILE = "subs/entity_settle.json"
SCHEMA = "entity-settle.v1"
SUSPENDED = "ENTITY_SETTLE_SUSPENDED"
FAILED = "ENTITY_SETTLE_FAILED"
UNSETTLED = "ENTITY_UNSETTLED"      # step 8: a pronoun of the final or speaker subtitles is not what the record settled

NOT_PRONOUN = "NOT_PRONOUN"
BASES = ("graph", "observed", "search", "clip")     # evidence kinds, best first; then the class default
CLASS_DEFAULT, GROUP_RULE, CONFLICT, NO_GENDER, NO_SOURCE = "class_default", "group_rule", "conflict", "no_gender", "no_source"
SETTLED, DEFAULT, OPEN = "settled", "default", "open"      # the state of a binding
GROUPS = ("single", "same_gender", *ep.GROUP_MARKERS)     # same_gender: a group of one gender is settled like its class

# Admin ruling code writes a glyph only where it can say why.  A pronoun is changed when (a) it is bound to
# exactly one object, a specific one (the model did not call the word generic and named no second candidate), and
# (b) that object's gender has a source: graph, observed fact, search result, a quote of the clip - or the class default
# of a class that has its own source (the session's host and guests, a graph node).  A class that is only the model's
# guess gives no source: the draft glyph stays, the pronoun is `open`, and the question list says so.
KEPT_AMBIGUOUS, KEPT_GENERIC, KEPT_CONFLICT, KEPT_GROUP, KEPT_GUESSED_CLASS, KEPT_NO_GENDER, KEPT_NO_SOURCE = (
    "ambiguous", "generic", "conflict", "group", "guessed_class", "no_gender", "no_source")
KEPT_UNKNOWN = "unknown"      # legacy reason tag retained only for historical record compatibility
# Administrator ruling an open item blocks the clip only when it AFFECTS THE MEANING, and that means one thing for
# pronouns and nouns alike: WHICH OBJECT is meant is not determined.  A near-sound spelling of the same object, a gender nobody
# found for a known person, a generic word, a spelling without a source: the object is the same, so they do not block.
# This set and `affects_meaning` are the only definition; the record's `affects_meaning` field and the step 8 gate read it.
# `unknown` (nothing could say what a noun is) is not in the set: what the name is and which object the sentence means are
# two questions (a viewer thanked for a light board is that viewer, whatever the name; noun measurement, ruling
# "按 §6 只有影响意思才拦，修判据不加白名单").  The agent that heard the place and asked answers the second
# (`affects_meaning` of its question); only where nobody asked does the code's own reading stand (`affects_meaning`).
OBJECT_UNCLEAR = frozenset({KEPT_AMBIGUOUS, KEPT_GROUP})
# The records this module writes carry RECORD_VERSION (version 1 predates meaning-blocking checks on open pronoun bindings).
RECORD_VERSION = 2


def affects_meaning(kept: str, declared: bool | None = None, *, plural: bool = False) -> bool:
    """Whether an open item changes which object is meant: the code's own reading of why it was kept (`kept` is one of the
    KEPT_* reasons) or the asking agent's declaration (`declared`, a noun question's `affects_meaning`, made by the same
    definition; None: nobody asked about the place).  A plural pronoun (`plural=True`: `他们`/`她们`/`它们`/`TA们`) refers to a
    group rather than a specific single person and does not block packaging when left open (维护者).  A noun
    nothing could name (`unknown`) affects the meaning as its asker declared; unasked, it does.  The one definition."""
    if plural and not declared:
        return False
    if kept == KEPT_UNKNOWN:
        return True if declared is None else declared
    return bool(declared) or kept in OBJECT_UNCLEAR


def _binding_blocks(b: Mapping[str, Any], *, current_sentence: str | None = None) -> bool:
    tok = str(b.get("before") or b.get("token") or "")
    if not (b.get("state") == OPEN and b.get("affects_meaning") and not ep.is_plural(tok)):
        return False
    return not (b.get("attested_harmless") and (current_sentence is None or str(b.get("sentence") or "") == current_sentence))


def active_bindings(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Effective bindings of `record`, with latest step-9 `review` entries superseding rewritten cues."""
    by_cue: dict[int, list[dict[str, Any]]] = {}
    for b in (record.get("bindings") if isinstance(record.get("bindings"), list) else ()):
        if isinstance(b, dict) and isinstance(b.get("cue"), int) and not isinstance(b.get("cue"), bool):
            by_cue.setdefault(b["cue"], []).append(b)
    for rev in (record.get("review") if isinstance(record.get("review"), list) else ()):
        if isinstance(rev, Mapping):
            for c in (rev.get("cues") if isinstance(rev.get("cues"), list) else ()):
                if isinstance(c, int) and not isinstance(c, bool):
                    by_cue[c] = []
            for b in (rev.get("bindings") if isinstance(rev.get("bindings"), list) else ()):
                if isinstance(b, dict) and isinstance(b.get("cue"), int) and not isinstance(b.get("cue"), bool):
                    by_cue.setdefault(b["cue"], []).append(b)
    return [b for c in sorted(by_cue) for b in by_cue[c]]


_KEPT_WORDS = {KEPT_AMBIGUOUS: "模型认为可能指两个以上的对象", KEPT_GENERIC: "泛指的词，不是具体的某个人",
               KEPT_CONFLICT: "证据冲突", KEPT_GROUP: "单复数与群体对不上（单数代词指向群体，或复数代词指向性别不明的单个对象）",
               KEPT_GUESSED_CLASS: "类别只是模型的猜测，没有出处", KEPT_NO_SOURCE: "群体的性别构成没有能核对的出处", KEPT_NO_GENDER: "有名有姓但没有查到性别（频道规则：先查证，查不到不凭空改字）"}


@dataclass
class Evidence:
    kind: str                 # graph | observed | search | clip
    gender: str               # F M O U
    ref: str = ""             # graph node id, url, ...
    quote: str = ""           # clip/search: the words, verbatim
    cue: int | None = None


@dataclass
class Obj:
    id: str
    cls: str
    names: list[str] = field(default_factory=list)
    summary: str = ""
    group: str = "single"
    needs_lookup: bool = False
    class_ref: str = ""       # where the CLASS comes from (session host/guest, graph node); "" = the model's guess
    group_reason: dict[str, Any] = field(default_factory=dict)   # why the group is mixed/unknown: {kind, cue+quote | text | ref+quote}
    group_note: str = ""      # set when a group called mixed had no reason and was treated as unknown
    node: str = ""            # the graph node this object is, when it is one (a looked-up fact is kept against it)
    looked_up: str = ""       # "" not asked; found | not_found | failed (entity_lookup)
    evidence: list[Evidence] = field(default_factory=list)
    gender: str = ""
    basis: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "class": self.cls, "names": self.names, "group": self.group,
                **({"group_reason": self.group_reason} if self.group_reason else {}),
                **({"group_note": self.group_note} if self.group_note else {}),
                "gender": self.gender, "basis": self.basis, **({"class_ref": self.class_ref} if self.class_ref else {}),
                "evidence": [{k: v for k, v in e.__dict__.items() if v not in ("", None)} for e in self.evidence],
                **({"looked_up": self.looked_up} if self.looked_up else {})}


@dataclass
class Settled:
    texts: list[str]
    record: dict[str, Any]
    cpa: list[CpaEvent] = field(default_factory=list)


class EntitySettleFailed(Exception):
    """The model could not be had, or never answered in the contract.  `cpa` holds the records of the calls."""

    def __init__(self, detail: str, cpa: Sequence[CpaEvent] = ()) -> None:
        super().__init__(detail)
        self.detail = detail
        self.cpa = list(cpa)


# The one place the settlement's model calls are kept.  Every call the settlement makes - the pronoun answer, the gender lookup,
# the noun answer, the noun spelling search, and any added later - goes through `ask`, which appends its record (`_log`) to the
# list of the `recording()` it runs in; `settle` here and `noun_settle.settle` each open one, so `Settled.cpa`, the record's
# `calls`, `outcome.cpa` and with it the cost summary are one list.  A call made outside a recording is an error, not a lost record.
_CALLS: ContextVar[list[CpaEvent] | None] = ContextVar("entity_settle_calls", default=None)


@contextmanager
def recording() -> Iterator[list[CpaEvent]]:
    """The records of the settlement's calls made inside the block; an EntitySettleFailed leaving it carries them (`cpa`)."""
    calls: list[CpaEvent] = []
    token = _CALLS.set(calls)
    try:
        yield calls
    except EntitySettleFailed as exc:
        exc.cpa = list(calls)
        raise
    finally:
        _CALLS.reset(token)


def ask(ctx: Ctx, call_id: str, prompt: str, **kw: Any) -> CpaEvent:
    """step_io._ask_cpa for a settlement call, its record kept in the active `recording()` (the full record is returned for parsing)."""
    calls = _CALLS.get()
    if calls is None:
        raise RuntimeError(f"model call {call_id} made outside entity_settle.recording(): its record would be lost")
    record = _ask_cpa(ctx, call_id, prompt, **kw)
    calls.append(_log(record))
    return record


# ----- the objects ----------------------------------------------------------------------------------------------
def object_table(ctx: Ctx, texts: Sequence[str], graph: Graph) -> list[Obj]:
    """The people the clip is known to have: the host, the session's guests, and the graph's nodes the texts name.
    A node's recorded pronoun is graph evidence; a node without one is listed for the model to see, nothing more."""
    host_label = step_io.HOST_LABEL
    table = [Obj("o1", "HOST", [host_label], class_ref="session:host")]
    by_name = {host_label: table[0]}
    for who in participant_names(ctx.session):
        if who not in by_name:
            by_name[who] = Obj(f"o{len(table) + 1}", "COLLAB", [who], class_ref=f"session:guest:{who}")
            table.append(by_name[who])
    text = "\n".join(texts)
    people = {n.id: (n, spelled) for n, spelled in named(graph, texts)}
    for n in graph.nodes.values():      # a recorded pronoun is wanted even where the node is no detection name (term:小室)
        if n.id not in people and n.status == "accepted" and n.pronoun:
            spelled = next((s for s in n.surfaces() if len(s) >= 2 and s in text), "")
            if spelled:
                people[n.id] = (n, spelled)
    for node, spelled in sorted(people.values(), key=lambda pair: pair[0].id):
        obj = by_name.get(spelled) or by_name.get(node.names.get("display", ""))
        if obj is None:
            obj = Obj(f"o{len(table) + 1}", "NAMED", [node.names.get("display") or spelled], class_ref=f"graph:{node.id}")
            table.append(obj)
            by_name[spelled] = obj
        obj.summary = node.summary
        if found := _graph_evidence(node):
            obj.evidence.append(found)
        elif obj.cls == "NAMED":      # a node the graph knows but gives no pronoun: its gender is looked up (once, then kept)
            obj.node, obj.needs_lookup = node.id, True
    return table


def _graph_evidence(node: Node) -> Evidence | None:
    """The graph's own word on the gender of a node: an accepted node's recorded pronoun."""
    return Evidence("graph", ep.gender_of(node.pronoun), ref=node.id) if node.status == "accepted" and node.pronoun else None


def bind_known(fresh: Sequence[Obj], objects: Sequence[Obj], graph: Graph, *, present: Sequence[str] = (),
               texts: Sequence[str] = ()) -> tuple[list[Obj], dict[str, str]]:
    """Before the model's new objects are taken as new, the graph is asked about their names, mechanically: a name (or its
    canonical writing, `writing_canon.canonical_form`) that is a name or alias of a person the graph knows
    (`Graph.find`; nodes tied by accepted alias_of edges are one person, `Graph.alias_groups`) makes the object that
    person.  It then is the table's own object for that person when the table has one (the host, a guest, a graph person
    already listed), else it is kept as a NAMED object that carries the node (its recorded pronoun is graph evidence; none:
    the gender is looked up).  A name that fits no node, or fits several different people, stays a new object.
    A nickname several people use (`Graph.shared_nicknames`) is no person: it binds to the one of them the clip's own
    context picks (`nickname_pick`: `present` the participants, `texts` the sentences), and stays a new object under its own
    spelling when the context does not say.
    Returns the objects still new and {the model's object id: the id it is now}."""
    group_of = {node_id: tuple(g) for g in graph.alias_groups() for node_id in g}
    shared = graph.shared_nicknames()
    by_ref = {o.class_ref: o for o in objects}
    by_name = {name: o for o in objects if o.cls in ("HOST", "COLLAB") for name in o.names}
    taken: dict[tuple[str, ...], Obj] = {}
    kept: list[Obj] = []
    remap: dict[str, str] = {}
    for obj in fresh:
        spellings = list(dict.fromkeys([*obj.names, *(writing_canon.canonical_form(n) for n in obj.names)]))
        mine = next((by_name[n] for n in spellings if n in by_name), None)
        nodes = {n.id: n for name in spellings for n in graph.find(name) if n.status != "retired" and (n.kind == "person" or n.pronoun)
                 and n.id not in shared}
        for name in spellings:
            if any(n.id in shared for n in graph.find(name)) and (who := nickname_pick.pick(graph, name, present=present, texts=texts)[0]):
                nodes[who.id] = who
        people = {group_of[i] for i in nodes}
        if mine is None and len(people) == 1:
            ids = next(iter(people))
            members = sorted((graph.nodes[i] for i in ids if graph.nodes[i].status != "retired"), key=lambda m: m.id not in nodes)
            mine = next((by_ref[f"graph:{i}"] for i in ids if f"graph:{i}" in by_ref), taken.get(ids))
            if mine is None:
                obj.cls, obj.class_ref = "NAMED", f"graph:{members[0].id}"
                for node in members:
                    obj.summary = obj.summary or node.summary
                    if found := _graph_evidence(node):
                        obj.evidence.append(found)
                if not any(e.kind == "graph" for e in obj.evidence):
                    obj.node, obj.needs_lookup = members[0].id, True
                taken[ids] = obj
        if mine is None or mine is obj:
            kept.append(obj)
        else:
            remap[obj.id] = mine.id
    return kept, remap


def viewers_from_chat(fresh: Sequence[Obj], senders: Sequence[str]) -> None:
    """维护者 (U718): a name the recorded chat file has is a viewer.  A new object of the model's whose name (or its
    canonical writing, `writing_canon.canonical_form`) is, whitespace aside, a sender of the clip's chat file
    (`chat_window.senders`) becomes class VIEWERS and the file is its class source; the object is then settled like any
    class-sourced one.  Exact match only.  An object with a class source already (a graph person, the host, a guest) is left
    as it is, and a name the file does not have keeps the model's class and no source (the glyph is kept)."""
    key = {writing_canon.canonical_form(s): s for s in senders}
    for obj in fresh:
        spelled = [writing_canon.canonical_form(" ".join(n.split())) for n in obj.names]
        if not obj.class_ref and (found := next((key[k] for k in spelled if k in key), "")):
            obj.cls, obj.class_ref = "VIEWERS", f"{chat_window.LINES_FILE}:sender:{found}"


def _reason_text(reason: dict[str, Any]) -> str:
    """The words of a group's reason that name what kind of group it is: the clip quote, the common-sense category, the search quote."""
    return str(reason.get("text") or reason.get("quote") or "")


def _regroup(obj: Obj, kinds: Sequence[str]) -> None:
    """What kind of group the object is, from its reason (the one definition of "a group's kind needs a source", shared by
    every glyph a group's kind decides): a group called unknown whose reason names a common-sense mixed kind (家人, 家长,
    观众: `ep.mixed_kind_in`) is mixed; a group called mixed without a reason is not claimed to be mixed, it is unknown."""
    if obj.cls == "THING" or obj.group not in ep.GROUP_MARKERS:
        return
    if obj.group == "mixed" and not obj.group_reason:
        obj.group, obj.group_note = "unknown", "判为男女混合但没有给理由（片内原话或常识类别），不按混合处理"
    elif obj.group == "unknown" and (kind := ep.mixed_kind_in(kinds, _reason_text(obj.group_reason))):
        obj.group, obj.group_note = "mixed", f"性别不明的理由「{_reason_text(obj.group_reason)}」是常识类别「{kind}」，男女都有，按混合处理"


def _unsourced(obj: Obj) -> str:
    """Why the channel's UNKNOWN glyph may not be written for this group, or "": a group is of unknown gender only on a
    recorded reason (a quote of the clip, a common-sense category), and a named group only after the look-up found nothing
    (a failed or missing look-up says nothing about who they are)."""
    if not obj.group_reason:
        return "判为性别不明但没有给理由（片内原话或常识类别），没有出处不改字"
    if obj.cls == "NAMED" and obj.looked_up != "not_found":
        return "有名有姓的群体，没有查证到「性别不明」（未查或查询失败），没有出处不改字"
    return ""


def decide(obj: Obj, defaults: dict[str, str], kinds: Sequence[str] = ()) -> None:
    """The object's gender and the basis for it, by the priority above.  Two different findings at the same level
    cancel that object (`conflict`): its pronouns keep their glyphs and are `open`.  A group glyph (the MIXED / UNKNOWN
    marker of the channel) is written only when the group's kind has a source (`_regroup`, `_unsourced`): else `no_source`."""
    for kind in BASES:
        found = {e.gender for e in obj.evidence if e.kind == kind}
        if len(found) > 1:
            obj.gender, obj.basis = "", CONFLICT
            return
        if found:
            obj.gender, obj.basis = next(iter(found)), kind
            return
    _regroup(obj, kinds)
    default, marker = ep.default_for(defaults, obj.cls, obj.group)
    if default == ep.LOOKUP:      # the channel's rule for a named person is "look it up": nothing found is no gender, not TA
        obj.gender, obj.basis = "", NO_GENDER
        return
    if marker == ep.GROUP_MARKERS["unknown"] and (why := _unsourced(obj)):
        obj.gender, obj.basis, obj.group_note = "", NO_SOURCE, "；".join(x for x in (obj.group_note, why) if x)
        return
    obj.gender, obj.basis = default, GROUP_RULE if marker in ep.GROUP_MARKERS.values() else CLASS_DEFAULT


def _reason_words(reason: dict[str, Any]) -> str:
    kind = reason["kind"]
    if kind == "clip":
        return f"片内句{reason['cue']}「{reason['quote']}」"
    if kind == "search":
        return f"检索 {reason.get('ref', '')}「{reason['quote']}」"
    return f"常识类别「{reason['text']}」"


def source_of(obj: Obj) -> str:
    """Why this object's gender is what it is, in words a reviewer can follow back: the evidence that decided it, or
    the class default with the source of the class."""
    if obj.basis == GROUP_RULE:
        return (f"群体规则 {ep.GROUP_MARKERS[obj.group]}（模型判定为{_GROUP_WORDS[obj.group]}的群体"
                + (f"，理由：{_reason_words(obj.group_reason)}" if obj.group_reason else "") + (f"；{obj.group_note}" if obj.group_note else "") + "）")
    if obj.basis == CLASS_DEFAULT:
        return f"类默认 {obj.cls}（类别出处 {obj.class_ref}）"
    found = [e for e in obj.evidence if e.kind == obj.basis]
    return "；".join(f"{e.kind}:{e.ref or ('句' + str(e.cue))}" + (f"「{e.quote}」" if e.quote else "") for e in found)


def glyph_of(obj: Obj, occ: ep.Occurrence, *, ambiguous: bool = False, generic: bool = False) -> tuple[str, str, str]:
    """(the glyph this occurrence gets, its state, why it is kept - "" when it is written).  Code writes a glyph only
    for a pronoun bound to exactly one specific object whose gender has a source (see KEPT_*)."""
    if ambiguous:
        return occ.token, OPEN, KEPT_AMBIGUOUS
    if generic:
        return occ.token, OPEN, KEPT_GENERIC
    if obj.basis == CONFLICT:
        return occ.token, OPEN, KEPT_CONFLICT
    if obj.basis == NO_GENDER:
        return occ.token, OPEN, KEPT_NO_GENDER
    if obj.basis == NO_SOURCE:
        return occ.token, OPEN, KEPT_NO_SOURCE
    if obj.basis == GROUP_RULE:       # the glyph of a group is a plural; a singular pronoun for one is not that group's
        return (ep.glyph(obj.gender, plural=True), DEFAULT, "") if occ.plural else (occ.token, OPEN, KEPT_GROUP)
    if occ.plural and obj.gender == "U":      # §六: TA is for one person; a group of unknown gender is the UNKNOWN glyph (above)
        return occ.token, OPEN, KEPT_GROUP
    if obj.basis != CLASS_DEFAULT:
        return ep.glyph(obj.gender, plural=occ.plural), SETTLED, ""
    if not obj.class_ref:
        return occ.token, OPEN, KEPT_GUESSED_CLASS
    return ep.glyph(obj.gender, plural=occ.plural), DEFAULT, ""


# ----- the question and the answer ------------------------------------------------------------------------------
_GROUP_WORDS = {"mixed": "男女混合", "unknown": "性别不明"}
_CLASS_WORDS = {"HOST": "主播自己", "COLLAB": "联动嘉宾或谈到的其他主播", "NAMED": "有名有姓、能查证的真实人物或角色",
                "VIEWERS": "弹幕、发弹幕的人或观众群体", "FRIEND": "主播的朋友、同学等身边人", "THING": "动物或物体",
                "ANON": "匿名、性别无从判断的人", "FICTIVE": "歌词或故事里的假想人物"}


def _rows(masked: Sequence[str], readings: Mapping[int, str] = {}) -> str:      # noqa: B006 - read only
    return "\n".join(f"{n}. {t}" + (f"　〔{readings[n]}〕" if n in readings else "") for n, t in enumerate(masked, 1))


def readings(clip_dir: Path, cues: Sequence[TrackCue]) -> dict[int, str]:
    """For the sentences that read a chat record aloud (read_aloud_copy.read_records over danmaku/lines.json), whose words
    they are (`read_aloud_copy.whose`), plus the record itself, pronouns blanked (`ep.blank`), where she said more or less
    than it has (a restart, a word added): 12-19 semantictalk_1578370_1685790_12081230_m 句47 「安晚知道她，你是她老公吗」
    over 「安晚知道你是她老公吗」, where the model could not tell her restart from the record's words.  The words of a
    reading speak for its sender - its 我 is the sender and a pronoun about the one who wrote it is that viewer, not the
    host (12-05 u1542160 句113-114).  No chat file: nothing is read."""
    plain = [cast("Mapping[str, object]", dict(c, text=writing_canon.join_lines(str(c["text"])))) for c in cues]
    found = read_aloud_copy.read_records(plain, [r for r in chat_window.rows(clip_dir) if r.get("text")])
    return {n: read_aloud_copy.whose(r) + ("" if read_aloud_copy.same_letters(str(plain[n - 1]["text"]), str(r["text"]))
                                           else f"，原文「{' '.join(ep.blank(str(r['text'])).split())}」") for n, r in found.items()}


def _objects_json(table: Sequence[Obj]) -> str:
    return json.dumps([{"id": o.id, "class": o.cls, "names": o.names, **({"summary": o.summary} if o.summary else {})}
                       for o in table], ensure_ascii=False, indent=1)


def _reason_problem(reason: object, masked: Sequence[str]) -> str:
    """Why `group_reason` breaks its form, or "": {"kind":"clip","cue":N,"quote":...} (the quote stands in sentence N) or
    {"kind":"common","text":...} (a non-empty common-sense category).  An absent reason is not a form error."""
    if not isinstance(reason, dict) or reason.get("kind") not in ("clip", "common"):
        return "group_reason must be an object with kind clip or common"
    if reason["kind"] == "common":
        return "" if isinstance(reason.get("text"), str) and reason["text"].strip() else "a common-sense group_reason needs its text"
    cue, quote = reason.get("cue"), reason.get("quote")
    ok = isinstance(cue, int) and 1 <= cue <= len(masked) and isinstance(quote, str) and len(quote) >= 2 and quote in masked[cue - 1]
    return "" if ok else "the group_reason quote is not a quote of the sentence it names"


def _problem(value: object, occs: Sequence[ep.Occurrence], masked: Sequence[str], known: set[str]) -> str:
    """Why an answer breaks the contract, or "" - every mark answered once, every object it names exists, every
    new object is described, every quoted gender claim stands in the sentence it names."""
    if not isinstance(value, dict) or not isinstance(value.get("bindings"), list):
        return "ENTITY_SETTLE_ANSWER_INVALID: no bindings list"
    new = value.get("objects") or []
    if not isinstance(new, list) or not all(isinstance(o, dict) for o in new):
        return "ENTITY_SETTLE_ANSWER_INVALID: objects is not a list of objects"
    new_ids = [str(o.get("id")) for o in new]
    if len(set(new_ids)) != len(new_ids) or set(new_ids) & known:
        return "ENTITY_SETTLE_ANSWER_INVALID: an object id is used twice"
    for o in new:
        if o.get("class") not in ep.CLASSES or o.get("group", "single") not in GROUPS:
            return f"ENTITY_SETTLE_ANSWER_INVALID: object {o.get('id')} has an unknown class or group"
        if o.get("group_reason") is not None and (bad := _reason_problem(o.get("group_reason"), masked)):
            return f"ENTITY_SETTLE_ANSWER_INVALID: object {o.get('id')}: {bad}"
        claim = o.get("gender_claim")
        if claim is not None:
            cue = claim.get("cue") if isinstance(claim, dict) else None
            ok = (isinstance(cue, int) and 1 <= cue <= len(masked) and claim.get("value") in ("F", "M", "O")
                  and isinstance(claim.get("quote"), str) and len(claim["quote"]) >= 2 and claim["quote"] in masked[cue - 1])
            if not ok:
                return f"ENTITY_SETTLE_ANSWER_INVALID: object {o.get('id')}: the gender claim is not a quote of a sentence"
    rows = value["bindings"]
    if not all(isinstance(r, dict) for r in rows):
        return "ENTITY_SETTLE_ANSWER_INVALID: a binding is not an object"
    got = [str(r.get("id")) for r in rows]
    if len(set(got)) != len(got) or set(got) != {o.id for o in occs}:
        return "ENTITY_SETTLE_ANSWER_INVALID: the answered marks are not the asked ones, once each"
    for r in rows:
        if r.get("object") not in {*known, *new_ids, NOT_PRONOUN}:
            return f"ENTITY_SETTLE_ANSWER_INVALID: {r.get('id')} names an object that does not exist"
        also = r.get("also") or []
        if not isinstance(also, list) or not all(a in {*known, *new_ids} and a != r.get("object") for a in also):
            return f"ENTITY_SETTLE_ANSWER_INVALID: {r.get('id')}: `also` is not a list of other existing objects"
        if not isinstance(r.get("generic", False), bool):
            return f"ENTITY_SETTLE_ANSWER_INVALID: {r.get('id')}: `generic` is not true or false"
    return ""


def _new_objects(value: dict[str, Any]) -> list[Obj]:
    out = []
    for o in value.get("objects") or []:
        reason = o.get("group_reason")
        obj = Obj(str(o["id"]), str(o["class"]), [str(n) for n in o.get("names") or []],
                  group=str(o.get("group", "single")), needs_lookup=bool(o.get("needs_lookup")),
                  group_reason={k: reason[k] for k in ("kind", "cue", "quote", "text") if k in reason} if reason else {})
        claim = o.get("gender_claim")
        if claim:
            obj.evidence.append(Evidence("clip", str(claim["value"]), quote=str(claim["quote"]), cue=int(claim["cue"])))
        out.append(obj)
    return out


def _ask(ctx: Ctx, call_id: str, table: Sequence[Obj], occs: Sequence[ep.Occurrence], masked: Sequence[str],
         read: Mapping[int, str]) -> dict[str, Any]:
    known = {o.id for o in table}
    prompt = _render("entity_settle.md", rows=_rows(masked, read), objects=_objects_json(table),
                     classes="\n".join(f"- {name}：{_CLASS_WORDS[name]}" for name in ep.CLASSES),
                     marks=", ".join(f"{o.id}（{'复数' if o.plural else '单数'}，句{o.cue + 1}）" for o in occs))
    record = ask(ctx, call_id, prompt, purpose=PURPOSE, json_object=True, accepts=lambda v: _problem(v, occs, masked, known))
    if not _cpa_ok(record):
        raise EntitySettleFailed(record.get("stderr_tail", "") or "no answer")
    try:
        value = _json_from_text(record["response_text"])
        bad = _problem(value, occs, masked, known)      # `accepts` ran on the same text; a cached older answer is checked again
    except ValueError as exc:
        value, bad = None, str(exc)
    if bad:
        Path(str(record.get("cache_path", ""))).unlink(missing_ok=True)
        raise EntitySettleFailed(f"the answer cannot be read: {bad}")
    return cast("dict[str, Any]", value)


# ----- the settlement -------------------------------------------------------------------------------------------
def settle(ctx: Ctx, texts: Sequence[str], table: Sequence[Obj], defaults: dict[str, str], *, call_id: str = PURPOSE,
           lookup: Callable[[Obj, Sequence[str]], list[Evidence]] | None = None, human: frozenset[int] = frozenset(),
           graph: Graph | None = None, kinds: Sequence[str] | None = None, read: Mapping[int, str] | None = None,
           senders: Sequence[str] = ()) -> Settled:
    """`_settle` with every model call of it - the pronoun answer and each lookup - recorded in `Settled.cpa` (see `ask`).
    `read`: the sentences that read a chat record aloud and whose words they are (`readings`).  `senders`: the names the clip's
    chat file has (`chat_window.senders`), whose new objects are viewers (`viewers_from_chat`)."""
    with recording() as cpa:
        return _settle(ctx, texts, table, defaults, cpa, call_id=call_id, lookup=lookup, human=human, graph=graph, kinds=kinds,
                       read=read or {}, senders=senders)


def _settle(ctx: Ctx, texts: Sequence[str], table: Sequence[Obj], defaults: dict[str, str], cpa: list[CpaEvent], *, call_id: str,
            lookup: Callable[[Obj, Sequence[str]], list[Evidence]] | None, human: frozenset[int], graph: Graph | None,
            kinds: Sequence[str] | None, read: Mapping[int, str], senders: Sequence[str]) -> Settled:
    """Every pronoun of `texts` (one per sentence) bound and written.  `table` is the clip's known objects; `lookup`
    gives search evidence for a person the clip names but the graph does not know (None: no search).  `human`: the
    1-based numbers of the sentences a person decided; their pronouns are neither masked nor bound nor written (TASK-107)
    and the record lists them.  `graph`: the model's new objects are first compared with its names and aliases
    (`bind_known`), so a person it knows is never made new.  `kinds`: the channel's common-sense mixed kinds of group
    (`ep.load_mixed_kinds`; None: the active channel's).  Raises EntitySettleFailed when the model cannot be had or never answers in the contract."""
    occs = [o for o in ep.enumerate_pronouns(texts) if o.cue + 1 not in human]
    objects = [Obj(o.id, o.cls, list(o.names), o.summary, group=o.group, group_reason=dict(o.group_reason), class_ref=o.class_ref, node=o.node, needs_lookup=o.needs_lookup,
                   evidence=list(o.evidence)) for o in table]
    answers: dict[str, dict[str, Any]] = {}
    if occs:
        value = _ask(ctx, call_id, table, occs, ep.mask(texts, occs), read)
        fresh, remap = bind_known(_new_objects(value), objects, graph, present=participant_names(ctx.session), texts=texts) if graph is not None else (_new_objects(value), {})
        viewers_from_chat(fresh, senders)
        objects += fresh
        answers = {str(r["id"]): {"object": remap.get(str(r["object"]), str(r["object"])), "why": str(r.get("why") or "").strip(),
                                  "also": [remap.get(str(a), str(a)) for a in r.get("also") or []],
                                  "generic": r.get("generic") is True}
                   for r in value["bindings"]}
    by_id = {o.id: o for o in objects}
    used = {a["object"] for a in answers.values()} - {NOT_PRONOUN}
    objects = [o for o in objects if o.id in used]
    kinds = ep.load_mixed_kinds(PKG_ROOT) if kinds is None else kinds
    for obj in objects:
        # every named object whose gender no better source gives is looked up, the model's `needs_lookup` flag or not:
        # a real person's gender is a fact to find (§六 "名人先查证"), not something to guess from the clip's wording
        if lookup is not None and obj.cls == "NAMED" and not any(e.kind in BASES[:3] for e in obj.evidence):
            obj.evidence += lookup(obj, ep.mask(texts, occs))
        decide(obj, defaults, kinds)
    glyphs: dict[str, str] = {}
    bindings: list[dict[str, Any]] = []
    ordinal: dict[int, int] = {}
    for occ in occs:
        ordinal[occ.cue] = ordinal.get(occ.cue, 0) + 1
        answer = answers[occ.id]
        target, why = answer["object"], answer["why"]
        kept, source = "", ""
        if target == NOT_PRONOUN:
            token, state, obj_id = occ.token, "not_pronoun", None
        else:
            token, state, kept = glyph_of(by_id[target], occ, ambiguous=bool(answer["also"]), generic=answer["generic"])
            obj_id = target
            source = "" if kept else source_of(by_id[target])
        if token != occ.token:
            glyphs[occ.id] = token
        bindings.append({"id": occ.id, "cue": occ.cue + 1, "ordinal": ordinal[occ.cue], "start": occ.start,
                         "end": occ.end, "before": occ.token, "token": token, "object": obj_id, "state": state,
                         "changed": token != occ.token, "why": why,
                         **({"also": answer["also"]} if answer["also"] else {}),
                         **({"kept": kept} if kept else {}), **({"source": source} if source else {}),
                         "affects_meaning": state == OPEN and affects_meaning(kept, plural=occ.plural)})
    new_texts = ep.rewrite(texts, occs, glyphs)
    for b in bindings:
        b["sentence"] = new_texts[b["cue"] - 1]
    record = {"schema": SCHEMA, "version": RECORD_VERSION, "status": "settled", "objects": [o.to_json() for o in objects], "bindings": bindings,
              "changes": [{"cue": b["cue"], "from": b["before"], "to": b["token"], "binding": b["id"]}
                          for b in bindings if b["changed"]],
              "questions": _questions(objects, bindings), "calls": cpa, "error": "",
              "human": sorted(n for n in human if ep.enumerate_pronouns([texts[n - 1]]))}
    return Settled(new_texts, record, cpa)


def _questions(objects: Sequence[Obj], bindings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The clip's list of what is not settled, for the reviewer to answer into the knowledge graph later: one `gender`
    question for every object whose gender is not sourced (or was looked up and not found), and one `binding` question
    for every pronoun left as it was written (`open`), with the reason.  Nothing here stops the clip."""
    out: list[dict[str, Any]] = []
    for obj in objects:
        mine = [b for b in bindings if b["object"] == obj.id]
        unfound = obj.looked_up in ("not_found", "failed") and obj.basis in (CLASS_DEFAULT, GROUP_RULE, NO_GENDER)
        state = OPEN if unfound or any(b["state"] == OPEN for b in mine) else (
            DEFAULT if obj.basis in (CLASS_DEFAULT, GROUP_RULE) else SETTLED)
        if obj.group_note:
            out.append({"id": f"q{len(out) + 1}", "kind": "group", "about": obj.id, "names": obj.names,
                        "cues": sorted({b["cue"] for b in mine}), "state": DEFAULT, "note": obj.group_note})
        if state != SETTLED:
            out.append({"id": f"q{len(out) + 1}", "kind": "gender", "about": obj.id, "names": obj.names,
                        "cues": sorted({b["cue"] for b in mine}), "state": state, "how": obj.basis,
                        **({"class_ref": obj.class_ref} if obj.class_ref else {}),
                        **({"lookup": obj.looked_up} if obj.looked_up else {})})
    for b in bindings:
        if b["state"] == OPEN:
            out.append({"id": f"q{len(out) + 1}", "kind": "binding", "about": b["object"], "cue": b["cue"],
                        "token": b["before"], "state": OPEN, "reason": b["kept"], **({"also": b["also"]} if "also" in b else {})})
    return out


# ----- the record, the PROCESS lines ----------------------------------------------------------------------------
def save(clip_dir: Path, record: dict[str, Any]) -> Path:
    path = clip_dir / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load(clip_dir: Path) -> dict[str, Any]:
    path = clip_dir / FILE
    return cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else {}


def process_lines(record: dict[str, Any]) -> list[str]:
    """The summary line, then one line for every open item: the owner reads these (an `open` item is not settled)."""
    bindings = record["bindings"]
    objects = record["objects"]
    basis = [o["basis"] for o in objects]
    line = (f"实体定案：代词 {len(bindings)} 处，改 {len(record['changes'])} 处"
            + ("（" + "、".join(f"{c['from']}→{c['to']}" for c in record["changes"]) + "）" if record["changes"] else "")
            + f"；对象 {len(objects)} 个，其中" + "、".join(f"{label} {basis.count(key)}" for key, label in
                                                    (("graph", "图定"), ("observed", "已观察"), ("search", "检索定"),
                                                     ("clip", "片内定"), (CLASS_DEFAULT, "类默认"), (GROUP_RULE, "群体规则"), (NO_GENDER, "未查到性别"),
                                                     (NO_SOURCE, "群体无出处"), (CONFLICT, "证据冲突"))))
    name_of = {o["id"]: "、".join(o["names"]) or o["class"] for o in objects}
    looked = {o["id"]: {"not_found": "，已查：没有查到性别", "failed": "，已查：查询失败"}.get(o.get("looked_up", ""), "") for o in objects}
    opens = [f"实体定案待定（open）：句{b['cue']}「{b['before']}」指 {name_of.get(b['object'], '?')}，{_KEPT_WORDS[b['kept']]}"
             f"{looked.get(b['object'], '')}，保留原字形"
             + ("；经语义质询独立复议确认不影响理解，保留原字放行" if b.get("attested_harmless")
                else ("；影响意思，拦发布（ENTITY_UNSETTLED）" if _binding_blocks(b) else ""))
             for b in bindings if b["state"] == OPEN]
    unfound = [f"实体定案待定（open）：「{'、'.join(q['names']) or q['about']}」{'查询失败' if q['lookup'] == 'failed' else '没有查到性别'}，"
               f"按类默认写（句{'、'.join(str(c) for c in q['cues'])}）"
               for q in record["questions"] if q.get("lookup") in ("not_found", "failed") and q["how"] in (CLASS_DEFAULT, GROUP_RULE)
               and q.get("class_ref")]
    regrouped = [f"实体定案：「{'、'.join(o['names']) or o['class']}」{o['group_note']}" for o in objects if o.get("group_note")]
    return [line, *opens, *unfound, *regrouped]


def suspended(ctx: Ctx, exc: EntitySettleFailed, outcome: StepOutcome) -> StepOutcome:
    """THE switch point for a failed call: the whole clip waits, the record says so, the step stops on the failed call
    (not a terminal failure: auto_run reads a stop with a failed call as waiting for the provider and runs it again).
    The call layer's unified suspension replaces the body of this function and nothing else."""
    save(ctx.clip_dir, {"schema": SCHEMA, "version": RECORD_VERSION, "status": "suspended", "objects": [], "bindings": [], "changes": [],
                        "questions": [], "calls": exc.cpa, "error": exc.detail})
    return _fail(SUSPENDED, exc.detail, cpa=[*outcome.cpa, *exc.cpa], process=outcome.process)


def human_cues(ctx: Ctx, rec: ImportRecord | None, cues: Sequence[TrackCue]) -> frozenset[int]:
    """The 1-based numbers of `cues` (subs/final.srt) a person decided: the sentences of an owner-decided import
    (`decided_by == "owner"`) that the owner edited (`owner_edited`; none recorded: every sentence).  An import that is
    not the owner's, and the sentences of his import he did not edit, are machine-made and settle like any others."""
    from . import owner_edits      # not at the top: owner_edits -> subtitle_track -> stage_impl -> step3_subtitles -> here
    from .step_import import IMPORT_DIR, decided_by_owner

    if not decided_by_owner(rec):
        return frozenset()
    mine = owner_edits.owner_numbers(ctx.clip_dir / IMPORT_DIR, rec, cues)
    return frozenset(range(1, len(cues) + 1)) if mine is None else frozenset(mine)


def settle_step3(ctx: Ctx, outcome: StepOutcome, *, imported: ImportRecord | None, graph: Graph,
                 lookup: Callable[[Obj, Sequence[str]], list[Evidence]] | None = None) -> StepOutcome:
    """Step 3's decided subtitles (subs/final.srt) with every pronoun settled.  Only pronoun glyphs change; the
    sentences, their times and speakers stay.  The pronouns a person decided (`human_cues`: the owner's edited sentences
    of an owner-decided import, TASK-107) keep their glyphs and are listed in the record's `human`; a machine-made import
    is settled like a clip made here.  Called from step 3 (step3_subtitles), before the table's canonical writing."""
    from . import subtitle_track as st

    if not outcome.ok:
        return outcome
    path = ctx.clip_dir / "subs/final.srt"
    cues = st.parse_blocks(path.read_text(encoding="utf-8"))
    joined = [writing_canon.join_lines(str(c["text"])) for c in cues]
    defaults = ep.load_class_defaults(PKG_ROOT)
    try:
        res = settle(ctx, joined, object_table(ctx, joined, graph), defaults, lookup=lookup, human=human_cues(ctx, imported, cues),
                     graph=graph, read=readings(ctx.clip_dir, cues),
                     senders=chat_window.senders(ctx.clip_dir))
        changed = [n for n, (was, now) in enumerate(zip(joined, res.texts, strict=True)) if was != now]
        wrapped = {n: writing_canon._wrap(res.texts[n], n + 1) for n in changed}
    except EntitySettleFailed as exc:
        return suspended(ctx, exc, outcome)
    except writing_canon.WritingCanonFailed as exc:
        # a glyph that does not fit its lines (TA is one letter longer than 她) is never cut to fit: the clip is held
        # exactly like a failed call (record says suspended, step 3 stops, nothing is packaged), under its own code
        save(ctx.clip_dir, {"schema": SCHEMA, "version": RECORD_VERSION, "status": "suspended", "objects": [], "bindings": [], "changes": [],
                            "questions": [], "calls": [], "error": exc.detail})
        return _fail(FAILED, exc.detail, cpa=outcome.cpa, process=outcome.process)
    for n, lines in wrapped.items():
        cues[n]["text"] = "\n".join(lines)
    if changed:
        path.write_text(st.format_blocks(cues, labels=True), encoding="utf-8")
    outcome.cpa.extend(res.cpa)
    outcome.products["entity_settle"] = str(save(ctx.clip_dir, res.record))
    outcome.process.extend(process_lines(res.record))
    return outcome


# ----- step 8 ---------------------------------------------------------------------------------------------------
def unsettled(ctx: Ctx) -> str:
    """"" when the settlement ran: the record says `settled` and no review settlement failed; else why not,
    for ENTITY_UNSETTLED (package_guards.check).  A settlement that did not run blocks - a call that failed or
    suspended the clip, a glyph that did not fit, a review settlement that failed, or a step 3 that never wrote its
    record on a clip that holds pronouns.
    An open item blocks only when it affects the meaning (`affects_meaning`: which object is meant is not determined);
    the others - a gender not found, a spelling without a source - are in the record's `questions` and the PROCESS lines."""
    from . import subtitle_track as st

    record = load(ctx.clip_dir)
    if not record:
        for name in ("subs/final.srt", "speaker/speaker.srt"):
            path = ctx.clip_dir / name      # a single-speaker clip has no speaker.srt
            if path.is_file() and ep.enumerate_pronouns([writing_canon.join_lines(str(c["text"]))
                                                         for c in st.parse_blocks(path.read_text(encoding="utf-8"))]):
                return f"{name} 有代词，但没有实体定案记录（第 3 步没有执行）"
        return ""
    if record.get("status") != "settled":
        return f"实体定案没有跑成（{record.get('status')}）：{record.get('error') or ''}"[:600]
    if failed := record.get("review_failed"):
        return f"第 9 步复核后的实体定案没有跑成：{'；'.join(failed)}"[:600]
    if record.get("version", 1) >= RECORD_VERSION:
        fp = ctx.clip_dir / "subs/final.srt"
        flat = [writing_canon.join_lines(str(c["text"])) for c in st.parse_blocks(fp.read_text(encoding="utf-8"))] if fp.is_file() else []
        for b in active_bindings(record):
            cn = b["cue"] if isinstance(b.get("cue"), int) and not isinstance(b.get("cue"), bool) else 0
            if _binding_blocks(b, current_sentence=flat[cn - 1] if 1 <= cn <= len(flat) else None):
                kk = str(b.get("kept") or "")
                return f"句{cn}「{b.get('before', '')}」指哪个对象没有定下（{_KEPT_WORDS.get(kk, kk)}），影响意思"[:600]
    return ""


# ----- step 9: what the review rewrote ---------------------------------------------------------------------------
def _review_failed(ctx: Ctx, record: dict[str, Any], changed: ReviewApplied, detail: str,
                   edited: dict[int, TrackCue]) -> dict[int, TrackCue]:
    """The review's texts stay as written; the record says its settlement did not run (the step 8 check reads that)."""
    changed["skipped"].append(f"review texts not settled for pronouns: {detail}"[:160])
    save(ctx.clip_dir, {**record, "review_failed": [*record.get("review_failed", []), detail[:160]]})
    return edited


def settle_edits(ctx: Ctx, edited: dict[int, TrackCue], track: Sequence[TrackCue], changed: ReviewApplied, *, graph: Graph,
                 lookup: Callable[[Obj, Sequence[str]], list[Evidence]] | None = None) -> dict[int, TrackCue]:
    """The review's rewritten sentences that hold a pronoun, settled again: the whole clip as the review leaves it goes
    through `settle` once and only the edited sentences take the result (the review's own glyph is the draft, so a
    pronoun that stays open keeps the review's choice).  Their bindings join the record's `review` list, which is what
    the step 8 check reads.  A call that fails or a glyph that does not fit leaves the edit as the review wrote it and
    says so and records `review_failed`; the step 8 check then refuses the clip (ENTITY_UNSETTLED): the settlement did not run."""
    numbers = [n for n, c in edited.items() if c["text"] != track[n - 1]["text"]
               and ep.enumerate_pronouns([writing_canon.join_lines(str(c["text"]))])]
    record = load(ctx.clip_dir)
    if not numbers or not record:
        return edited
    texts = [writing_canon.join_lines(str(edited.get(n, c)["text"])) for n, c in enumerate(track, 1)]
    try:
        res = settle(ctx, texts, object_table(ctx, texts, graph), ep.load_class_defaults(PKG_ROOT),
                     call_id=f"{PURPOSE}-review", lookup=lookup,
                     human=frozenset(record.get("human") or []), graph=graph, read=readings(ctx.clip_dir, track),
                     senders=chat_window.senders(ctx.clip_dir))
        wrapped = {n: writing_canon._wrap(res.texts[n - 1], n) for n in numbers if res.texts[n - 1] != texts[n - 1]}
    except EntitySettleFailed as exc:
        changed["cpa"].extend(exc.cpa)
        return _review_failed(ctx, record, changed, exc.detail, edited)
    except writing_canon.WritingCanonFailed as exc:
        return _review_failed(ctx, record, changed, exc.detail, edited)
    changed["cpa"].extend(res.cpa)
    out = dict(edited)
    for n, lines in wrapped.items():
        out[n] = cast("TrackCue", dict(edited[n], text="\n".join(lines)))
    mine = [b for b in res.record["bindings"] if b["cue"] in numbers]
    save(ctx.clip_dir, {**record, "review": [*record.get("review", []), {"cues": numbers, "bindings": mine,
                                                                        "questions": [b for b in mine if b["state"] == OPEN]}]})
    return out
