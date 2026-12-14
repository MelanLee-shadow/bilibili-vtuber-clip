"""A gift name in a thank-you line is a member of a closed set, never a hearing's vote (SUB-12: gift names are not heard, they are copied; Fable verdict h1213-context-decide §二,).

Witness: clip 1016460 thanked 「谢谢〔观众〕的好运柚叶」; the recognisers heard 「永夜／用夜／用业／又叶」 and step 3 (a vote of
listening runs plus ad-hoc name lookups) wrote 「好运永夜」 in two of two runs.  Nothing in the lane compared the gift slot
with the one list that decides it: the channel's gift table (profile asset `gift_names`), and the gift records of
the stream itself when the danmaku file carries them (`type == "gift"` rows of danmaku/lines.json).

Relation (one definition, run by code before the subtitle is final):

- Thank-you line: a line holding a thanks word of lane_rules `knowledge_observe.viewer_thanks.thanks`.  Its gift slot is what
  stands after the last 的 / 送的 / 送了 / 送 of the clause that starts at the thanks word (「谢谢 ___ 的〔礼物〕」, the shape
  knowledge_observe.thanked_senders reads the sender from); a clause with none has no slot and is left alone.
- Name and source (补记八, h1213-context-decide; the weaker the likeness, the firmer the source).  A window of the slot is as
  long as the name and its right edge is the slot's end (the 补记二 E1 verdict; the sentence-final fillers, doubt_policy.FILLERS, not counted).
  A name followed by more words (「…好运永夜我真的很喜欢」) is left alone: a miss is cheaper than a wrong rewrite.

  | the window and the name | the source it needs |
  |---|---|
  | three characters or more, the whole window near the whole name syllable by syllable (name_sound.window_near) | the name is in this stream's gift records; only when the stream has no gift record at all, in the channel table |
  | two characters near syllable by syllable; or four or more differing in exactly one character | a record of this stream within WINDOW_S before the line, whose sender matches the line's (below) |

  A slot that already writes a name of either list letter for letter is right as written.  The window comparison is name_sound.window_near,
  the one near-sound definition this module uses: the whole window is compared syllable by syllable, and it does NOT count "a syllable left out"
  (near_sound does, which on a window of the name's own length meant any first or last character: 「真心陪伴」 was 「暖心陪伴」).  A stream
  with gift records never falls through to the table: a name it did not record is not a gift here, or was missed, and is left alone.  A name of
  two characters is never evidence by sound alone, from either list (「谢谢你的主机」 was written 「足迹」, 「笔芯」 for 「比心」).
- One name near the place: the window is rewritten as that name and the change is recorded.  Two or more names near one
  place (or one name near two different windows): the line is held (`vote_conflicts`; pending when the names sound different,
  the path near_sound_terms uses; one sound written two ways is the lane's spelling doubt, never an audio hold); the words stay and the wide listening round of step 9 decides.
- Backstop: `mark` (write_subtitles, after every step-3 path) holds a line whose gift place is still near a name and
  unequal to it, whatever the reason the rewrite did not happen (a layout refusal restored the row).  Step 9's review
  rewrites pass `settle_edits` (settle_review): a rewrite is given the same rewrite, or dropped where it would be held.
- This stream's gift records in time (补记六, 补记八): a thank-you line MATCHES one of the stream's gift records when all three
  hold: the record was sent within WINDOW_S seconds before the line starts; its sender matches (`_same_sender`: the letters between the thanks
  word and 的 / 送 and the record's user name contain one another, or are near in sound (name_sound.window_near when the two are of one length, else near_sound); a pronoun, a group word
  (你, 你们, 大家, 各位 ...: lane_rules `viewer_thanks.no_sender`) or a single character is no sender, on either side: 「你」 is not in 「爱你的猫」, 「大家」 is not
  「大家好呀」); and the END of the gift slot stands to the record's gift name as the table's second row says.  The gift name is then written as the
  record's.  Matching two records of different gift names holds the line (as a place near two names does).  A window that already writes some name
  of the evidence letter for letter is right as written (星愿／星语水晶球 are both gifts).  Decided before the sound tier: one place, one decision.
- A line without a thanks word is never read: 「棉花糖」 in an ordinary sentence is an ordinary word.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import chat_window, name_sound, text_overlap
from .lane_rules import rules

if TYPE_CHECKING:
    from .doubt_policy import FinalDoubt
    from .runner import Ctx

RECORD = "subs/gift_names.json"
WINDOW_S = 360.0           # a gift record this long before the line's start or less can be the one the line thanks for (h1213-gift-delay: 14 of 15 pairs by sender and name within 311 s)
RECORD_MIN_LEN = 4         # a gift name of fewer characters is never matched by "differs in one character"
PAIR_LEN = 2               # a gift name of exactly this many characters is matched only by a near sound AND a record of this stream in time, from its sender
SOUND_MIN_LEN = 3          # a name shorter than this is never rewritten to by a sound alone, whatever list it is in
LABELS = {"gift_record": "本场礼物记录", "gift_table": "礼物表"}      # where the spelling came from, in the order they are read
_CLAUSE_END = re.compile(r"[，,。.！!？?；;\n]")
_BOUNDARY = re.compile(r"送的|送了|送|的")
_RUN = re.compile(r"[一-鿿A-Za-z0-9（）()]+")
HOLD_REASON = "礼物位置「{written}」与礼物名{names}近音而写法不同，没有一个能凭听写定字，须复听裁决（不改字）"


@dataclass(frozen=True)
class Place:
    start: int
    end: int
    written: str
    name: str
    source: str


@dataclass(frozen=True)
class Record:
    """One gift of this stream's recorder: seconds on the clip's clock, the user it came from, the gift's name."""
    t_s: float
    sender: str
    name: str


