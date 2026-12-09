"""One conclusion per line from the voice, the context and any plugged evidence.  Not a vote: each source counts only
where it can be trusted, and a line no trusted source settles stays undecided.

- Plugged evidence of the deciding kind (weight >= PLUG_DECIDES; a physical measurement) decides, the heaviest first:
  a lighter deciding source that disagrees with it (names someone else, or rules its person out) is overruled, named
  in the reason, and the line is only 中 (a doubt for whoever reviews it); two of the same weight disagreeing leave
  the line undecided.  The caller ranks its sources by their weights, so the order they are passed in never matters.
  When the deciding evidence only rules people out (one
  of several who share a sound path), the person is chosen among the rest by the voice or the context, and when
  neither can, the line is "one of" them (`among`; with an unnamed voice, those of them without a voice centre).
- The voice is trusted on a line holding OWN_MIN windows of its own with one voice in them (voice.weight > 0) and a
  margin of VOICE_TRUST; it is strong from VOICE_STRONG.  A short line, a line where the voice changes, a line where
  several voices are near: no voice opinion.
- The context is trusted from CONTEXT_TRUST (a cue with one reading, 中 or better) and strong at CONTEXT_STRONG (高:
  the reader points at the words).  Without a cue the reader says nothing.
- The context is a prior, never a veto on the voice (owner 2009-12-20: the meaning is a clue, not a clue on its own;
  reading the words alone, and a reviewer overturning the voice, were both measured and failed): a strong voice stands
  whatever the context says (only 中 when the context disagrees); a trusted voice that is not strong gives way only to
  a strong context naming someone the voice cannot tell from its own pick (the voice's score for that person within
  VOICE_STRONG of its best), and any other disagreement leaves the line undecided.  Where the voice gives no opinion
  (a short line, a changing line) a trusted context decides, 中.
- Both trusted and agreeing: that person, sure.  One trusted, the other silent: that one (sure only when strong).
  A trusted voice for someone the context rules out (the line calls that person by name) is a disagreement too.
- Plugged evidence below the deciding kind stands with the voice or the context that agrees with it, and against both
  of them disagreeing it does not.
An anonymous voice (a centre nobody's evidence named) is named from the context: the person the trusted readings of
its own lines give, when they give one person (NAME_MIN readings, NAME_SHARE of them) who has no centre of their own.
Unnamed, a trusted anonymous voice still says the line is one of the people without a centre of their own: with a
trusted context naming one of them, that one; with nobody named, the line is "one of" them (`among`), even when only
one person is left without a centre (the voice is not named by elimination: it may be no one's, see `voice`).
An undecided line where the voice changes carries the voice's cut (`parts`: who, by centre, holds each turn)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict

from .types import Line, Opinion
from .voice import VoiceOpinion

PLUG_DECIDES = 0.9
VOICE_TRUST = 0.04
VOICE_STRONG = 0.10
CONTEXT_TRUST = 0.6
CONTEXT_STRONG = 0.9
SEED_CUES = ("自称", "自述", "被叫")     # context cues settled enough to teach the voice who sounds how
NAME_MIN = 2
NAME_SHARE = 2 / 3


class Said(TypedDict):
    person: str | None
    sure: str                  # 高 / 中 / 不确定
    by: str                    # which sources the conclusion rests on
    why: str
    among: NotRequired[list[str]]   # person None but the line is known to be one of these
    parts: NotRequired[list["Part"]]   # person None and the voice changes inside the line: its turns
    review: NotRequired[bool]          # a source that only vetoes (the channel) contradicts the conclusion: for a person
    main: NotRequired[str | None]                 # `main.main_speakers`: who mainly speaks in the line
    main_speaker_spans: NotRequired[list["Part"]]  # ... the stretches to subtitle, each with who holds it
    interjections: NotRequired[list["Part"]]       # ... someone else's short stretches: candidates to leave out


class Part(TypedDict):
    person: str | None         # the turn's centre's person (None: an anonymous centre nobody named)
    cluster: str
    start_ms: int
    end_ms: int


def seed_of(i: int, context: Sequence[Opinion] | None, plugged: Mapping[str, Sequence[Opinion]] | None) -> str | None:
    """The person a line can teach the voice: the deciding plugged evidence naming one person (`plugged_decision`),
    else a strong context reading with a cue in SEED_CUES."""
    got = plugged_decision([rows[i] for rows in (plugged or {}).values()])
    if got is not None:
        return got[0]["person"] if got[1] is None else None
    if context is not None:
        op = context[i]
        if op["person"] is not None and op["weight"] >= CONTEXT_STRONG and op["kind"] in SEED_CUES:
            return op["person"]
    return None


def name_anonymous(voice: Sequence[VoiceOpinion], context: Sequence[Opinion] | None) -> dict[str, str]:
    """{anonymous centre: person} from the trusted context readings of the centre's own trusted lines."""
    if context is None:
        return {}
    named = {v["cluster"] for v in voice if v["person"] is not None}
    votes: dict[str, Counter[str]] = {}
    for v, c in zip(voice, context, strict=True):
        if v["person"] is None and v["cluster"] and v["weight"] >= VOICE_TRUST and c["person"] and c["weight"] >= CONTEXT_TRUST:
            votes.setdefault(v["cluster"], Counter())[c["person"]] += 1
    out: dict[str, str] = {}
    for cluster, got in sorted(votes.items(), key=lambda kv: -sum(kv[1].values())):
        person, n = got.most_common(1)[0]
        if n >= NAME_MIN and n >= NAME_SHARE * sum(got.values()) and person not in named and person not in out.values():
            out[cluster] = person
    return out


