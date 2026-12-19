"""Entity settlement, part one: find every pronoun in code, hide it from the model, write it back by code.

他/她/它 are one sound (tā), so the audio cannot say which glyph was meant and the agent's glyph is a guess.  Code lists
every pronoun occurrence (`enumerate_pronouns`), the model only ever sees the text with each one replaced by a mark
`〔p007〕` (`mask`), and a glyph is put back only at a recorded span (`rewrite`), which keeps all other text identical.

The default glyph of each kind of referent is not stated here.  It is read from the channel's own pronoun section
(§六 of its subtitle correction principles), where a bullet carries `〔CLASS=token〕` for the classes it settles; this
module owns only the closed set of class names.  Text shown to a model has the markers removed by
principles_markers.strip_markers (the one exit for every reader).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from src.autoslice.profile.channel_profile import load_channel_profile
from src.autoslice.base.principles_markers import markers, strip_markers

HEADING = "## 六、代词与指代对象一致"

# The kinds of referent a pronoun can have; the channel section gives each its default.  NAMED has no glyph of its own:
# its marker says "look the person up".
CLASSES = ("THING", "HOST", "COLLAB", "NAMED", "VIEWERS", "FRIEND", "ANON", "FICTIVE")
# What a group is made of (`Obj.group`: mixed / unknown; a group of one gender is just its class) -> the marker that gives
# the channel's default glyph of such a group.  Not a kind of referent: the model never picks these as a class.
GROUP_MARKERS = {"mixed": "MIXED", "unknown": "UNKNOWN"}
MARKERS = (*CLASSES, *GROUP_MARKERS.values())     # every name the channel section must settle, once each
KINDS = "MIXEDOF"      # the marker that lists the common-sense kinds of group that are of both genders (家长, 观众, ...)
LOOKUP = "查证"
GENDER_OF_GLYPH = {"她": "F", "他": "M", "它": "O", "TA": "U"}
_SINGULAR_OF = {"F": "她", "M": "他", "O": "它", "U": "TA"}
_PLURAL_OF = {"F": "她们", "M": "他们", "O": "它们", "U": "TA们"}

# Ported from the old pronoun pass (`pronoun_consistency._PRONOUN_RE`): the same spans, so old and new see one set.
PRONOUN_RE = re.compile(
    r"(?<![A-Za-z0-9_])TA们(?![A-Za-z0-9_])"
    r"|(?<!其)[他她它]们"
    r"|(?<![A-Za-z0-9_])TA(?![A-Za-z0-9_们])"
    r"|(?<!其)[他她它](?!们)"
)
_MASK_RE = re.compile(r"〔p\d{3,}〕")


def blank(text: str) -> str:
    """`text` (a chat record, not a cue) with each pronoun replaced by 【代词】: a reader sees where one stands, not its glyph."""
    return PRONOUN_RE.sub("【代词】", text)


def is_plural(token: str) -> bool:
    """Whether a pronoun token is plural (`他们` / `她们` / `它们` / `TA们`)."""
    return token.endswith("们")


@dataclass(frozen=True)
class Occurrence:
    """One pronoun in one cue: `cue` is the index in the list given, `start`/`end` are code points in that cue."""
    id: str
    cue: int
    start: int
    end: int
    token: str

    @property
    def plural(self) -> bool:
        return is_plural(self.token)


def enumerate_pronouns(texts: Sequence[str]) -> list[Occurrence]:
    """Every pronoun in the cue texts, numbered p001, p002, ... in reading order."""
    for number, text in enumerate(texts):
        if _MASK_RE.search(text):
            raise ValueError(f"cue {number} already contains a pronoun mark: {text!r}")
    found = [(cue, m) for cue, text in enumerate(texts) for m in PRONOUN_RE.finditer(text)]
    return [Occurrence(f"p{n:03d}", cue, m.start(), m.end(), m.group(0)) for n, (cue, m) in enumerate(found, 1)]


def _by_cue(occurrences: Sequence[Occurrence], count: int) -> list[list[Occurrence]]:
    rows: list[list[Occurrence]] = [[] for _ in range(count)]
    for o in occurrences:
        if not 0 <= o.cue < count:
            raise ValueError(f"{o.id}: cue {o.cue} is outside the {count} cues")
        rows[o.cue].append(o)
    for row in rows:
        row.sort(key=lambda o: o.start)
    return rows


def _splice(texts: Sequence[str], occurrences: Sequence[Occurrence], put: Mapping[str, str]) -> list[str]:
    out = []
    for text, row in zip(texts, _by_cue(occurrences, len(texts)), strict=True):
        for o in reversed(row):
            if text[o.start:o.end] != o.token:
                raise ValueError(f"{o.id}: the text no longer has {o.token!r} at {o.start}:{o.end}")
            if o.id in put:
                text = text[:o.start] + put[o.id] + text[o.end:]
        out.append(text)
    return out


def mask(texts: Sequence[str], occurrences: Sequence[Occurrence]) -> list[str]:
    """The cue texts with every occurrence replaced by `〔pNNN〕`, so no glyph is left for the model to repeat."""
    return _splice(texts, occurrences, {o.id: f"〔{o.id}〕" for o in occurrences})


def rewrite(texts: Sequence[str], occurrences: Sequence[Occurrence], glyphs: Mapping[str, str]) -> list[str]:
    """Put `glyphs[id]` at each listed occurrence and nowhere else; an id that is not an occurrence is an error."""
    known = {o.id for o in occurrences}
    if not set(glyphs) <= known:
        raise ValueError(f"not occurrences: {sorted(set(glyphs) - known)}")
    out = _splice(texts, occurrences, glyphs)
    if mask(out, _moved(len(texts), occurrences, glyphs)) != mask(texts, occurrences):
        raise ValueError("the text outside the pronoun spans changed")
    return out


def _moved(count: int, occurrences: Sequence[Occurrence], glyphs: Mapping[str, str]) -> list[Occurrence]:
    """The same occurrences located in the rewritten texts (a glyph can change length: TA is two letters)."""
    shift = [0] * count
    moved = []
    for o in sorted(occurrences, key=lambda o: (o.cue, o.start)):
        token = glyphs.get(o.id, o.token)
        start = o.start + shift[o.cue]
        moved.append(Occurrence(o.id, o.cue, start, start + len(token), token))
        shift[o.cue] += len(token) - len(o.token)
    return moved


def glyph(gender: str, *, plural: bool) -> str:
    """The glyph of a settled gender: F she, M he, O it, U TA; the plural form for a group."""
    table = _PLURAL_OF if plural else _SINGULAR_OF
    if gender not in table:
        raise ValueError(f"unknown gender {gender!r}")
    return table[gender]


def gender_of(token: str) -> str:
    """F/M/O/U of a written pronoun (他们 is M, TA们 is U)."""
    gender = GENDER_OF_GLYPH.get(token.removesuffix("们"))
    if gender is None:
        raise ValueError(f"not a pronoun: {token!r}")
    return gender


def class_defaults(section: str) -> dict[str, str]:
    """marker name (a class or a group kind, MARKERS) -> gender (F/M/O/U) or LOOKUP, read from the `〔NAME=token〕` markers of
    the channel's pronoun section.  Every name must be given exactly once and with a token the section can mean; anything
    else is an error."""
    given: dict[str, str] = {}
    for body in markers(section):
        for pair in body.split():
            name, _, token = pair.partition("=")
            if name == KINDS:
                continue
            if name not in MARKERS:
                raise ValueError(f"pronoun section: unknown class {name!r}")
            if name in given:
                raise ValueError(f"pronoun section: class {name} is given twice")
            if token == LOOKUP:
                given[name] = LOOKUP
            elif token in GENDER_OF_GLYPH:
                given[name] = GENDER_OF_GLYPH[token]
            else:
                raise ValueError(f"pronoun section: class {name} has no usable token {token!r}")
    missing = [name for name in MARKERS if name not in given]
    if missing:
        raise ValueError(f"pronoun section: no default for {missing}")
    if given["NAMED"] != LOOKUP or any(given[n] == LOOKUP for n in MARKERS if n != "NAMED"):
        raise ValueError("pronoun section: only NAMED may be a look-up")
    return given


def default_for(defaults: Mapping[str, str], cls: str, group: str = "single") -> tuple[str, str]:
    """(the channel's default gender, the marker it came from) of an object of class `cls` that is `group` (single,
    same_gender, mixed, unknown).  The one place that says which default a group gets: a mixed group has the MIXED
    default (not a thing: a THING keeps its own); a group of unknown gender has the UNKNOWN default where its class gives no
    gender of its own (TA, or a look-up); anything else has its class default."""
    own = defaults[cls]
    if group == "mixed" and own != "O":
        return defaults["MIXED"], "MIXED"
    if group == "unknown" and own in ("U", LOOKUP):
        return defaults["UNKNOWN"], "UNKNOWN"
    return own, cls


def mixed_kinds(section: str) -> tuple[str, ...]:
    """The kinds of group the channel section says are of both genders by common sense (`〔MIXEDOF=家长、观众〕`), once."""
    found = [pair.partition("=")[2] for body in markers(section) for pair in body.split() if pair.partition("=")[0] == KINDS]
    if len(found) != 1 or not found[0].strip("、"):
        raise ValueError(f"pronoun section: {KINDS} must be given exactly once and not empty")
    return tuple(k for k in found[0].split("、") if k)


def mixed_kind_in(kinds: Sequence[str], text: str) -> str:
    """The first of `kinds` that `text` (a group's reason) names, else ""."""
    return next((k for k in kinds if k in text), "")


def _section(root: Path) -> str:
    path = load_channel_profile(root).asset_file("subtitle_correction_principles")
    _, found, rest = path.read_text(encoding="utf-8").partition(HEADING)
    section, end, _ = rest.partition("\n## ")
    if not found or not end:
        raise ValueError(f"{path}: missing pronoun section")
    return section


def pronoun_section(root: Path) -> str:
    """The channel's pronoun section (§六 of its subtitle correction principles) with its class markers removed: for a
    reader outside the lane that puts the rule before a model (the lane's own readers have step_io.PRONOUN_RULE)."""
    return strip_markers(_section(root))


def load_class_defaults(root: Path) -> dict[str, str]:
    """`class_defaults` of the active channel profile's subtitle correction principles."""
    return class_defaults(_section(root))


def load_mixed_kinds(root: Path) -> tuple[str, ...]:
    """`mixed_kinds` of the active channel profile's subtitle correction principles."""
    return mixed_kinds(_section(root))