@dataclass
class Scan:
    fixes: list[Place] = field(default_factory=list)
    holds: list[tuple[str, list[str]]] = field(default_factory=list)      # (the written window, the names near it)


def table_names() -> tuple[str, ...]:
    """The channel's gift table, through the profile's `gift_names` entry (the way gemini_slice_jingting reads it)."""
    from .channel import profile

    payload = json.loads(profile().asset_file("gift_names").read_text(encoding="utf-8"))
    return tuple(dict.fromkeys(str(n).strip() for n in payload["names"] if str(n).strip()))


def record_names(clip_dir: Path) -> tuple[str, ...]:
    """The gifts this stream's recorder saw (gift rows of the clip's danmaku file, whole-broadcast lookback included)."""
    return tuple(dict.fromkeys(str(r["gift_name"]).strip() for r in chat_window.rows(clip_dir)
                               if r.get("type") == "gift" and str(r.get("gift_name") or "").strip()))


def records(clip_dir: Path) -> tuple[Record, ...]:
    """The gift rows of the clip's danmaku file with their time and sender (a row without either is no record for the window rule)."""
    found = []
    for r in chat_window.rows(clip_dir):
        name, sender = str(r.get("gift_name") or "").strip(), " ".join(str(r.get("sender") or "").split())
        if r.get("type") == "gift" and name and sender and isinstance(r.get("t_s"), int | float):
            found.append(Record(float(r["t_s"]), sender, name))
    return tuple(found)


def cue_start_s(ctx: Ctx, doubt: Mapping[str, Any]) -> float:
    """Where the doubt's sentence starts on the clip's clock (the clock of danmaku/lines.json), by the lane's one reading of a
    doubt's time (subtitle_track.doubt_span).  A row with no time cannot be placed against the stream's gift records: an error."""
    from .subtitle_track import doubt_span

    clip = getattr(getattr(ctx, "state", None), "data", {}).get("clip") or {}
    span = doubt_span(doubt, {}, int(clip.get("start_ms") or 0))     # type: ignore[arg-type]
    if span is None:
        raise ValueError(f"doubt {doubt.get('id')} has no time (start_s, abs_start_ms): it cannot be placed against the gift records")
    return span[0]


def _line_start(ctx: Ctx, doubt: Mapping[str, Any], text: str, recs: Sequence[Record]) -> float | None:
    return cue_start_s(ctx, doubt) if slots(text) and any(len(r.name) >= PAIR_LEN for r in recs) else None      # a time is needed only where a record could match


def tiers(clip_dir: Path) -> list[tuple[str, tuple[str, ...]]]:
    return [("gift_record", record_names(clip_dir)), ("gift_table", table_names())]


def slots(text: str) -> list[tuple[int, str]]:
    """(offset, text) of the gift slot of every thanks word in `text`."""
    return [(offset, slot) for _sender, offset, slot in sender_slots(text)]