def decide(lines: Sequence[Line], people: Sequence[str], voice: Sequence[VoiceOpinion],
           context: Sequence[Opinion] | None, plugged: Mapping[str, Sequence[Opinion]] | None = None) -> list[Said]:
    """`people`: every name who may speak (the voice's centres name only some of them)."""
    names = name_anonymous(voice, context)
    out: list[Said] = []
    for i in range(len(lines)):
        v = voice[i]
        v_person = v["person"] or names.get(v["cluster"])
        v_ok = v["weight"] >= VOICE_TRUST and bool(v["cluster"])
        v_strong = v_ok and v["weight"] >= VOICE_STRONG
        centred = {k for k in v["scores"] if not k.startswith("?")} | set(names.values())
        v_among = [p for p in people if p not in centred] if v_ok and v_person is None else []
        c = context[i] if context is not None else None
        c_person = c["person"] if c is not None and c["weight"] >= CONTEXT_TRUST else None
        c_strong = c_person is not None and c is not None and c["weight"] >= CONTEXT_STRONG
        ruled = set(c.get("not_people") or []) if c is not None else set()
        plugs = [op for rows in (plugged or {}).values() if (op := rows[i])["weight"] > 0]
        said = _one(people, v, v_person if v_ok else None, v_among, v_strong, c, c_person, c_strong, ruled, plugs)
        if said["person"] is None and v["turns"]:
            said["parts"] = [{"person": k if k in people else names.get(k), "cluster": k, "start_ms": a, "end_ms": b}
                             for k, a, b in v["turns"]]
        out.append(said)
    return out


def _against(a: Opinion, b: Opinion) -> bool:
    """Two opinions that cannot both hold: they name two people, or one rules out the other's person."""
    return (a["person"] is not None and b["person"] is not None and a["person"] != b["person"]) or \
        (a["person"] is not None and a["person"] in (b.get("not_people") or [])) or \
        (b["person"] is not None and b["person"] in (a.get("not_people") or []))


def plugged_decision(plugs: Sequence[Opinion]) -> tuple[Opinion, Opinion | None] | None:
    """(the heaviest deciding opinion, the one of the same weight that disagrees with it or None); None when no plugged
    opinion is of the deciding kind.  Among deciding opinions agreeing with the heaviest, one naming a person is
    preferred to one only ruling people out."""
    deciding = sorted((op for op in plugs if op["weight"] >= PLUG_DECIDES), key=lambda op: -op["weight"])
    if not deciding:
        return None
    top = deciding[0]
    tie = next((op for op in deciding[1:] if op["weight"] == top["weight"] and _against(top, op)), None)
    if tie is None and top["person"] is None:
        top = next((op for op in deciding if op["person"] is not None and not _against(top, op)), top)
    return top, tie


def _one(people: Sequence[str], v: VoiceOpinion, vp: str | None, v_among: Sequence[str], v_strong: bool,
         c: Opinion | None, cp: str | None, c_strong: bool, ruled: set[str], plugs: Sequence[Opinion]) -> Said:
    got = plugged_decision(plugs)
    if got is not None:
        op, tie = got
        if tie is not None:
            return {"person": None, "sure": "不确定", "by": "plugged≠plugged", "why": f"{op['why']}；{tie['why']}"}
        over = [x["why"] for x in plugs if x["weight"] >= PLUG_DECIDES and _against(op, x)]
        why = f"{op['why']}（压过：{'；'.join(over)}）" if over else op["why"]
        if op["person"] is not None:
            return {"person": op["person"], "sure": "中" if over else "高", "by": "plugged", "why": why}
        out_ = {p for x in plugs if x["weight"] >= PLUG_DECIDES and x["person"] is None and not _against(op, x)
                for p in x.get("not_people") or []}
        allowed = [p for p in people if p not in out_]
        pick = vp if vp is not None and vp not in out_ else cp if cp is not None and cp not in out_ else None
        if pick is not None:
            return {"person": pick, "sure": "中", "by": "plugged+" + ("context" if pick == cp and pick != vp else "voice"),
                    "why": why}
        return {"person": None, "sure": "不确定", "by": "plugged", "why": why,
                "among": [p for p in allowed if p in v_among] or allowed}
    close = cp is not None and _close(v, cp)  # the voice cannot tell the context's person from its own pick
    if v_among:                                 # an unnamed voice: one of the people without a centre
        among = [p for p in v_among if p not in ruled]
        if cp is not None and cp in among:
            return {"person": cp, "sure": "高" if c_strong else "中", "by": "voice+context",
                    "why": f"{v['why']}（不是有声纹中心的人）；{c['why'] if c else ''}"}
        if cp is not None and not v_strong and c_strong and close:
            return _ctx(c, cp, "声纹倾向一个没认出的人，但和她拉不开")
        if cp is not None and not v_strong:
            return {"person": None, "sure": "不确定", "by": "voice≠context", "why": f"{v['why']}；语境说 {cp}：{c['why'] if c else ''}"}
        return {"person": None, "sure": "不确定", "by": "voice", "why": v["why"] + "（声音不是有声纹中心的人）",
                "among": among}
    if vp is not None and v_strong and (vp in ruled or (cp is not None and cp != vp)):
        return {"person": vp, "sure": "中", "by": "voice>context",
                "why": f"{v['why']}（语境倾向不同，声纹强，不改：{c['why'] if c else ''}）"}
    if vp is not None and vp in ruled:          # the context rules the voice's person out, the voice is not strong
        if c_strong and cp is not None and close:
            return _ctx(c, cp, "语境排除了声纹的人，声纹和她拉不开")
        return {"person": None, "sure": "不确定", "by": "voice≠context", "why": f"{v['why']}；但语境说不是她：{c['why'] if c else ''}"}
    for op in plugs:                            # weaker plugged evidence: with an agreeing source it stands
        if op["person"] is not None and op["person"] in (vp, cp):
            return {"person": op["person"], "sure": "高" if op["person"] == vp == cp else "中",
                    "by": "plugged+" + ("voice" if op["person"] == vp else "context"), "why": op["why"]}
    if vp is not None and cp is not None:
        if vp == cp:
            return {"person": vp, "sure": "高", "by": "voice+context", "why": f"{v['why']}；{c['why'] if c else ''}"}
        if c_strong and close:
            return _ctx(c, cp, f"声纹倾向 {vp}，但和 {cp} 拉不开")
        return {"person": None, "sure": "不确定", "by": "voice≠context", "why": f"{v['why']}；语境说 {cp}：{c['why'] if c else ''}"}
    if vp is not None:
        return {"person": vp, "sure": "高" if v_strong else "中", "by": "voice", "why": v["why"]}
    if cp is not None:
        return _ctx(c, cp, v["why"])
    return {"person": None, "sure": "不确定", "by": "none", "why": v["why"] + (f"；语境：{c['why']}" if c and c["why"] else "")}


def _close(v: VoiceOpinion, person: str) -> bool:
    """The voice's score for the person is within VOICE_STRONG of its best (a person without a centre of their own is
    close only when the voice's best is an anonymous centre)."""
    if not v["scores"]:
        return True
    best = max(v["scores"].values())
    if person in v["scores"]:
        return best - v["scores"][person] < VOICE_STRONG
    return v["cluster"].startswith("?")


def _ctx(c: Opinion | None, cp: str, note: str) -> Said:
    return {"person": cp, "sure": "中", "by": "context", "why": f"{c['why'] if c else ''}（{note}）"}