def sender_slots(text: str) -> list[tuple[str, int, str]]:
    """(sender, offset, slot) of every thanks word in `text`: the sender is what stands between the thanks word and the 的 / 送 that
    opens the gift slot."""
    thanks = [t for t in rules("knowledge_observe")["viewer_thanks"]["thanks"]]
    starts = sorted((m.start(), m.end()) for t in thanks for m in re.finditer(re.escape(t), text))
    found: list[tuple[str, int, str]] = []
    for i, (_start, after) in enumerate(starts):
        end_m = _CLAUSE_END.search(text, after)
        end = min([end_m.start() if end_m else len(text), *(s for s, _ in starts[i + 1:])])
        bounds = list(_BOUNDARY.finditer(text, after, end))
        if bounds:
            found.append((text[after:bounds[-1].start()].strip(" ，,、:："), bounds[-1].end(), text[bounds[-1].end():end]))
    return found


def slot_end(text: str, offset: int, slot: str) -> int:
    """Where the gift name of the slot must end: the end of the slot's last run of characters, the trailing fillers
    (doubt_policy.FILLERS) of that end not counted."""
    from .doubt_policy import FILLERS

    runs = list(_RUN.finditer(slot))
    if not runs:
        return offset
    end = offset + runs[-1].end()
    while end > offset + runs[-1].start() and text[end - 1] in FILLERS:
        end -= 1
    return end


def no_sender_words() -> frozenset[str]:
    """What a line says in the sender place that is no one's name: the words of lane_rules `knowledge_observe.viewer_thanks.no_sender` (the criterion
    is written beside them)."""
    cfg = rules("knowledge_observe")["viewer_thanks"]["no_sender"]
    return frozenset(text_overlap.key(w) for w in (*cfg["pronouns"], *cfg["general_terms"]))


def is_sender(name: str) -> bool:
    """A name that can tell one viewer from another: not a single character, not a word that could call anyone present (`no_sender_words`; a
    trailing 们 is the plural of the same word: 你们, 朋友们)."""
    key, words = text_overlap.key(name), no_sender_words()
    return len(key) >= 2 and key not in words and key.removesuffix("们") not in words


def _same_sender(sender: str, user: str) -> bool:
    """The thank-you line's sender and a record's user name, both real senders (`is_sender`): one holds the other, or they are near in
    sound (two names of one length: whole against whole, `name_sound.window_near`, so a first or last character off is no match; else
    `near_sound`).  「你」 is not in 「爱你的猫」, 「大家」 is not 「大家好呀」: a pronoun or a group word is no one's name."""
    if not (is_sender(sender) and is_sender(user)):
        return False
    a, b = text_overlap.key(sender).casefold(), text_overlap.key(user).casefold()
    if a in b or b in a:
        return True
    return name_sound.window_near(sender, user) if len(a) == len(b) else name_sound.near_sound(sender, user)       # two names of one length: whole name against whole name


def _one_character_apart(written: str, name: str) -> bool:
    """Equal length on letters and digits (a symbol is no position: 「处女座说烁」 is not one character off 「处女座·烁」) and exactly one position
    differs, a Han character on both sides (a letter is never swapped: the rule of `name_sound.window_near`)."""
    a, b = text_overlap.key(written), text_overlap.key(name)
    off = [(x, y) for x, y in zip(a, b, strict=True) if x != y] if len(a) == len(b) else []
    return len(off) == 1 and all("一" <= c <= "鿿" for c in off[0])


def _record_relation(written: str, name: str) -> bool:
    """The weaker relations that need a record of this stream in time from the sender: two characters near syllable by syllable
    (`name_sound.window_near`), four or more differing in exactly one character.  Three characters have neither."""
    if len(name) == PAIR_LEN:
        return written != name and name_sound.window_near(written, name)
    return len(name) >= RECORD_MIN_LEN and _one_character_apart(written, name)


def window_matches(text: str, sender: str, offset: int, slot: str, start_s: float, recs: Sequence[Record]
                   ) -> list[tuple[int, int, str]]:
    """The gift records the slot's END is one character off (module note, 补记六): (start, end, name) of each distinct matching name."""
    final = slot_end(text, offset, slot)
    found: dict[str, tuple[int, int, str]] = {}
    for rec in recs:
        n = len(rec.name)
        if (n < PAIR_LEN or not 0 <= start_s - rec.t_s <= WINDOW_S or final - n < offset
                or not _RUN.fullmatch(text[final - n:final]) or not _record_relation(text[final - n:final], rec.name)
                or not _same_sender(sender, rec.sender)):
            continue
        found.setdefault(rec.name, (final - n, final, rec.name))
    return list(found.values())


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def usable(evidence: Sequence[tuple[str, Sequence[str]]]) -> list[tuple[str, tuple[str, ...]]]:
    """The evidence lists as `scan` reads them: from the channel table only names of SOUND_MIN_LEN characters or more."""
    return [(src, tuple(n for n in names if src != "gift_table" or len(n) >= SOUND_MIN_LEN)) for src, names in evidence]


def scan(text: str, evidence: Sequence[tuple[str, Sequence[str]]], *, start_s: float | None = None,
         recs: Sequence[Record] = ()) -> Scan:
    """Every gift slot of the thank-you line `text` against the evidence lists (see the module note).  `start_s` (where the line
    starts on the clip's clock) and `recs` (the stream's gift records) let the window rule decide a slot first; a line whose start
    is not known is read by the sound tiers only."""
    out = Scan()
    evidence = usable(evidence)
    all_names = [n for _src, names in evidence for n in names]
    has_records = any(names for src, names in evidence if src == "gift_record")
    for sender, offset, slot in sender_slots(text):
        final = slot_end(text, offset, slot)
        runs = [(offset + m.start(), m.group()) for m in _RUN.finditer(slot)]
        exact = [(base + i, base + i + len(n), n) for base, run in runs for n in all_names
                 for i in range(len(run) - len(n) + 1) if run[i:i + len(n)] == n]
        matched = [] if start_s is None else [m for m in window_matches(text, sender, offset, slot, start_s, recs)
                                              if not any(m[0] >= s_ and m[1] <= e for s_, e, _n in exact)]       # a name written right stays
        if matched:
            if len(matched) == 1:
                out.fixes.append(Place(matched[0][0], matched[0][1], text[matched[0][0]:matched[0][1]], matched[0][2], "gift_record"))
            else:
                out.holds.append((text[min(s_ for s_, *_r in matched):final], [n for *_s, n in matched]))
            continue
        for source, names in evidence:
            if source == "gift_table" and has_records:
                break                   # a stream with gift records never falls through to the table: a name it did not record is not a gift here
            hits: list[tuple[int, int, str]] = []
            for base, run in runs:
                for name in (n for n in names if len(n) >= SOUND_MIN_LEN):
                    for i in range(len(run) - len(name) + 1):
                        span, window = (base + i, base + i + len(name)), run[i:i + len(name)]
                        if span[1] != final or window == name or not name_sound.window_near(window, name):
                            continue
                        if any((span[0] >= s and span[1] <= e) or (n == name and _overlap(span, (s, e))) for s, e, n in exact):
                            continue                # a name written right, or a window beside it
                        hits.append((*span, name))
            if not hits:
                continue
            for cluster in _clusters(sorted(hits)):
                names_near = list(dict.fromkeys(n for *_s, n in cluster))
                windows = list(dict.fromkeys((s, e) for s, e, _n in cluster))
                head = text[min(s for s, _e, _n in cluster):max(e for _s, e, _n in cluster)]
                if len(names_near) == 1 and len(windows) == 1:
                    out.fixes.append(Place(windows[0][0], windows[0][1], text[windows[0][0]:windows[0][1]], names_near[0], source))
                else:
                    out.holds.append((head, names_near))
            break
    return out


def _clusters(hits: Sequence[tuple[int, int, str]]) -> list[list[tuple[int, int, str]]]:
    """Hits that share a character, in order: one place of the slot."""
    groups: list[list[tuple[int, int, str]]] = []
    for hit in hits:
        if groups and hit[0] < max(e for _s, e, _n in groups[-1]):
            groups[-1].append(hit)
        else:
            groups.append([hit])
    return groups


def rewritten(text: str, fixes: Sequence[Place]) -> str:
    """`text` with each fixed window written as its name (the window is as long as the name: no later offset moves)."""
    for p in sorted(fixes, key=lambda p: -p.start):
        text = text[:p.start] + p.name + text[p.end:]
    return text


def _is_reviewer(doubt: Mapping[str, Any]) -> bool:
    from .step3_evidence import REVIEWER_SOURCE

    return doubt.get("source") == REVIEWER_SOURCE


def settle(ctx: Ctx, doubts: Sequence[FinalDoubt], text_of: Callable[[FinalDoubt], str],
           rewrite: Callable[[FinalDoubt, str, Sequence[Any]], None]) -> list[dict[str, Any]]:
    """Rewrite the gift slots of the thank-you lines among `doubts` that are near one name of the evidence, and write
    subs/gift_names.json (every change and every line left held).  Returns the changes as name_consistency's NameFix rows
    (`cue_id`, `doubt_id` added), in the coordinates of the text they stand in before this pass."""
    evidence, recs, changes, held = tiers(ctx.clip_dir), records(ctx.clip_dir), [], []
    for doubt in doubts:
        text = text_of(doubt)
        if not text or _is_reviewer(doubt):
            continue
        found = scan(text, evidence, start_s=_line_start(ctx, doubt, text, recs), recs=recs)
        held += [{"cue_id": doubt.get("cue_id"), "written": w, "near": n} for w, n in found.holds]
        fixes = [{"from": p.written, "to": p.name, "group": "gift", "place": f"{doubt.get('cue_id')}@{p.start}", "start": p.start,
                  "end": p.end, "stage": 0, "spelling_source": p.source, "reason": "礼物名取封闭集合，不凭听写（SUB-12）",
                  "cue_id": doubt.get("cue_id"), "doubt_id": doubt.get("id")} for p in found.fixes]
        if fixes:
            rewrite(doubt, rewritten(text, found.fixes), fixes)
            changes += fixes
    path = ctx.clip_dir / RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"changes": changes, "held": held, "evidence": {s: list(n) for s, n in evidence}},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return changes


def mark(ctx: Ctx, doubts: Sequence[FinalDoubt]) -> list[tuple[Any, str, list[str]]]:
    """Hold each thank-you line whose gift place is still not a name of the evidence: near two or more names, or near one and
    written differently (the rewrite did not stand).  The words are untouched; the doubt carries the candidates as an ordinary
    spelling conflict (mark_doubt: names that sound different are pending and held; names of one sound are the lane's spelling doubt, which is
    never an audio hold: doubt_policy.is_hold).  Returns (cue_id, written, names)."""
    from .name_consistency import decided_text
    from .playbook_vote import mark_doubt

    evidence, recs, marked = tiers(ctx.clip_dir), records(ctx.clip_dir), []
    for doubt in doubts:
        text = decided_text(doubt)
        if not text or _is_reviewer(doubt):
            continue
        found = scan(text, evidence, start_s=_line_start(ctx, doubt, text, recs), recs=recs)
        for written, names in [*found.holds, *((text[p.start:p.end], [p.name]) for p in found.fixes)]:
            doubt.setdefault("candidates", [])
            conflict = {"candidates": [written, *names], "phonetic": "near"}
            mark_doubt(doubt, {"vote_conflicts": [conflict]}, why=HOLD_REASON.format(written=written, names="、".join(names)))
            marked.append((doubt.get("cue_id"), written, names))
    return marked


def settle_edits(ctx: Ctx, edited: dict[int, Any], track: Sequence[Mapping[str, Any]], skipped: list[str]) -> dict[int, Any]:
    """Step 9's review rewrites (settle_review): a rewritten sentence gets the same rewrite of its gift place; one that
    would be held (a place near two names) is not applied, the sentence keeps the text it had."""
    evidence, recs, out = tiers(ctx.clip_dir), records(ctx.clip_dir), dict(edited)
    for n, cue in edited.items():
        text = str(cue["text"])
        if text == track[n - 1]["text"]:
            continue
        found = scan(text, evidence, start_s=float(cue.get("start_s", track[n - 1]["start_s"])) if recs else None, recs=recs)
        if found.holds:
            out.pop(n)
            skipped.append(f"subtitle fix {n} not applied: its gift place is near more than one name of the closed gift list: {found.holds}"[:200])
        elif found.fixes:
            out[n] = dict(cue, text=rewritten(text, found.fixes))
    return out


def summary(changes: Sequence[Mapping[str, Any]]) -> str:
    """The PROCESS words of the pass (the gift changes among `changes`)."""
    gift = [c for c in changes if c.get("group") == "gift"]
    detail = "；".join(f"{c.get('cue_id')}「{c['from']}」→「{c['to']}」（{LABELS[c['spelling_source']]}）" for c in gift)
    return f"礼物名（致谢句里取封闭集合，SUB-12）：改 {len(gift)} 处" + ("：" + detail if detail else "")


def drop_reverted(clip_dir: Path, cue_ids: Collection[Any]) -> None:
    """The playbook layout refused the rows of `cue_ids`: their gift changes did not happen, so the record no longer lists them."""
    path = clip_dir / RECORD
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["changes"] = [c for c in doc["changes"] if c["cue_id"] not in cue_ids]
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
